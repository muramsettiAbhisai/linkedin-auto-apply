"""Orchestration: launches agents until the target is met, records results,
and sends the summary email."""

import os
import asyncio

from pydantic import BaseModel, Field

from browser_use import Agent, Browser

from . import db
from .config import Applicant
from .emailer import send_summary_email
from .llm import build_llm, is_quota_error, model_chain
from .prompts import apply_task, normalize_location, search_urls
from .tools import build_tools


# ---- structured output schema — what the agent must hand back ----
class JobApplication(BaseModel):
    title: str = Field(description="Job title")
    company: str = Field(description="Company / employer name")
    location: str = Field(default="", description="Job location")
    url: str = Field(default="", description="Link to the job posting")
    status: str = Field(description="One of: applied, failed, skipped")
    notes: str = Field(default="", description="Short note, e.g. why skipped/failed")


class ApplicationReport(BaseModel):
    applications: list[JobApplication] = Field(default_factory=list)
    summary: str = Field(default="", description="One-line overall summary")


def build_browser() -> Browser:
    # keep_alive=True so an agent finishing/failing never tears down the shared
    # Chrome we connected to over CDP (each agent gets its own session object).
    cdp_url = os.getenv("CDP_URL", "http://localhost:9222")
    return Browser(cdp_url=cdp_url, keep_alive=True)


def _extract_report(history) -> ApplicationReport | None:
    """Pull the structured ApplicationReport out of the agent history."""
    # Preferred: structured_output property
    try:
        out = history.structured_output
        if isinstance(out, ApplicationReport):
            return out
        if out:
            return ApplicationReport.model_validate(
                out if isinstance(out, dict) else out.model_dump()
            )
    except Exception:
        pass
    # Fallback: parse the final result JSON (raw, or embedded in prose)
    try:
        final = history.final_result()
        if final:
            try:
                return ApplicationReport.model_validate_json(final)
            except Exception:
                import re
                m = re.search(r"\{.*\}", final, re.S)
                if m:
                    return ApplicationReport.model_validate_json(m.group(0))
    except Exception:
        pass
    return None


async def run_async(run_id: int, keywords: str, location: str, count: int,
                    send_email: bool = True):
    ap = Applicant()

    def log(msg):
        db.append_log(run_id, msg)
        print(f"[run {run_id}] {msg}")

    available_files = [
        p for p in (ap.resume_path, ap.resume_ml_path) if p and os.path.exists(p)
    ]
    if not available_files:
        log("⚠️ No resume files found — applications may be limited to no-upload forms.")

    def on_step(*_args, **_kwargs):
        # keep the dashboard's log alive with a heartbeat per step
        db.append_log(run_id, "…agent step")

    chain = model_chain()
    max_steps = int(os.getenv("AGENT_MAX_STEPS", "80"))
    max_attempts = int(os.getenv("MAX_ATTEMPTS_PER_RUN", "4"))
    daily_cap = int(os.getenv("MAX_APPLICATIONS_PER_DAY", "15"))

    model_idx = 0
    urls = search_urls(keywords, normalize_location(location))
    run_tools = build_tools(run_id, search_urls=urls,
                            avoid_companies=ap.avoid_companies,
                            exclude_locations=ap.exclude_locations)
    # ONE instance per run — instant DB writes make dedupe state survive
    # across attempts

    def run_applied() -> int:
        """Source of truth: successful applies recorded for THIS run."""
        row = db.get_run(run_id)
        return row["applied_count"] if row else 0

    try:
        # ---- keep launching agents until the target is met ----
        # remaining is recomputed from the DB EVERY attempt, because the
        # record_application tool writes instantly mid-attempt.
        for attempt in range(1, max_attempts + 1):
            already_today = db.applied_today_count()
            if already_today >= daily_cap:
                log(f"🛑 Daily safety cap reached ({already_today}/{daily_cap}) — "
                    "stopping (protects the LinkedIn account).")
                break
            remaining = min(count - run_applied(), daily_cap - already_today)
            if remaining <= 0:
                break
            primary = chain[min(model_idx, len(chain) - 1)]
            fallback = (chain[model_idx + 1]
                        if model_idx + 1 < len(chain) else None)
            log(f"Attempt {attempt}/{max_attempts}: need {remaining} more | "
                f"today {already_today}/{daily_cap} | model={primary}"
                + (f" (fallback={fallback})" if fallback else ""))

            task_text = apply_task(keywords, location, remaining, ap,
                                   already_applied=db.applied_identifiers())
            first_url = urls[0]
            apply_browser = build_browser()
            try:
                apply_agent = Agent(
                    task=task_text,
                    llm=build_llm(primary),
                    fallback_llm=build_llm(fallback) if fallback else None,
                    browser=apply_browser,
                    tools=run_tools,  # dedupe check + INSTANT recording
                    # open the exact search URL ourselves — small models rewrite
                    # URLs from memory and silently break the filters
                    initial_actions=[{"navigate": {"url": first_url}}],
                    output_model_schema=ApplicationReport,
                    available_file_paths=available_files,
                    register_new_step_callback=on_step,
                    # token savers: minimal system prompt + low-res vision
                    flash_mode=True,
                    vision_detail_level="low",
                    # 8 history items made the model forget its own progress
                    # and re-evaluate jobs; 12 costs a little more per call
                    # but calls (RPD) are the scarce resource, not tokens
                    max_history_items=12,
                    # batch more form-fills per LLM call — fewer round-trips
                    max_actions_per_step=8,
                )
                history = await apply_agent.run(max_steps=max_steps)
            finally:
                try:
                    await apply_browser.stop()
                except Exception:
                    pass

            # Backfill from the final report ONLY what the instant tool didn't
            # already record (match by company, case-insensitive).
            recorded = {(a["company"] or "").strip().lower()
                        for a in db.applications_for_run(run_id)}
            report = _extract_report(history)
            backfilled = 0
            for j in (report.applications if report else []):
                if (j.company or "").strip().lower() not in recorded:
                    db.add_application(run_id, j.title, j.company, j.location,
                                       j.url, j.status, j.notes)
                    backfilled += 1
            applied_now = run_applied()
            log(f"Attempt {attempt}: {applied_now}/{count} applied this run "
                f"({backfilled} backfilled from report).")

            if applied_now >= count:
                break  # target met
            if is_quota_error(history):
                if model_idx + 1 < len(chain):
                    model_idx += 1
                    log(f"⚠️ Quota hit on {primary} → switching to {chain[model_idx]}")
                else:
                    log("🛑 All models quota-exhausted — stopping attempts.")
                    break
            elif applied_now == 0 and attempt >= 2:
                errs = [e for e in (history.errors() if history else []) if e]
                if errs:
                    log(f"⚠️ Agent error: {errs[-1][:150]}")
                log("No progress after retry — stopping attempts.")
                break

        # -------- email summary (HTML via SMTP, no browser) --------
        if send_email:
            log("Sending summary email via SMTP…")
            first_name = ap.name.split()[0].title() if ap.name else ""
            run_apps = db.applications_for_run(run_id)
            applied = run_applied()
            try:
                sent = send_summary_email(ap.notify_email, keywords, applied,
                                          run_apps, first_name)
            except Exception as e:
                sent = False
                log(f"⚠️ SMTP error: {e}")
            db.set_email_sent(run_id, sent)
            if sent:
                log(f"Summary email sent to {ap.notify_email}. ✅")
            else:
                log("⚠️ Email not sent — set SMTP_USER and SMTP_APP_PASSWORD in .env "
                    "(create an App Password at https://myaccount.google.com/apppasswords).")

        db.set_run_status(run_id, "done")
        log("Run complete. ✅")

    except Exception as e:
        db.set_run_status(run_id, "error", str(e))
        log(f"ERROR: {e}")
        raise


def run_sync(keywords: str, location: str, count: int, send_email: bool = True) -> int:
    """Blocking entry point — creates a run row and executes it."""
    db.init_db()
    run_id = db.create_run(keywords, location, count)
    asyncio.run(run_async(run_id, keywords, location, count, send_email))
    return run_id

"""Browser-use + Gemini agent that searches LinkedIn Jobs, applies via
Easy Apply, records every application, and emails a summary via Gmail.

It connects to your ALREADY-RUNNING, ALREADY-LOGGED-IN Chrome over the
DevTools protocol (CDP) so no passwords are ever typed by the agent.

Start Chrome first with:
    open -a "Google Chrome" --args --remote-debugging-port=9222

Run standalone:
    python agent_runner.py --keywords "sde-1 mle-1 ds-1" --count 3
Or drive it from the Streamlit dashboard (app.py).
"""

import os
import asyncio
import argparse
from datetime import datetime

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from browser_use import Agent, Browser, ChatGoogle, Tools

import db


# --------------------------------------------------------------------------
# Custom agent tool: deterministic dedupe against the local DB
# --------------------------------------------------------------------------
def build_tools(run_id: int) -> Tools:
    """One application per company — enforced against the DB (past runs)
    AND an in-memory set shared across every attempt of this run.
    record_application writes the DB IMMEDIATELY on submit, so a crashed
    attempt can never leave real LinkedIn applications unrecorded."""
    tools = Tools()
    cleared: set[str] = set()

    @tools.action(
        description=(
            "MUST be called before clicking Easy Apply on any job. Checks the "
            "local application database. Returns SKIP if ANY role at this "
            "company was already applied to (one application per company), "
            "or OK if it is safe to apply."
        )
    )
    def check_already_applied(job_title: str, company: str) -> str:
        key = (company or "").strip().lower()
        if db.has_applied(job_title, company) or key in cleared:
            return (f"SKIP — an application was already sent to '{company}'. "
                    "Only ONE application per company is allowed (multiple "
                    "applications look like spam). Move to the next job.")
        if key:
            cleared.add(key)
        return f"OK — no previous application to '{company}'. Safe to apply."

    @tools.action(
        description=(
            "MUST be called IMMEDIATELY after the application-submitted "
            "confirmation appears (status='applied'), and also when you skip "
            "or fail a job (status='skipped'/'failed'). Saves the result to "
            "the local database instantly."
        )
    )
    def record_application(job_title: str, company: str, status: str,
                           url: str = "", location: str = "",
                           notes: str = "") -> str:
        db.add_application(run_id, job_title, company, location, url,
                           status, notes)
        return f"Recorded {status}: {job_title} @ {company}."

    return tools

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))


# --------------------------------------------------------------------------
# Structured output schema — what the agent must hand back
# --------------------------------------------------------------------------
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


# --------------------------------------------------------------------------
# Config loaded from .env
# --------------------------------------------------------------------------
class Applicant:
    def __init__(self):
        self.name = os.getenv("APPLICANT_NAME", "")
        self.email = os.getenv("APPLICANT_EMAIL", "")
        self.phone = os.getenv("APPLICANT_PHONE", "")
        self.resume_path = os.getenv("RESUME_PATH", "")          # SDE/backend roles
        self.resume_ml_path = os.getenv("RESUME_PATH_ML", "")    # DS/ML/AI roles
        self.notify_email = os.getenv("NOTIFY_EMAIL", self.email)
        # professional profile used to answer screening questions
        self.years_experience = os.getenv("YEARS_EXPERIENCE", "")
        self.current_ctc = os.getenv("CURRENT_CTC", "")
        self.expected_ctc = os.getenv("EXPECTED_CTC", "")
        self.notice_period = os.getenv("NOTICE_PERIOD", "")
        # companies to NEVER apply to (tier-1 / tier-2, comma-separated)
        self.avoid_companies = [
            c.strip() for c in os.getenv("AVOID_COMPANIES", "").split(",") if c.strip()
        ]


def build_llm(model: str | None = None) -> ChatGoogle:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Put it in linkedin_automation/.env"
        )
    model = model or os.getenv("GEMINI_MODEL", "gemini-flash-latest")
    # Cap thinking: uncapped thoughts were eating the whole output budget and
    # truncating action JSON (MAX_TOKENS). API differs per family:
    #   - gemini-flash-latest (3.5 Flash) & 2.5 family -> thinking_budget (tokens)
    #   - gemini-3-flash-preview / 3.1 lite            -> thinking_level
    think: dict = {}
    if model in ("gemini-flash-latest",) or "2.5" in model or "3.5" in model:
        think["thinking_budget"] = 1024
    else:
        think["thinking_level"] = "low"
    return ChatGoogle(
        model=model,
        api_key=api_key,
        temperature=0.2,
        max_output_tokens=16384,
        **think,
    )


# Free Gemini models to rotate through when quota (429) is hit, BEST-FIRST:
# 3.5 Flash (20 req/day) -> 3 Flash (20/day) -> 3.1 Flash Lite (500/day).
DEFAULT_MODEL_CHAIN = [
    "gemini-flash-latest",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
]


def model_chain() -> list[str]:
    """The ordered list of models to try. GEMINI_MODEL_CHAIN overrides;
    otherwise GEMINI_MODEL (if set) leads the default chain."""
    raw = os.getenv("GEMINI_MODEL_CHAIN")
    if raw:
        return [m.strip() for m in raw.split(",") if m.strip()]
    chain = list(DEFAULT_MODEL_CHAIN)
    primary = os.getenv("GEMINI_MODEL")
    if primary:
        if primary in chain:
            chain.remove(primary)
        chain = [primary] + chain
    return chain


def _is_quota_error(history) -> bool:
    """True if the agent failed because a model's free quota was exhausted."""
    try:
        for e in history.errors():
            if e and ("RESOURCE_EXHAUSTED" in e or "429" in e):
                return True
    except Exception:
        pass
    return False


def build_browser() -> Browser:
    # keep_alive=True so an agent finishing/failing never tears down the shared
    # Chrome we connected to over CDP (each agent gets its own session object).
    cdp_url = os.getenv("CDP_URL", "http://localhost:9222")
    return Browser(cdp_url=cdp_url, keep_alive=True)


# --------------------------------------------------------------------------
# Task prompts
# --------------------------------------------------------------------------
# Candidate background used to answer screening questions. Personal —
# loaded from a gitignored file (CANDIDATE_SUMMARY_FILE, default
# candidate_summary.txt next to this script). Falls back to a generic line.
def _load_candidate_summary() -> str:
    path = os.getenv(
        "CANDIDATE_SUMMARY_FILE",
        os.path.join(os.path.dirname(__file__), "candidate_summary.txt"),
    )
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "See the attached resume for education, experience and skills."


CANDIDATE_SUMMARY = _load_candidate_summary()

# Location values that mean "no location filter / worldwide".
_ANYWHERE = {"", "anything", "any", "anywhere", "worldwide", "world", "global"}


def _normalize_location(location: str) -> str:
    return "" if (location or "").strip().lower() in _ANYWHERE else location.strip()


def _search_urls(keywords: str, location: str) -> list[str]:
    """Pre-built LinkedIn search URLs: Easy Apply + Entry/Associate level,
    posted recently + newest first (early applicants get far better response
    rates), Worldwide (geoId 92000000) unless a specific location is given."""
    from urllib.parse import quote
    posted_within = os.getenv("JOB_POSTED_WITHIN_SECONDS", "86400")  # last 24h
    urls = []
    for kw in [k.strip() for k in keywords.split(",") if k.strip()]:
        base = (
            f"https://www.linkedin.com/jobs/search/?keywords={quote(kw)}"
            f"&f_AL=true&f_E=2%2C3&f_TPR=r{posted_within}&sortBy=DD"
        )
        if location:
            base += f"&location={quote(location)}"
        else:
            base += "&location=Worldwide&geoId=92000000"
        urls.append(base)
    return urls


# The full agent task prompt lives in a gitignored file (PROMPT_TEMPLATE_FILE,
# default prompt_template.txt next to this script) with {placeholders} filled
# in by apply_task(). Write your own — see README.
def _load_prompt_template() -> str:
    path = os.getenv(
        "PROMPT_TEMPLATE_FILE",
        os.path.join(os.path.dirname(__file__), "prompt_template.txt"),
    )
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        raise SystemExit(
            f"Prompt template not found: {path}\n"
            "Create prompt_template.txt (see README for the expected "
            "{placeholders}) or set PROMPT_TEMPLATE_FILE."
        )


def apply_task(keywords: str, location: str, count: int, ap: Applicant,
               already_applied: list[str] | None = None) -> str:
    avoid = ", ".join(ap.avoid_companies) if ap.avoid_companies else "(none)"
    location = _normalize_location(location)
    sde_pdf = os.path.basename(ap.resume_path) if ap.resume_path else "resume.pdf"
    ml_pdf = os.path.basename(ap.resume_ml_path) if ap.resume_ml_path else "resume_ML.pdf"
    urls = "\n".join(f"   {u}" for u in _search_urls(keywords, location))
    dedupe = ""
    if already_applied:
        dedupe = ("\nCOMPANIES ALREADY APPLIED TO (skip all their jobs instantly):\n  "
                  + "; ".join(already_applied) + "\n")
    return _load_prompt_template().format(
        count=count,
        name=ap.name,
        email=ap.email,
        phone=ap.phone,
        years_experience=ap.years_experience or "1 year",
        current_ctc=ap.current_ctc,
        expected_ctc=ap.expected_ctc,
        notice_period=ap.notice_period,
        candidate_summary=CANDIDATE_SUMMARY,
        sde_pdf=sde_pdf,
        ml_pdf=ml_pdf,
        avoid=avoid,
        dedupe=dedupe,
        urls=urls,
    ).strip()


# ---- email design tokens (mobile-first, email-safe) ----
_INK = "#191b1f"
_MUTED = "#6d7380"
_PAPER = "#faf9f6"
_LINE = "#e8e5de"
_BLUE = "#0a66c2"
_MONO = "'SF Mono',Menlo,Consolas,'Courier New',monospace"
_SANS = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_SERIF = "Georgia,'Times New Roman',serif"

_STATUS = {
    "applied": ("#0e7c42", "APPLIED"),
    "skipped": ("#8a8f98", "SKIPPED"),
    "failed":  ("#b3261e", "FAILED"),
}


def _job_card(a: dict) -> str:
    """One stacked card per job — readable at 360px, no side-by-side columns."""
    color, label = _STATUS.get(a.get("status", ""), (_MUTED, (a.get("status") or "?").upper()))
    title = a.get("title") or "Untitled role"
    if a.get("url"):
        title = (f'<a href="{a["url"]}" style="color:{_INK};text-decoration:none;">'
                 f'{title}</a>')
    note = a.get("notes") or ""
    note_html = (f'<span style="color:{_MUTED};"> · {note}</span>' if note else "")
    return (
        f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        f'style="margin:0 0 10px;background:#ffffff;border:1px solid {_LINE};'
        f'border-left:4px solid {color};border-radius:6px;">'
        f'<tr><td style="padding:12px 14px;">'
        f'<div style="font-family:{_SANS};font-size:15px;font-weight:700;'
        f'color:{_INK};line-height:1.35;">{title}</div>'
        f'<div style="font-family:{_SANS};font-size:13px;color:{_MUTED};'
        f'margin-top:2px;">{a.get("company") or "—"}</div>'
        f'<div style="font-family:{_MONO};font-size:11px;margin-top:8px;'
        f'letter-spacing:1px;color:{color};">{label}{note_html}</div>'
        f'</td></tr></table>'
    )


def _section_label(text: str) -> str:
    return (f'<div style="font-family:{_MONO};font-size:11px;letter-spacing:2px;'
            f'color:{_MUTED};margin:26px 0 10px;border-bottom:1px solid {_LINE};'
            f'padding-bottom:6px;">{text}</div>')


def _progress_bar(done: int, cap: int) -> str:
    pct = max(2, min(100, round(done * 100 / max(cap, 1))))
    return (
        f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        f'style="margin-top:6px;"><tr>'
        f'<td width="{pct}%" style="background:#0e7c42;height:6px;'
        f'border-radius:3px 0 0 3px;font-size:0;line-height:0;">&nbsp;</td>'
        f'<td style="background:{_LINE};height:6px;'
        f'border-radius:0 3px 3px 0;font-size:0;line-height:0;">&nbsp;</td>'
        f'</tr></table>'
    )


def send_summary_email(notify_email: str, keywords: str, applied: int,
                       run_apps: list[dict], first_name: str = "") -> bool:
    """Neat HTML summary (plain-text fallback) via Gmail SMTP.
    Pulls today's digest + all-time stats from the DB."""
    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart

    user = os.getenv("SMTP_USER", "")
    pwd = os.getenv("SMTP_APP_PASSWORD", "")
    if not user or not pwd:
        print("SMTP_USER / SMTP_APP_PASSWORD not set — cannot send email.")
        return False

    today_apps = db.applications_today()
    today_applied = db.applied_today_count()
    st = db.stats()
    daily_cap = int(os.getenv("MAX_APPLICATIONS_PER_DAY", "15"))
    stamp = datetime.now().strftime("%d %b %H:%M")

    # ---------- plain-text fallback ----------
    def line(a):
        return f"[{a.get('status','?')}] {a.get('title','—')} @ {a.get('company','—')} {a.get('url','')}"
    text = (
        f"Hi {first_name or 'there'},\n\nRun finished. Search: {keywords}\n"
        f"This run: {applied} applied / {len(run_apps)} reviewed\n\n"
        "THIS RUN:\n" + ("\n".join(line(a) for a in run_apps) or "(none)") + "\n\n"
        f"TODAY: {today_applied}/{daily_cap} applied\n"
        + "\n".join(line(a) for a in today_apps) + "\n\n"
        f"ALL-TIME: {st['applied']} applied, {st['touched']} reviewed, {st['runs']} runs\n"
        "Dashboard: http://localhost:8501\n"
    )

    # ---------- HTML (single column, mobile-first, dispatch style) ----------
    run_cards = "".join(_job_card(a) for a in run_apps) or (
        f'<div style="font-family:{_SANS};font-size:14px;color:{_MUTED};'
        f'padding:14px;background:#ffffff;border:1px dashed {_LINE};'
        f'border-radius:6px;">No applications this run. The next scheduled '
        f'slot will try again.</div>'
    )
    today_lines = "".join(
        f'<div style="font-family:{_MONO};font-size:12px;color:{_INK};'
        f'padding:7px 0;border-bottom:1px solid {_LINE};">'
        f'<span style="color:{_STATUS.get(a.get("status",""),(_MUTED,""))[0]};">'
        f'{(a.get("status") or "?")[:1].upper()}</span>'
        f'&nbsp; {a.get("applied_at","")[11:16]} &nbsp;{a.get("title") or "—"}'
        f' <span style="color:{_MUTED};">@ {a.get("company") or "—"}</span></div>'
        for a in today_apps
    ) or f'<div style="font-family:{_MONO};font-size:12px;color:{_MUTED};padding:6px 0;">no entries yet</div>'

    html = f"""<!doctype html><html><body style="margin:0;padding:0;background:{_PAPER};">
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="background:{_PAPER};">
<tr><td align="center" style="padding:0 14px;">
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:560px;">
 <tr><td style="background:{_BLUE};height:3px;font-size:0;line-height:0;">&nbsp;</td></tr>
 <tr><td style="padding:26px 4px 0;">

  <div style="font-family:{_MONO};font-size:11px;letter-spacing:2px;color:{_MUTED};">
   AUTO-APPLY DISPATCH &middot; {stamp.upper()} IST</div>

  <div style="font-family:{_SERIF};font-size:64px;line-height:1;color:{_INK};
   margin-top:14px;">{applied}</div>
  <div style="font-family:{_SANS};font-size:15px;color:{_INK};margin-top:4px;">
   applied this run for {first_name or 'you'}
   <span style="color:{_MUTED};">&middot; {len(run_apps)} reviewed</span></div>

  <div style="font-family:{_MONO};font-size:11px;letter-spacing:1px;color:{_MUTED};
   margin-top:22px;">TODAY {today_applied} / {daily_cap}</div>
  {_progress_bar(today_applied, daily_cap)}

  {_section_label("THIS RUN")}
  {run_cards}

  {_section_label("TODAY'S LOG")}
  {today_lines}

  <div style="font-family:{_MONO};font-size:11px;color:{_MUTED};margin:26px 0 34px;
   line-height:1.7;">ALL-TIME {st["applied"]} APPLIED &middot; {st["touched"]} REVIEWED
   &middot; {st["runs"]} RUNS<br>
   SEARCH &ldquo;{keywords}&rdquo;<br>
   DASHBOARD localhost:8501</div>

 </td></tr>
</table>
</td></tr></table>
</body></html>"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Job applications: {applied} applied, {len(run_apps)} reviewed - {stamp}"
    msg["From"] = user
    msg["To"] = notify_email
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pwd)
        s.send_message(msg)
    return True


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------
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
    run_tools = build_tools(run_id)  # ONE instance per run — the in-run
    # dedupe memory and instant DB writes survive across attempts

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
            first_url = _search_urls(keywords, _normalize_location(location))[0]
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
                    max_history_items=8,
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
            if _is_quota_error(history):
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


if __name__ == "__main__":
    # Defaults come from .env; CLI flags override them when given.
    p = argparse.ArgumentParser(description="LinkedIn auto-apply agent")
    p.add_argument("--keywords", default=os.getenv("JOB_KEYWORDS", "sde-1 mle-1 ds-1"))
    p.add_argument("--location", default=os.getenv("JOB_LOCATION", "India"))
    p.add_argument("--count", type=int, default=int(os.getenv("JOB_COUNT", "3")))
    p.add_argument("--no-email", action="store_true")
    args = p.parse_args()
    print(f"Applying to {args.count} job(s) | keywords='{args.keywords}' | location='{args.location}'")
    rid = run_sync(args.keywords, args.location, args.count, send_email=not args.no_email)
    print(f"Finished run {rid}")

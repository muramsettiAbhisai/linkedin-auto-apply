"""Custom agent tools: deterministic dedupe + instant recording."""

import asyncio
import json
import re

from browser_use import ActionResult, BrowserSession, Tools
from browser_use.browser.events import NavigateToUrlEvent
from browser_use.tools.views import NoParamsAction

from . import db

# Titles that can be rejected without opening the job — the LLM used to burn
# 2-3 steps apiece discovering these are senior roles.
_SENIOR_TITLE_RE = re.compile(
    r"\b(senior|staff|principal|lead|architect|manager|director|head|vp|"
    r"sr\.?|iii|iv|[3-9]\+?\s*(?:years|yrs))\b",
    re.IGNORECASE,
)

# JS: force-render the virtualized results list, then dump every job card.
# Parses card innerText (title / company lines) instead of CSS classes —
# LinkedIn obfuscates class names but the text structure is stable.
_SCAN_JS = r"""
(async () => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const cards = () => Array.from(
    document.querySelectorAll('li[data-occludable-job-id]'));
  // The list is virtualized: cards un-render once scrolled away, so capture
  // each card's text DURING the scroll pass, not after it.
  const seen = new Map();
  const grab = () => {
    for (const li of cards()) {
      const id = li.getAttribute('data-occludable-job-id');
      const text = (li.innerText || '').trim();
      if (!text || (seen.get(id) || {}).title) continue;
      const lines = text.split('\n').map(s => s.trim()).filter(Boolean);
      const title = lines[0] || '';
      let company = '';
      for (let i = 1; i < lines.length; i++) {
        if (lines[i] !== title && !/verification/i.test(lines[i])) {
          company = lines[i].split('·')[0].trim();
          break;
        }
      }
      seen.set(id, {id, title, company,
                    meta: lines.slice(1, 6).join(' | '),
                    applied: /\bApplied\b/.test(text)});
    }
  };
  grab();
  let lis = cards();
  for (let i = 0; i < Math.min(lis.length, 40); i++) {
    lis[i].scrollIntoView({block: 'center'});
    await sleep(150);
    grab();
    lis = cards();
  }
  return JSON.stringify(Array.from(seen.values()).filter(j => j.title));
})()
"""

# JS: read the opened job page's company name + whether LinkedIn already
# shows an "Applied N minutes/hours/days ago" chip. The time phrase is
# required — a bare \bApplied\b would false-positive on titles like
# "Applied AI Engineer".
_JOB_PAGE_JS = r"""
(() => {
  const a = document.querySelector('a[href*="/company/"]');
  const company = a ? (a.innerText || '').trim().split('\n')[0] : '';
  const main = document.querySelector('main') || document.body;
  const txt = (main.innerText || '').slice(0, 4000);
  const applied = /\bApplied\s+(\d+\s*(?:minute|hour|day|week|month)s?\s+ago|just now|today|yesterday)/i.test(txt);
  return JSON.stringify({company, applied, head: txt.slice(0, 400)});
})()
"""


async def _run_js(browser_session: BrowserSession, code: str):
    cdp_session = await browser_session.get_or_create_cdp_session()
    result = await cdp_session.cdp_client.send.Runtime.evaluate(
        params={"expression": code, "returnByValue": True,
                "awaitPromise": True},
        session_id=cdp_session.session_id,
    )
    if result.get("exceptionDetails"):
        raise RuntimeError(result["exceptionDetails"].get("text", "JS error"))
    return result.get("result", {}).get("value")


def build_tools(run_id: int, search_urls: list[str] | None = None,
                avoid_companies: list[str] | None = None,
                exclude_locations: list[str] | None = None) -> Tools:
    """One application per company — enforced against the DB, which is the
    single source of truth. record_application writes the DB IMMEDIATELY on
    submit, so a crashed attempt can never leave real LinkedIn applications
    unrecorded — and the next attempt's checks see them via the DB.

    A check must NEVER mark a company as handled: only record_application
    changes state. (A check-then-crash used to poison later attempts with a
    false "already applied" for jobs that were never submitted.)"""
    tools = Tools()
    urls = list(search_urls or [])
    avoid = [a.strip().lower() for a in (avoid_companies or []) if a.strip()]
    # Word-boundary match so "India" hits "Chennai, India" / "Remote - India"
    # but NOT company names like "FundsIndia".
    excl = [e.strip() for e in (exclude_locations or []) if e.strip()]
    exclude_re = re.compile(
        r"\b(?:" + "|".join(re.escape(e) for e in excl) + r")\b",
        re.IGNORECASE) if excl else None

    def _norm(s: str) -> str:
        return (s or "").strip().lower()

    def _handled_companies() -> set[str]:
        """Companies to never show again: applied to EVER, or touched (any
        status) earlier TODAY — cron re-runs kept re-reading the same
        skipped jobs."""
        handled = {_norm(c) for c in db.applied_identifiers(limit=10000)}
        handled |= {_norm(a["company"]) for a in db.applications_today()}
        handled.discard("")
        return handled

    def _evaluated_this_run(company: str) -> dict | None:
        """The most recent record for this company within THIS run, if any."""
        comp = _norm(company)
        for row in db.applications_for_run(run_id):
            if _norm(row["company"]) == comp:
                return row
        return None

    def _progress() -> str:
        row = db.get_run(run_id)
        if not row:
            return ""
        return (f"PROGRESS: {row['applied_count']}/{row['target_count']} "
                "applied this run.")

    @tools.action(
        description=(
            "MUST be called before clicking Easy Apply on any job. Checks the "
            "local application database. Returns SKIP if ANY role at this "
            "company was already applied to (one application per company), "
            "or OK if it is safe to apply."
        )
    )
    def check_already_applied(job_title: str, company: str) -> str:
        if db.has_applied(job_title, company):
            return (f"SKIP — an application was already sent to '{company}'. "
                    "Only ONE application per company is allowed (multiple "
                    "applications look like spam). Move to the next job.")
        prev = _evaluated_this_run(company)
        if prev and prev["status"] != "applied":
            note = f" ({prev['notes']})" if prev["notes"] else ""
            return (f"SKIP — you already evaluated '{prev['title']}' at "
                    f"'{company}' earlier this run and recorded "
                    f"'{prev['status']}'{note}. Do NOT evaluate it again — "
                    "move to the NEXT job. " + _progress())
        return (f"OK — no previous application to '{company}'. Safe to "
                "apply. " + _progress())

    @tools.action(
        description=(
            "MUST be called IMMEDIATELY after the application-submitted "
            "confirmation appears (status='applied'), and also when you skip "
            "or fail a job (status='skipped'/'failed'). Saves the result to "
            "the local database instantly and returns your progress toward "
            "the run target."
        )
    )
    def record_application(job_title: str, company: str, status: str,
                           url: str = "", location: str = "",
                           notes: str = "") -> str:
        prev = _evaluated_this_run(company)
        if prev and prev["status"] == status:
            return (f"Already recorded {status} for '{company}' this run — "
                    "no duplicate saved. Move to the next job. " + _progress())
        # Cross-run duplicate backstop: run 28 re-applied to a company run 26
        # had applied to 20 min earlier because the model skipped
        # check_already_applied. A repeat company NEVER counts toward the
        # target, so gaming the count this way is pointless.
        if status == "applied" and db.has_applied(job_title, company):
            db.add_application(run_id, job_title, company, location, url,
                               "duplicate",
                               notes or "company already applied to in an "
                                        "earlier run")
            return (f"NOT COUNTED — '{company}' was already applied to in a "
                    "previous run, so this does NOT count toward your "
                    "target. Only ONE application per company is allowed. "
                    "ALWAYS call check_already_applied BEFORE applying. "
                    "Move to the NEXT company. " + _progress())
        db.add_application(run_id, job_title, company, location, url,
                           status, notes)
        return f"Recorded {status}: {job_title} @ {company}. " + _progress()

    @tools.action(
        description=(
            "Scan the CURRENT LinkedIn job-search results list and return "
            "ONLY the promising jobs — senior-titled roles, companies "
            "already applied to / evaluated today, famous tier-1/2 "
            "companies, and jobs in excluded countries are filtered out for "
            "you. Call this right after a "
            "search page opens. NEVER scroll or read the results list "
            "yourself — this tool sees all of it. Then use open_job on "
            "each returned job id."
        ),
        # Zero-param actions need NoParamsAction: Gemini rejects empty object
        # schemas, so browser-use injects a placeholder property that a plain
        # (extra-forbidding) auto-generated model then fails to validate.
        param_model=NoParamsAction,
        terminates_sequence=True,
    )
    async def scan_jobs(_: NoParamsAction,
                        browser_session: BrowserSession) -> ActionResult:
        try:
            raw = await _run_js(browser_session, _SCAN_JS)
            jobs = json.loads(raw or "[]")
        except Exception as e:
            return ActionResult(
                error=(f"scan failed ({e}) — the results list may not be "
                       "loaded yet. Wait 3 seconds and call scan_jobs "
                       "again."))
        if not jobs:
            return ActionResult(
                extracted_content=("No job cards found on this page — call "
                                   "open_search_page with the next page "
                                   "number."),
                long_term_memory="scan_jobs: page empty, move to next search")
        handled = _handled_companies()
        seen: set[str] = set()
        keep, dropped = [], 0
        for j in jobs:
            comp = _norm(j.get("company"))
            title = (j.get("title") or "").strip()
            if (j.get("applied") or not title
                    or _SENIOR_TITLE_RE.search(title)
                    or comp in handled or comp in seen
                    or any(a in comp for a in avoid)
                    or (exclude_re and exclude_re.search(
                        f"{title} {j.get('meta', '')}"))):
                dropped += 1
                continue
            seen.add(comp)
            keep.append(f"  {j['id']}: {title} @ {j.get('company', '?')}")
        if not keep:
            return ActionResult(
                extracted_content=(f"All {dropped} visible jobs were "
                                   "filtered out (senior/duplicate/already "
                                   "handled). Call open_search_page with "
                                   "the next page number."),
                long_term_memory="scan_jobs: nothing promising, next search")
        msg = (f"{len(keep)} promising jobs ({dropped} filtered out). "
               "Work through them with open_job(id), top first:\n"
               + "\n".join(keep[:10]))
        return ActionResult(extracted_content=msg,
                            long_term_memory=msg[:600])

    @tools.action(
        description=(
            "Open a specific job by the id that scan_jobs returned. "
            "Navigates directly to the job page — use this instead of "
            "clicking cards in the results list."
        ),
        terminates_sequence=True,
    )
    async def open_job(job_id: str,
                       browser_session: BrowserSession) -> ActionResult:
        jid = str(job_id).strip()
        if not jid.isdigit():
            return ActionResult(
                error=f"'{job_id}' is not a job id — use an id from scan_jobs.")
        url = f"https://www.linkedin.com/jobs/view/{jid}/"
        event = browser_session.event_bus.dispatch(
            NavigateToUrlEvent(url=url, new_tab=False))
        await event
        await event.event_result(raise_if_any=True, raise_if_none=False)
        # Best-effort deterministic gate on the opened page itself: catch an
        # already-applied job / already-handled company here so a model that
        # forgets check_already_applied can't double-apply. On any JS hiccup,
        # fall through to the normal message.
        try:
            await asyncio.sleep(2)  # let the job page render
            info = json.loads(
                await _run_js(browser_session, _JOB_PAGE_JS) or "{}")
            comp = _norm(info.get("company"))
            if info.get("applied"):
                return ActionResult(
                    extracted_content=(
                        f"SKIP job {jid} — LinkedIn shows an application was "
                        "ALREADY submitted to it. Do NOT apply or record it. "
                        "Open the next job id."),
                    long_term_memory=f"job {jid}: already applied, skipped")
            if comp and (comp in _handled_companies()
                         or any(a in comp for a in avoid)):
                return ActionResult(
                    extracted_content=(
                        f"SKIP job {jid} — '{info['company']}' was already "
                        "applied to / handled (one application per company). "
                        "Do NOT apply. Open the next job id."),
                    long_term_memory=f"job {jid}: company already handled")
            if exclude_re and exclude_re.search(info.get("head") or ""):
                return ActionResult(
                    extracted_content=(
                        f"SKIP job {jid} — it is located in an excluded "
                        "country. Do NOT apply. record_application(skipped, "
                        "note 'location') and open the next job id."),
                    long_term_memory=f"job {jid}: excluded location")
        except Exception:
            pass
        msg = (f"Opened job {jid}. Read the description; if it fits, run "
               "check_already_applied then Easy Apply. If not, "
               "record_application(skipped) and open the next job id.")
        return ActionResult(extracted_content=msg,
                            long_term_memory=f"Opened job {jid} ({url})")

    if urls:
        @tools.action(
            description=(
                "Open one of the pre-configured LinkedIn job-search pages by "
                f"its number (1-{len(urls)}). Call this when the current "
                "search's results run dry, with the NEXT page number. NEVER "
                "type or edit a search URL yourself — this tool navigates to "
                "the exact URL with all required filters."
            ),
            terminates_sequence=True,
        )
        async def open_search_page(page: int,
                                   browser_session: BrowserSession) -> ActionResult:
            if not 1 <= page <= len(urls):
                return ActionResult(
                    error=(f"No search page {page} — valid pages are "
                           f"1-{len(urls)}. If all are exhausted, finish up "
                           "and return the report."))
            url = urls[page - 1]
            event = browser_session.event_bus.dispatch(
                NavigateToUrlEvent(url=url, new_tab=False))
            await event
            await event.event_result(raise_if_any=True, raise_if_none=False)
            msg = f"Opened search page {page} of {len(urls)}."
            return ActionResult(extracted_content=msg, long_term_memory=msg)

    return tools

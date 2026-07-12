"""Custom agent tools: deterministic dedupe + instant recording."""

from browser_use import Tools

from . import db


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

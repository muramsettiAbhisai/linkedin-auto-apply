"""Builds the agent's task prompt.

The full prompt text lives in a gitignored file (PROMPT_TEMPLATE_FILE,
default prompt_template.txt in the project root) with {placeholders}
filled in by apply_task(). Write your own — see README.
"""

import os

from .config import BASE_DIR, Applicant


# Candidate background used to answer screening questions. Personal —
# loaded from a gitignored file (CANDIDATE_SUMMARY_FILE, default
# candidate_summary.txt in the project root). Falls back to a generic line.
def _load_candidate_summary() -> str:
    path = os.getenv("CANDIDATE_SUMMARY_FILE", str(BASE_DIR / "candidate_summary.txt"))
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "See the attached resume for education, experience and skills."


CANDIDATE_SUMMARY = _load_candidate_summary()

# Location values that mean "no location filter / worldwide".
_ANYWHERE = {"", "anything", "any", "anywhere", "worldwide", "world", "global"}


def normalize_location(location: str) -> str:
    return "" if (location or "").strip().lower() in _ANYWHERE else location.strip()


def search_urls(keywords: str, location: str) -> list[str]:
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


def _load_prompt_template() -> str:
    path = os.getenv("PROMPT_TEMPLATE_FILE", str(BASE_DIR / "prompt_template.txt"))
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
    location = normalize_location(location)
    sde_pdf = os.path.basename(ap.resume_path) if ap.resume_path else "resume.pdf"
    ml_pdf = os.path.basename(ap.resume_ml_path) if ap.resume_ml_path else "resume_ML.pdf"
    # Numbered searches for the open_search_page tool — raw URLs are kept out
    # of the prompt entirely: small models rewrite them from memory and
    # silently break the filters.
    kws = [k.strip() for k in keywords.split(",") if k.strip()]
    urls = "\n".join(
        f"   page {i}: {kw}" + (" (ALREADY OPEN)" if i == 1 else "")
        for i, kw in enumerate(kws, 1)
    )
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

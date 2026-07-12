"""Project paths, .env loading, and the applicant profile."""

import os
from pathlib import Path

from dotenv import load_dotenv

# Project root (the directory that holds .env, the DB, and your resumes).
BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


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

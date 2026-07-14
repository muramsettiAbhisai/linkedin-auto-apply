# linkedin-auto-apply

Applies to LinkedIn jobs via Easy Apply using [browser-use](https://github.com/browser-use/browser-use) driven by Gemini. Tracks every application in SQLite, shows them in a Streamlit dashboard, and emails a summary after each run.

It connects to your already-logged-in Chrome over the DevTools protocol, so it never types your passwords.

## Features

- Searches with pre-built LinkedIn URLs: Easy Apply only, entry/associate level, posted in the last 24h, worldwide (all configurable)
- Deterministic browsing tools instead of free-form clicking: `scan_jobs` reads the whole (virtualized) results list over CDP and pre-filters it, `open_job` / `open_search_page` navigate by id — the model never scrolls result lists or types URLs
- One application per company, ever — enforced in layers: a pre-apply check tool, a pre-filtered results scan, an already-applied check on the opened job page, and a recorder that refuses to count cross-run repeats toward the target
- Skips senior-titled roles, companies you list in `AVOID_COMPANIES`, and jobs in countries you list in `EXCLUDE_LOCATIONS` (word-matched against job locations, e.g. `EXCLUDE_LOCATIONS=India`)
- Picks between two resumes (SDE vs ML/DS) per role type
- Rotates through free-tier Gemini models when quota runs out, mid-run
- Daily application cap and step caps to protect your LinkedIn account and API quota
- Streamlit dashboard with live logs and CSV export
- HTML summary email via Gmail SMTP (app password)

## Setup

1. Python 3.11 environment:

   ```bash
   conda create -n linkedinautomation python=3.11
   conda activate linkedinautomation
   pip install -r requirements.txt
   ```

2. Config:

   ```bash
   cp .env.example .env   # fill in your values
   ```

   Also create `candidate_summary.txt` (gitignored) — a short paragraph about your education, experience and skills. The agent uses it to answer screening questions.

   And `prompt_template.txt` (gitignored) — the agent's task prompt. Write your own instructions (search strategy, rules, dedupe policy, steps) using these `{placeholders}`, all of which are filled in from your `.env` profile at runtime: `{count}`, `{name}`, `{email}`, `{phone}`, `{years_experience}`, `{current_ctc}`, `{expected_ctc}`, `{notice_period}`, `{candidate_summary}`, `{sde_pdf}`, `{ml_pdf}`, `{avoid}` (skip-list companies), `{dedupe}` (already-applied companies block), `{urls}` (pre-built search URLs). Every placeholder is optional except that any literal `{` or `}` in the file must be doubled (`{{`, `}}`). Path override: `PROMPT_TEMPLATE_FILE` in `.env`.

3. Chrome with remote debugging. Chrome 136+ refuses the debug port on your default profile, so copy your profile once and launch from the copy:

   ```bash
   rsync -a --exclude 'Cache/' --exclude 'Code Cache/' --exclude 'GPUCache/' \
     "$HOME/Library/Application Support/Google/Chrome/Local State" \
     "$HOME/Library/Application Support/Google/Chrome/Default" \
     "$HOME/chrome-debug/"
   open -na "Google Chrome" --args --user-data-dir="$HOME/chrome-debug" \
     --profile-directory="Default" --remote-debugging-port=9222
   ```

   Log in to LinkedIn in that window (persists across restarts).

## Run

```bash
# apply to N jobs (N from JOB_COUNT in .env, or --count)
python -m autoapply --count 2

# dashboard
streamlit run app.py
```

### Scheduled runs

`run_once.sh` applies to one job with lock/CDP guards, suitable for cron:

```
*/5 14 * * * /path/to/linkedin_automation/run_once.sh >> /path/to/linkedin_automation/cron.log 2>&1
```

## Project structure

```
app.py                  Streamlit dashboard
run_once.sh             guarded single-application run for cron
autoapply/
├── __main__.py         CLI (python -m autoapply)
├── config.py           .env loading, paths, applicant profile
├── db.py               SQLite store (runs, applications, dedupe helpers)
├── llm.py              Gemini client + free-tier model fallback chain
├── prompts.py          task prompt from prompt_template.txt + search URLs
├── tools.py            agent tools: results scanner, job/search navigation,
│                       dedupe checks, instant recording
├── emailer.py          HTML summary email (Gmail SMTP)
└── runner.py           orchestration loop (attempts, caps, backfill)
```

Your private files (all gitignored) sit in the project root: `.env`, `prompt_template.txt`, `candidate_summary.txt`, `applications.db`, resumes.

## Notes

- Real applications get submitted. Start with `--count 1`.
- Keep `MAX_APPLICATIONS_PER_DAY` modest; LinkedIn restricts accounts that mass-apply.
- The agent answers screening questions from your `.env` profile and `candidate_summary.txt`, and is instructed not to fabricate anything.
- Free-tier Gemini quotas are small; the model chain falls back automatically (`gemini-flash-lite-latest` has the largest daily quota).

## License

MIT

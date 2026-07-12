"""Streamlit dashboard for the LinkedIn auto-apply agent.

Run:
    streamlit run app.py

It lets you launch a run, watch it live, and browse a summary of every job
the agent has applied to across all runs.
"""

import os
import io
import csv
import time
import threading
import asyncio

import streamlit as st
from dotenv import load_dotenv

import db
import agent_runner

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
db.init_db()

st.set_page_config(page_title="LinkedIn Auto-Apply", page_icon="💼", layout="wide")


def _to_csv(rows: list[dict]) -> str:
    if not rows:
        return ""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()

# --------------------------------------------------------------------------
# Background run management (Streamlit reruns on every interaction, so we keep
# the worker thread + active run id in session_state)
# --------------------------------------------------------------------------
if "active_run_id" not in st.session_state:
    st.session_state.active_run_id = None
if "worker" not in st.session_state:
    st.session_state.worker = None


def start_run(keywords, location, count, send_email):
    run_id = db.create_run(keywords, location, count)

    def _worker():
        try:
            asyncio.run(
                agent_runner.run_async(run_id, keywords, location, count, send_email)
            )
        except Exception:
            pass  # error is already recorded in the DB

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    st.session_state.worker = t
    st.session_state.active_run_id = run_id
    return run_id


# --------------------------------------------------------------------------
# Sidebar — configuration & environment checks
# --------------------------------------------------------------------------
with st.sidebar:
    st.header("⚙️ Configuration")

    ap = agent_runner.Applicant()
    gemini_ok = bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    resume_ok = bool(ap.resume_path and os.path.exists(ap.resume_path))

    st.subheader("Environment")
    st.write("Gemini API key:", "✅" if gemini_ok else "❌ missing")
    st.write("Resume file:", "✅" if resume_ok else "❌ not found")
    st.caption(f"Applicant: **{ap.name or '—'}**")
    st.caption(f"Notify: {ap.notify_email or '—'}")
    st.caption(f"CDP: {os.getenv('CDP_URL', 'http://localhost:9222')}")

    st.divider()
    st.subheader("Run settings")
    keywords = st.text_input("Search keywords", value="sde-1 mle-1 ds-1")
    location = st.text_input("Location", value="India")
    count = st.slider("How many jobs to apply to", 1, 10, 3)
    send_email = st.toggle("Email me a summary (via Gmail)", value=True)

    st.divider()
    st.caption(
        "Before running, start Chrome with remote debugging and log in to "
        "LinkedIn + Gmail:\n\n"
        "`open -a \"Google Chrome\" --args --remote-debugging-port=9222`"
    )

    active = st.session_state.active_run_id
    run_row = db.get_run(active) if active else None
    is_running = bool(run_row and run_row["status"] == "running")

    launch = st.button(
        "🚀 Launch run",
        type="primary",
        use_container_width=True,
        disabled=is_running or not gemini_ok,
    )
    if launch:
        start_run(keywords, location, count, send_email)
        st.rerun()


# --------------------------------------------------------------------------
# Header + top-line metrics
# --------------------------------------------------------------------------
st.title("💼 LinkedIn Auto-Apply Dashboard")

all_apps = db.all_applications()
all_runs = db.all_runs()
total_applied = sum(1 for a in all_apps if a["status"] == "applied")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Total runs", len(all_runs))
c2.metric("Jobs applied", total_applied)
c3.metric("Jobs touched", len(all_apps))
c4.metric("Emails sent", sum(1 for r in all_runs if r["email_sent"]))

st.divider()

# --------------------------------------------------------------------------
# Live status of the current / most recent run
# --------------------------------------------------------------------------
active = st.session_state.active_run_id
run_row = db.get_run(active) if active else db.latest_run()

if run_row:
    status = run_row["status"]
    badge = {"running": "🟡 Running", "done": "🟢 Done", "error": "🔴 Error"}.get(
        status, status
    )
    st.subheader(f"Run #{run_row['id']} — {badge}")

    m1, m2, m3 = st.columns(3)
    m1.metric("Searching for", run_row["keywords"])
    m2.metric("Applied this run", run_row["applied_count"])
    m3.metric("Email sent", "Yes" if run_row["email_sent"] else "No")

    if run_row["error"]:
        st.error(run_row["error"])

    # live log
    import json
    log_lines = json.loads(run_row["log"] or "[]")
    with st.expander("📜 Live agent log", expanded=(status == "running")):
        st.code("\n".join(log_lines[-200:]) or "(no log yet)", language="text")

    # applications from this run
    run_apps = db.applications_for_run(run_row["id"])
    if run_apps:
        st.markdown("**Applications this run**")
        st.dataframe(
            [
                {
                    "Title": a["title"],
                    "Company": a["company"],
                    "Location": a["location"],
                    "Status": a["status"],
                    "Notes": a["notes"],
                    "Link": a["url"],
                }
                for a in run_apps
            ],
            use_container_width=True,
            hide_index=True,
        )

    # auto-refresh while running
    if status == "running":
        time.sleep(2)
        st.rerun()
else:
    st.info("No runs yet. Configure the search in the sidebar and hit **Launch run**.")

st.divider()

# --------------------------------------------------------------------------
# Full history across all runs
# --------------------------------------------------------------------------
st.subheader("📚 All applications")
if all_apps:
    statuses = sorted({a["status"] for a in all_apps})
    chosen = st.multiselect("Filter by status", statuses, default=statuses)
    rows = [
        {
            "When": a["applied_at"],
            "Title": a["title"],
            "Company": a["company"],
            "Location": a["location"],
            "Status": a["status"],
            "Search": a["run_keywords"],
            "Link": a["url"],
        }
        for a in all_apps
        if a["status"] in chosen
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)
    st.download_button(
        "⬇️ Export CSV",
        data=_to_csv(rows),
        file_name="applications.csv",
        mime="text/csv",
    ) if rows else None
else:
    st.caption("Applications will show up here once a run completes.")

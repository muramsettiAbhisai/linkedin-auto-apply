"""HTML summary email (plain-text fallback) sent via Gmail SMTP."""

import os
from datetime import datetime

from . import db

# ---- design tokens (mobile-first, email-safe) ----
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

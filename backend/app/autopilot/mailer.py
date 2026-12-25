"""Review emails to the owner through Resend (same verified domain Crowscap sends from)."""

import html
from datetime import datetime
from typing import Optional
from urllib.parse import quote

import requests

from app.core import login
from app.core.config import get_settings

ORANGE = "#FF6B00"


def send(subject: str, body_html: str, log=print) -> bool:
    s = get_settings()
    if not s.resend_api_key_value or not s.approval_email:
        log("Email not sent: RESEND_API_KEY or APPROVAL_EMAIL is not set.")
        return False
    try:
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {s.resend_api_key_value}"},
            json={"from": s.email_from, "to": [s.approval_email], "subject": subject, "html": _page(body_html)},
            timeout=20,
        )
        if resp.status_code >= 300:
            log(f"Email not sent ({resp.status_code}): {resp.text[:200]}")
            return False
        return True
    except requests.RequestException as e:
        log(f"Email not sent: {e}")
        return False


def review_link(item_id: Optional[str] = None) -> str:
    base = get_settings().public_url.rstrip("/")
    path = f"/review/{item_id}" if item_id else "/review"
    if login.is_online(base):
        # The online page needs a sign-in; the link signs the owner in on the way.
        return f"{base}/api/login?t={login.login_token()}&next={quote(path)}"
    return f"{base}{path}"


def _page(inner: str) -> str:
    where = ("Links open your review page and sign you in (they work for 14 days)."
             if login.is_online(get_settings().public_url) else "Links open the studio on the laptop it runs on.")
    return (
        "<div style=\"font-family:-apple-system,Segoe UI,Arial,sans-serif;background:#f4f4f5;padding:24px 12px\">"
        "<div style=\"max-width:600px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e4e4e7\">"
        f"<div style=\"background:#111114;padding:16px 22px;color:#fff;font-weight:800;font-size:15px\">"
        f"<span style=\"color:{ORANGE}\">&#9679;</span>&nbsp; Startup Daily Studio</div>"
        f"<div style=\"padding:22px\">{inner}</div>"
        "<div style=\"padding:14px 22px;border-top:1px solid #eee;color:#71717a;font-size:12px\">"
        f"{where} Nothing is posted until you press Approve."
        "</div></div></div>"
    )


def _button(href: str, label: str) -> str:
    return (f"<a href=\"{html.escape(href)}\" style=\"display:inline-block;background:{ORANGE};color:#fff;"
            f"text-decoration:none;font-weight:700;font-size:14px;padding:10px 18px;border-radius:9px\">{label}</a>")


def footage_line(item: dict) -> str:
    orig = item.get("original")
    if item.get("mode") == "original" and orig:
        quality = f", {item['clip_height']}p" if item.get("clip_height") else ""
        return (f"Cut fresh from the full original: “{html.escape(orig['title'][:90])}” "
                f"({html.escape(orig['channel'])}{quality}).")
    return "Cleaned-up copy of the Short itself (the full original wasn't found)."


def proof_line(item: dict) -> str:
    return (f"{html.escape(item.get('source_channel', ''))}'s Short of this moment has "
            f"<b>{item.get('source_views', 0):,} views</b>, {item.get('source_outlier', 0):.0f}× their usual.")


def item_card(item: dict) -> str:
    meta = item.get("meta") or {}
    return (
        "<div style=\"border:1px solid #e4e4e7;border-radius:12px;padding:16px;margin:0 0 14px\">"
        f"<div style=\"font-weight:800;font-size:15px;color:#111;margin-bottom:6px\">{html.escape(item.get('hook_title', ''))}</div>"
        f"<div style=\"font-size:13px;color:#3f3f46;margin-bottom:4px\">{proof_line(item)}</div>"
        f"<div style=\"font-size:13px;color:#3f3f46;margin-bottom:4px\">{footage_line(item)}</div>"
        f"<div style=\"font-size:13px;color:#71717a;margin-bottom:12px\">YouTube title: {html.escape(meta.get('title', ''))}</div>"
        f"{_button(review_link(item['id']), 'Watch &amp; approve')}"
        "</div>"
    )


def results_table(results: list[dict], previous: dict) -> str:
    if not results:
        return ""
    rows = ""
    for v in results:
        before = previous.get(v["video_id"])
        delta = f" <span style=\"color:#16a34a\">(+{v['views'] - before:,})</span>" if before is not None and v["views"] > before else ""
        title = " ".join(w for w in v["title"].split() if not w.startswith("#"))
        title = title if len(title) <= 64 else title[:62].rstrip() + "…"
        posted = datetime.strptime(v["published"], "%Y-%m-%d").strftime("%d %b").lstrip("0") if v.get("published") else ""
        rows += (f"<tr><td style=\"padding:6px 8px;border-top:1px solid #eee;font-size:12px\">{html.escape(title)}</td>"
                 f"<td style=\"padding:6px 8px;border-top:1px solid #eee;font-size:12px;color:#71717a;white-space:nowrap\">{posted}</td>"
                 f"<td style=\"padding:6px 8px;border-top:1px solid #eee;font-size:12px;text-align:right\">{v['views']:,}{delta}</td></tr>")
    return ("<div style=\"font-weight:800;font-size:14px;margin:22px 0 6px\">How your latest Shorts are doing</div>"
            "<table style=\"width:100%;border-collapse:collapse\">"
            "<tr><th style=\"text-align:left;font-size:11px;color:#71717a;padding:4px 8px\">Short</th>"
            "<th style=\"text-align:left;font-size:11px;color:#71717a;padding:4px 8px\">Posted</th>"
            "<th style=\"text-align:right;font-size:11px;color:#71717a;padding:4px 8px\">Views (since last email)</th></tr>"
            f"{rows}</table>")


def digest(made: list[dict], failed: list[dict], results: list[dict], previous_views: dict, notes: list[str],
           waiting: list[dict] = ()) -> tuple[str, str]:
    n = len(made)
    subject = (f"{n} new Short{'s' if n != 1 else ''} ready for your OK" if n
               else f"{len(waiting)} Short{'s' if len(waiting) != 1 else ''} still waiting for your OK" if waiting
               else "Startup Daily: nothing new today")
    body = ""
    if made:
        body += (f"<p style=\"margin:0 0 16px;font-size:14px;color:#111\">Picked from Shorts that already did far better than "
                 f"usual on other channels. Watch each one, then approve, ask for a change, or say why not.</p>")
        body += "".join(item_card(i) for i in made)
        if n > 1:
            body += f"<p style=\"margin:4px 0 0\">{_button(review_link(), 'Open the review queue')}</p>"
    else:
        body += "<p style=\"font-size:14px\">No new Shorts today.</p>"
    if waiting:
        body += ("<div style=\"font-weight:800;font-size:14px;margin:22px 0 6px\">Still waiting from earlier</div>"
                 "<ul style=\"font-size:13px;padding-left:18px;margin:0\">")
        body += "".join(f"<li style=\"margin-bottom:4px\"><a href=\"{html.escape(review_link(i['id']))}\" style=\"color:{ORANGE}\">"
                        f"{html.escape(i.get('hook_title') or i.get('source_title', ''))}</a></li>" for i in waiting)
        body += "</ul>"
    if failed:
        body += "<div style=\"font-weight:800;font-size:14px;margin:22px 0 6px\">Skipped</div><ul style=\"font-size:12px;color:#52525b;padding-left:18px\">"
        body += "".join(f"<li>{html.escape(i.get('source_title', '')[:70])}: {html.escape((i.get('error') or '')[:160])}</li>" for i in failed)
        body += "</ul>"
    if notes:
        body += "<ul style=\"font-size:12px;color:#52525b;padding-left:18px\">" + "".join(f"<li>{html.escape(x)}</li>" for x in notes) + "</ul>"
    body += results_table(results, previous_views)
    return subject, body


def revised(item: dict, note: str) -> tuple[str, str]:
    subject = f"Changed as asked: {item.get('hook_title', 'your Short')}"
    body = f"<p style=\"font-size:14px;color:#111;margin:0 0 14px\">{html.escape(note)}</p>" + item_card(item)
    return subject, body

#!/usr/bin/env python3
"""The communication server's sender (analysis one-client-journey v57-v60, decisions 963, 964, 975-977).

For each kind of work in COMM_KINDS (mail, push, calendar, social) it asks the platform's door for the items the data
policy lets out (action «take»), sends them with the same code the platform server used, and reports each result back
(action «done»). It holds no database key: only its own worker key, and the providers' secrets the manager put in
/etc/mumakkin/ on this server. Live meetings are untouched: these are small outbound calls.
    COMM_WORKER_URL   the platform's door (worker.env)
    COMM_KINDS        the kinds this server sends, e.g. mail,push,calendar,social (worker.env)
    key               /etc/mumakkin/comm-worker.key (the key the platform showed once when the worker was registered)
"""
from __future__ import annotations

import json
import os
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gcal_worker as gcal  # noqa: E402
import notify_worker as nw  # noqa: E402
import push_worker as pw  # noqa: E402
import social_worker as sw  # noqa: E402

URL = os.environ.get("COMM_WORKER_URL", "").strip()
KINDS = [k.strip() for k in os.environ.get("COMM_KINDS", "").split(",") if k.strip()]
KEY_FILE = Path(os.environ.get("COMM_WORKER_KEY_FILE", "/etc/mumakkin/comm-worker.key"))


def door(key: str, body: dict) -> dict:
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


# ---------------------------------------------------------------------------------------------- mail
def send_mail(items: list[dict]) -> list[dict]:
    env = nw.ENV
    host, user, pw_ = env.get("SMTP_HOST"), env.get("SMTP_USER"), env.get("SMTP_PASS")
    if not (host and user and pw_):
        print("SMTP is not configured in /etc/mumakkin/comm-worker.env")
        return []  # nothing reported: the items return to the queue when their claim expires
    sender = formataddr(("مُمكِّن", env.get("EMAIL_FROM_ADDRESS", user)))
    port = int(env.get("SMTP_PORT", "465"))
    out = []
    smtp = smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
    with smtp:
        if port != 465:
            smtp.starttls()
        smtp.login(user, pw_)
        for it in items:
            m = EmailMessage()
            frm = sender
            if it.get("from_name"):
                frm = formataddr((f"{it['from_name']} — مُمكِّن", env.get("EMAIL_FROM_ADDRESS", user)))
            m["From"], m["To"], m["Subject"] = frm, it["to_email"], it["subject"]
            if it.get("reply_to"):
                m["Reply-To"] = it["reply_to"]
            m["Message-ID"] = make_msgid(domain=env.get("ROOT_DOMAIN", "mumakkin.org"))
            m.set_content(nw.plain(it["body"]) + (f"\n\n{it['link']}" if it.get("link") else ""))
            m.add_alternative(nw.render(it["subject"], it["body"], it.get("link")), subtype="html")
            if it.get("ics"):
                ics = nw.fold_ics(it["ics"])
                method = "CANCEL" if "\r\nMETHOD:CANCEL\r\n" in ics else "REQUEST"
                m.add_attachment(ics.encode("utf-8"), maintype="text", subtype="calendar",
                                 filename="invite.ics", params={"method": method, "charset": "UTF-8"})
            try:
                smtp.send_message(m)
                out.append({"id": it["id"], "ok": True})
            except Exception as exc:  # noqa: BLE001
                out.append({"id": it["id"], "ok": False, "error": str(exc)[:500]})
    return out


# ---------------------------------------------------------------------------------------------- push
def send_push(items: list[dict]) -> list[dict]:
    sa = pw.service_account()
    if not sa:
        print("FCM is not configured (FCM_SERVICE_ACCOUNT_FILE)")
        return []
    token = pw.access_token(sa)
    out = []
    for it in items:
        ok, err, gone = pw.send(sa["project_id"], token, it)
        out.append({"id": it["id"], "ok": ok, "gone": bool(gone and not ok), "error": err})
    return out


# ---------------------------------------------------------------------------------------------- calendar
def calendar_one(token: str, it: dict) -> dict:
    if it["state"] == "cancel":
        if it.get("event_id"):
            gcal.call(token, "DELETE", f"{gcal.API}/{urllib.parse.quote(it['event_id'])}?sendUpdates=all")
        return {"id": it["id"]}
    body = gcal.event_body(it)
    if it["state"] == "create" or not it.get("event_id"):
        body["conferenceData"] = {"createRequest": {"requestId": f"{it['id']}-{it['seq']}",
                                                    "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
        ev = gcal.call(token, "POST", f"{gcal.API}?conferenceDataVersion=1&sendUpdates=all", body)
    else:
        ev = gcal.call(token, "PATCH",
                       f"{gcal.API}/{urllib.parse.quote(it['event_id'])}?conferenceDataVersion=1&sendUpdates=all", body)
    link = gcal.meet_link(ev)
    if not link:
        time.sleep(2)
        ev = gcal.call(token, "GET", f"{gcal.API}/{urllib.parse.quote(ev['id'])}")
        link = gcal.meet_link(ev)
    if not link:
        raise RuntimeError("the event has no Google Meet link (is Meet enabled for this Workspace user?)")
    return {"id": it["id"], "event_id": ev["id"], "meet_url": link}


def send_calendar(items: list[dict]) -> list[dict]:
    sa = gcal.service_account()
    subject = nw.ENV.get("GCAL_IMPERSONATE", "").strip()
    if not (sa and subject):
        print("Google Calendar is not configured (GCAL_SERVICE_ACCOUNT_FILE, GCAL_IMPERSONATE)")
        return []
    try:
        token = gcal.access_token(sa, subject)
    except Exception as exc:  # noqa: BLE001
        return [{"id": it["id"], "error": str(exc)[:500]} for it in items]
    out = []
    for it in items:
        try:
            out.append(calendar_one(token, it))
        except Exception as exc:  # noqa: BLE001
            out.append({"id": it["id"], "error": str(exc)[:500]})
    return out


# ---------------------------------------------------------------------------------------------- social
def send_social(items: list[dict]) -> list[dict]:
    out = []
    for p in items:
        ready, _, post = sw.PROVIDERS.get(p["channel"], (lambda: False, None, None))
        try:
            if not ready():
                raise RuntimeError("credentials missing on the communication server")
            out.append({"id": p["id"], "url": post(p) or ""})
        except Exception as exc:  # noqa: BLE001
            out.append({"id": p["id"], "error": str(exc)[:500]})
    return out


SENDERS = {"mail": send_mail, "push": send_push, "calendar": send_calendar, "social": send_social}


def ready(kind: str) -> bool:
    """A kind is asked for only when its provider's secrets are on this server: an item taken without them would wait
    claimed instead of being sent by the platform's own sender."""
    env = nw.ENV
    if kind == "mail":
        return bool(env.get("SMTP_HOST") and env.get("SMTP_USER") and env.get("SMTP_PASS"))
    if kind == "push":
        return pw.service_account() is not None
    if kind == "calendar":
        return gcal.service_account() is not None and bool(env.get("GCAL_IMPERSONATE", "").strip())
    if kind == "social":
        return any(r() for r, _, _ in sw.PROVIDERS.values())
    return False


def main() -> None:
    if not URL or not KINDS:
        sys.exit("COMM_WORKER_URL and COMM_KINDS are set in worker.env")
    if not KEY_FILE.is_file() or not KEY_FILE.read_text(encoding="utf-8").strip():
        sys.exit(f"waiting for the worker key in {KEY_FILE}")
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    print("communication worker started:", ", ".join(KINDS))
    wait = 30
    while True:
        for kind in KINDS:
            if not ready(kind):
                continue
            try:
                got = door(key, {"action": "take", "kind": kind})
                wait = int(got.get("poll_seconds") or wait)
                items = got.get("items") or []
                if not items:
                    continue
                results = SENDERS[kind](items)
                if results:
                    door(key, {"action": "done", "kind": kind, "results": results})
                print(kind, len(items), "taken,", sum(1 for r in results if r.get("ok") or r.get("url") or r.get("event_id")
                                                    or (kind == "calendar" and not r.get("error"))), "sent")
            except urllib.error.HTTPError as e:
                print(kind, "platform answered", e.code, "(is the key registered for this kind?)")
            except Exception as exc:  # noqa: BLE001
                print(kind, "failed:", str(exc)[:300])
        time.sleep(wait)


if __name__ == "__main__":
    main()

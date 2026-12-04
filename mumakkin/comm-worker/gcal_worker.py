#!/usr/bin/env python3
"""Creates, moves and removes the Google Calendar events (with Google Meet links) of client meetings.

Rows come from public.meeting_gcal_pending() (db/migrations/2027-01-08-meetings-google-calendar.sql): meetings the
team scheduled with "automatic Meet link". Each event is created in the calendar of GCAL_IMPERSONATE (the
team calendar account) through a service account with Google Workspace domain-wide delegation, with the client and
the team as guests; Google sends the calendar invitations, updates and cancellations. The result goes back to
public.meeting_gcal_done(), which emails the platform invitation once the Meet link exists.
Run every minute by ops/notify_worker.py (same cron).

Needs, in deploy/.env (set by scripts/gcal-enable.sh; the key never enters git):
    GCAL_SERVICE_ACCOUNT_FILE=/opt/mumakkin-secrets/gcal-sa.json
    GCAL_IMPERSONATE=the team calendar account
Workspace Admin console → Security → API controls → Domain-wide delegation: the service account's client ID with
the scope https://www.googleapis.com/auth/calendar.events

    python3 ops/gcal_worker.py          process pending meetings
    python3 ops/gcal_worker.py --check  get a token and read the calendar (setup test, changes nothing)
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from notify_worker import ENV, gate, lit, psql  # noqa: E402
from push_worker import b64, sign_rs256  # noqa: E402 — same RS256 signing (openssl)

SCOPE = "https://www.googleapis.com/auth/calendar.events"
API = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
TZ = "Asia/Riyadh"


def service_account() -> dict | None:
    path = ENV.get("GCAL_SERVICE_ACCOUNT_FILE", "").strip()
    if not path or not Path(path).is_file():
        return None
    sa = json.loads(Path(path).read_text())
    return sa if sa.get("private_key") and sa.get("client_email") else None


def access_token(sa: dict, subject: str) -> str:
    """OAuth token acting as `subject` (a Workspace user) — domain-wide delegation."""
    now = int(time.time())
    token_uri = sa.get("token_uri", "https://oauth2.googleapis.com/token")
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = b64(json.dumps({"iss": sa["client_email"], "sub": subject, "scope": SCOPE, "aud": token_uri,
                             "iat": now, "exp": now + 3600}).encode())
    signing_input = f"{head}.{claims}".encode()
    jwt = signing_input.decode() + "." + b64(sign_rs256(sa["private_key"], signing_input))
    body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(token_uri, data=body), timeout=30) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"token {e.code}: {e.read().decode(errors='replace')[:300]}") from None


def call(token: str, method: str, url: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(url, method=method, data=json.dumps(body, ensure_ascii=False).encode() if body else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        if method == "DELETE" and e.code in (404, 410):
            return {}  # already gone
        raise RuntimeError(f"{method} {e.code}: {raw[:300]}") from None


def event_body(it: dict) -> dict:
    return {
        "summary": it["title"],
        "description": it["description"],
        "start": {"dateTime": it["start"], "timeZone": TZ},
        "end": {"dateTime": it["end"], "timeZone": TZ},
        "attendees": [{"email": e} for e in it["attendees"]],
        "guestsCanSeeOtherGuests": True,
        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 30}, {"method": "email", "minutes": 1440}]},
    }


def meet_link(ev: dict) -> str | None:
    if ev.get("hangoutLink"):
        return ev["hangoutLink"]
    for ep in (ev.get("conferenceData") or {}).get("entryPoints", []):
        if ep.get("entryPointType") == "video":
            return ep.get("uri")
    return None


def process(token: str, it: dict) -> None:
    if it["state"] == "cancel":
        if it.get("event_id"):
            call(token, "DELETE", f"{API}/{urllib.parse.quote(it['event_id'])}?sendUpdates=all")
        psql(f"select public.meeting_gcal_done({lit(it['id'])}::uuid, null, null, null)")
        return
    body = event_body(it)
    if it["state"] == "create" or not it.get("event_id"):
        body["conferenceData"] = {"createRequest": {"requestId": f"{it['id']}-{it['seq']}",
                                                    "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
        ev = call(token, "POST", f"{API}?conferenceDataVersion=1&sendUpdates=all", body)
    else:
        ev = call(token, "PATCH", f"{API}/{urllib.parse.quote(it['event_id'])}?conferenceDataVersion=1&sendUpdates=all", body)
    link = meet_link(ev)
    if not link:  # the conference can take a moment: read the event again once
        time.sleep(2)
        ev = call(token, "GET", f"{API}/{urllib.parse.quote(ev['id'])}")
        link = meet_link(ev)
    if not link:
        raise RuntimeError("the event has no Google Meet link (is Meet enabled for this Workspace user?)")
    psql(f"select public.meeting_gcal_done({lit(it['id'])}::uuid, {lit(ev['id'])}, {lit(link)}, null)")


def main() -> None:
    sa = service_account()
    subject = ENV.get("GCAL_IMPERSONATE", "").strip()
    if "--check" in sys.argv:
        if not sa:
            print("GCAL_SERVICE_ACCOUNT_FILE is missing or not a service account key"); sys.exit(1)
        token = access_token(sa, subject)
        call(token, "GET", f"{API}?maxResults=1")
        print(f"token ok — calendar of {subject} is reachable"); return
    if not sa:
        return
    try:
        items = json.loads(psql("select public.meeting_gcal_pending()").strip() or "[]")
    except Exception:  # noqa: BLE001 — migration not applied yet
        return
    if not items:
        return
    try:
        token = access_token(sa, subject)
    except Exception as exc:  # noqa: BLE001
        for it in items:
            psql(f"select public.meeting_gcal_done({lit(it['id'])}::uuid, null, null, {lit(str(exc)[:500])})")
        return
    for it in items:
        g = gate("calendar", it["id"])
        if not g.get("send"):
            print("gcal", it["no"], "held by the data policy", g.get("reasons"))
            continue
        try:
            process(token, it)
            print("gcal", it["no"], it["state"], "ok")
        except Exception as exc:  # noqa: BLE001
            psql(f"select public.meeting_gcal_done({lit(it['id'])}::uuid, null, null, {lit(str(exc)[:500])})")
            print("gcal", it["no"], it["state"], "failed:", exc)


if __name__ == "__main__":
    main()

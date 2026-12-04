#!/usr/bin/env python3
"""Sends the push notifications queued in public.push_outbox to Android phones (Firebase Cloud Messaging, HTTP v1).

Rows are written by db/migrations/2027-01-05-push-sending.sql: every notification emailed to a registered person,
and messages the administrator sends from /admin/mobile. Run every minute by ops/notify_worker.py (same cron).

Needs, in deploy/.env (added by the administrator on the server, never committed):
    FCM_SERVICE_ACCOUNT_FILE=/opt/mumakkin/secrets/firebase-service-account.json
The file is the key created in Firebase console → Project settings → Service accounts (project mumakkinai).
Only the Python standard library and the openssl command are used.

    python3 ops/push_worker.py          send pending pushes
    python3 ops/push_worker.py --dry    show what would be sent and whether the key is readable
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from notify_worker import ENV, gate, lit, psql  # noqa: E402 — same .env and database access as the email worker

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
BATCH = 200
# FCM answers that mean the token is gone for good: the device is removed (its queued rows go with it).
DEAD = {"UNREGISTERED", "NOT_FOUND"}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def service_account() -> dict | None:
    path = ENV.get("FCM_SERVICE_ACCOUNT_FILE", "").strip()
    if not path or not Path(path).is_file():
        return None
    sa = json.loads(Path(path).read_text())
    return sa if sa.get("private_key") and sa.get("client_email") and sa.get("project_id") else None


def sign_rs256(key_pem: str, data: bytes) -> bytes:
    """RS256 with the openssl command; the key is written to a private temporary file and removed at once."""
    folder = "/dev/shm" if os.path.isdir("/dev/shm") else None
    fd, key_path = tempfile.mkstemp(dir=folder, suffix=".pem")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(key_pem)
        r = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_path], input=data, capture_output=True, timeout=20)
        if r.returncode:
            raise RuntimeError("openssl: " + r.stderr.decode(errors="replace").strip()[:200])
        return r.stdout
    finally:
        os.unlink(key_path)


def access_token(sa: dict) -> str:
    now = int(time.time())
    token_uri = sa.get("token_uri", "https://oauth2.googleapis.com/token")
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = b64(json.dumps({"iss": sa["client_email"], "scope": SCOPE, "aud": token_uri, "iat": now, "exp": now + 3600}).encode())
    signing_input = f"{head}.{claims}".encode()
    jwt = signing_input.decode() + "." + b64(sign_rs256(sa["private_key"], signing_input))
    body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt}).encode()
    with urllib.request.urlopen(urllib.request.Request(token_uri, data=body), timeout=30) as r:
        return json.load(r)["access_token"]


def send(project: str, token: str, it: dict) -> tuple[bool, str | None, bool]:
    """Returns (sent, error, device_gone)."""
    data = {"kind": it["kind"]}
    if it.get("path"):
        data["path"] = it["path"]
    msg = {"message": {
        "token": it["token"],
        "notification": {"title": it["title"], "body": it["body"] or ""},
        "data": data,
        "android": {"priority": "high", "notification": {"sound": "default", "default_vibrate_timings": True}},
    }}
    req = urllib.request.Request(
        f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
        data=json.dumps(msg, ensure_ascii=False).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30):
            return True, None, False
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            err = json.loads(raw).get("error", {})
        except ValueError:
            err = {}
        codes = {d.get("errorCode") for d in err.get("details", []) if isinstance(d, dict)}
        gone = e.code == 404 or bool(codes & DEAD)
        return False, f"{e.code} {err.get('status', '')} {err.get('message', raw)[:300]}".strip(), gone
    except Exception as exc:  # noqa: BLE001 — network trouble: retried next minute
        return False, str(exc)[:300], False


def pending() -> list[dict]:
    rows = psql("select coalesce(json_agg(t order by t.id),'[]') from ("
                "select o.id, o.kind, o.title, o.body, o.path, d.token, d.id device_id "
                "from public.push_outbox o join public.push_devices d on d.id = o.device_id "
                "where o.sent_at is null and o.attempts < (public.setting_req('one.workers.gateway')->>'max_attempts')::int "
                "and (o.taken_at is null or o.taken_at < now() - make_interval(mins => "
                "(public.setting_req('one.workers.gateway')->>'claim_minutes')::int)) "
                f"and d.provider = 'fcm' order by o.id limit {BATCH}) t")
    return json.loads(rows.strip() or "[]")


def main() -> None:
    dry = "--dry" in sys.argv
    try:
        items = pending()
    except Exception as exc:  # noqa: BLE001 — table not migrated yet
        if dry:
            print("push_outbox not available:", exc)
        return
    sa = service_account()
    if dry:
        print("service account:", f"ok ({sa['client_email']}, project {sa['project_id']})" if sa else "not configured")
        for it in items:
            print(it["id"], it["kind"], it["title"], it.get("path") or "")
        return
    if not items:
        return
    if not sa:
        print("FCM is not configured: set FCM_SERVICE_ACCOUNT_FILE in deploy/.env —", len(items), "push(es) waiting")
        return
    try:
        token = access_token(sa)
    except Exception as exc:  # noqa: BLE001
        print("fcm auth failed:", str(exc)[:300])
        return
    for it in items:
        g = gate("push", it["id"])
        if not g.get("send"):
            print("push held by the data policy", it["id"], g.get("reasons"))
            continue
        if g.get("mode") == "no_content":
            it = {**it, "title": g.get("title") or "", "body": g.get("body") or ""}
        ok, err, gone = send(sa["project_id"], token, it)
        if ok:
            psql(f"update public.push_outbox set sent_at=now(), attempts=attempts+1, last_error=null where id={int(it['id'])}")
            print("push sent", it["id"], it["kind"])
        elif gone:
            psql(f"delete from public.push_devices where id={lit(it['device_id'])}")
            print("push device removed", it["device_id"], err)
        else:
            psql(f"update public.push_outbox set attempts=attempts+1, last_error={lit(err or 'failed')} where id={int(it['id'])}")
            print("push failed", it["id"], err)


if __name__ == "__main__":
    main()

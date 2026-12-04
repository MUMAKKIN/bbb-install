#!/usr/bin/env python3
"""Automatic social publishing: posts approved items on the networks set to "automatic" in /admin/social.

Rows come from public.social_auto_pending() (db/migrations/2027-01-13-social-auto-publishing.sql): approved posts
whose network is automatic and connected, due now. Each result goes back through public.social_auto_done().
Run every minute by ops/notify_worker.py (same cron), Python stdlib only.

Credentials are read from the file named by SOCIAL_SECRETS_FILE in deploy/.env (default
/opt/mumakkin-secrets/social.env, chmod 600, KEY=value lines). The administrator fills it; it never enters git:

    TELEGRAM_BOT_TOKEN=…         TELEGRAM_CHAT_ID=@channel_username     (bot added as channel admin)
    FACEBOOK_PAGE_ID=…           FACEBOOK_PAGE_TOKEN=…                  (long-lived Page token, pages_manage_posts)
    INSTAGRAM_USER_ID=…          (Instagram professional account linked to the Page; uses FACEBOOK_PAGE_TOKEN)
    LINKEDIN_ORG_ID=…            LINKEDIN_TOKEN=…   LINKEDIN_VERSION=202510   (w_organization_social)
    X_API_KEY=…  X_API_SECRET=…  X_ACCESS_TOKEN=…  X_ACCESS_SECRET=…     (OAuth 1.0a, read and write)

    python3 ops/social_worker.py          publish what is due
    python3 ops/social_worker.py --check  test every configured network, record the result in social_channels
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from notify_worker import ENV, gate, lit, psql  # noqa: E402

GRAPH = "https://graph.facebook.com/v21.0"
CHANNELS = ("telegram", "facebook", "instagram", "linkedin", "x")


def secrets_env() -> dict[str, str]:
    path = Path(ENV.get("SOCIAL_SECRETS_FILE", "/opt/mumakkin-secrets/social.env"))
    out: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


S = secrets_env()


def http(method: str, url: str, *, data: dict | None = None, body: dict | None = None,
         headers: dict | None = None) -> tuple[dict, dict]:
    h = dict(headers or {})
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode()
        h["Content-Type"] = "application/json; charset=utf-8"
    elif data is not None:
        payload = urllib.parse.urlencode(data).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=payload, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            return (json.loads(raw) if raw.strip() else {}), dict(r.headers)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code}: {e.read().decode(errors='replace')[:300]}") from None


# ---------------------------------------------------------------- Telegram (Bot API)

def tg_ready() -> bool:
    return bool(S.get("TELEGRAM_BOT_TOKEN") and S.get("TELEGRAM_CHAT_ID"))


def tg_check() -> str:
    chat, _ = http("GET", f"https://api.telegram.org/bot{S['TELEGRAM_BOT_TOKEN']}/getChat?chat_id={urllib.parse.quote(S['TELEGRAM_CHAT_ID'])}")
    r = chat.get("result", {})
    return "@" + r["username"] if r.get("username") else r.get("title", S["TELEGRAM_CHAT_ID"])


def tg_post(p: dict) -> str:
    api = f"https://api.telegram.org/bot{S['TELEGRAM_BOT_TOKEN']}"
    chat = S["TELEGRAM_CHAT_ID"]
    text = p["body"].replace("*", "")  # WhatsApp-style bold markers are not Telegram markup
    if p.get("image_url") and len(text) <= 1024:
        res, _ = http("POST", f"{api}/sendPhoto", data={"chat_id": chat, "photo": p["image_url"], "caption": text})
    else:
        res, _ = http("POST", f"{api}/sendMessage", data={"chat_id": chat, "text": text})
    msg = res.get("result", {})
    user = (msg.get("chat") or {}).get("username")
    return f"https://t.me/{user}/{msg.get('message_id')}" if user else ""


# ---------------------------------------------------------------- Facebook Page / Instagram (Graph API)

def fb_ready() -> bool:
    return bool(S.get("FACEBOOK_PAGE_ID") and S.get("FACEBOOK_PAGE_TOKEN"))


def fb_check() -> str:
    res, _ = http("GET", f"{GRAPH}/{S['FACEBOOK_PAGE_ID']}?fields=name&access_token={S['FACEBOOK_PAGE_TOKEN']}")
    return res.get("name", S["FACEBOOK_PAGE_ID"])


def fb_post(p: dict) -> str:
    tok, page = S["FACEBOOK_PAGE_TOKEN"], S["FACEBOOK_PAGE_ID"]
    if p.get("link"):
        res, _ = http("POST", f"{GRAPH}/{page}/feed", data={"message": p["body"], "link": p["link"], "access_token": tok})
        pid = res.get("id", "")
    elif p.get("image_url"):
        res, _ = http("POST", f"{GRAPH}/{page}/photos", data={"url": p["image_url"], "caption": p["body"], "access_token": tok})
        pid = res.get("post_id") or res.get("id", "")
    else:
        res, _ = http("POST", f"{GRAPH}/{page}/feed", data={"message": p["body"], "access_token": tok})
        pid = res.get("id", "")
    return f"https://www.facebook.com/{pid}" if pid else ""


def ig_ready() -> bool:
    return bool(S.get("INSTAGRAM_USER_ID") and S.get("FACEBOOK_PAGE_TOKEN"))


def ig_check() -> str:
    res, _ = http("GET", f"{GRAPH}/{S['INSTAGRAM_USER_ID']}?fields=username&access_token={S['FACEBOOK_PAGE_TOKEN']}")
    return "@" + res.get("username", S["INSTAGRAM_USER_ID"])


def ig_post(p: dict) -> str:
    if not p.get("image_url"):
        raise RuntimeError("Instagram needs an image: add one to the post, or publish it by hand")
    tok, ig = S["FACEBOOK_PAGE_TOKEN"], S["INSTAGRAM_USER_ID"]
    box, _ = http("POST", f"{GRAPH}/{ig}/media", data={"image_url": p["image_url"], "caption": p["body"], "access_token": tok})
    for _ in range(10):  # the container is processed asynchronously
        st, _ = http("GET", f"{GRAPH}/{box['id']}?fields=status_code&access_token={tok}")
        if st.get("status_code") in ("FINISHED", None):
            break
        if st.get("status_code") == "ERROR":
            raise RuntimeError("Instagram could not process the image")
        time.sleep(3)
    res, _ = http("POST", f"{GRAPH}/{ig}/media_publish", data={"creation_id": box["id"], "access_token": tok})
    link, _ = http("GET", f"{GRAPH}/{res['id']}?fields=permalink&access_token={tok}")
    return link.get("permalink", "")


# ---------------------------------------------------------------- LinkedIn (Posts API, organization page)

def li_ready() -> bool:
    return bool(S.get("LINKEDIN_ORG_ID") and S.get("LINKEDIN_TOKEN"))


def li_headers() -> dict:
    return {"Authorization": f"Bearer {S['LINKEDIN_TOKEN']}", "LinkedIn-Version": S.get("LINKEDIN_VERSION", "202510"),
            "X-Restli-Protocol-Version": "2.0.0"}


def li_check() -> str:
    res, _ = http("GET", f"https://api.linkedin.com/rest/organizations/{S['LINKEDIN_ORG_ID']}", headers=li_headers())
    return res.get("localizedName", f"organization {S['LINKEDIN_ORG_ID']}")


def li_text(s: str) -> str:
    """LinkedIn "little text": reserved characters are escaped; hashtags stay hashtags."""
    for ch in "\\|{}@[]()<>*_~":
        s = s.replace(ch, "\\" + ch)
    return s


def li_post(p: dict) -> str:
    body = {"author": f"urn:li:organization:{S['LINKEDIN_ORG_ID']}", "commentary": li_text(p["body"]),
            "visibility": "PUBLIC", "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False,
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []}}
    if p.get("link"):
        body["content"] = {"article": {"source": p["link"], "title": p["title"][:200]}}
    _, headers = http("POST", "https://api.linkedin.com/rest/posts", body=body, headers=li_headers())
    urn = headers.get("x-restli-id") or headers.get("X-RestLi-Id") or ""
    return f"https://www.linkedin.com/feed/update/{urn}/" if urn else ""


# ---------------------------------------------------------------- X (API v2, OAuth 1.0a user context)

def x_ready() -> bool:
    return all(S.get(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"))


def x_auth(method: str, url: str, query: dict | None = None) -> str:
    q = lambda s: urllib.parse.quote(str(s), safe="~")  # noqa: E731
    oauth = {"oauth_consumer_key": S["X_API_KEY"], "oauth_nonce": secrets.token_hex(16),
             "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": str(int(time.time())),
             "oauth_token": S["X_ACCESS_TOKEN"], "oauth_version": "1.0"}
    params = {**oauth, **(query or {})}  # a JSON body is not part of the signature
    base = "&".join([method.upper(), q(url), q("&".join(f"{q(k)}={q(v)}" for k, v in sorted(params.items())))])
    key = f"{q(S['X_API_SECRET'])}&{q(S['X_ACCESS_SECRET'])}"
    oauth["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{q(k)}="{q(v)}"' for k, v in sorted(oauth.items()))


def x_check() -> str:
    url = "https://api.x.com/2/users/me"
    res, _ = http("GET", url, headers={"Authorization": x_auth("GET", url)})
    return "@" + res.get("data", {}).get("username", "?")


def x_post(p: dict) -> str:
    url = "https://api.x.com/2/tweets"
    res, _ = http("POST", url, body={"text": p["body"]}, headers={"Authorization": x_auth("POST", url)})
    tid = res.get("data", {}).get("id")
    return f"https://x.com/i/web/status/{tid}" if tid else ""


PROVIDERS = {
    "telegram": (tg_ready, tg_check, tg_post),
    "facebook": (fb_ready, fb_check, fb_post),
    "instagram": (ig_ready, ig_check, ig_post),
    "linkedin": (li_ready, li_check, li_post),
    "x": (x_ready, x_check, x_post),
}


def check() -> None:
    for ch, (ready, chk, _) in PROVIDERS.items():
        if not ready():
            psql(f"select public.social_channel_checked({lit(ch)}, false, null, 'not configured')")
            print(f"{ch:10} not configured")
            continue
        try:
            account = chk()
            psql(f"select public.social_channel_checked({lit(ch)}, true, {lit(account)}, null)")
            print(f"{ch:10} OK  {account}")
        except Exception as exc:  # noqa: BLE001
            psql(f"select public.social_channel_checked({lit(ch)}, false, null, {lit(str(exc)[:500])})")
            print(f"{ch:10} FAILED  {exc}")


def main() -> None:
    if "--check" in sys.argv:
        check()
        return
    try:
        items = json.loads(psql("select public.social_auto_pending()").strip() or "[]")
    except Exception:  # noqa: BLE001 — migration not applied yet
        return
    for p in items:
        g = gate("social_publishing", p["id"])
        if not g.get("send"):
            print("social", p["channel"], "held by the data policy", g.get("reasons"))
            continue
        ready, _, post = PROVIDERS.get(p["channel"], (lambda: False, None, None))
        try:
            if not ready():
                raise RuntimeError("credentials missing on the server")
            url = post(p) or ""
            psql(f"select public.social_auto_done({lit(p['id'])}::uuid, {lit(url)}, null)")
            print("social", p["channel"], "posted", url)
        except Exception as exc:  # noqa: BLE001
            psql(f"select public.social_auto_done({lit(p['id'])}::uuid, null, {lit(str(exc)[:500])})")
            print("social", p["channel"], "failed:", exc)


if __name__ == "__main__":
    main()

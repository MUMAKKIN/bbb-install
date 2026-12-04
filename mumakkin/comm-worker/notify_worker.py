#!/usr/bin/env python3
"""What the senders copied from the platform (push_worker, gcal_worker, social_worker) import from «notify_worker», on the
communication server (decisions 963, 964): their settings and secrets from /etc/mumakkin/comm-worker.env, the e-mail
layout, and NO database access. The data policy is asked by the platform before it hands an item out (worker_take), so
the gate here only lets through what was handed out."""
from __future__ import annotations

import html
import os
import re
from pathlib import Path

ENV_FILE = Path(os.environ.get("COMM_WORKER_ENV", "/etc/mumakkin/comm-worker.env"))


def env() -> dict[str, str]:
    out: dict[str, str] = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


ENV = env()


def lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def gate(flow: str, ref) -> dict:  # noqa: ARG001 — decided by the platform before the item was handed out
    return {"send": True}


def psql(query: str) -> str:  # noqa: ARG001
    raise RuntimeError("no database on the communication server: results go back through the platform's door")


# A body line that is only «![alt](/path)» or «![alt](https://mumakkin.org/…)» is shown as an image.
# Images come only from MUMAKKIN's own site, so a message can never embed third-party content.
IMG_LINE = re.compile(r"^!\[([^\]]{0,200})\]\((/[^)\s]+|https://(?:[a-z0-9-]+\.)?mumakkin\.org/[^)\s]+)\)$")
URL_TAIL = re.compile(r"^(.*?)(https://(?:[a-z0-9-]+\.)?mumakkin\.org/\S*)$")


def site_base() -> str:
    return "https://" + ENV.get("ROOT_DOMAIN", "mumakkin.org")


def image_url(src: str) -> str:
    return site_base() + src if src.startswith("/") else src


def plain(body: str) -> str:
    """Text alternative: image lines become «(صورة: …) url»."""
    out = []
    for line in body.split("\n"):
        m = IMG_LINE.match(line.strip())
        out.append(f"(صورة: {m.group(1)}) {image_url(m.group(2))}" if m else line)
    return "\n".join(out)


def para(p: str) -> str:
    m = IMG_LINE.match(p.strip())
    if m:
        alt, url = html.escape(m.group(1)), html.escape(image_url(m.group(2)))
        return (f"<p style='margin:6px 0 14px'><img src='{url}' alt='{alt}' width='512' "
                "style='max-width:100%;height:auto;border:1px solid #e3e8e6;border-radius:8px;display:block'></p>")
    m = URL_TAIL.match(p.strip())
    if m:
        url = html.escape(m.group(2))
        return f"<p style='margin:0 0 10px'>{html.escape(m.group(1))}<a href='{url}' style='color:#0f5c4d'>{url}</a></p>"
    return f"<p style='margin:0 0 10px'>{html.escape(p)}</p>"


def render(subject: str, body: str, link: str | None) -> str:
    paras = "".join(para(p) for p in body.split("\n") if p.strip())
    button = (f"<p style='margin:22px 0 6px'><a href='{html.escape(link)}' style='background:#0f5c4d;color:#fff;"
              "text-decoration:none;padding:11px 22px;border-radius:8px;display:inline-block'>فتح المنصة</a></p>") if link else ""
    return f"""<!doctype html><html lang="ar" dir="rtl"><body style="margin:0;background:#f4f6f5;font-family:Tahoma,Arial,sans-serif">
<div style="max-width:560px;margin:24px auto;background:#fff;border-radius:12px;overflow:hidden;border:1px solid #e3e8e6">
<div style="background:#0f5c4d;color:#fff;padding:16px 24px;font-size:18px;font-weight:bold">مُمكِّن</div>
<div style="padding:24px;color:#1d2b27;font-size:15px;line-height:1.8">
<h2 style="margin:0 0 14px;font-size:18px">{html.escape(subject)}</h2>{paras}{button}</div>
<div style="padding:14px 24px;background:#f4f6f5;color:#6b7a75;font-size:12px">هذه رسالة آلية من منصة مُمكِّن — mumakkin.org</div>
</div></body></html>"""


def fold_ics(text: str) -> str:
    """iCalendar lines are at most 75 octets: longer ones continue on the next line after a space (RFC 5545 §3.1)."""
    out: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line:
            continue
        chunk, size = "", 0
        for ch in line:
            n = len(ch.encode("utf-8"))
            if size + n > 75:
                out.append(chunk)
                chunk, size = " ", 1
            chunk += ch
            size += n
        out.append(chunk)
    return "\r\n".join(out) + "\r\n"



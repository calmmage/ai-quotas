"""Telegram + Healthchecks delivery. Stdlib only (tg_kit optional). Fail-open: never raise into callers."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ENV_TG_TOKEN = "AI_QUOTAS_TELEGRAM_BOT_TOKEN"
ENV_TG_CHAT = "AI_QUOTAS_TELEGRAM_CHAT_ID"
ENV_TG_TOKEN_FALLBACK = "CALMMAGE_SERVICE_BOT_TOKEN_PROD"
ENV_TG_CHAT_FALLBACK = "CALMMAGE_SERVICE_BOT_CHAT_ID"
ENV_TG_CHAT_FALLBACK_2 = "CALMMAGE_TELEGRAM_MY_CHAT_ID"
# Optional local commands. Each reads the alert text on stdin.
# Email is unset until a Gmail sender exists on this machine.
# Urgent is the primary Telethon account DM to @petrlavrovurgent; only a
# process on this Mac can run it, because the session file stays here.
ENV_EMAIL_COMMAND = "AI_QUOTAS_EMAIL_COMMAND"
ENV_URGENT_COMMAND = "AI_QUOTAS_URGENT_COMMAND"
ENV_ALERTS = "AI_QUOTAS_ALERTS"

ENV_HC_SAMPLE_URL = "AI_QUOTAS_HC_SAMPLE_URL"
ENV_HC_DASH_URL = "AI_QUOTAS_HC_DASH_URL"
ENV_HC_PING_KEY = "CALMMAGE_HEALTHCHECKS_PING_KEY"
ENV_HC_BASE = "CALMMAGE_HEALTHCHECKS_BASE_URL"
ENV_HC_SAMPLE_SLUG = "AI_QUOTAS_SAMPLE_HC_SLUG"
ENV_HC_DASH_SLUG = "AI_QUOTAS_DASH_HC_SLUG"
ENV_HC_INTERVAL = "AI_QUOTAS_HC_INTERVAL"

DEFAULT_HC_BASE = "https://healthchecks.calmmage.com"
DEFAULT_SAMPLE_SLUG = "ai-quotas-sample"
DEFAULT_DASH_SLUG = "ai-quotas-dash"
DEFAULT_HC_INTERVAL = 300.0

_DOTENV = Path.home() / ".env"
_CALMMAGE_ROOTS = (
    Path.home() / "work" / "calmmage",
    Path.home() / "calmmage",
)


def _read_dotenv_enabled() -> bool:
    raw = (os.environ.get("AI_QUOTAS_READ_DOTENV") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _dotenv_get(name: str) -> str:
    if not _read_dotenv_enabled():
        return ""
    if not _DOTENV.is_file():
        return ""
    try:
        text = _DOTENV.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, _, value = raw.partition("=")
        if key.strip() == name:
            return value.strip().strip("'").strip('"')
    return ""


def _calmmage_key(name: str) -> str:
    """Owner-machine Keys lookup; retains the explicit integration opt-in."""
    if not _read_dotenv_enabled():
        return ""
    try:
        from .keys_bridge import resolve
        return resolve(name) or ""
    except Exception:
        return ""


def env_or_dotenv(*names: str) -> str:
    for name in names:
        raw = os.environ.get(name) or _dotenv_get(name)
        if raw and raw.strip():
            return raw.strip()
    return ""


def resolve_telegram() -> tuple[str, str]:
    token = env_or_dotenv(ENV_TG_TOKEN, ENV_TG_TOKEN_FALLBACK)
    chat = env_or_dotenv(ENV_TG_CHAT, ENV_TG_CHAT_FALLBACK, ENV_TG_CHAT_FALLBACK_2)
    if not token:
        token = _calmmage_key(ENV_TG_TOKEN) or _calmmage_key(ENV_TG_TOKEN_FALLBACK)
    if not chat:
        chat = (
            _calmmage_key(ENV_TG_CHAT)
            or _calmmage_key(ENV_TG_CHAT_FALLBACK)
            or _calmmage_key(ENV_TG_CHAT_FALLBACK_2)
        )
    return token, chat


def _target(token: str | None, chat: str | None) -> tuple[str, str, dict[str, str]]:
    """(token, chat, extra form fields). No explicit route → the quiet «AI quotas» feed when set up
    (a silent comment under this week's channel post, ``feed_route``), else Calmmage bot as before."""
    if token is None and chat is None:
        from ai_quotas.feed_route import route

        found = route()
        if found is not None:
            extra = found.form_fields()
            return found.token, extra.pop("chat_id"), extra
    tok = token if token is not None else resolve_telegram()[0]
    cid = chat if chat is not None else resolve_telegram()[1]
    return tok, cid, {}


def send_telegram(text: str, *, token: str | None = None, chat: str | None = None,
                  parse_mode: str | None = "HTML", exclude_html: bool = False) -> str:
    """Send a plain-text Telegram message. Returns 'sent' | 'skip' | 'error:…'."""
    tok, cid, extra = _target(token, chat)
    if not tok or not cid:
        return "skip"
    if len(text) > 4000:
        return "error:message-too-long"
    fields = {
            "chat_id": cid,
            "text": text,
            "disable_web_page_preview": "true",
            **extra,
        }
    if parse_mode and not exclude_html:
        fields["parse_mode"] = parse_mode
    body = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{tok}/sendMessage",
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return f"error:{exc}"
    try:
        ok = bool(json.loads(raw).get("ok"))
    except json.JSONDecodeError:
        return "error:bad-json"
    return "sent" if ok else "error:not-ok"


def send_card(card: str, *, fallback: str = "", token: str | None = None, chat: str | None = None) -> str:
    """Lev's card through tg_kit: rich → standard HTML → plain. 'sent' | 'skip' | 'error:…'.

    tg_kit is the shared stdlib-only kit (~/calm/framework/tools/tg-kit, a .pth line per
    interpreter). Without it the standard-HTML ``fallback`` goes out as before.
    """
    tok, cid, extra = _target(token, chat)
    if not tok or not cid:
        return "skip"
    try:
        import tg_kit

        chat_id = int(cid)
    except (ImportError, ValueError):
        return send_telegram(fallback, token=tok, chat=cid) if fallback else "error:no-tg-kit"
    reply = json.loads(extra["reply_parameters"])["message_id"] if extra else None
    res = tg_kit.deliver(tg_kit.http_api(tok, timeout=30), chat_id, card, auto_icons=False,
                         reply_to=reply, silent=bool(extra))
    return "sent" if res.get("ok") else f"error:{res.get('description') or 'not-ok'}"


CAPTION_LIMIT = 1024  # Telegram counts the caption after its tags are parsed


def _multipart(fields: dict[str, str], files: list[tuple[str, str, bytes]]) -> tuple[bytes, str]:
    boundary = "aiq" + os.urandom(12).hex()
    out = bytearray()
    for name, value in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                f"{value}\r\n").encode()
    for name, filename, data in files:
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                f"filename=\"{filename}\"\r\nContent-Type: image/png\r\n\r\n").encode()
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _post(token: str, method: str, body: bytes, content_type: str) -> str:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=body, method="POST", headers={"Content-Type": content_type},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8", "replace")).get("description") or exc.code
        except (OSError, ValueError):
            detail = exc.code
        return f"error:{detail}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return f"error:{exc}"
    try:
        ok = bool(json.loads(raw).get("ok"))
    except json.JSONDecodeError:
        return "error:bad-json"
    return "sent" if ok else "error:not-ok"


def send_telegram_photo(photo: bytes, *, caption: str = "", parse_mode: str | None = "HTML",
                        token: str | None = None, chat: str | None = None, exclude_html: bool = False) -> str:
    """One PNG with the message as its caption. 'sent' | 'skip' | 'error:…'."""
    tok, cid, extra = _target(token, chat)
    if not tok or not cid:
        return "skip"
    fields = {"chat_id": cid, "caption": caption, **extra}
    if parse_mode and not exclude_html:
        fields["parse_mode"] = parse_mode
    body, content_type = _multipart(fields, [("photo", "quota.png", photo)])
    return _post(tok, "sendPhoto", body, content_type)


def send_telegram_album(photos: list[bytes], *, caption: str = "", parse_mode: str | None = "HTML",
                        token: str | None = None, chat: str | None = None, exclude_html: bool = False) -> str:
    """Up to 10 PNGs as one album; the caption sits on the first photo."""
    photos = photos[:10]
    if len(photos) == 1:
        return send_telegram_photo(photos[0], caption=caption, parse_mode=parse_mode, token=token, chat=chat, exclude_html=exclude_html)
    if not photos:
        return send_telegram(caption, parse_mode=parse_mode, token=token, chat=chat, exclude_html=exclude_html)
    tok, cid, extra = _target(token, chat)
    if not tok or not cid:
        return "skip"
    media = []
    for index in range(len(photos)):
        entry: dict[str, Any] = {"type": "photo", "media": f"attach://p{index}"}
        if index == 0 and caption:
            entry["caption"] = caption
            if parse_mode and not exclude_html:
                entry["parse_mode"] = parse_mode
        media.append(entry)
    body, content_type = _multipart(
        {"chat_id": cid, "media": json.dumps(media, ensure_ascii=False), **extra},
        [(f"p{index}", f"quota-{index}.png", data) for index, data in enumerate(photos)],
    )
    return _post(tok, "sendMediaGroup", body, content_type)


def alerts_enabled() -> bool:
    """False on a node that samples but must not send (one sender per chat).

    ``AI_QUOTAS_ALERTS=off``. Two hubs each with their own dedupe state sent
    the same Grok warning twice on 1 and 2 Nov 2026.
    """
    raw = (env_or_dotenv(ENV_ALERTS) or "on").strip().lower()
    return raw not in {"0", "off", "false", "no"}


def _run_command(spec: str, text: str) -> str:
    """Run a local sender. ``spec`` is a shell-split argv; the body is stdin."""
    if not spec or not text.strip():
        return "skip"
    try:
        argv = shlex.split(spec)
    except ValueError as exc:
        return f"error:{exc}"
    if not argv:
        return "skip"
    try:
        proc = subprocess.run(
            argv,
            input=text.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"error:{exc}"
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        tail = err[-1][:200] if err else f"exit {proc.returncode}"
        return f"error:{tail}"
    return "sent"


def send_email(text: str) -> str:
    """Deliver via AI_QUOTAS_EMAIL_COMMAND. 'skip' when that command is unset."""
    return _run_command(env_or_dotenv(ENV_EMAIL_COMMAND), text)


def send_urgent(text: str) -> str:
    """Deliver via AI_QUOTAS_URGENT_COMMAND. 'skip' when that command is unset."""
    return _run_command(env_or_dotenv(ENV_URGENT_COMMAND), text)


def _compose_hc_url(role: str) -> str:
    if role == "dash":
        explicit = env_or_dotenv(ENV_HC_DASH_URL)
        slug = env_or_dotenv(ENV_HC_DASH_SLUG)
    else:
        explicit = env_or_dotenv(ENV_HC_SAMPLE_URL)
        slug = env_or_dotenv(ENV_HC_SAMPLE_SLUG)
    if explicit:
        return explicit.rstrip("/")
    key = env_or_dotenv(ENV_HC_PING_KEY)
    if not key or not slug:
        return ""
    base = (env_or_dotenv(ENV_HC_BASE) or DEFAULT_HC_BASE).rstrip("/")
    return f"{base}/ping/{key}/{slug}"


def ping_healthchecks(url: str, *, suffix: str = "") -> str:
    """GET a Healthchecks ping URL. Returns 'ok' | 'skip' | 'error:…'."""
    if not url:
        return "skip"
    target = url.rstrip("/") + suffix
    req = urllib.request.Request(target, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
        return "ok"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return f"error:{exc}"


def ping_role(role: str, *, suffix: str = "") -> str:
    """Ping the sample or dash check. role is 'sample' | 'dash'."""
    return ping_healthchecks(_compose_hc_url(role), suffix=suffix)


def heartbeat_due(last: float, now: float, every: float) -> bool:
    if every <= 0:
        return False
    return (now - last) >= every


def hc_interval() -> float:
    raw = env_or_dotenv(ENV_HC_INTERVAL)
    if not raw:
        return DEFAULT_HC_INTERVAL
    try:
        val = float(raw)
    except ValueError:
        return DEFAULT_HC_INTERVAL
    return val if val > 0 else DEFAULT_HC_INTERVAL


def doctor_notify_lines() -> list[str]:
    keys = (
        ENV_TG_TOKEN,
        ENV_TG_CHAT,
        ENV_HC_SAMPLE_URL,
        ENV_HC_DASH_URL,
        ENV_HC_PING_KEY,
        ENV_HC_BASE,
        ENV_HC_SAMPLE_SLUG,
        ENV_HC_DASH_SLUG,
        ENV_HC_INTERVAL,
        "AI_QUOTAS_READ_DOTENV",
        ENV_EMAIL_COMMAND,
        ENV_URGENT_COMMAND,
        ENV_ALERTS,
    )
    lines = []
    for key in keys:
        raw = os.environ.get(key)
        lines.append(f"  {key}={'set' if raw else '(unset)'}")
    return lines


def notify_status() -> dict[str, Any]:
    token, chat = resolve_telegram()
    return {
        "telegram": bool(token and chat),
        "hc_sample": bool(_compose_hc_url("sample")),
        "hc_dash": bool(_compose_hc_url("dash")),
    }

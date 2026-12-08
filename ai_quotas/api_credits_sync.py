"""Sync verified OpenAI & Anthropic API credit grant emails into quota_api_records."""
from __future__ import annotations

import email.utils
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from ai_quotas import api_tracking

GMAIL_TOOL = Path.home() / "calm" / "framework" / "tools" / "gmail-inbox" / "gmail.py"
PYTHON_BIN = Path.home() / ".local" / "bin" / "python3"
DEFAULT_GMAIL_ACCOUNT = "petr.b.lavrov@gmail.com"
_AMOUNT_RE = re.compile(r"\$([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:USD\s+)?(?:in\s+)?API\s+credits", re.IGNORECASE)
_ANTHROPIC_AMT_RE = re.compile(r"\$([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*USD", re.IGNORECASE)
_ORG_RE = re.compile(r"Organization:\s*([^\r\n]+)", re.IGNORECASE)
_MONTHS = (
    "January|February|March|April|May|June|July|August|September|October|November|December"
)
_EXPIRY_RE = re.compile(rf"(?:expire[^\n.]*?[:\s]|valid\s+until\s+|through\s+|renew:\s*)(({_MONTHS})\s+\d{{1,2}},\s+\d{{4}})", re.IGNORECASE)
_DATE_RE = re.compile(rf"\b(({_MONTHS})\s+\d{{1,2}},\s+\d{{4}})\b")


def _parse_date_utc(text: str) -> str | None:
    try:
        dt = datetime.strptime(text.strip(), "%B %d, %Y").replace(
            hour=23, minute=59, second=59, tzinfo=UTC
        )
        return dt.isoformat(timespec="seconds")
    except ValueError:
        return None


def _parse_header_date(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat(timespec="seconds")
    except (TypeError, ValueError, IndexError):
        return None


def parse_credit_email(provider: str, account: str, message: dict) -> dict | None:
    """Extract a structured API credit grant record from a Gmail message dict."""
    body = str(message.get("body") or message.get("snippet") or "")
    subject = str(message.get("subject") or "")
    combined = f"{subject}\n{body}"
    match = _AMOUNT_RE.search(combined) or (
        _ANTHROPIC_AMT_RE.search(combined) if provider == "claude" else None
    )
    if not match:
        return None
    amount = float(match.group(1).replace(",", ""))
    if amount <= 0:
        return None
    org_match = _ORG_RE.search(body)
    organization = re.sub(r"<[^>]+>", "", org_match.group(1)).strip(" \t\r\n.\"“”")[:180] if org_match else ""
    if not organization and provider == "claude":
        org_alt = re.search(r"for\s+([A-Za-z0-9 _.-]{2,60})\s+organization", body, re.IGNORECASE)
        organization = org_alt.group(1).strip() if org_alt else "Anthropic Console"
    if not organization:
        organization = "OpenAI API"
    exp_match = _EXPIRY_RE.search(body) or _DATE_RE.search(body)
    expires_at = _parse_date_utc(exp_match.group(1)) if exp_match else None
    observed_at = _parse_header_date(message.get("date"))
    status = "issued"
    if expires_at and datetime.fromisoformat(expires_at) <= datetime.now(UTC):
        status = "expired"
    return {
        "kind": "grant",
        "provider": provider,
        "account": account,
        "organization": organization,
        "amount_usd": amount,
        "expires_at": expires_at,
        "observed_at": observed_at,
        "status": status,
    }


_GMAIL_FETCH_SCRIPT = r"""
import base64, json, sys
from pathlib import Path
sys.path.insert(0, str(Path.home() / "calm/framework/tools/gmail-inbox"))
import gmail

def extract_body(payload):
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")
    for part in payload.get("parts") or []:
        text = extract_body(part)
        if text:
            return text
    if payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")
    return ""

svc = gmail.service()
out = []
for provider, query in json.loads(sys.argv[1]):
    res = svc.users().messages().list(userId="me", q=query, maxResults=6).execute()
    for m in res.get("messages") or []:
        full = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
        headers = {h["name"].lower(): h["value"] for h in full.get("payload", {}).get("headers") or []}
        out.append({
            "provider": provider,
            "id": m["id"],
            "subject": headers.get("subject", ""),
            "date": headers.get("date", ""),
            "snippet": full.get("snippet", ""),
            "body": extract_body(full.get("payload") or {}),
        })
print(json.dumps(out))
"""


def _fetch_gmail_messages(queries: tuple[tuple[str, str], ...]) -> list[dict]:
    if not GMAIL_TOOL.exists():
        return []
    py = str(PYTHON_BIN) if PYTHON_BIN.exists() else sys.executable
    try:
        proc = subprocess.run(
            [py, "-c", _GMAIL_FETCH_SCRIPT, json.dumps(list(queries))],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        parsed = json.loads(proc.stdout)
        return parsed if isinstance(parsed, list) else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def _grant_fingerprint(rec: dict) -> tuple:
    return (
        rec.get("kind"),
        rec.get("provider"),
        rec.get("account"),
        (rec.get("organization") or "").strip(),
        round(float(rec.get("amount_usd") or 0), 2),
        (rec.get("expires_at") or "")[:10],
    )


def sync_from_gmail(account: str = DEFAULT_GMAIL_ACCOUNT) -> list[dict]:
    """Scan Gmail for OpenAI & Anthropic API credit emails and record unseen grants."""
    existing = {_grant_fingerprint(r) for r in api_tracking.read_records() if r.get("kind") == "grant"}
    queries = (
        ("codex", 'from:noreply@tm.openai.com "API credits"'),
        ("claude", 'from:anthropic.com "API credits"'),
    )
    added: list[dict] = []
    known = {(provider, account) for provider, _ in queries}
    for detail in _fetch_gmail_messages(queries):
        provider = str(detail.get("provider") or "")
        if not provider:
            continue
        parsed = parse_credit_email(provider, account, detail)
        if not parsed:
            continue
        fp = _grant_fingerprint(parsed)
        if fp in existing:
            continue
        row = api_tracking.record(parsed, known_accounts=known, source="gmail")
        existing.add(fp)
        added.append(row)
    return added


def sync_due() -> None:
    """Best-effort sync called from `ai-quotas sample`; never raises."""
    try:
        added = sync_from_gmail()
        if added:
            print(f"  API credits synced from Gmail: +{len(added)} grant(s)", file=sys.stderr)
    except Exception as exc:
        print(f"  API credits Gmail sync skipped: {exc}", file=sys.stderr)


if __name__ == "__main__":
    print(json.dumps(sync_from_gmail(), indent=2))

"""Receive numeric billing observations from the local Chrome extension."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shlex
import struct
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

from ai_quotas import config

HOST = "com.calmmage.ai_quotas_billing"
TRACKING_URL = "http://127.0.0.1:8876/api/tracking"
EXTENSION = Path(__file__).resolve().parents[1] / "integrations" / "chrome-billing"
MAX_MESSAGE_BYTES = 8192
ORG_ID = {
    "codex": re.compile(r"org-[A-Za-z0-9]+"),
    "claude": re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"),
}


def _account(provider: str, org_id: str, accounts: list[dict]) -> dict:
    mappings = config.section("api_balance_orgs").get(provider)
    configured = mappings.get(org_id) if isinstance(mappings, dict) else None
    candidates = [row for row in accounts if row.get("provider") == provider]
    if configured:
        candidates = [row for row in candidates if row.get("account") == configured]
    elif provider == "codex":
        candidates = [row for row in candidates if _recorded_org_id(row) == org_id]
    else:
        candidates = []
    if len(candidates) != 1:
        raise ValueError(f"No unique AI quotas account is configured for {provider} organization {org_id}.")
    return candidates[0]


def _recorded_org_id(account: dict) -> str | None:
    for field in ("balance", "grant"):
        name = (account.get(field) or {}).get("organization") or ""
        match = ORG_ID["codex"].search(name)
        if match:
            return match.group()
    return None


def _balance_record(provider: str, org_id: str, account: dict, billing: dict) -> dict:
    name = (account.get("balance") or account.get("grant") or {}).get("organization") or org_id
    record = {"kind": "balance", "provider": provider, "account": account["account"],
              "organization": name, "amount_usd": billing["amount"]}
    if billing.get("expiry") and billing.get("expiring") is not None:
        expiry = datetime.fromisoformat(billing["expiry"]).astimezone(UTC).isoformat(timespec="seconds")
        record.update(next_expiry_at=expiry, next_expiry_usd=billing["expiring"])
        if billing["amount"] == billing["expiring"]:
            record["expires_at"] = expiry
    return record


def _recent_duplicate(previous: dict, record: dict) -> bool:
    if previous.get("source") != "provider-billing":
        return False
    observed = datetime.fromisoformat(previous["observed_at"])
    fields = ("organization", "amount_usd", "expires_at", "next_expiry_at", "next_expiry_usd")
    return (datetime.now(UTC) - observed < timedelta(minutes=5)
            and all(previous.get(key) == record.get(key) for key in fields))


def capture(message: dict) -> dict:
    provider, org_id, billing = (message.get(name) for name in ("provider", "organizationId", "balance"))
    if provider not in ORG_ID or not isinstance(org_id, str) or not ORG_ID[provider].fullmatch(org_id):
        raise ValueError("The billing page did not verify its organization ID.")
    if not isinstance(billing, dict) or not isinstance(billing.get("amount"), (int, float)):
        raise ValueError("The billing page did not provide a numeric balance.")
    with urlopen(TRACKING_URL, timeout=10) as response:
        state = json.load(response)
    account = _account(provider, org_id, state["tracking"]["accounts"])
    record = _balance_record(provider, org_id, account, billing)
    if not _recent_duplicate(account.get("balance") or {}, record):
        request = Request(TRACKING_URL, data=json.dumps(record).encode(), headers={
            "Content-Type": "application/json",
            "X-Quota-Token": state["token"],
            "X-Quota-Observation-Source": "provider-billing",
        })
        with urlopen(request, timeout=10) as response:
            if not json.load(response).get("saved"):
                raise ValueError("AI quotas did not save the billing observation.")
    return {"ok": True, "account": f"{provider} {account['label']}"}


def install() -> None:
    if sys.platform != "darwin":
        raise SystemExit("This installer is for macOS Google Chrome.")
    manifest = json.loads((EXTENSION / "manifest.json").read_text())
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
    extension_id = digest.translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
    target = Path.home() / "Library" / "Application Support" / "Google" / "Chrome" / "NativeMessagingHosts"
    target.mkdir(parents=True, exist_ok=True)
    executable = target / HOST
    executable.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -m ai_quotas.billing_capture\n")
    executable.chmod(0o700)
    (target / f"{HOST}.json").write_text(json.dumps({
        "name": HOST, "description": "Read-only provider billing capture for AI quotas",
        "path": str(executable), "type": "stdio", "allowed_origins": [f"chrome-extension://{extension_id}/"],
    }))
    print(EXTENSION)


def main() -> None:
    if sys.argv[1:] == ["--install"]:
        install()
        return
    stream = sys.stdin.buffer
    header = stream.read(4)
    if len(header) != 4:
        return
    size, = struct.unpack("=I", header)
    try:
        if not 0 < size <= MAX_MESSAGE_BYTES:
            raise ValueError("Invalid billing observation size.")
        message = json.loads(stream.read(size))
        if not isinstance(message, dict):
            raise ValueError("Invalid billing observation.")
        result = capture(message)
    except ValueError as error:
        result = {"ok": False, "error": str(error)}
    except (KeyError, OSError, TypeError):
        result = {"ok": False, "error": "Could not save the reading. Check the local AI quotas dashboard."}
    body = json.dumps(result).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(body)) + body)


if __name__ == "__main__":
    main()

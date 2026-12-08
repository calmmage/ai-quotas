"""Edit one dashboard account's billing record in the node TOML file."""

import copy
import fcntl
import json
import math
import os
from pathlib import Path
import re
import tempfile
import tomllib
from datetime import date

from ai_quotas import config


class BillingConflict(ValueError):
    pass


def _number(value, label):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError(f"Enter a valid {label}.")
    return value


def billing_fields(data):
    record = {}
    for key in ("plan", "description", "as_of", "valid_before"):
        value = data.get(key, "")
        if not isinstance(value, str) or len(value) > 2000:
            raise ValueError(f"Invalid {key}.")
        if value.strip():
            record[key] = value.strip()
            if key in ("as_of", "valid_before"):
                record[key] = date.fromisoformat(record[key]).isoformat()
    if data.get("amount") is None:
        return record
    amount = _number(data["amount"], "subscription amount")
    currency = data.get("currency")
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError("Enter a three-letter currency code.")
    period = data.get("period")
    if period not in ("month", "year"):
        raise ValueError("Choose monthly or annual billing.")
    rate = 1 if currency == "USD" else _number(data.get("usd_rate"), "USD conversion rate")
    if rate <= 0:
        raise ValueError("The conversion rate must be positive.")
    monthly = _number(amount * rate / (12 if period == "year" else 1), "monthly cost")
    return {**record, "amount": amount, "currency": currency, "period": period,
            "usd_rate": rate, "monthly_usd": monthly}


def _replace_record(source, account, record):
    # Keep comments and unrelated config verbatim. Verify the full parsed
    # document before replacing it, including when a file uses unusual TOML.
    parsed = tomllib.loads(source)
    expected = copy.deepcopy(parsed)
    owner = expected.setdefault("google_ai_billing", {})
    current = owner.get(account, {})
    editable = {"amount", "currency", "period", "usd_rate", "monthly_usd",
                "plan", "description", "as_of", "valid_before"}
    owner[account] = {**{k: v for k, v in current.items() if k not in editable}, **record}
    lines = source.splitlines(keepends=True)
    start = end = len(lines)
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("["):
            continue
        if start < len(lines):
            end = index
            break
        try:
            header = tomllib.loads(line)
        except tomllib.TOMLDecodeError:
            continue
        if header == {"google_ai_billing": {account: {}}}:
            start = index
    section = lines[start + 1:end]
    kept = [line for line in section if not re.match(r"^\s*(" + "|".join(editable) + r")\s*=", line)]
    title = lines[start] if start < len(lines) else f'\n[google_ai_billing.{json.dumps(account)}]\n'
    values = [f"{key} = {json.dumps(value, ensure_ascii=False, allow_nan=False)}\n" for key, value in record.items()]
    updated = "".join([*lines[:start], title.rstrip("\n") + "\n", *values, *kept, *lines[end:]])
    if tomllib.loads(updated) != expected:
        raise ValueError("The billing section could not be safely updated.")
    return updated


def save(account, expected, data):
    record = billing_fields(data)
    path = config.config_path().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".billing.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if config.google_ai_billing(account) != expected:
            raise BillingConflict("Billing changed. Close and reopen the editor.")
        source = path.read_text() if path.exists() else ""
        updated = _replace_record(source, account, record)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as temp:
            name = Path(temp.name)
            try:
                temp.write(updated)
                temp.flush()
                if path.exists():
                    os.fchmod(temp.fileno(), path.stat().st_mode & 0o777)
                if (path.read_text() if path.exists() else "") != source:
                    raise BillingConflict("Configuration changed. Reopen the editor.")
                os.replace(name, path)
            finally:
                name.unlink(missing_ok=True)
    return config.google_ai_billing(account)

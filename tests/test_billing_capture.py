import json
import shutil
import subprocess

import pytest

from ai_quotas import billing_capture


def test_capture_requires_matching_billing_organization(monkeypatch):
    monkeypatch.setattr(billing_capture.config, "section", lambda _: {})
    account = {"provider": "codex", "account": "shared@example.test",
               "grant": {"organization": "Personal (org-Shared)"}}
    assert billing_capture._account("codex", "org-Shared", [account]) == account
    with pytest.raises(ValueError, match="No unique"):
        billing_capture._account("codex", "org-Main", [account])


def test_capture_keeps_partial_expiration_distinct_from_total():
    account = {"account": "main@example.test", "balance": {"organization": "Fusion (org-A)"}}
    reading = {"amount": 463.18, "expiry": "2026-12-30T23:59:59.000Z", "expiring": 458.15}
    observation = billing_capture._balance_record("codex", "org-A", account, reading)
    assert observation["amount_usd"] == 463.18
    assert observation["next_expiry_usd"] == 458.15
    assert observation["next_expiry_at"] == "2026-12-30T23:59:59+00:00"
    assert "expires_at" not in observation


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required to exercise the Chrome reader")
def test_chrome_reads_balances_and_rejects_login_pages():
    reader = (billing_capture.EXTENSION / "read.mjs").as_uri()
    script = f"import {{readBillingPage}} from {json.dumps(reader)};" + r"""
globalThis.location = new URL('https://platform.openai.com/settings/organization/billing/overview');
const page = {innerText: 'Billing\nAPI credit balance\n$463.18\nNext expiration: $458.15 on Dec 30, 2026.'};
globalThis.document = {querySelector: () => page, querySelectorAll: () => []};
const openai = readBillingPage(['codex', 'billing']);

globalThis.location = new URL('https://platform.claude.com/settings/organization');
page.innerText = 'Organization\nOrganization ID:\n00000000-0000-0000-0000-000000000001';
const claudeOrg = readBillingPage(['claude', 'organization']);

globalThis.location = new URL('https://platform.claude.com/spending/billing');
page.innerText = 'Billing\nCredit balance\n$0.00\n$170.43 promotional credit available\nPromotional credits';
document.querySelectorAll = () => [{cells: ['API credit (Ultra)', '$170.43 of $200.00',
    'API, Batch API', 'Dec 16, 2026, 3:00 AM GMT+3', 'Nov 13, 2026'].map(innerText => ({innerText}))}];
const claude = readBillingPage(['claude', 'billing']);

page.innerText = 'Build on the Claude Platform\nContinue with Google';
const signIn = readBillingPage(['claude', 'billing']);
globalThis.location = new URL('https://example.test/spending/billing');
const otherOrigin = readBillingPage(['claude', 'billing']);
console.log(JSON.stringify({openai, claude, claudeOrg, signIn, otherOrigin}));
"""
    result = subprocess.run(["node", "--input-type=module", "-e", script], check=True, capture_output=True, text=True)
    assert json.loads(result.stdout) == {
        "openai": {"amount": 463.18, "expiring": 458.15, "expiry": "2026-12-30T23:59:59.000Z"},
        "claude": {"amount": 170.43, "expiring": 170.43, "expiry": "2026-12-16T00:00:00.000Z"},
        "claudeOrg": "00000000-0000-0000-0000-000000000001",
        "signIn": None,
        "otherOrigin": None,
    }

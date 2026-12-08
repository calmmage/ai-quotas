"""Tests for Gmail API credit email parsing and local host reset/tracking endpoints."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from ai_quotas import api_credits_sync, claude_reset_worker
from ai_quotas.plots.dash import make_server
from ai_quotas.service_dashboard import summarize_usage


def test_parse_openai_and_anthropic_credit_emails():
    openai_msg = {
        "subject": "You've received more API credits",
        "date": "Mon, 30 Nov 2026 18:32:48 +0000",
        "body": (
            "You've received $500 in API credits through our API credits program.\n"
            "These credits expire at the end of your current billing cycle: December 30, 2026.\n"
            "Organization: Fusion Lab (org-cSwRU2HIBymBxEijKOapuNID)\n"
        ),
    }
    parsed = api_credits_sync.parse_credit_email("codex", "main@example.com", openai_msg)
    assert parsed is not None
    assert parsed["amount_usd"] == 500.0
    assert parsed["organization"] == "Fusion Lab (org-cSwRU2HIBymBxEijKOapuNID)"
    assert parsed["expires_at"] == "2026-12-30T23:59:59+00:00"
    assert parsed["observed_at"] == "2026-11-30T18:32:48+00:00"

    html_org_msg = {
        "subject": "You've received $100 in API credits",
        "date": "Thu, 03 Dec 2026 15:38:00 +0000",
        "body": "Organization: <strong>“Personal”</strong>.\nExpires: January 3, 2027.",
    }
    parsed_html = api_credits_sync.parse_credit_email("codex", "shared@example.com", html_org_msg)
    assert parsed_html is not None
    assert parsed_html["organization"] == "Personal"
    assert parsed_html["amount_usd"] == 100.0
    assert parsed_html["expires_at"] == "2027-01-03T23:59:59+00:00"


def test_dash_reset_check_allows_home_host_and_all_accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_reset_worker, "profiles", lambda: {"a@example.com": "Default"})
    called = []

    def fake_check_all(*, force=True, **_kw):
        called.append(force)
        return {"a@example.com": {"account": "a@example.com", "status": "ok", "groups": []}}

    monkeypatch.setattr(claude_reset_worker, "check_all", fake_check_all)
    server = make_server(tmp_path, 0)
    server.reset_checks_enabled = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        base = f"http://{host}:{port}"
        req = urllib.request.Request(f"{base}/api/reset-check?account=all", headers={"Host": "home"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            cap = json.loads(resp.read())
        assert cap["accounts"] == ["a@example.com"]
        post_req = urllib.request.Request(
            f"{base}/api/reset-check",
            data=json.dumps({"account": "all"}).encode(),
            headers={
                "Host": "home",
                "Origin": "http://home",
                "Content-Type": "application/json",
                "X-Quota-Token": cap["token"],
            },
            method="POST",
        )
        with urllib.request.urlopen(post_req, timeout=5) as resp:
            assert resp.status == 202
        assert server.settings_changed.wait(3)
        assert called == [True]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_service_dashboard_preserves_gateway_who_used_fields():
    rows = [{
        "ts": "2026-12-03T18:00:00Z",
        "provider": "model_gateway",
        "window": "gateway_activity",
        "status": "ok",
        "activity": {"2026-12-03": 42},
        "project_keys": {"item-lookup": {"2026-12-03": 42}},
        "costs": {"item-lookup": 0.12},
        "budget_left": {"item-lookup": 9.88},
        "key_details": {"item-lookup": {"name": "item-lookup", "requests_90d": 42, "requests_7d": 42}},
        "models": [{"model": "perplexity/pplx-decider-v1.2", "requests": 42, "callers": ["item-lookup"]}],
    }]
    summary = summarize_usage(rows)
    gw = summary["model_gateway"]
    assert gw["key_details"]["item-lookup"]["requests_7d"] == 42
    assert gw["models"][0]["callers"] == ["item-lookup"]

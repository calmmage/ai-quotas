"""Account plots scale by plan price; account labels come from config and env."""
import json
import shutil
import subprocess
from importlib.resources import files

import pytest


def _panel(provider, account, price):
    return {"provider": provider, "vendor": f"{provider} · {account}", "account": account,
            "source": {"account": account},
            "subscription": {"monthly_usd": price, "source": "configured" if price else "unknown"},
            "series": [{"window": "week", "label": "week", "t": [1, 2], "y": [90, 80]}]}


def test_scale_shrinks_cheaper_accounts_and_marks_unknown_prices():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    static = files("ai_quotas.plots.static")
    raw = [_panel("codex", "main@x", 500), _panel("codex", "shared@x", 100), _panel("codex", "work@x", None),
           _panel("grok", "main@x", 300)]
    script = """
const raw = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let quotaLayoutRead = () => null, quotaDisplayTitle, quotaSeriesLegend, quotaHeader, fillPanel, updateQuotaHeader;
const quotaEscape = s => String(s), window = {addEventListener() {}};
const isConfiguredPanel = p => (p.series || []).some(s => s.y.some(v => v != null));
""" + static.joinpath("stacked.js").read_text() + static.joinpath("scaled.js").read_text() + """
const view = mode => { quotaScaleMode = mode; return quotaScalePanels(raw, raw).map(p => p.plot_scale || null); };
console.log(JSON.stringify({none: view('none'), provider: view('provider'), all: view('all'),
  untouched: JSON.stringify(raw[1].series[0].y)}));
"""
    result = subprocess.run(["node", "-e", script], input=json.dumps(raw), capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["none"] == [None] * 4
    main, shared, work, grok = out["provider"]
    assert main["factor"] == 1 and shared["factor"] == pytest.approx(0.2)
    assert work["source"] == "assumed" and work["usd"] == 20 and work["factor"] == pytest.approx(0.04)
    assert grok is None  # one account: nothing to compare against
    assert out["all"][3]["factor"] == pytest.approx(0.6)
    assert out["untouched"] == "[90,80]"  # readings stay as measured; only the axis grows


def test_account_labels_config_wins_over_env(tmp_path, monkeypatch):
    from ai_quotas.plots import generate

    cfg = tmp_path / "config.toml"
    cfg.write_text('[account_labels]\n"Main@X.com" = "main"\n"work@x.com" = "work"\n')
    monkeypatch.setenv("AI_QUOTAS_CONFIG", str(cfg))
    monkeypatch.setenv("AI_QUOTAS_ACCOUNT_LABELS_JSON", json.dumps({"main@x.com": "personal", "old@x.com": "old"}))
    assert generate.account_labels() == {"main@x.com": "main", "work@x.com": "work", "old@x.com": "old"}

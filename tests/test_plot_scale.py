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


def test_small_plans_share_one_chart_with_equal_bands():
    """Petr, 8 Dec 2026: «All 20$ +- subs should be stacked on ONE plot … take 100% height together»."""
    if not shutil.which("node"):
        pytest.skip("node not installed")
    static = files("ai_quotas.plots.static")
    raw = [_panel("claude", "main@x", 200), _panel("claude", "old@x", 20), _panel("claude", "swiss@x", 20),
           _panel("codex", "work@x", None), _panel("grok", "main@x", 300)]
    for p in raw:
        p["series"][0]["color"] = "#c49a6c"
    script = """
const raw = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let quotaLayoutRead = () => null, quotaDisplayTitle, quotaSeriesLegend, quotaHeader, fillPanel, updateQuotaHeader;
const quotaEscape = s => String(s), window = {addEventListener() {}}, quotaLastNumber = ys => ys.findLast(Number.isFinite);
const isConfiguredPanel = p => (p.series || []).some(s => s.y.some(v => v != null));
let quotaGooglePanels = panels => panels;
""" + "".join(static.joinpath(f).read_text() for f in ("stacked.js", "scaled.js", "small_plans.js")) + """
const panels = quotaStackedPanels({panels: raw});
const bundle = panels.find(p => p.small_bundle);
console.log(JSON.stringify({vendors: panels.map(p => p.vendor), capacity: bundle.stack_capacity,
  weights: bundle.series.slice(1).map(s => s.stack_weight), top: bundle.series.at(-1).y.at(-1),
  labels: bundle.series.slice(1).map(s => s.label)}));
"""
    result = subprocess.run(["node", "-e", script], input=json.dumps(raw), capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["vendors"] == ["claude · main@x", "grok · main@x", "Small plans"]
    assert out["capacity"] == 1 and out["weights"] == pytest.approx([1 / 3] * 3)
    assert out["top"] == pytest.approx(80)  # each band at 80% → the whole chart at 80%
    assert out["labels"] == ["claude", "claude", "codex"]

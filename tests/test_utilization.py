"""Match the observed interval independently of the estimate's usable segments."""

from datetime import UTC, datetime, timedelta

import pytest

pd = pytest.importorskip("pandas")
from ai_quotas.plots import generate, prep, spend_blocks, utilization  # noqa: E402
from ai_quotas.storage import append_spend  # noqa: E402

START = datetime(2026, 12, 10, tzinfo=UTC)


def samples(values, series="Claude week", vendor="Claude"):
    return pd.DataFrame([
        {"ts_local": START + timedelta(hours=i), "series": series, "vendor": vendor,
         "remaining_percent": 100 - n, "used_percent": n, "gap_fill": False}
        for i, n in enumerate(values)
    ])


def spend(model, count, account="one"):
    return {"ts": (START + timedelta(minutes=30)).isoformat(), "provider": "claude",
            "account": account, "model": model, "total_tokens": count, "session_id": "s",
            "turn_id": model + account, "cached_tokens": count - 100, "output_tokens": 100}


@pytest.mark.parametrize("blocks", [False, True])
def test_scoped_and_observed_counts_are_independent(tmp_path, blocks):
    rows = [spend("claude-opus", 10_000_000), spend("claude-fable", 2_000_000),
            spend("claude-fable", 99_000_000, account="two")]
    if blocks:
        db = tmp_path / "spend.sqlite3"
        append_spend(db, rows)
        rows = spend_blocks.from_database(db)
    df = pd.concat([samples([0, 10]), samples([0, 20], "Claude Fable")])
    primaries = {"claude": "one"}
    df.attrs["primaries"] = primaries
    week = prep.calibrate_panel_tokens(df, [], rows, "Claude")
    fable = prep.calibrate_panel_tokens(df, [], rows, "Claude", "Claude Fable")
    assert week["tokens_per_pct"] == 1_200_000
    assert fable["tokens_per_pct"] == 100_000
    assert fable["dominant_model"] == "claude-fable"
    result = utilization.usage_summary(df, rows, "Claude", primaries, week, shared=False)
    assert result["tokens"] == 12_000_000
    assert result["cached"] == 11_999_800
    assert result["output"] == 200
    assert result["full_week_tokens"] == 120_000_000
    assert result["trust"] == "Low"
    assert result["counts"] == {"raw": 12_000_000, "adjusted": 200, "weighted": 600_190, "output": 200}
    assert result["model_counts"]["claude-fable"]["adjusted"] == 100
    assert week["token_modes"]["adjusted"]["rate"] == 20
    assert fable["token_modes"]["adjusted"]["rate"] == 5
    assert fable["token_modes"]["weighted"]["rate"] == 5004.75
    days = prep.daily_spend_for_vendor(rows, "Claude", primaries=primaries, now=START + timedelta(days=1))
    assert sum(d["counts"]["adjusted"] for d in days) == 200
    assert utilization.usage_summary(df, rows, "Claude", primaries, week, shared=True) is None


def test_no_model_logs_means_no_fable_estimate():
    df = samples([0, 25], "Claude Fable")
    assert prep.calibrate_panel_tokens(df, [], [spend("claude-opus", 12_000_000)], "Claude", "Claude Fable") is None
    panel = {"configured": True, "provider": "claude", "subscription": {"monthly_usd": 100},
             "series": [{"window": "week"}, {"window": "week_fable"}]}
    other = {**panel, "token_calibration": {"tokens_per_pct": 123, "burn_pct_sampled": 40}}
    generate._fill_uncalibrated_series_tokens_per_pct([panel, other])
    assert panel["series"][0]["tokens_per_pct"] == 123
    assert not panel["series"][1].get("tokens_per_pct")


def test_resets_jitter_and_missing_logs():
    df = samples([0, 50, 49, 50, 95, 0, 55])
    df.loc[2, "gap_fill"] = True
    df.loc[3, "used_percent"] = 49
    df.loc[6, "ts_local"] = START + timedelta(days=7)
    assert utilization.usage_summary(df, [], "Claude", {}, None, shared=False) is None
    summary = utilization.usage_summary(df, [spend("claude-opus", 9_000_000)], "Claude", {}, None, shared=False)
    assert summary["utilization_pct"] == 150
    assert summary["full_week_tokens"] is None
    assert summary["trust"] == "Unknown"


def test_known_discontinuities_only_affect_estimates(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text("""[token_calibration.codex.one]
since = 2024-01-01T10:00:00Z
[token_calibration.agy.two]
exclude = [2024-01-05T15:00:00Z, 2024-01-08T09:00:00Z]
""")
    monkeypatch.setenv("AI_QUOTAS_CONFIG", str(path))
    df = samples([0, 10, 20], "Codex week", "Codex")
    df["ts_local"] = pd.date_range("2024-01-01T09:00Z", periods=3, freq="h")
    assert list(utilization.calibration_rows(df, "codex", "one").used_percent) == [10, 20]
    assert len(utilization._period(df, "Codex week")) == 3
    df["ts_local"] = pd.to_datetime(["2024-01-05T13:00Z", "2024-01-06T16:00Z", "2024-01-09T00:00Z"])
    assert list(utilization.calibration_rows(df, "agy", "two").used_percent) == [0, 20]
    assert len(utilization.calibration_rows(df, "agy", "one")) == 3

def test_modes_preserve_reported_total_and_recompute_variation():
    segments = [{"raw": 10000, "cached": cached, "out": 20, "delta_pct": 25}
                for cached in (9900, 9000, 9900, 9000)]
    modes = utilization.calibration_modes(segments, False)
    assert modes["raw"] == {"rate": 400, "spread": 0, "trust": "High"}
    assert modes["adjusted"] == {"rate": 22, "spread": 0.8182, "trust": "Low"}
    assert modes["output"]["rate"] == 0.8
    assert modes["weighted"]["rate"] == 40.9
    assert utilization.calibration_modes(segments, True)["raw"]["trust"] == "Low"
    empty = utilization.calibration_modes([dict(segments[0], out=0, cached=10000)], False)
    assert "output" not in empty and "adjusted" not in empty


def test_dashboard_mode_switch_keeps_quota_and_scoped_rates():
    import shutil
    import subprocess
    from importlib.resources import files

    if not shutil.which("node"):
        pytest.skip("node unavailable")
    static = files("ai_quotas.plots.static")
    scripts = [static.joinpath(f).read_text() for f in ("token_modes.js", "availability.js")]
    setup = """
const assert = require('node:assert/strict');
const location = {search:'', href:'https://example.com/quotas/'}, window = {_quotaRawData:{}};
const quotaLayoutRead = () => null, quotaLayoutSave = (_,val) => {window.saved = val};
const picker = {add(){},addEventListener(_,f){this.switchMode = f}};
const Option = class {};
const render = data => assert.equal(data,window._quotaRawData);
"""
    check = """
wireTokenMode({querySelector:()=>picker});
assert.equal(picker.value,'adjusted');
const s = {t:[100],y:[40],tokens_per_pct:100,token_modes:{adjusted:{rate:4},weighted:{rate:9},output:{rate:2}}};
for(const [key,expected] of Object.entries({adjusted:160,weighted:360,output:80,raw:4000})) {
  picker.value = key; picker.switchMode();
  assert.equal(window.saved,key);
  assert.deepEqual(availabilityReading(s,101),{tokens:expected,pct:40});
  assert.deepEqual(availabilityReading(s,30000),{tokens:null,pct:null});
}
picker.value = 'output'; picker.switchMode();
assert.equal(availabilityReading({...s,token_modes:null},101).tokens,null);
"""
    subprocess.run(["node", "-"], input="\n".join([setup, *scripts, check]), text=True, check=True)

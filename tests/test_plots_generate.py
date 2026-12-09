"""Integration: real generate_plots writes dashboards (shipped entry)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pandas")

from importlib.resources import files  # noqa: E402

from ai_quotas.plots.generate import generate_plots  # noqa: E402


def test_plot_templates_are_package_resources():
    static = files("ai_quotas.plots.static")
    for name in ("plotly.html", "uplot.html", "index.html", "time_axis.js", "theme.js", "live_refresh.js", "range_nav.js", "range_nav.css", "layout.js", "layout.css"):
        target = static.joinpath(name)
        assert target.is_file(), name
        text = target.read_text(encoding="utf-8")
        assert text.strip()
        if name.endswith(".html"):
            assert "<!DOCTYPE html>" in text
            # A phone lays the page out at 980px unless this is set, so the
            # 430px rules never match.
            assert 'name="viewport"' in text
            assert "width=device-width" in text


def test_generate_plots_writes_index_and_engines(tmp_path):
    fixture = Path(__file__).resolve().parent / "fixtures" / "multi.jsonl"
    out = tmp_path / "plots"
    result = generate_plots(samples=fixture, out_dir=out, engines=("plotly", "uplot"))
    assert result["index"].is_file()
    assert result["money"].is_file()
    assert (out / "03_plotly" / "index.html").is_file()
    assert (out / "10_uplot" / "index.html").is_file()
    html = (out / "03_plotly" / "index.html").read_text(encoding="utf-8")
    uplot = (out / "10_uplot" / "index.html").read_text(encoding="utf-8")
    assert result["n_rows"] > 0
    for page in (html, uplot):
        for token in ("__PANELS__", "__CUTOFF__", "__BURN_W__", "__BURN_A__", "__VENDORS__", "__SHELL_VERSION__", "__PANELS_NAME__", "__RANGE_NAV_JS__", "__RANGE_NAV_CSS__", "__LAYOUT_JS__", "__LAYOUT_CSS__", "__TIME_AXIS_JS__", "__THEME_JS__"):
            assert token not in page
        assert "../panels.json" in page
    assert (out / "panels.json").is_file()
    assert "__SPEND_ROWS__" not in result["index"].read_text(encoding="utf-8")
    # 5h series may still be drawn; reset marks must not mention it
    from ai_quotas.plots.generate import _vendor_panel_payload
    from ai_quotas.plots.prep import prepare

    df, resets, _ = prepare(fixture)
    payload = _vendor_panel_payload(df, resets, "Claude")
    assert all("5h" not in r["label"].lower() for r in payload["resets"])
    assert all("5h" not in (r.get("pill") or "").lower() for r in payload["resets"])
    assert all("Fable" not in (r.get("tooltip") or "") for r in payload["resets"])
    fiveh = [s for s in payload["series"] if "5h" in s["label"]]
    if fiveh:
        assert all(s["dim"] for s in fiveh)
        assert all(s["window_usd"] == 0 for s in fiveh)
    week = [s for s in payload["series"] if s["label"] == "Claude week"]
    if week:
        assert not week[0]["dim"]


def test_time_axis_tick_density():
    """1w / 1m / 1q must not emit a label per day."""
    import json
    import shutil
    import subprocess

    from ai_quotas.plots.generate import TIME_AXIS_JS

    if not shutil.which("node"):
        pytest.skip("node not available")
    script = (
        TIME_AXIS_JS
        + """
const week = timeAxis(0, 7*86400);
const month = timeAxis(0, 30*86400);
const quarter = timeAxis(0, 90*86400);
console.log(JSON.stringify({
  week: week.majors.length,
  month: month.majors.length,
  quarter: quarter.majors.length,
  weekFmt: week.fmt(week.majors[0] || 0),
  monthFmt: month.fmt(month.majors[0] || 0),
}));
"""
    )
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    counts = json.loads(proc.stdout)
    assert 6 <= counts["week"] <= 10
    assert 4 <= counts["month"] <= 8
    assert 5 <= counts["quarter"] <= 10


def test_charts_below_the_fold_wait_for_scroll():
    """The first paint is the charts on screen. Already-drawn charts stay there."""
    import json
    import shutil
    import subprocess

    from ai_quotas.plots.generate import LAYOUT_JS

    if not shutil.which("node"):
        pytest.skip("node not available")
    script = (
        LAYOUT_JS
        + """
const charts = [];
for (let i = 0; i < 14; i++) {
  charts.push({id: i, top: i * 400, bottom: i * 400 + 380, drawn: false});
}
const split = quotaChartsToPaint(charts, 900, 0);
if (split.now.join(',') !== '0,1,2') throw new Error('now ' + JSON.stringify(split.now));
charts[10].drawn = true;
const again = quotaChartsToPaint(charts, 900, 0);
if (again.now.indexOf(10) < 0) throw new Error('drawn chart left the first paint');
if (again.later.indexOf(10) >= 0) throw new Error('drawn chart deferred');
console.log(JSON.stringify({now: split.now, later: split.later.length}));
"""
    )
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got["now"] == [0, 1, 2]
    assert got["later"] == 11


def test_close_plan_changes_share_one_pill():
    """Overlapping Plan change pills become one. The hover keeps each change.

    A week-wide chart is 640px. Four changes a few hours apart overlap.
    Two changes three days apart do not. A money pill between them stays.
    A third change joins only while it still overlaps the first pill.
    """
    import json
    import shutil
    import subprocess

    from ai_quotas.plots.generate import LAYOUT_JS

    if not shutil.which("node"):
        pytest.skip("node not available")
    script = (
        LAYOUT_JS
        + """
function px(seconds) { return seconds / (168 * 3600) * 640; }
const tips = ['5x → 20x', '20x → 5x', '5x → 20x again', '20x → 5x again'];
const hours = [0, 4, 9, 10];
const markers = hours.map((h, i) => ({
  kind: 'plan_change', t: h, x: px(h * 3600), pill: 'Plan change', tooltip: tips[i],
}));
markers.splice(2, 0, {kind: 'burn', t: 5, x: px(5 * 3600), pill: '−$12', tooltip: 'money tip'});
const merged = quotaMergePlanChanges(markers, {xOf: m => m.x, widthOf: () => 93});
const plans = merged.filter(m => m.kind === 'plan_change');
const money = merged.filter(m => m.kind === 'burn');
if (plans.length !== 1) throw new Error('close ' + plans.length);
tips.forEach(tip => { if (plans[0].tooltip.indexOf(tip) < 0) throw new Error('missing ' + tip); });
if (plans[0].tooltip !== tips.join('\\n')) throw new Error('one change per line: ' + plans[0].tooltip);
if (plans[0].pill !== 'Plan change') throw new Error(plans[0].pill);
if (money.length !== 1 || money[0].pill !== '−$12' || money[0].tooltip !== 'money tip') {
  throw new Error('money changed');
}
const far = [0, 72].map((h, i) => ({
  kind: 'plan_change', t: h, x: px(h * 3600), pill: 'Plan change', tooltip: 'tip ' + i,
}));
const apart = quotaMergePlanChanges(far, {xOf: m => m.x, widthOf: () => 93});
if (apart.length !== 2) throw new Error('apart ' + apart.length);
const chain = [0, 80, 160].map((x, i) => ({
  kind: 'plan_change', t: i, x: x, pill: 'Plan change', tooltip: 't' + i,
}));
const chained = quotaMergePlanChanges(chain, {xOf: m => m.x, widthOf: () => 93});
if (chained.length !== 2) throw new Error('chain ' + chained.length);
if (chained[0].tooltip.indexOf('t0') < 0 || chained[0].tooltip.indexOf('t1') < 0) throw new Error(chained[0].tooltip);
if (chained[0].tooltip.indexOf('t2') >= 0) throw new Error('third joined the first cluster');
const one = quotaMergePlanChanges(
  [{kind: 'plan_change', t: 1, x: 0, pill: 'Plan change', tooltip: 'pro → promax'}],
  {xOf: m => m.x, widthOf: () => 93},
);
if (one.length !== 1 || one[0].tooltip !== 'pro → promax') throw new Error('single');
const pending = markers.filter(m => m.kind === 'plan_change').map(m => ({...m, pill:'Plan reading'}));
const readings = quotaMergePlanChanges(pending, {xOf:m=>m.x,widthOf:()=>93});
if (readings.length !== 1 || readings[0].pill !== 'Plan reading') throw new Error('unconfirmed readings became confirmed');
if (readings[0].tooltip !== tips.join('\\n')) throw new Error('lost an uncertain observation');
const long = '24 Oct 15:48 · Max 5x → Max 20x · 80% left before · unconfirmed';
const wrapped = quotaWrapTooltip(long,43);
if (wrapped.split('\\n').some(line=>line.length>43)) throw new Error('phone hover overflow');
if (wrapped.replace(/\\s+/g,' ') !== long) throw new Error('hover lost content');
console.log(JSON.stringify({close: plans.length, apart: apart.length, chain: chained.length}));
"""
    )
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got == {"close": 1, "apart": 2, "chain": 2}


def test_close_money_pills_do_not_cover_each_other():
    """19 Oct review, 390px phone: "$20 unused" at x=127 and "+$4 bonus" at
    x=186 overlapped, because the rows were a fixed 7% of a short chart (9px)
    and the row was the pill's index, not where there was room.

    Pills that overlap go to separate rows, a pill with room stays on the
    bottom row, and a row is a full pill tall in pixels.
    """
    import json
    import shutil
    import subprocess

    from ai_quotas.plots.generate import LAYOUT_JS

    if not shutil.which("node"):
        pytest.skip("node not available")
    script = LAYOUT_JS + """
const w = t => quotaPlanPillWidth(t);
const items = [
  {x: 127, w: w('$20 unused')},
  {x: 186, w: w('+$4 bonus')},
  {x: 330, w: w('Plan change')},
  {x: 140, w: w('+$1 bonus')},
];
const rows = quotaPillRows(items, 3);
const full = quotaPillRows([{x: 0, w: 100}, {x: 10, w: 100}, {x: 20, w: 100}], 2);
console.log(JSON.stringify({rows, full, rowPx: QUOTA_PILL_ROW_PX}));
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10, check=False)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    rows = got["rows"]
    assert rows[0] != rows[1]  # the two that overlapped on the phone
    assert rows[2] == 0  # room on the bottom row
    assert len({rows[0], rows[1], rows[3]}) == 3
    assert got["full"] == [0, 1, 0]
    assert got["rowPx"] >= 22  # a pill is ~22px tall with its border


def test_night_chart_keeps_plan_change_kind_so_close_pills_merge():
    """Night mode copies each reset before drawing it.

    Dropping kind made quotaMergePlanChanges skip every Plan change, and the
    night chart then stacked them with idx % 3. The four real transitions a
    few hours apart on a week-wide chart become one pill whose hover keeps
    every line. The same markers without kind stay separate. A narrow pill
    width, as when the chart is zoomed, splits them again. Money pills are
    not merged.
    """
    import json
    import shutil
    import subprocess

    from ai_quotas.plots.generate import LAYOUT_JS

    if not shutil.which("node"):
        pytest.skip("node not available")
    script = LAYOUT_JS + """
function px(hours) { return hours / 168 * 480; }
const tips = [
  '16 Oct 19:47 · Max 5x → Max 20x · 59% left before',
  '16 Oct 23:52 · Max 20x → Max 5x · 53% left before',
  '17 Oct 04:46 · Max 5x → Max 20x · 31% left before',
  '17 Oct 04:58 · Max 20x → Max 5x · 31% left before',
];
const hours = [0, 4.08, 8.983, 9.183];
const withKind = hours.map((h, i) => ({
  kind: 'plan_change', t: h, x: px(h), pill: 'Plan change', tooltip: tips[i],
}));
withKind.push({kind: 'burn', t: 2, x: px(2), pill: '−$12', tooltip: 'money'});
const merged = quotaMergePlanChanges(withKind, {xOf: m => m.x, widthOf: () => 93});
const plans = merged.filter(m => m.kind === 'plan_change');
const money = merged.filter(m => m.kind === 'burn');
if (plans.length !== 1) throw new Error('merged ' + plans.length);
if (plans[0].tooltip !== tips.join('\\n')) throw new Error(plans[0].tooltip);
if (money.length !== 1) throw new Error('money ' + money.length);
const zoomed = quotaMergePlanChanges(withKind, {xOf: m => m.x, widthOf: () => 10});
const zoomPlans = zoomed.filter(m => m.kind === 'plan_change');
if (zoomPlans.length < 2) throw new Error('zoomed ' + zoomPlans.length);
const seen = zoomPlans.map(m => m.tooltip).join('\\n');
tips.forEach(tip => { if (seen.indexOf(tip) < 0) throw new Error('zoom lost ' + tip); });
const stripped = hours.map((h, i) => ({
  t: h, x: px(h), pill: 'Plan change', tooltip: tips[i],
}));
const apart = quotaMergePlanChanges(stripped, {xOf: m => m.x, widthOf: () => 93});
if (apart.length !== 4) throw new Error('stripped ' + apart.length);
console.log(JSON.stringify({merged: plans.length, stripped: apart.length, zoomed: zoomPlans.length}));
"""
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"merged": 1, "stripped": 4, "zoomed": 3}


def test_reset_pills_are_short_tooltips_hold_copy(tmp_path):
    import json
    from datetime import timedelta

    from ai_quotas.plots.generate import _vendor_panel_payload
    from ai_quotas.plots.prep import CreditEvent, prepare

    def row(ts: str, used: float) -> str:
        return json.dumps(
            {
                "ts": ts,
                "provider": "codex",
                "window": "week",
                "used_percent": used,
                "resets_at": None,
                "plan": "pro_200",
                "status": "ok",
                "reason": None,
                "limit": None,
                "used": None,
            }
        )

    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                row("2026-09-01T10:00:00+03:00", 50.0),
                row("2026-09-01T10:30:00+03:00", 0.0),
                row("2026-09-02T10:00:00+03:00", 20.0),
                row("2026-09-02T10:30:00+03:00", 0.0),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    df, resets, _ = prepare(samples)
    payload = _vendor_panel_payload(df, resets, "Codex")
    pills = [r["pill"] for r in payload["resets"]]
    assert pills
    assert all("Codex week" not in p for p in pills)
    assert all("tok" not in p.lower() for p in pills)
    assert any(p.endswith("unused") for p in pills)
    assert any(p.endswith("bonus") for p in pills)
    tips = [r["tooltip"] for r in payload["resets"]]
    assert any(t.startswith("Quota left unused") for t in tips)
    assert any(t.startswith("Inferred bonus refill") for t in tips)
    assert all("Codex week" in t for t in tips)

    free = next(r for r in resets if r.kind == "free")
    when = free.at
    credits = [
        CreditEvent(
            vendor="Codex",
            provider="codex",
            credit_id="used-1",
            title="Full reset",
            status="consumed",
            granted_at=when - timedelta(days=10),
            expires_at=when + timedelta(days=5),
            ended_at=when,
            window_usd=46.0,
            money_usd=20.0,
            money_label="reset redeemed +$20",
            used_before=20.0,
        ),
        CreditEvent(
            vendor="Codex",
            provider="codex",
            credit_id="exp-1",
            title="Full reset",
            status="expired",
            granted_at=when - timedelta(days=20),
            expires_at=when + timedelta(days=2),
            ended_at=when + timedelta(days=2),
            window_usd=46.0,
            money_usd=-46.0,
            money_label="reset expired unused −$46",
            used_before=None,
        ),
    ]
    with_credits = _vendor_panel_payload(df, resets, "Codex", credits=credits)
    kinds = {r["kind"] for r in with_credits["resets"]}
    pills2 = {r["pill"] for r in with_credits["resets"]}
    assert "credit_used" in kinds
    assert "credit_expired" in kinds
    assert "Reset used" in pills2
    assert "Reset expired" in pills2
    used_tip = next(r["tooltip"] for r in with_credits["resets"] if r["kind"] == "credit_used")
    assert used_tip.startswith("Quota reset used")
    exp_tip = next(r["tooltip"] for r in with_credits["resets"] if r["kind"] == "credit_expired")
    assert exp_tip.startswith("Quota reset expired")
    leftover_free = [r for r in with_credits["resets"] if r["kind"] == "free"]
    assert leftover_free == []


def test_claude_pills_only_on_weekly_total(tmp_path):
    """Fable resets must not mint a second $ pill next to weekly_all."""
    import json

    from ai_quotas.plots.generate import _vendor_panel_payload
    from ai_quotas.plots.prep import prepare

    def row(ts: str, window: str, used: float) -> str:
        return json.dumps(
            {
                "ts": ts,
                "provider": "claude",
                "window": window,
                "used_percent": used,
                "resets_at": None,
                "plan": None,
                "status": "ok",
                "reason": None,
                "limit": None,
                "used": None,
            }
        )

    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            [
                row("2026-08-10T10:00:00+03:00", "week", 40.0),
                row("2026-08-10T10:00:00+03:00", "week_fable", 80.0),
                row("2026-08-10T10:30:00+03:00", "week", 0.5),
                row("2026-08-10T10:30:00+03:00", "week_fable", 0.5),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    df, resets, _ = prepare(samples)
    payload = _vendor_panel_payload(df, resets, "Claude")
    pills = [r for r in payload["resets"] if r["kind"] in {"burn", "free"}]
    assert len(pills) == 1
    assert "Fable" not in pills[0]["tooltip"]
    assert "Claude week" in pills[0]["tooltip"]


def test_sparse_history_panel_includes_inferred(tmp_path):
    import json
    from datetime import datetime, timedelta, timezone

    from ai_quotas.plots.generate import _vendor_panel_payload
    from ai_quotas.plots.prep import prepare

    now = datetime(2026, 9, 16, 18, tzinfo=timezone.utc)
    reset = now + timedelta(hours=18)
    samples = tmp_path / "one.jsonl"
    samples.write_text(
        json.dumps(
            {
                "ts": now.isoformat(),
                "provider": "codex",
                "window": "week",
                "used_percent": 30.0,
                "resets_at": reset.isoformat(),
                "plan": "pro",
                "status": "ok",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    df, resets, _ = prepare(samples)
    payload = _vendor_panel_payload(df, resets, "Codex")
    assert payload["configured"] is True
    assert payload["inferred"]
    assert payload["inferred"][0]["label"] == "Estimated since last reset"
    assert payload["inferred"][0]["segs"][0][0][1] == 100.0
    assert payload["inferred"][0]["segs"][0][-1][1] == 70.0


def test_empty_samples_write_unconfigured_panels(tmp_path):
    import json

    samples = tmp_path / "none.jsonl"
    samples.write_text(
        '{"ts":"2026-09-16T12:00:00Z","provider":"claude","window":"week","used_percent":null,"status":"unavailable"}\n',
        encoding="utf-8",
    )
    result = generate_plots(samples=samples, out_dir=tmp_path / "plots", engines=("uplot",))
    payload = json.loads(result["panels"].read_text())
    assert payload["panels"]
    assert all(not p["configured"] for p in payload["panels"])
    html = (tmp_path / "plots" / "10_uplot" / "index.html").read_text(encoding="utf-8")
    assert "No quota samples yet" in html


def test_unconfigured_vendor_is_flagged(tmp_path):
    import json

    from ai_quotas.plots.generate import _vendor_panel_payload
    from ai_quotas.plots.prep import prepare

    fixture = Path(__file__).resolve().parent / "fixtures" / "unavailable.jsonl"
    df, resets, _ = prepare(fixture)
    payload = json.loads(
        generate_plots(samples=fixture, out_dir=tmp_path / "plots", engines=("uplot",))["panels"].read_text()
    )
    by = {p["vendor"]: p for p in payload["panels"]}
    assert by["Codex"]["configured"] is True
    assert by["Claude"]["configured"] is False
    assert by["Grok"]["configured"] is False
    assert by["Gemini"]["configured"] is False
    assert by["Kimi"]["configured"] is False
    assert by["Kimi"]["setup"]["source"] == "orca"
    assert by["Gemini"]["setup"]["body"] == "Connect Gemini CLI, then collect a sample."
    assert by["OpenRouter"]["setup"]["body"] == "Set OPENROUTER_API_KEY, then collect a sample."
    assert by["Muse"]["configured"] is False
    assert by["Muse"]["setup"]["provider"] == "muse"
    assert by["Muse"]["setup"]["command"] == "muse login"
    assert "Set it up" in (tmp_path / "plots" / "10_uplot" / "index.html").read_text(encoding="utf-8")
    claude = _vendor_panel_payload(df, resets, "Claude")
    assert claude["configured"] is False
    assert claude["inferred"] == []


def test_range_nav_zoom_math():
    import json
    import shutil
    import subprocess

    from ai_quotas.plots.generate import RANGE_NAV_JS

    if not shutil.which("node"):
        pytest.skip("node not available")
    script = (
        RANGE_NAV_JS
        + """
const week = 7*86400, month = 30*86400;
const c = clampWindow(0, week, 0, month);
const z = zoomWindow(0, week, week/2, 2, 0, month);
const tight = clampWindow(0, 1, 0, month);
console.log(JSON.stringify({c, z, tight, min: RANGE_MIN_WINDOW, week}));
"""
    )
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["c"] == [0, out["week"]]
    assert out["z"][0] < 0 + 1e-6 or out["z"][0] == 0
    assert out["z"][1] > out["week"]
    assert out["tight"][1] - out["tight"][0] == out["min"]


def test_codex_header_retains_only_the_logins_last_complete_listing():
    from ai_quotas.plots.generate import _codex_inventory
    from ai_quotas.reset_credits import credit_row, none_row

    account = "shared@example.com"
    ts = "2026-10-01T12:00:00Z"
    rows = [credit_row(ts, "codex", account=account, credit_id=cid, title="Full reset")
            for cid in ("a", "b")]
    rows.append(none_row("2026-10-02T12:00:00Z", "codex", account="main@example.com"))
    rows.append(credit_row("2026-10-03T12:00:00Z", "codex", account=account, credit_id=None,
                           status="error", reason="Login expired"))
    reading = _codex_inventory(rows, account)
    assert reading["groups"] == [{"title": "Full reset", "count": 2, "expires_at": None}]
    assert reading["checked_at"] == ts and reading["error"] == "Login expired"
    assert _codex_inventory(rows, "main@example.com")["groups"] == []
    assert _codex_inventory(rows, "unseen@example.com") is None


def test_generated_panels_and_shells_include_sanity_check_and_modal(tmp_path: Path, multi_path: Path):
    import gzip
    import json
    import re

    from ai_quotas.plots.generate import generate_plots

    out = tmp_path / "plots"
    res = generate_plots(samples=multi_path, out_dir=out, engines=("plotly", "uplot"))
    payload = json.loads(res["panels"].read_text(encoding="utf-8"))
    assert "sanity_check" in payload
    sc = payload["sanity_check"]
    assert set(sc) >= {"alerts", "proportions", "billing"}
    assert all("token_calibration" in p and "sanity_alerts" in p for p in payload["panels"])

    snapshot_file = out / "subscription-snapshot.json"
    snapshot = json.loads(snapshot_file.read_bytes())
    assert gzip.decompress(snapshot_file.with_suffix(".json.gz").read_bytes()) == snapshot_file.read_bytes()
    assert snapshot["sanity_check"] == sc
    assert snapshot["shell_version"] == payload["shell_version"]
    assert snapshot["written_at"] == payload["written_at"]
    assert len(snapshot["panels"]) == len(payload["panels"])
    for summary, panel in zip(snapshot["panels"], payload["panels"], strict=True):
        assert summary["subscription"] == panel["subscription"]
        assert summary["source"] == panel["source"]
        assert summary["vendor"] == panel["vendor"]
        assert "series" not in summary and "resets" not in summary

    for engine in ("10_uplot", "03_plotly"):
        html = (out / engine / "index.html").read_text(encoding="utf-8")
        assert "quotaSanityUpdate" in html
        assert "quotaOpenSanityModal" in html
        assert "../subscription-snapshot.json" in html
        assert not re.search(r"__[A-Z0-9_]+__", html)

"""Saved quota-page decisions: offline regressions, never a vendor probe."""
import json
import subprocess
from pathlib import Path

import pandas as pd
import pytest

from ai_quotas.plots import dash
from ai_quotas.plots.generate import _series_reset_unix, _vendor_panel_payload
from ai_quotas.plots.prep import prepare

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "ai_quotas/plots/static/panel_header.js"


def node(script):
    result = subprocess.run(["node", "-e", JS.read_text() + script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("enabled,platform,shown", [(None, "darwin", False), ("1", "linux", False), ("1", "darwin", True)])
def test_chat_is_an_explicit_mac_setting(tmp_path, monkeypatch, enabled, platform, shown):
    monkeypatch.delenv("AI_QUOTAS_PAGE_CHAT", raising=False)
    if enabled:
        monkeypatch.setenv("AI_QUOTAS_PAGE_CHAT", enabled)
    monkeypatch.setattr(dash.sys, "platform", platform)
    monkeypatch.setenv("AI_QUOTAS_PAGE_CHAT_URL", 'https://example.test/button.js?a=1&b=2')
    monkeypatch.setenv("AI_QUOTAS_PAGE_CHAT_CODE", '/owner/"code')
    monkeypatch.setenv("AI_QUOTAS_PAGE_CHAT_DATA", "/owner/data")
    text = dash.write_live_page(tmp_path, interval=15).read_text()
    assert ("data-page-chat" in text) == shown
    assert ("example.test" in text) == shown
    assert "tasks.tail845ace" not in text and "/Users/petrlavrov" not in text
    if shown:
        assert "&amp;" in text and "&quot;code" in text
    monkeypatch.setenv("AI_QUOTAS_PAGE_CHAT_URL", "javascript:alert(1)")
    assert dash.page_chat_tag() == ""


def test_latest_missing_deadline_is_unknown_not_an_old_schedule():
    assert _series_reset_unix(pd.DataFrame({"resets_at": ["2026-10-30T12:00:00Z", None]})) is None


def test_header_reports_both_windows_and_keeps_full_status_details():
    result = node("""
const now = Date.parse('2026-10-25T12:00:00Z');
const p = {vendor:'Gemini', subscription:{provider:'agy'}, sampled_at:now/1000-10800,
  source:{failing:'Full provider error with a long diagnostic reason'},
  series:[{label:'Gemini week', y:[37], resets_at:1793102400},
          {label:'Gemini 5h', y:[62], resets_at:1792933200},
          {label:'Argon week',window:'week_gemini_argon',y:[null],resets_at:null}],
  missing_windows:[{window:'week_gemini_pro'}],
  model_limits:[{window:'week_gemini_argon', resets_at:'2026-10-29T12:00:00Z'}],
  short_reading:{used_percent:38,ts:'2026-10-25T12:00:00Z'}};
console.log(JSON.stringify({summary:quotaResetSummary(p,now),
  items:quotaStatusItems(p,now,quotaPanelState(p,now))}));
""")
    assert "week unknown · reset not reported" in result["summary"]
    assert "5h 62% remaining" in result["summary"]
    assert "Argon week 0% remaining · resets" in result["summary"]
    assert "37%" not in result["summary"]
    assert "STOP" in result["items"][0]["text"]
    assert any("Full provider error" in x["detail"] for x in result["items"])
    assert any("UNKNOWN" in x["text"] for x in result["items"])
    assert any("separate Gemini pool" in x["text"] for x in result["items"])


def test_reset_summary_preserves_hidden_short_sessions_and_usable_argon():
    result = node("""
const now = Date.parse('2026-10-31T12:00:00Z');
const p = {vendor:'Gemini',subscription:{provider:'agy'},sampled_at:now/1000,
  series:[{label:'Gemini week',window:'week_gemini_pro',y:[37],resets_at:1793620800},
          {label:'Gemini 5h',window:'5h_gemini_pro',dim:true,y:[62],resets_at:1793455200},
          {label:'Argon week',window:'week_gemini_argon',y:[null],resets_at:null}],
  model_limits:[{window:'week_gemini_argon',availability:'usable',resets_at:'2026-11-03T12:00:00Z'}],
  short_reading:{used_percent:38,ts:'2026-10-31T12:00:00Z'}};
console.log(JSON.stringify({summary:quotaResetSummary(p,now,false),
  items:quotaStatusItems(p,now,quotaPanelState(p,now),false)}));
""")
    assert "37% remaining" in result["summary"]
    assert "5h" not in result["summary"]
    assert "Argon week unknown" in result["summary"]
    assert "0% remaining" not in result["summary"]
    assert not any("5h" in x["text"] for x in result["items"])


def test_observed_refill_is_not_labelled_as_a_published_schedule(tmp_path):
    rows = [{"provider":"codex", "window":"week", "status":"ok", "used_percent":used,
             "ts":f"2026-10-25T{hour}:00:00Z", "resets_at":None}
            for hour, used in [("10", 60), ("12", 0)]]
    samples = tmp_path / "samples.jsonl"
    samples.write_text("\n".join(map(json.dumps, rows)))
    df, resets, _ = prepare(samples)
    budget = _vendor_panel_payload(df, resets, "Codex")["budget"][0]
    assert budget["segs"][0][-1][1] == 0
    assert budget["label"] == "Budget"
    assert "observed refill" in budget["tooltip"] and "not a published schedule" in budget["tooltip"]


def test_save_survives_failed_refresh_and_next_edit_uses_saved_version():
    result = node(r"""
const fields = Object.fromEntries(['monthly_usd','regular_allocations','included_resets'].map(k=>[k,{value:'',focus(){}}]));
const status = {textContent:'',append(){}};
const save = {disabled:true};
const form = {dataset:{},elements:{namedItem:k=>fields[k]},addEventListener(){},
  reportValidity:()=>true,querySelector:()=>save};
const dialog = {
  open:false,
  querySelector:s=>s==='form'?form:s==='.subscription-status'?status:
    s==='.subscription-cancel'?{}:{textContent:''},
  addEventListener(){},showModal(){this.open=true},close(){this.open=false},remove(){},
};
const live = {
  lastElementChild:{textContent:''},
  classList:{toggle(name,on){if(name==='error') this.error=on}},
};
globalThis.document = {createElement:()=>dialog,getElementById:()=>live,body:{append(){}}};
globalThis.location = {href:'https://fixture.test/03_plotly/index.html'};
const redraws = [];
globalThis.window = {quotaRefresh:()=>new Promise((_, reject)=>redraws.push(reject))};
globalThis.setTimeout = fn => {fn();return 1};
let config = null, revision = 0, posts = [];
const initial = {plan:'ultra',monthly_usd:300,regular_allocations:4,included_resets:0,window_hours:168};
const panel = {vendor:'Grok',subscription:{provider:'grok',...initial}};
globalThis.fetch = async (url,opts={})=>{
  if (String(url).endsWith('meta.json')) return {json:async()=>({generated_at:String(revision)})};
  if (opts.method !== 'POST') {
    const view = {plan:'standard',by_plan:{ultra:{...initial,...config,entry:config}}};
    return {ok:true,json:async()=>({token:'fixture',writable:true,providers:{grok:view}})};
  }
  const p=JSON.parse(opts.body);posts.push(p);
  if (p.plan!==initial.plan || JSON.stringify(p.expected)!==JSON.stringify(config)) {
    return {ok:false,json:async()=>({error:'stale conflict'})};
  }
  config=Object.fromEntries(['plan','monthly_usd','regular_allocations','included_resets'].map(k=>[k,p[k]]));
  revision++;
  return {ok:true,json:async()=>({saved:true,config,applied:{monthly_usd:config.monthly_usd}})};
};
const flush = () => new Promise(resolve=>setImmediate(resolve));
const settleFailedRedraw = async () => {
  await flush();
  redraws.shift()(Error('Chart refresh unavailable'));
  await flush();
};
(async()=>{
  await openSubscriptionSettings(panel);
  fields.monthly_usd.value='350';
  await form.onsubmit({preventDefault(){}});
  const immediate={closed:!dialog.open,pending:window.quotaSettingsPending,text:live.lastElementChild.textContent};
  await settleFailedRedraw();
  const failure={text:live.lastElementChild.textContent,error:live.classList.error,pending:window.quotaSettingsPending};
  const firstConfig=config;
  await openSubscriptionSettings(panel);
  const reopened={price:Number(fields.monthly_usd.value),enabled:!save.disabled};
  fields.monthly_usd.value='360';
  await form.onsubmit({preventDefault(){}});
  await settleFailedRedraw();
  console.log(JSON.stringify({immediate,failure,firstConfig,reopened,posts,config,closed:!dialog.open}));
})().catch(e=>{console.error(e);process.exit(1)});
""")
    assert result["immediate"] == {"closed": True, "pending": True, "text": "Grok $350 saved · redrawing…"}
    assert result["failure"] == {"text": "Grok price saved · reload to see it", "error": True, "pending": False}
    assert result["firstConfig"]["monthly_usd"] == 350
    assert result["reopened"] == {"price": 350, "enabled": True}
    assert result["posts"][1]["expected"] == result["firstConfig"]
    assert result["config"]["monthly_usd"] == 360
    assert result["closed"]

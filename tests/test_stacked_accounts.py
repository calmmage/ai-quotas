"""The shipped stack must include accounts and bridge marked display gaps."""
import json
import shutil
import subprocess
from importlib.resources import files

import pytest


def test_real_stack_function_keeps_work_and_all_google_accounts_without_erasing_history():
    if not shutil.which('node'):
        pytest.skip('node not installed')
    t=1900000000
    def panel(provider,account,price,label,stale=False):
        at=t-14*86400 if stale else t
        return {'provider':provider,'vendor':provider+' · '+account,'account':account,'account_label':label,
                'source':{'account':account},'subscription':{'monthly_usd':price,'source':'configured' if price else 'unknown'},
                'series':[{'window':'week_gemini_pro' if provider=='agy' else 'week','label':'week','color':'#5B9BD5','t':[at,at+3600,at+72000],'y':[100,None,50],'resets_at':at+7*86400}],
                'burn_ticks':[],'resets':[],'budget':[],'inferred':[]}
    raw={'panels':[]}
    for provider in ['claude','codex','agy']:
        for i,label in enumerate(['personal','shared','work']):
            raw['panels'].append(panel(provider,label+'@example.com',500 if provider=='codex' and i==0 else 100 if i==1 else None,label))
    for i in range(3):
        raw['panels'].append(panel('agy',f'extra{i}@example.com',20,f'extra{i}',True))
    cancelled = panel('agy', 'cancelled@example.com', 0, 'swiss', True)
    cancelled['google_ai_billing'] = {'monthly_usd': 0, 'cancelled': True}
    raw['panels'].append(cancelled)
    google_panels = [p for p in raw['panels'] if p['provider'] == 'agy' and not (p.get('google_ai_billing') or {}).get('cancelled')]
    google_panels[0]['google_ai_billing'] = {'monthly_usd': 20}
    google_panels[1]['google_ai_billing'] = {'monthly_usd': 0}
    for p in google_panels[:2]:
        p['series'].append({**p['series'][0], 'window': 'week_gemini_argon'})
    source=files('ai_quotas.plots.static').joinpath('stacked.js').read_text()
    script="""
const raw=JSON.parse(require('fs').readFileSync(0,'utf8'));
const original=JSON.stringify(raw);
let quotaLayoutRead=()=>null,quotaDisplayTitle=p=>p.title,quotaSeriesLegend=(p,s)=>s,quotaHeader=()=>'',fillPanel=()=>{},updateQuotaHeader=()=>{};
const quotaLastNumber=ys=>ys.findLast(Number.isFinite),window={addEventListener(){}};
"""+source+"""
const p=quotaStackedStacks(raw),google=p.find(p=>p.provider==='agy'),codex=p.find(p=>p.provider==='codex');
const assert = require('node:assert/strict');
const promo = {monthly_usd:5, valid_before:'2026-12-17'};
assert.equal(quotaGoogleBillingPrice(promo, '2026-12-16'), 5);
assert.equal(quotaGoogleBillingPrice(promo, '2026-12-17'), null);
assert.equal(quotaGoogleBillingPrice(promo, '2026-12-18'), null);
assert.equal(google.vendor, 'Stacked Gemini');
assert.equal(google.title, 'Gemini · all accounts');
assert.equal(google.stack_accounts.length, 6);
assert.ok(!google.stack_accounts.some(a => a.account === 'cancelled@example.com'));
assert.equal(google.stack_accounts[0].price, 20);
assert.equal(google.stack_accounts[0].weight, 0.2);
assert.equal(google.stack_accounts[1].price, 0);
assert.equal(google.stack_accounts[2].price, null);
assert.equal(quotaStackedUnit(google, 100), '1');
assert.equal(quotaStackedAxisLabel(google), 'weighted quota');
quotaGooglePool = 'week_gemini_argon';
const argon = quotaStackedStacks(raw, true)[0];
assert.equal(argon.stack_accounts.length, 6);
assert.equal(argon.stack_missing, 4);
assert.equal(argon.series.at(-1).y.at(-1), 20);
console.log(JSON.stringify({work:p.every(p=>p.series.some(s=>s.stack_account==='work@example.com')),google:google.series.length-1,
 holes:p.some(p=>p.series.at(-1).y.some(v=>v==null)),marked:p.some(p=>p.series.some(s=>s.stack_state?.includes('interpolated'))),
 stale:google.stack_stale,untouched:JSON.stringify(raw)===original,weights:codex.series.slice(1).map(s=>s.stack_weight)}));
"""
    result=subprocess.run(['node','-e',script],input=json.dumps(raw),capture_output=True,text=True,check=False)
    assert result.returncode==0, result.stderr
    data=json.loads(result.stdout)
    assert data['work'] and data['google']==6
    assert not data['holes'] and data['marked']
    assert data['stale']==3 and data['untouched']
    assert data['weights'][:2]==[5,1]


def test_stacks_take_the_position_of_their_first_account_in_the_saved_order():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    static = files("ai_quotas.plots.static")
    script = """
const assert = require('node:assert/strict');
const preferences = new Map([
  ['quota-layout-order', '["Grok","Stacked Codex","Muse"]'],
]);
const localStorage = {getItem: key => preferences.get(key) ?? null};
const window = {addEventListener() {}};
const isConfiguredPanel = () => true;
const quotaGooglePanels = panels => panels;
let quotaDisplayTitle, quotaSeriesLegend, quotaHeader, fillPanel, updateQuotaHeader;
"""
    script += static.joinpath("layout.js").read_text() + static.joinpath("stacked.js").read_text()
    script += """
const panels = [
  ['Claude', 'claude'], ['Claude shared', 'claude'], ['Claude work', 'claude'],
  ['Codex', 'codex'], ['Codex shared', 'codex'], ['Codex work', 'codex'],
  ['Grok', 'grok'], ['Gemini', 'agy'], ['Gemini · old@x', 'agy'], ['Muse', 'muse'],
].map(([vendor, provider]) => ({vendor, provider}));
quotaStackedStacks = () => [
  {vendor: 'Stacked Claude', provider: 'claude'},
  {vendor: 'Stacked Codex', provider: 'codex'},
  {vendor: 'Stacked Gemini', provider: 'agy'},
];
const order = () => quotaOrderedPanels(quotaStackedPanels({panels})).map(p => p.vendor);
const defaults = panels.map(p => p.vendor);
assert.deepEqual(order(), defaults);
quotaStackedShowStacks = true;
assert.deepEqual(order(), ['Stacked Claude', 'Stacked Codex', 'Grok', 'Stacked Gemini', 'Muse']);

const saved = ['Codex work', 'Grok', 'Google', ...defaults.filter(v => !['Codex work', 'Grok', 'Gemini', 'Gemini · old@x'].includes(v))];
preferences.set(QUOTA_ORDER_KEY, JSON.stringify(saved));
assert.deepEqual(order(), ['Stacked Codex', 'Grok', 'Stacked Gemini', 'Stacked Claude', 'Muse']);
quotaStackedShowStacks = false;
assert.deepEqual(order(), ['Codex work', 'Grok', 'Gemini', 'Gemini · old@x', 'Claude', 'Claude shared', 'Claude work', 'Codex', 'Codex shared', 'Muse']);
"""
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr

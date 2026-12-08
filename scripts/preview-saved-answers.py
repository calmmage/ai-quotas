#!/usr/bin/env python3
"""Render synthetic, self-contained quota pages. No server or vendor access.

The production shells and bundled chart libraries are used unchanged. A fixture
transport serves only in-memory JSON. All other requests are rejected. This is
local browser evidence, not a live dashboard or a provider observation.
"""
import argparse
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
out = args.out.resolve()
out.mkdir(parents=True, exist_ok=True)
for key, value in {
    "AI_QUOTAS_SUBSCRIPTIONS": str(out / "subscriptions.json"),
    "AI_QUOTAS_CONFIG": str(out / "no-config.toml"),
    "AI_QUOTAS_LOGINS_DIR": str(out / "no-logins"),
    "AI_QUOTAS_READ_DOTENV": "0",
    "AI_QUOTAS_DEVICE": "fixture-mac",
}.items():
    os.environ[key] = value
os.environ.pop("AI_QUOTAS_SUBSCRIPTIONS_JSON", None)

from ai_quotas.plots.generate import generate_plots  # noqa: E402
from ai_quotas.plots.dash import write_live_page, write_meta  # noqa: E402

now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
rows = []
def row(t, provider, window, used, account, plan, default=True, **extra):
    return {"ts":t.isoformat(), "provider":provider, "window":window,
            "used_percent":used, "account":account, "account_default":default,
            "device":"fixture-mac", "plan":plan, "status":"ok",
            "resets_at":(now + timedelta(days=2)).isoformat(), **extra}

five, twenty = "max+default_claude_max_5x", "max+default_claude_max_20x"
for i in range(97):
    t = now - timedelta(hours=(96-i)*3)
    plan = twenty if i in (86, 87, 91) else five
    rows.append(row(t, "claude", "week", 20 + i % 30, "shared@example.test", plan))
    rows.append(row(t, "claude", "week", 40 + i % 20, "other@example.test", twenty, False))
    rows.append(row(t, "codex", "week", 25 + i % 40, "primary@example.test", "promax"))
    rows.append(row(t, "codex", "5h", 20 + i % 20, "primary@example.test", "promax",
                    resets_at=(now+timedelta(hours=2)).isoformat()))
    rows.append(row(t, "grok", "week", 15 + i % 20, "primary@example.test", "ultra"))
    rows.append(row(t, "agy", "week_gemini_pro", 20 + i % 30, "google@example.test", "Google AI Pro"))
    rows.append(row(t, "agy", "5h_gemini_pro", 38, "google@example.test", "Google AI Pro",
                    resets_at=(now+timedelta(hours=3)).isoformat()))
rows.append(row(now+timedelta(seconds=1), "agy", "week_gemini_pro", None, "google@example.test", "Google AI Pro",
                status="unavailable", resets_at=None, reason="Provider does not report the weekly window"))
rows.append(row(now, "agy", "week_gemini_argon", 100, "google@example.test", "Google AI Pro",
                individual_cap=True, observed_at=now.isoformat(),
                reason="Individual quota reached", resets_at=(now+timedelta(days=3)).isoformat()))
samples = out / "samples.jsonl"
samples.write_text("\n".join(map(json.dumps, rows)) + "\n")
result = generate_plots(samples=samples, out_dir=out)
write_live_page(out, interval=15, generated_at=now.isoformat())
write_meta(out, interval=15, generated_at=now.isoformat(), sampled_at=now.isoformat())
panels = json.loads((out / "panels.json").read_text())
meta = json.loads((out / "meta.json").read_text())
fixture_js = """
window.fixtureReceipt = {requests:[], posts:[], config:{}, revision:0};
const fixturePanels = __PANELS__;
const fixtureMeta = __META__;
window.fetch = async (url, options={}) => {
  const path = new URL(String(url), location.href).pathname;
  fixtureReceipt.requests.push({path,method:options.method || 'GET'});
  const response = (body, ok=true) => ({ok, status:ok?200:409, json:async()=>structuredClone(body)});
  if (path.endsWith('/api/sample')) return response({error:'Offline fixture: sampling disabled'}, false);
  if (path.endsWith('/panels.json')) return response(fixturePanels);
  if (path.endsWith('/meta.json')) return response({...fixtureMeta, generated_at:fixtureMeta.generated_at + fixtureReceipt.revision});
  if (path.endsWith('/api/subscriptions')) {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body); fixtureReceipt.posts.push(body);
      if (JSON.stringify(body.expected) !== JSON.stringify(fixtureReceipt.config[body.provider] || null)) return response({error:'Stale fixture version'},false);
      const entry = Object.fromEntries(['plan','monthly_usd','regular_allocations','included_resets'].map(k=>[k,body[k]]));
      fixtureReceipt.config[body.provider] = entry; fixtureReceipt.revision++;
      window.quotaRefresh = async()=>{throw Error('Fixture refresh failure')};
      return response({saved:true,config:entry});
    }
    return response({token:'offline-fixture',writable:true,config:fixtureReceipt.config,
      providers:Object.fromEntries(fixturePanels.panels.map(p=>[p.subscription.provider, {...p.subscription,...fixtureReceipt.config[p.subscription.provider]}]))});
  }
  throw Error('Offline fixture rejected request: ' + path);
};
""".replace("__PANELS__", json.dumps(panels)).replace("__META__", json.dumps(meta))
for folder in ("03_plotly", "10_uplot"):
    path = out / folder / "index.html"
    text = path.read_text()
    text = text.replace("<head>", "<head><script>" + fixture_js.replace("</script", "<\\/script") + "</script>", 1)
    # Self-contained files avoid file:// fetch restrictions without running a
    # service. Only the fixture transport above supplies data to the real UI.
    def inline_script(match):
        asset = (path.parent / match.group(1)).resolve()
        return "<script>" + asset.read_text().replace("</script", "<\\/script") + "</script>"
    text = re.sub(r'<script src="([^"]+)"[^>]*></script>', inline_script, text)
    def inline_style(match):
        return "<style>" + (path.parent / match.group(1)).resolve().read_text() + "</style>"
    text = re.sub(r'<link rel="stylesheet" href="([^"]+)"[^>]*>', inline_style, text)
    text = text.replace("<body>", '<body><p style="margin:0;padding:8px;font:12px system-ui;background:#e9edf3;color:#20232a">Offline synthetic fixture · no provider calls · saves stay in this page</p>', 1)
    path.write_text(text)
print(json.dumps({"out":str(out), "rows":len(rows), "sampled_at":now.isoformat(),
                  "panels":[p["vendor"] for p in panels["panels"]], "n_events":result["n_resets"]}))

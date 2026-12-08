"""Rebuild the correction preview from the installed, existing renderer.

No live source or provider state is changed. Runtime snapshot stays in local output.
"""
from pathlib import Path
import hashlib
import json
import os
import re
import sys

REPO = Path(__file__).resolve().parents[2]
RUNTIME = Path.home() / '.local/share/ai-quotas/plots'
OUT = REPO / 'output/playwright/ai-quotas-native-correction'
OUT.mkdir(parents=True, exist_ok=True)
source = Path(__file__).with_name('accounts-api-unified.html')
prior = OUT / 'previous-mockup.html'
if not prior.exists():
    prior.write_text(source.read_text())
outer = prior.read_text()
outer = outer.replace('<title>AI quotas · accounts, API and unified view</title>',
                      '<title>AI quotas · original plots + stacked totals</title>')
outer = outer.replace('Five layout alternatives with invented data, shaped around your real account list. All interaction is local to this HTML file.',
                      'The original quota renderer with a captured data snapshot, plus native stacked totals on the same page. API tabs use illustrative data.')
outer = outer.replace('Layout and notes are saved in this browser.', 'Feedback is saved in this browser. The original plot layout controls keep their existing behavior.')
snapshot = json.loads((RUNTIME / 'panels.json').read_text())
sys.path.insert(0,str(REPO))
from ai_quotas import subscriptions
# Read the persisted owner settings; the launching shell can carry an old copy.
os.environ.pop(subscriptions.ENV_JSON,None)
pricing=subscriptions.load_config()
for panel in snapshot['panels']:
    panel['checkout'] = ''
    panel['troubleshoot_bin'] = ''
    panel['subscription']['settings_url'] = ''
    plan=panel['subscription'].get('plan')
    current=subscriptions.resolve(panel['provider'],plan,pricing)
    panel['subscription'].update(current)
    panel['subscription']['basis']=subscriptions.describe(panel['subscription'],panel['subscription'].get('window_hours',168))
    declared=panel.get('declared_subscription')
    if declared:
        panel['preview_monthly_usd']=subscriptions.resolve(panel['provider'],declared.get('plan'),pricing)['monthly_usd']
data = json.dumps(snapshot, separators=(',', ':')).replace('</', '<\\/')
extension = Path(__file__).with_name('native-stacked-preview.js').read_text()
native = {}
baselines = {}
receipts = {}
for engine, folder, library in [('night','10_uplot','uPlot.iife.min.js'),('day','03_plotly','plotly-basic-2.35.2.min.js')]:
    original = (RUNTIME/folder/'index.html').read_text()
    receipts[engine] = hashlib.sha256(original.encode()).hexdigest()
    html = original
    html = re.sub(r'<link rel="preload"[^>]+>', '', html)
    html = html.replace('<link rel="stylesheet" href="../vendor/uPlot.min.css">',
        '<style>'+(RUNTIME/'vendor/uPlot.min.css').read_text()+'</style>')
    html = re.sub(r'<script defer src="\.\./vendor/[^\"]+"></script>',
        lambda _: '<script>'+(RUNTIME/'vendor'/library).read_text().replace('</script','<\\/script')+'</script>',html)
    html = html.replace('fetchImpl: (url, init) => fetch(url, init),',
        "fetchImpl: url => Promise.resolve(url === DATA_URL ? {ok:true,json:()=>Promise.resolve(QUOTA_PREVIEW_DATA)} : {status:404,ok:false,json:()=>Promise.resolve({})}),")
    # The native day/night controls still switch renderers in the preview frame.
    html = html.replace('location.href = wantNight ? NIGHT : DAY;',
        "parent.postMessage({type:'quota-preview-theme',theme:wantNight?'night':'day'},'*');")
    html = html.replace('const wantNight = t === "night";', 'const wantNight = t === "night";')
    html = html.replace('return location.pathname.indexOf("10_uplot") !== -1;',f'return {str(engine=="night").lower()};')
    insertion = '<script>const QUOTA_PREVIEW_DATA='+data+';</script>'
    html = html.replace('</head>', insertion+'</head>')
    baselines[engine] = html
    html = html.replace('data = {...data, panels:quotaGooglePanels(data.panels)};',
                        'data = {...data, panels:quotaPreviewPanels(data)};')
    html = html.replace('range.setBounds(boundsFromPanels(visible));',
                        'range.setBounds(quotaPreviewShowStacks ? boundsFromPanels(quotaGooglePanels(window._quotaRawData.panels).filter(isConfiguredPanel)) : boundsFromPanels(visible));')
    # Keep ordinary panels and their rendering options byte-for-byte on the old branch.
    if engine == 'night':
        html = html.replace('  const u = new uPlot(opts, data, wrap);', """  if (chart.panel.preview_stack) {
    opts.bands=chart.panel.series.slice(1).map((s,i)=>({series:[i+2,i+1],fill:mixHex(s.color,'#151821',s.stack_stale?.12:.32)}));
    opts.hooks.drawClear=opts.hooks.drawClear.filter(fn=>![draws.drawBurnTicks,draws.drawBudget,draws.drawInferred].includes(fn));
    opts.hooks.draw.unshift(u=>quotaPreviewDrawGaps(u,chart.panel),draws.drawBudget,draws.drawInferred,draws.drawBurnTicks);
    chart.panel.series.forEach((s,i)=>{if(s.stack_stale)opts.series[i+1].dash=[4,4]});
    opts.axes[1].label='weighted quota';
    opts.axes[1].splits=()=>quotaPreviewTicks(chart.panel);
    opts.axes[1].values=(u,vals)=>vals.map(quotaPreviewUnit);
    opts.scales.y.range=[-chart.panel.stack_capacity,chart.panel.stack_capacity*101];
  }
  const u = new uPlot(opts, data, wrap);""")
        html = html.replace('const y = u.data[i + 1][idx];',
            "if (chart.panel.preview_stack && i===0) continue;\n            const y = chart.panel.preview_stack ? seriesData[i].stack_raw[idx] : u.data[i + 1][idx];")
        html=html.replace('const t = hit ? hit.t : tokenDay ?',
            "if(chart.panel.preview_stack&&!wrap.matches(':hover')){tip.style.display='none';return;}\n        const t = hit ? hit.t : tokenDay ?")
        html=html.replace("${hoverExtra(s, y, t)}</div>","${chart.panel.preview_stack?quotaPreviewHover(s,y,t):hoverExtra(s,y,t)}</div>")
        html=html.replace('if (y == null) continue;',
            "if(y==null){if(chart.panel.preview_stack)rows.push('<div class=\"row\">'+esc(seriesData[i].label)+' · not observed yet</div>');continue;}")
        html = html.replace("const ctx=u.ctx, {left,top,width,height}=u.bbox;\n    const vline", "const ctx=u.ctx, {left,top,width,height}=u.bbox;\n    const maxY=chart.panel.preview_stack ? chart.panel.stack_capacity*100 : 100;\n    const vline")
        html = html.replace('for (let v=5; v<100; v+=5)', 'for (let v=maxY/20; v<maxY; v+=maxY/20)')
        html = html.replace('for (let v=0; v<=100; v+=20)', 'for (let v=0; v<=maxY; v+=maxY/5)')
        # Keep native consumption bars, offset to their own filled layer.
        html=html.replace('s.pts.forEach(([t,yTop]) => {','s.pts.forEach(([t,yTop,yBase]) => {')
        html=html.replace("ctx.beginPath(); ctx.moveTo(x,y0); ctx.lineTo(x,y1); ctx.stroke();",
            "ctx.beginPath(); ctx.moveTo(x,chart.panel.preview_stack?u.valToPos(yBase,'y',true):y0); ctx.lineTo(x,y1); ctx.stroke();")
        # Reset/event lines and their native badges stay inside the owning layer.
        html=html.replace('t: r.t, line_color: r.line_color,','t: r.t, line_color: r.line_color, stack_bounds:r.stack_bounds,')
        html=html.replace("ctx.beginPath(); ctx.moveTo(x,top); ctx.lineTo(x,yb); ctx.stroke();",
            "const territory=r.stack_bounds;\n      const layerTop=territory?u.valToPos(territory[1],'y',true):top;\n      const layerBottom=territory?u.valToPos(territory[0],'y',true):yb;\n      ctx.beginPath(); ctx.moveTo(x,layerTop); ctx.lineTo(x,layerBottom); ctx.stroke();")
        html=html.replace('const boxTop=yb-6*DPR-(idx%3)*rowH-boxH;',
            'const boxTop=r.stack_bounds?Math.max(layerTop,layerBottom-6*DPR-boxH):yb-6*DPR-(idx%3)*rowH-boxH;')
        html=html.replace('ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, top+height); ctx.stroke();',
            "const territory=chart.panel.preview_stack?quotaPreviewTerritory(chart.panel,g.stack_layer,t):null;\n      ctx.beginPath(); ctx.moveTo(x,territory?u.valToPos(territory[1],'y',true):top); ctx.lineTo(x,territory?u.valToPos(territory[0],'y',true):top+height); ctx.stroke();")
    else:
        html = html.replace("range: [-2, 102],", "range: p.preview_stack ? [-p.stack_capacity,p.stack_capacity*101] : [-2,102],")
        html = html.replace("title: { text: '% remaining',", "title: { text: p.preview_stack ? 'weighted quota' : '% remaining',")
        html = html.replace("zeroline: false,", "tickvals:p.preview_stack?quotaPreviewTicks(p):undefined, ticktext:p.preview_stack?quotaPreviewTicks(p).map(quotaPreviewUnit):undefined, zeroline: false,")
        html = html.replace("const traces = p.series.filter(s => !isDim(s) || layout.sessions()).map(s => ({", "const traces = p.series.filter(s => !isDim(s) || layout.sessions()).map(s => ({\n    fill:p.preview_stack && s.window!=='stack_baseline' ? 'tonexty' : 'none',")
        html = html.replace("name: quotaSeriesLegend(p, s.label),", "name: quotaSeriesLegend(p, s.label), showlegend:s.window!=='stack_baseline', customdata:s.stack_raw||s.y,")
        html=html.replace("mode: 'lines+markers',", "mode:'lines+markers', hoverinfo:s.window==='stack_baseline'?'skip':undefined,")
        html = html.replace("hovertemplate: `<b>${s.label}</b><br>%{x}<br>remaining %{y:.1f}%<br>%{text}<extra></extra>`,", "hovertemplate:s.window==='stack_baseline'?null:p.preview_stack ? `<b>${s.label}</b><br>%{x}<br>remaining %{customdata:.1f}%<br>%{text}<extra></extra>` : `<b>${s.label}</b><br>%{x}<br>remaining %{y:.1f}%<br>%{text}<extra></extra>`,")
        html=html.replace('text: s.y.map((y,i) => hoverExtra(s, y, i)),',
            'text:s.y.map((y,i)=>p.preview_stack?quotaPreviewHover(s,s.stack_raw?.[i]??0,s.t[i]):hoverExtra(s,y,i)),')
        html=html.replace('opacity: isDim(s) ? 0.22 : 1,',
            'opacity:p.preview_stack&&s.stack_stale?.3:isDim(s)?.22:1,')
        html=html.replace('line: { color: s.color, width: isDim(s) ? 1.0 : 2.4 },',
            "line: {color:s.color,width:isDim(s)?1.0:2.4,dash:p.preview_stack&&s.stack_stale?'dot':'solid'},")
        html=html.replace('const shapes = [];', """const shapes = [];
  if(p.preview_stack)p.stack_gaps.forEach(([a,b])=>{
    if(b<vmin||a>vmax)return;
    shapes.push({type:'rect',x0:new Date(a*1000),x1:new Date(b*1000),y0:0,y1:1,yref:'paper',
      fillcolor:'rgba(150,165,180,.1)',line:{width:0},layer:'above'});
  });""")
        html=html.replace('s.pts.forEach(([t, yTop]) => {','s.pts.forEach(([t, yTop, yBase]) => {')
        html=html.replace("type: 'line', x0: x, x1: x, y0: 0, y1: yTop,",
            "type: 'line', x0: x, x1: x, y0:p.preview_stack?yBase:0, y1: yTop,")
        html=html.replace("opacity: BURN_A, layer: 'below',", "opacity: BURN_A, layer:p.preview_stack?'above':'below',")
        html=html.replace("type: 'line', x0: x, x1: x, y0: 0, y1: 1, yref: 'paper',\n      line: { color: b.color",
            "type: 'line', x0: x, x1: x, y0:p.preview_stack?quotaPreviewTerritory(p,b.stack_layer,seg[0][0])[0]:0, y1:p.preview_stack?quotaPreviewTerritory(p,b.stack_layer,seg[0][0])[1]:1, yref:p.preview_stack?'y':'paper',\n      line: { color: b.color")
        html=html.replace("type: 'line', x0: x, x1: x, y0: 0, y1: 1, yref: 'paper',\n      line: { color: r.line_color,",
            "type: 'line', x0: x, x1: x, y0:r.stack_bounds?r.stack_bounds[0]:0, y1:r.stack_bounds?r.stack_bounds[1]:1, yref:r.stack_bounds?'y':'paper',\n      line: { color: r.line_color,")
        html=html.replace("x, y: 0, yref: 'paper', yshift: pillBottom(i),",
            "x, y:r.stack_bounds?r.stack_bounds[0]:0, yref:r.stack_bounds?'y':'paper', yshift:r.stack_bounds?2:pillBottom(i),")
        html=html.replace('y: [-2 + 104 * (pillBottom(i) + 11) / plotH],',
            'y: [r.stack_bounds?r.stack_bounds[0]+p.stack_capacity*100*13/plotH:-2+104*(pillBottom(i)+11)/plotH],')
    # All declarations exist by boot time; this only appends new behavior.
    html = html.replace('\nboot();\n', '\n'+extension+'\nboot();\n')
    native[engine] = html
    (OUT/f'baseline-{engine}.html').write_text(baselines[engine])
    (OUT/f'corrected-{engine}.html').write_text(html)

# Remove the replacement chart renderer and separate Unified page from the mockup.
start = outer.index('function history(')
end = outer.index('function title(', start)
outer = outer[:start]+outer[end:]
start = outer.index('function subscriptions(')
end = outer.index('function summaryMetric(', start)
outer = outer[:start]+"function quotas(){return ''}\n"+outer[end:]
start = outer.index('function updateCursor(')
end = outer.index('let previousFocus', start)
outer = outer[:start]+outer[end:]
outer = outer.replace("tab:'unified'", "tab:'quotas'")
outer = outer.replace("const tabs=[['subscriptions','Subscriptions'],['unified','Unified'],", "const tabs=[['quotas','Quotas'],")
outer = outer.replace('({unified,subscriptions,api,credits,keys}[state.tab])()', '({quotas,api,credits,keys}[state.tab])()')
outer = outer.replace("state.tab='unified'", "state.tab='quotas'")
outer = outer.replace("$('#scope').onchange=e=>", "if($('#scope'))$('#scope').onchange=e=>")
outer = outer.replace('Design preview</button>', 'Preview · API demo</button>')
outer = outer.replace("render()}", "render()}")
outer = outer.replace('<main class="shell">', '<main class="shell ${state.tab===\'quotas\'?\'plots-shell\':\'\'}">')
outer = outer.replace(";bind()}\n", ";bind();mountNativePlots()}\n")
outer = outer.replace("toast('Layout choice saved in this preview.')", "toast('Feedback saved in this preview.')")
start = outer.index('function copyFeedback(')
end = outer.index('\ndocument.addEventListener', start)
outer = outer[:start]+"function copyFeedback(){persist();copyText('AI quotas design\\nMain page: original plots plus native stacked totals\\nFeedback: '+state.notes,'Feedback copied.')}"+outer[end:]
# The native frame stays mounted across tab switches, preserving range/layout/scroll.
mount = """
let nativeHost=null,nativeFrame=null,nativeTheme='night';
function mountNativePlots(){
  if(!nativeHost){
    nativeHost=document.createElement('div');nativeHost.className='native-frame-host';
    nativeFrame=document.createElement('iframe');nativeFrame.title='Original quota plots and stacked provider totals';
    nativeFrame.srcdoc=NATIVE_PLOTS.night;nativeHost.append(nativeFrame);document.body.append(nativeHost);
    new ResizeObserver(()=>{const y=document.querySelector('.topbar').getBoundingClientRect().bottom;nativeHost.style.top=y+'px'}).observe(document.querySelector('.topbar'));
  }
  nativeHost.hidden=state.tab!=='quotas';
  const y=document.querySelector('.topbar').getBoundingClientRect().bottom;nativeHost.style.top=y+'px';
  if(state.previewJump){state.previewJump=false;setTimeout(()=>nativeFrame.contentWindow.postMessage({type:'quota-preview-stacks'},'*'),250)}
}
window.addEventListener('resize',()=>{
  if(nativeHost) nativeHost.style.top=document.querySelector('.topbar').getBoundingClientRect().bottom+'px';
});
window.addEventListener('message',e=>{if(e.source===nativeFrame?.contentWindow&&e.data?.type==='quota-preview-theme'){
  nativeTheme=e.data.theme;nativeFrame.srcdoc=NATIVE_PLOTS[nativeTheme];
}});
"""
outer = outer.replace("state.scope=r.account;state.tab='quotas';", "state.previewJump=true;state.tab='quotas';")
outer = outer.replace("document.addEventListener('keydown',", mount+"\ndocument.addEventListener('keydown',")
outer = outer.replace("render();\n</script>", "render();\n</script>")
outer = outer.replace("'use strict';", "'use strict';\nconst NATIVE_PLOTS="+json.dumps(native).replace('</','<\\/')+';')
outer = outer.replace('</style></head>', ".plots-shell{display:none}.native-frame-host{position:fixed;inset:55px 0 0;background:#111318;z-index:1}.native-frame-host[hidden]{display:none}.native-frame-host iframe{width:100%;height:100%;border:0;display:block}</style></head>")
source.write_text(outer)
(OUT/'source-receipt.json').write_text(json.dumps({'renderer_sha256':receipts,'main_panels':len(snapshot['panels']),
    'snapshot_written_at':snapshot.get('written_at'),'production_source_changed':False},indent=2))
print(f'Rebuilt {source.name}: original renderer plus additional native stacked panels.')

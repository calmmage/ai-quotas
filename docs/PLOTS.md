# Plots

Interactive multi-vendor dashboards for subscription quota **% remaining** over time.

[Install ai-quotas](../README.md#install) · [All docs](../README.md#docs)

## What you get

| Engine | File | Notes |
|--------|------|--------|
| Live | `<data_dir>/plots/live.html` | Default landing. Day = Plotly, night = uPlot (`localStorage.quota-theme`) |
| Plotly | `<data_dir>/plots/03_plotly/index.html` | Day / light, hover tooltips (kept as backup) |
| uPlot | `<data_dir>/plots/10_uplot/index.html` | Night / dark canvas, fast (kept as backup) |
| Index | `<data_dir>/plots/00_INDEX.html` | Money table + reset list + links. Linked from the plot header |
| Data | `<data_dir>/plots/panels.json` (+ `.gz`) | The series both engine pages fetch and redraw in place. The pages themselves are static shells |
| Subscription snapshot | `<data_dir>/plots/subscription-snapshot.json` (+ `.gz`) | Timeline, billing comparisons and editor context from the same generation as the chart data |

Each page shows every catalog vendor. Configured vendors (those with samples) get a remaining-% plot. Unconfigured vendors get a setup card with **Set it up** instead of empty axes. Catalog: Claude, Codex, Grok, Gemini, OpenRouter, Muse, plus Orca-tracked extras (Kimi, MiniMax, OpenCode, Antigravity). Grok Bot is not a panel: its pool is the Grok quota. Gemini still uses `AI_QUOTAS_EXTRA_ADAPTERS` for its native adapter. The Gemini row draws Gemini week/5h (and Argon when reported) and receives 100% of its Google plan; Antigravity's Claude+GPT bucket is excluded. Orca's duplicate Antigravity card is omitted while any agy sample is ok. A $0 Antigravity line is not printed when that row has no events. Muse Code is sampled from the `muse` CLI (`muse serve` MSP `usage/read`), not Orca.

- **Layout** opens controls for plots per row (1–4), dashboard width (50–100%), and plot height (180–600 px or **Fit plots to screen**). Fit (the default) splits the window height between the rows so every plot is visible without scrolling; plots stop shrinking at 150 px and the page scrolls instead. With one column, heights follow the panel width. Charts fill their cell, so plots in one row end level. Preferences are shared between day/night and survive reloads; **Reset layout** restores two columns, full width, fit height and the default panel order. Narrow screens reduce columns automatically and use full width.
- **Phone vs desktop layout** is decided in `<head>` before layout (`static/view_mode.js`, also in `live.html`, whose viewport the iframe follows): the saved header toggle (phone/monitor icon, words on hover; shown only on phone-sized or touch screens; `localStorage` `quota-view`) > the browser's desktop-site request (iOS Safari: Mac agent + touch; Android: Linux desktop agent + touch) > width ≤ 430 px. It sets `html[data-view=phone|desktop]`; desktop on a phone screen lays out at `width=1100`, zoomed to fit. All phone CSS is scoped to `[data-view=phone]`, never to a width media query. Phone: one column, two plots per screen, and each panel head is the title plus one short line per fact (window · credits and resets, e.g. `84,336 credits  3 resets · Expires 07 Nov · 5d left` · value). Captions such as "Current balance" or "Burn alerts relaxed" open on tap; "Provider does not report resets" is hidden.
- drag a panel by its header to reorder; the order is saved per browser (`localStorage`) and kept across live refreshes. Touch needs a long press. Esc while dragging puts the panel back. Vendors not yet in the saved order follow in catalog order.
- under each vendor name, one muted line says where the latest reading came from: `account · device` (the vendor login email and the sampling machine; see [CONTRACT.md → Source](CONTRACT.md#source-account--device)). Another login of the same vendor gets its own panel `Codex · <email>` with its own line and reset count — never blended into the first login's line. A credits card, separate from the reset count, shows the current balance in the Codex settings words: `62,231` / `credits remaining` / `Current balance` (no $). Grok prepaid is the same card in dollars (`$10` / `remaining`). A published expiry replaces “Current balance”; when the vendor published none, the caption stays “Current balance” and the tooltip says so.
- configured vendors appear first (in the dragged order), including after a live refresh; setup cards are collapsed under **Add providers** (opened automatically when no provider has samples). Catalog order is preserved within each group.
- selected dates appear once in the toolbar. Presets retain the selected amount of history plus one future day. The pace-guide legend reads **Budget**; hover distinguishes a reported deadline from a historical observed refill.
- panel summaries show **$ lost**, **% plan utilisation**, and **$ used effectively**, with calculation details under **Details & settings** (the sliders icon next to the vendor name). Header rows stay one line each and truncate with the full text on hover; the reset card floats right and is hidden for vendors whose reset credits were never checked. Utilisation covers observed quota periods ending in view, expired unused credits (0% used), and the active period when its latest reading is in view; complete periods can include usage from before the selected dates. Known allocation prices weight utilisation; unpriced/free periods use equal weights. Effective value is consumed quota at its allocation price, not cash savings or an assessment of output quality. Unspent available resets are excluded, and unknown dollar values stay unknown.
- family colors (orange / blue / green / purple)
- resets from a used% drop, and from a published `resets_at` this sample crossed when the next deadline opened (a week that ended at 2% used is still the periodic reset). A 1–2 point wiggle that is not on that date stays noise. 5h session windows are drawn but **not** marked (too many refreshes)
- false refill: remaining jumps up then snaps back to the previous used% within 3h — those samples are dropped (a real reset stays high and burns down)
- small sampling holes (≤ 12h) keep the usage line connected (assume continuity); longer collection outages hold the last remaining % (no invented burn). If a reported reset falls in the hole and remaining jumped up, the line jumps to 100% at that reset then holds until samples resume. Unexplained remaining jumps still insert a NaN break
- uPlot night view aligns series onto a shared x-axis: missing timestamps of *another* window are spanned (not drawn as holes). Only the >12h NaNs break the line
- default window is **1 week**. Zoom lives on the mini time-axis under the plots (drag the window to pan, drag the left/right borders to zoom, wheel only on that bar). 1w / 1m / 1q / all are snap presets; they stay hidden until at least one vendor has samples. Double-click on a plot returns to the last snap. Plot canvases do not capture page scroll.
- **scale** (header select, `localStorage` `quota-plot-scale`, default **by provider**) sizes account plots by monthly plan price: **by provider** — the priciest account of each provider fills its plot and the others shrink (a $100 plan next to a $500 one uses the bottom fifth); **across all** — the priciest plan on the page fills its plot; **none** — every plot uses its full height. Readings, hovers and header numbers stay as measured: only the y axis grows (`% of $500 plan`), with a ceiling line at the account's own plan and the unreachable part hatched. Price order: a weight edited under Stack accounts, then the known plan price, else an assumed **$20** drawn dashed amber and labelled `$20? plan`. Stacked plots are weighted already and stay as they are. Source: `static/scaled.js`.
- **Small plans** (Layout menu, `localStorage` `quota-small-bundle`, default on): accounts at $40/month or less, and accounts with no price on record, share one chart at the end of the page. Each one gets an equal band, so the full height is all of them untouched, with no price scaling. With Stack accounts on, they stay in their provider stacks. Source: `static/small_plans.js`.
- **Top row**: one line per widget (API credits, API usage, 30-day activity). Click a tile to expand it to the full card; **Open ↗** opens the full view. Expanded tiles persist in `localStorage` `quota-home-expanded`. Source: `static/home_tiles.js`.
- **account labels**: `[account_labels]` in `~/.config/ai-quotas/config.toml` (`"me@example.com" = "main"`), merged with the older `AI_QUOTAS_ACCOUNT_LABELS_JSON` (the config file wins per login). The header chip shows the label; the full login is its tooltip. Stacks, the morning report and API tracking use the same label.
- **Show 5h quotas / Hide 5h quotas** toggles short-window lines in both day and night views. Hidden by default; shown lines are dim. The choice persists across reloads, themes, and date ranges. Collection and stored history are always retained, including Codex 5h when reported. Wide date ranges thin burn ticks and reset pills without overriding this choice.
- money markers: first reset = burn (−$ leftover); early reset within window = free (+$ of used% refilled). On the plot these are short pills (`+$42` / `-$45`); the full line (Lost unused / Gained free · series · leftover · tokens) is the hover tooltip. Nested scoped windows (Claude Fable / `weekly_scoped`) are drawn but **not** priced — only the billed total (Claude week / `weekly_all`) carries $
- reset credits: subtitle badge `1 reset · exp 12 Sep (8d)` while available; **Reset expired** / **Reset used** pills on the timeline (hover has the credit title and $); the y-axis never shows >100 %
- boosts: subtitle badge on the vendor panel while a temporary limit perk is active (`+50% through 13 Sep`); y-axis stays ≤ 100 %; history only, no money
- time-axis ticks/grid scale with the visible window (day labels on a week, week labels on a month), including after a free zoom
- denser grid + burn-density ticks under the curve (ticks keep going across holes ≤ 12h, same as the usage line). Tick spacing adapts separately per reset/gap segment, so collecting older history does not erase recent low-burn bars. Renderers thin closely spaced bars at wider time ranges.
- budget dotted line aims at 0 at the window's real end: reported deadline if still open, or the observed reset if the window already refilled early
- when collection started mid-window, a dotted **Estimated since last reset** line runs from 100% at (next reset − window length) to the first sample, with a vertical at that inferred start — approximate, not measured

Default `data_dir` is `~/.local/share/ai-quotas`; the default source is
`ai-quotas.sqlite3` there (override with `AI_QUOTAS_DATABASE` or
`AI_QUOTAS_DATA_DIR`). Explicit JSONL remains supported via `--samples`.

Page **source** ships in the wheel: `ai_quotas/plots/static/` (`plotly.html`, `uplot.html`, `index.html`, `time_axis.js`, `theme.js`, `panel_header.js`/`.css`, `live_refresh.js`, `range_nav.js`/`.css`). `generate_plots` writes the sample data to `panels.json` and the engine pages as **static shells**: byte-identical across regenerations, so a browser keeps them cached and only re-fetches the data. Plotly (`plotly-basic` 2.35.2, MIT) and uPlot (1.6.31, MIT) load from the local `vendor/` copy, deferred, with their license files beside the scripts. Panels are created after `panels.json` arrives, and only for vendors that have samples.

## Loading and refresh

- A direct `#subscriptions` visit paints the subscription snapshot before requesting the chart library and history. If the snapshot is unavailable or was generated for another shell version, the full data renders the tab.
- First paint is the header. Charts fill in when the library and `panels.json` have arrived; only configured vendors get a panel. Zero configured vendors → empty state. Panels fade in once.
- The dash serves everything `Cache-Control: no-cache` with `Last-Modified`: repeat visits revalidate and get `304` until a regeneration; the API is `no-store`. Clients that accept gzip get the `.gz` sibling written next to each shell and `panels.json` (≈ 40 KB instead of ≈ 290 KB).
- Open pages poll `meta.json` (200 bytes) every `poll_interval_s` and, when `generated_at` changes, fetch `panels.json` and redraw **in place**: uPlot `setData`, `Plotly.react`. Nothing reloads, so there is no flicker on a tick. Changed numbers in the panel header dip briefly; the header dot pulses. Under `prefers-reduced-motion` all motion is off.
- A hidden tab skips polls and catches up when it becomes visible. Plain `ai-quotas plot` output has no `meta.json`, so the page paints once and stops polling.
- `panels.json` carries `shell_version` (a hash of the page sources). A page whose sources were redeployed reloads itself once, deferred while a settings dialog is open.

Default landing (`ai-quotas dash --open`) is the **plot**, not the nav index: `http://127.0.0.1:8765/live.html`. Day/night in the header swaps Plotly ↔ uPlot (same % remaining series; not a second curve). `index` in that header opens the money/reset page.

## Where the dash lives

| Surface | How |
|---------|-----|
| Package | `ai-quotas plot` / `ai-quotas dash` writes `<data_dir>/plots/` (`live.html`, `03_plotly/`, `10_uplot/`, `00_INDEX.html`) |
| Local viewer | `ai-quotas dash --open` serves that directory on `127.0.0.1` only (default port 8765) |
| Optional copy | `AI_QUOTAS_AFTER_REGEN` / `--after-regen CMD` runs after each generation so you can rsync the plots dir to a static host. Not installed by the package. A copied `live.html` shows a stale bar past 2 h. |

## CLI

Run these from the cloned repo after [installation](../README.md#install); `make setup` includes the plot dependencies.

```bash
uv run ai-quotas plot                          # live samples path
uv run ai-quotas --samples path/to.jsonl plot  # explicit file (root flag)
uv run ai-quotas plot --out ./my-plots --open
uv run ai-quotas plot --money                  # also print $ report
uv run ai-quotas dash --open                   # generate + local server
```

## Live viewer (`dash`)

`ai-quotas dash` is the same generators as `plot`, plus a **local** stdlib HTTP server.

It is **not** a push stream. The loop is:

1. `generate_plots` into `--out` or `<data_dir>/plots`
2. serve that directory on `127.0.0.1` only (default port 8765)
3. poll the SQLite sample count/max-id change token every `--interval` seconds (default 15)
4. on change, regenerate in place; open pages see the new `generated_at` in `meta.json` on their next poll and redraw from the fresh `panels.json` without reloading (see *Loading and refresh*)
5. after every successful generation (the first one included): write `meta.json` (`generated_at` UTC, `stale_after_s`, `poll_interval_s`, `host`, `producer`), stamp the same `generated_at` into `live.html`, then run `AI_QUOTAS_AFTER_REGEN` / `--after-regen CMD` in a background thread — 60 s timeout, one run at a time (a fire during a running hook is skipped), failures logged (`hook fail rc=N` / `hook timeout`) and never fatal

```bash
uv run ai-quotas dash --open
uv run ai-quotas --samples path/to.jsonl dash --port 8765 --interval 15
uv run ai-quotas dash --engine plotly --out ./my-plots
```

`live.html` re-checks `meta.json` every minute and shows `plots generated DD MMM YYYY HH:MM · stale` once the stamp is older than 2 h — nothing is shown while fresh. A copied plots dir shows the same stale bar when the producer is off.

`--open` opens `http://127.0.0.1:<port>/live.html` (the plot; day/night remembers the last engine). Bind failure prints the error and exits 1 (no silent port hop unless you pass `--port 0`, which prints the chosen URL). Ctrl-C stops the server. Plot dependencies are included in `make setup`.

## Library

```python
from pathlib import Path
from ai_quotas import generate_plots, prepare_plots, is_reset, classify_money

df, resets, cutoff = prepare_plots()  # default SQLite database
result = generate_plots(out_dir=Path("/tmp/qplots"))
print(result["index"])
```

Core install stays **stdlib-only**. Plot stack is optional: `ai-quotas[plot]` → pandas, plotly.

## Example preview

Screenshot of the night dash (uPlot), using recorded samples. Same image as the README hero; this is a static preview.

![Quota remaining dashboard](examples/dash-night.png)

## Tokens and $ (labels / hover, not a second curve)

The y-axis stays **% remaining**. Session token/$ is harvested into SQLite `spend_turns` (`ai-quotas spend`) — a different grain.

1. Hover (Plotly + uPlot): remaining % · leftover $ (remaining% × window value) · leftover tokens when the current reset period can be calibrated ([TOKEN-GAUGE.md](TOKEN-GAUGE.md): tokens observed ÷ Δused%).
2. Reset pills on the canvas: `+$N` / `-$N` / `Reset expired` / `Reset used`. Hover tooltip: Lost unused (leftover remaining × window) / Gained free (used% refilled × window), period, tokens when calibrated (`~12k tok`).
3. **Layout → Token activity**: hidden by default, **Behind plot**, or **Separate strip**. These show recorded token totals per calendar day (including cached tokens when reported), filtered to the visible dates and scaled to the busiest visible day. Background bars align to dates on the time axis and use an independent hidden scale, capped at 22% of plot height; they never represent remaining-quota percentages. Hover shows the date and raw token total. Missing records do not prove zero usage. The archive table remains on `00_INDEX.html`.
4. **Show 5h quotas** reveals dim session lines (they recycle all day). **Hide 5h quotas** hides them again. This never changes sampling or stored history. Session windows are not priced.

Grok `cost_usd` is the TUI estimate. Claude/Codex subscription $ stays unknown; show tokens only. Uncalibrated leftover tokens are omitted, never invented.

## Money rules (short)

1. First reset on a series → **burn** (leftover remaining valued as lost $).
2. Reset before a full expected window since last burn → **free** (+$ of the **used% refilled**, not leftover remaining: 80% left → +20% of the window).
3. Reset after a full window → new **burn**.
4. Rolling 5h session windows are **not priced** (label only).
5. Nested scoped windows (Claude Fable) are **not priced** — they sit inside the weekly total. One pill per reset, on the billed total only.
6. Every **plan observation** on the same login is retained, including a single different reading. The display says **Plan change** only when the new plan holds for at least two distinct sample timestamps; an isolated reading and its return say **Plan reading**, with **unconfirmed** in the hover. Overlapping pills merge visually and retain every transition in the hover. Each login keeps its own history. Plan edges are not priced as resets or redeemed credits; points retain their own reported plan prices. A real deadline rollover on the same pair remains a separate reset.

## Saved page decisions (20 Oct 2026)

Each configured card has a header summary of remaining percentage and reset time, per displayed window. Missing windows and missing deadlines say unknown/not reported; old readings and overdue deadlines are labelled. Argon's observed cap stays separate from the Gemini allowance.

One status line shows the highest-priority issue; the **i** control opens all status details on click, tap or keyboard. Its tooltip contains the full reasons. Closing it returns to the same chart. Settings remain under the existing sliders control.

Page chat is off by default, with no owner URL or paths in portable output. A Mac owner can opt in using `AI_QUOTAS_PAGE_CHAT=1` plus `AI_QUOTAS_PAGE_CHAT_URL` (HTTPS), `AI_QUOTAS_PAGE_CHAT_CODE` and `AI_QUOTAS_PAGE_CHAT_DATA`. The dashboard installer forwards explicitly supplied values. No owner defaults are bundled. Regenerate `live.html` after changing the setting. Owner deployment and LaunchAgent changes require a separate release; they are not performed by this local implementation.

Subscription saves retain the server's saved configuration even if refreshing the chart fails. The form says **Saved. Plots could not refresh** and a subsequent edit uses the saved version, while concurrent edits still conflict.

Rates: Claude/Codex $200/mo · Grok $300/mo · Gemini $30/mo, pro-rated to window length.

## Sources-only policy

Filled dashboards are **generated at runtime** and live under the data dir (gitignored). This repo ships **templates** (`ai_quotas/plots/static/`) + generators + static README PNG examples, not live HTML trees with sample data.

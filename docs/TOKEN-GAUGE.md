# Token gauge — estimate absolute quota from measured spend

Plots use this for hover/reset leftover-token **labels** (not a second curve).

[Plots](PLOTS.md) · [All docs](../README.md#docs)

## Why

Vendors mostly expose **percent** only. Grok exposes `monthlyLimit=150000` +
`used` from the billing API — those are **opaque billing units** (`u`), not
verified LLM tokens. 150k "tokens"/month would be absurd for agent work; treat
as `u` until calibrated.

## Goal

For each (provider, window), estimate:

```
token_limit ≈ tokens_we_measured / (Δused_percent / 100)
leftover_tokens ≈ remaining_percent / 100 * token_limit
```

The dashboard uses the observed model and speed mix for each account. A change in cache use, model or speed can change how many tokens a full week delivers.

## Token counting modes

The Quotas page remembers the selector across day and night themes. The URL can override the saved preference with `?tokens=adjusted`, `raw`, `weighted` or `output`. Add `&utilization=1` to open the table directly.

| Mode | Count |
| --- | --- |
| Cache-adjusted (default) | Reported total minus cache reads |
| Raw | Reported total |
| Weighted | Cache-adjusted plus 5% of cache reads |
| Output only | Reported output |

The 5% weight is a comparison assumption. All modes use the same qualifying intervals. Each mode has its own tokens per point, variation and trust rating. Quota percentages and the billing audit remain independent. The terminal and daily image continue to use raw totals.

## Utilization

Weekly availability remains the default. Select **Utilization** or open an engine with `?utilization=1`. Expand a row for exact model counts, cache reads, output, dates and variation.

- **Used** sums positive harvested `spend_turns.total_tokens` between the first and last real readings in the trailing 30 days. For Gemini the interval begins no earlier than the current plan. The selector controls how cache reads count. Missing logs cannot establish zero use.
- **Quota** is the sum of net percentage points used within reset cycles times seven divided by elapsed days. For example, 250 points in 14 days gives 125%. Extra resets or using a week early can take this above 100%. Gaps can hide resets. Shared logins are omitted except Grok, whose meter includes everyone while token counts cover only harvested logs.
- **Full wk** projects the tokens measured during qualifying same-tier intervals to 100 quota points. Reset boundaries, gaps over 12 hours and drops of at least five points split intervals. Each needs at least five points of usage. The existing coverage and outlier checks still apply. Fable uses only Fable turns against its own meter. Its cap sits inside All.
- **Trust** describes the projection. Shared logins, a single interval, less than 25 points or over 40% variation give Low. High requires at least four intervals, at least 100 points and at most 20% variation. Other measured estimates get Medium. Variation is the burn-weighted coefficient of variation in tokens per point.

A node can record a rate change or long meter outage per account in `config.toml`. Both settings are optional and affect calibration only. Use timestamps with time zones. The excluded interval must exceed 12 hours so it divides the calibration segments.

```toml
[token_calibration.codex."example@example.com"]
since = 2026-01-01T00:00:00Z
exclude = [2026-01-10T00:00:00Z, 2026-01-11T00:00:00Z]
```

## Data sources (local, already on disk)

| provider | token accounting |
|----------|------------------|
| claude | `~/.claude/projects/**/*.jsonl` → `message.usage` (`input_tokens`, `output_tokens`, cache_*) |
| codex  | rollout/session jsonl usage blocks |
| grok   | per-turn session logs (not subscription quota) — sum for calibration |
| gemini | extra adapter; session logs if present (not in the public wheel) |

# Random custom emoji in quota reset alerts

Petr, 29 October 2026: “use the RANDOM custom emoji of that color every time.
And either COMPLETELY RANDOM, or A VERY LARGE POOL”.

Enabled in the existing sampler's configuration: a fresh uniform draw per reset
line from **483 custom emoji across 333 packs** — 163 green, 138 yellow, 182 red.
Every colour uses its whole pool. Independent draws may repeat by chance.

## What the person sees

The entry remains the existing Telegram quota-reset alert. Read the provider,
account, window and prior-period consumption; expand the quote for observation
details, then collapse it to return. The next alert chooses new random artwork
within the same consumption colour.

These after screenshots are **local browser previews at 390 × 844**, using the
production HTML formatter, synthetic readings, and real Telegram thumbnails.
The preview's “Next random example” button is a review aid, not a new bot button.
Native Telegram rendering of the new selection remains unverified until the
next genuine alert; no synthetic alert or unrelated message was sent.

| Step | Screenshot | Result inspected |
|---|---|---|
| Before | [Petr's supplied screenshot](../../output/playwright/random-reset-before.png) | Same heart repeats in each colour. |
| Open alert | [Collapsed](../../output/playwright/random-emoji-collapsed.png) | Three distinct custom assets; the quota text and colours remain visible. |
| Expand details | [Expanded](../../output/playwright/random-emoji-expanded.png) | Observation details are readable; no horizontal overflow. |
| Next alert | [Fresh selection](../../output/playwright/random-emoji-next.png) | Different assets, same colour bands; details start collapsed. |

[Interactive local preview](../../output/playwright/random-emoji-preview.html).

## Five frictions fixed

| Friction | Change and evidence |
|---|---|
| One fixed heart per colour | Fresh `secrets.choice` for each line; tests exercise separate draws. |
| A small rotation would still repeat constantly | 483 distinct IDs from 333 packs; tests require at least 128 per colour and no duplicate IDs. |
| Search labels can hide the wrong colour | Checked pixel hue and contact sheets, excluded text-recoloured assets, then removed 23 assets that changed dominant colour in sampled animation frames. |
| Custom emoji need their own Unicode fallback | Every ID and original fallback resolved through the existing bot's `getCustomEmojiStickers`; no invented IDs or fallback substitutions. |
| Random rerendering could make the receipt differ from delivery | Prepared each delivery batch once; an integration test checks exact receipt equality and no extra notification on rerun. |

## Verification and activation

- `uv run pytest`: **583 passed**. Existing weekly/monthly filtering, 5h suppression,
  account identity, 50/80% boundaries, retries and deduplication remain covered.
- Telegram-format check: `ok`, four visible lines with evidence folded.
- Built the wheel and read its catalogue back: 163 / 138 / 182 assets included.
- Browser: inspected collapsed, expanded and fresh-selection screenshots; the
  390px preview has no horizontal overflow and all three asset images loaded.
- Updated only the three emoji settings in `~/.config/ai-quotas/config.toml` to
  `"random"`; retained a backup next to that file. Fresh runtime import and
  configuration readback produce custom tags from all three colour pools.
- The existing `com.calmmage.ai-quotas-sample` job is loaded and starts from this
  canonical checkout. It reads the change on its next invocation; no extra job
  or dashboard restart is needed.

[Activation receipt](../../output/playwright/random-reset-emoji-activation.json),
[animation checks](../../output/playwright/reset-emoji-animation-checks.json),
[catalogue and API sources](../TELEGRAM-EMOJI.md).

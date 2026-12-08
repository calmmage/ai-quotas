# ai-quotas rework: status on 19 Oct 2026

Branch `rework-1019` in `/Users/petrlavrov/calm/.ai-worktrees/p-ai-quotas/rework-1019`. It is cut from main 216bd47 and is committed locally only: nothing is pushed or merged.

Deploy (merge into main, tests, dash restart, wait for the new build):

```sh
bash /Users/petrlavrov/calm/.ai-worktrees/p-ai-quotas/rework-1019/scripts/deploy-rework-1019.sh --dry-run
bash /Users/petrlavrov/calm/.ai-worktrees/p-ai-quotas/rework-1019/scripts/deploy-rework-1019.sh
```

The new build is live when `panels.json` → `shell_version` reads `7fb8d78a47f3` on both `http://127.0.0.1:8876/` and `http://home/quotas/`. Today both still serve `19a489de564d`, which is main 216bd47.

## Asks

Every quote below was checked with `origins.py verify` and returned OK.

| # | Petr's words | Source · date | Status | Evidence |
|---|---|---|---|---|
| 1 | «where is our ai-quotas sourcing the reset date from? … Do we have an access to the actual projected reset date? Can we extract that automatically?» | `grok:…%2FUsers%2Fpetrlavrov%2Fcalm/prompt_history.jsonl#L142` (session e929e5a4) · 19 Oct 02:58 MSK | Answered; nothing to build | See "Answer to (a)" below |
| 2 | «If the reset was scheduled at X, and we have gap in data and only have new 100% point at point Y - STILL ASSUME IT WAS RESET ON X!! (up to 4-6 days, of course)» | same line | Ready in rework-1019 (4af9e55) | `ROLLOVER_SKEW` in `_budget_cap_start`. Test `test_budget_after_gap_starts_at_scheduled_reset_despite_deadline_jitter`. In the local preview the Claude 20x budget starts Thu 15 08:00 at 100; live starts it Sat 17 |
| 3 | «if we know that the previous reset date was targetting day X, why the heck is the dotted line only starts on the new data point Y?!» | same line | Ready (4af9e55) | Same fix as #2 |
| 4 | «The 'free limit reset' data - where are we getting that from? The reset on main account was already used, why does the ai-quotas still showing it?» | same line | Ready (4af9e55 + c682863) | Source: Claude's usage API does not list reset credits. The adapter re-emitted a known client-banner grant («extra reset to explore Opus 5.5, expires Oct 22») until it expired. `retire_redeemed` now marks it consumed from the first mid-week refill: main on 4 Oct 19:48 (97%→0%, deadline 8 Oct); calmmage.shared on 13 Oct 15:09 (38%→0%). The card reads «0 resets available · Already used»; live shows «1 reset available · Expires 23 Oct» |
| 5 | «The grok bot quota == grok quota, so remove it from the list as separate entity please» | same line | Ready (4af9e55) | Grok Bot is no longer sampled and old `grok-bot` rows are ignored. The panel is gone in the preview; live still shows «Grok Bot» |
| 6 | «Gemini doesn't show argon / pro quota (or is it total?) - that's the most important one» | same line | Part live, rest ready | Live since 17 Oct: the Argon STOP line on Gemini Pro (msuorange). In rework: an «Argon week» series on that panel, «Argon · not measured» on the other three Gemini panels, and the line shortened to «Argon · STOP · cap reached · Resets in …» with details in the tooltip |
| 7 | «Gemini itself is used at 0.... Did you even check the model list?» | `history:/Users/petrlavrov/.claude/history.jsonl#L9692` · 17 Oct 08:06 | Live | 216bd47 is main, and main's marker equals live's (19a489de564d). The dash restarted 17 Oct 12:24. `integrations/agy-gemini.patch` is applied to `private/ai-quotas-extra/agy.py` (it reverse-applies cleanly) |
| 8 | «So... How can we make a reliable way of tracking the remaining usage with multi-account setup?» | `grok:…p-ai-quotas/prompt_history.jsonl#L4` (session 2170651e) · 17 Oct 00:01 MSK | Code ready; server step open | #9–#11 |
| 9 | «Maybe do a cloud docker instance that polls each account in a separate small container, without reliance on a local client?» | same file `#L5` | Code ready (97eaec4); not deployed | `deploy/docker/`, one sampler per login. Running it on hetzner waits on Petr's `p-launchpad/deploy/ai-quotas-samplers.sh` and five browser sign-ins |
| 10 | «cloud-based samplers authenticate them once and they will then maintain the authenticated login and token refresh on their own. … If the cloud measurements fail for any reason, at least have the local ones once active.» | `claude:…/81ecc645-….jsonl#L17` · 17 Oct 00:04 MSK | Code ready (97eaec4, b5444d2) | `ai-quotas login`, owned logins that refresh themselves, and an owned/borrowed merge so either side can carry the series alone. Tests in `tests/test_owned_samplers.py` |
| 11 | «This is a public product. Hence, ideally, both options should be viable … Please just make it work reliably and isolated enough). Add config for these things.» | same chat `#L404` · 17 Oct 01:40 MSK | Code ready (97eaec4) | `docs/SAMPLERS.md` covers three setups (one machine, server samplers, server hub) plus launchd/systemd/cron/Docker and the config |

Found on the journey walk and fixed in c682863:
- The check on calmmage.shared said «Checked · week 43% remaining», but that was petr.b.lavrov's week.
- A stale panel did not say why, and its fix command was generic.
- The Argon line wrapped to three lines.
- The used reset read «No spare quota resets».
- On phones the legend covered the plot.

Journey report with «было → стало» screenshots, all taken from local screens: https://claude.ai/artifact/37QsDSEuwFsTU1TDA3MYFf. The capture scripts are in `/Users/petrlavrov/calm/.ai-worktrees/p-ai-quotas/rework-1019-journey/`.

## Answer to (a)

The reset date comes from the vendor and is not estimated:
- **Claude:** `api.anthropic.com/api/oauth/usage` returns `resets_at` for each window. For the main week that is 22 Oct 08:00 UTC, which is Thu 11:00 MSK, the same moment Claude's UI shows. That field is the projected reset date, and it is read on every sample.
- **The client's «Limit resets» list:** the extra resets granted are not in that API. That is why #4 needed the banner rule.
- **The estimated part:** only the budget line, which runs from the last reset to the next one. #2–#3 fix where it starts after a gap.

## What changes on the page after the deploy

- **A failed probe no longer blanks a panel.** The last good reading stays until it is 90 minutes old (`FALLBACK_OK`). Rows from different samplers within 45 minutes count as the same round.
- **Stale panels say why.** Example: «Data stale · login expired 17 Oct · last sample …». «Copy fix command» carries the actual error and the sampler-login command.

## Not code, needs Petr

- **calmmage.shared (Claude):** stale since 17 Oct 08:01. The «stored token for this login expired 17 Oct 2026 04:14 UTC; not refreshing (rotation would log Orca out)». Use that login once in Orca, or make a sampler login: `make -C /Users/petrlavrov/calm/projects/p-ai-quotas login PROVIDER=claude NAME=shared`.
- **Cloud samplers:** `bash /Users/petrlavrov/calm/projects/p-launchpad/deploy/ai-quotas-samplers.sh` (five browser sign-ins). The file exists, dated 17 Oct.
- **Launchpad registry:** `registry/services.json` rows `automation-ai-quotas-dash` and `-sample` still point at `~/calmmage/slow/...` paths. Reported only; not changed here.

## Unverified

- Real owned-login flows against vendor token endpoints. Tests mock them.
- The live deploy itself. The script was tested on scratch clones and dry-run against real main.
- Whether the 4 Oct refill on main was this Opus 5.5 grant or another reset. Petr's words confirm a reset was used; the date is inferred from the data.

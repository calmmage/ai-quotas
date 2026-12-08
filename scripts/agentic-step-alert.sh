#!/usr/bin/env bash
# Weekly agentic_step burn check.
# Exit 0 = ok · 1 = substantial (telegram sent if creds resolve) · 2 = check error.
#
# Telegram path (same as daily-plots-bot / calmlib service bot):
#   resolve CALMMAGE_SERVICE_BOT_TOKEN_PROD + CALMMAGE_SERVICE_BOT_CHAT_ID
#   via Engine Keys, then Lev's card through tg_kit.deliver (rich → HTML → plain).
# Healthchecks is a dead-man's switch (alerts when THIS job does not run).
# Optional: set CALMMAGE_HEALTHCHECKS_PING_KEY and the check slug
# AI_QUOTAS_AGENTIC_STEP_HC_SLUG to ping success/fail after the verdict.
set -u

REPO="$(cd "$(dirname "$0")/.." && pwd)"
TOKEN_KEY="${AGENTIC_STEP_ALERT_TOKEN_KEY:-CALMMAGE_SERVICE_BOT_TOKEN_PROD}"
CHAT_KEY="${AGENTIC_STEP_ALERT_CHAT_KEY:-CALMMAGE_SERVICE_BOT_CHAT_ID}"
CHAT_KEY_FALLBACK="CALMMAGE_TELEGRAM_MY_CHAT_ID"
SINCE="${AGENTIC_STEP_CHECK_SINCE:-7d}"
LOG_DIR="${AI_QUOTAS_DATA_DIR:-$HOME/.local/share/ai-quotas}"
mkdir -p "$LOG_DIR"

if command -v uv >/dev/null 2>&1 && [[ -f "$REPO/pyproject.toml" ]]; then
  AQ=(uv --directory "$REPO" run ai-quotas)
else
  AQ=(python3 -m ai_quotas)
fi

# Fresh harvest so the join is not a week stale. Fail-open.
"${AQ[@]}" spend --max-seconds 90 --json >/dev/null || true

verdict="$("${AQ[@]}" agentic-step-check --since "$SINCE")"
rc=$?
printf '%s\n' "$verdict"

send_telegram() {
  # Lev's card (tg_kit, write:telegram-formatting): bold title, one line, the rest in a named fold.
  AGENTIC_STEP_VERDICT="$1" AGENTIC_STEP_SINCE="$SINCE" \
  "$HOME/calm/projects/p-engine/.venv/bin/python" - "$REPO" "$TOKEN_KEY" "$CHAT_KEY" "$CHAT_KEY_FALLBACK" <<'PYKEYS'
import html, json, os, runpy, sys
from pathlib import Path
import tg_kit
bridge = runpy.run_path(str(Path(sys.argv[1]) / "ai_quotas/keys_bridge.py"))
resolve = bridge["resolve"]
token = resolve(sys.argv[2])
chat = resolve(sys.argv[3]) or resolve(sys.argv[4])
if not token or not chat:
    sys.exit("agentic-step-alert: credential unavailable")
d = json.loads(os.environ["AGENTIC_STEP_VERDICT"])
since = os.environ["AGENTIC_STEP_SINCE"]
tokens, usd = d.get("total_tokens") or 0, d.get("cost_usd")
line = " · ".join(x for x in (f"{tokens / 1e6:.1f}M tokens",
                              f"{usd:.2f} USD" if isinstance(usd, (int, float)) else "") if x)
why = "<br>".join(html.escape(r) for r in d.get("reasons") or [])
card = (f"<p><b>{{fire}} agentic_step burn high · {html.escape(since)}</b></p><p>{line}</p>"
        f"<details><summary>thresholds and command</summary><p>{why}</p>"
        f"<p><code>ai-quotas spend --agentic-step --since {html.escape(since)}</code></p></details>")
res = tg_kit.deliver(tg_kit.http_api(token, timeout=30), int(chat), card, auto_icons=False)
if not res.get("ok"):
    print(f"agentic-step-alert: telegram {res.get('description') or 'send not ok'}", file=sys.stderr)
    raise SystemExit(2)
print("agentic-step-alert: telegram sent")
PYKEYS
}

hc_ping() {
  local suffix="$1"
  local key="${CALMMAGE_HEALTHCHECKS_PING_KEY:-}"
  local base="${CALMMAGE_HEALTHCHECKS_BASE_URL:-https://healthchecks.calmmage.com}"
  local slug="${AI_QUOTAS_AGENTIC_STEP_HC_SLUG:-}"
  if [[ -z "$key" || -z "$slug" ]]; then
    return 0
  fi
  curl -fsS --max-time 15 "${base%/}/ping/${key}/${slug}${suffix}" >/dev/null || \
    echo "agentic-step-alert: healthchecks ping failed (slug=$slug)" >&2
}

if [[ "$rc" -eq 1 ]]; then
  send_telegram "$verdict" || echo "agentic-step-alert: telegram delivery failed" >&2
  hc_ping "/fail"
else
  hc_ping ""
fi

exit "$rc"

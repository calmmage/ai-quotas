"""Helpers for targeting the real Chrome process and closing marked reset-check tabs."""
from __future__ import annotations

import subprocess

CHROME_APP_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

_CLOSE_MARKED_JXA = r"""
function run([pidStr, marker]) {
    const app = Application(Number(pidStr));
    if (!app.running()) return "0";
    let closed = 0;
    for (const win of app.windows()) {
        const tabs = win.tabs();
        for (let i = tabs.length - 1; i >= 0; i--) {
            let url = "";
            try { url = String(tabs[i].url() || ""); } catch (_) { continue; }
            if (url.includes(marker)) {
                try { tabs[i].close(); closed += 1; } catch (_) {}
            }
        }
    }
    return String(closed);
}
"""


def parse_real_chrome_pid(ps_output: str) -> int | None:
    """Return the main Chrome PID from `ps -ax -o pid=,command=`, skipping sidecars."""
    for raw in ps_output.splitlines():
        line = raw.strip()
        if not line or CHROME_APP_BIN not in line:
            continue
        if "--type=" in line or "--user-data-dir=" in line:
            continue
        pid_tok = line.split(None, 1)[0]
        if pid_tok.isdigit():
            return int(pid_tok)
    return None


def real_chrome_pid() -> int | None:
    """Find the PID of Petr's real Google Chrome (excluding --user-data-dir sidecars)."""
    try:
        proc = subprocess.run(
            ["/bin/ps", "-ax", "-o", "pid=,command="],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_real_chrome_pid(proc.stdout) if proc.returncode == 0 else None


def close_marked_tabs(marker: str) -> int:
    """Close only Chrome tabs whose URL carries `marker` in the real Chrome process."""
    if not marker:
        return 0
    pid = real_chrome_pid()
    if pid is None:
        return 0
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-", str(pid), marker],
            input=_CLOSE_MARKED_JXA, capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    out = proc.stdout.strip()
    return int(out) if proc.returncode == 0 and out.isdigit() else 0


def build_chrome_reset_prompt(org: str, marker: str) -> str:
    """Build the `claude --chrome` prompt with marker URLs and mandatory tab cleanup."""
    return (
        "Use claude-in-chrome tools ONLY. "
        "1. Call list_connected_browsers first. If multiple browsers are connected, "
        "select one with isLocal true using select_browser (NEVER call switch_browser). "
        "2. Call tabs_context_mcp with createIfEmpty: true and remember the tabId. "
        f"3. Navigate that tab to 'https://claude.ai/api/organizations#{marker}' and call get_page_text. "
        f"4. If that array contains the organization UUID {org}, navigate the tab to "
        f"'https://claude.ai/api/organizations/{org}/usage?cedar_ember=1&skip_spend=1#{marker}' "
        "and call get_page_text. If cedar_ember has boolean eligible and a grants array, "
        f"prepare JSON with organization='{org}' and usage=<the cedar_ember object>. "
        "Otherwise, once the organization UUID has been verified, navigate to "
        f"'https://claude.ai/settings/usage#{marker}' and read the visible Limit resets section "
        f"into JSON with organization='{org}' and visible={{total, groups}} "
        "(total = displayed number available; each group has title 'Weekly reset' or 'Fable reset', "
        "count, and expires_at as ISO 8601 with time zone; never click Reset or infer zero; "
        "if unavailable, prepare {{}}). "
        "5. MANDATORY BEFORE REPLYING ON EVERY PATH (success, org mismatch, or {{}}): "
        "call tabs_close_mcp for every tabId in your MCP tab group so the 'Claude' tab group "
        "auto-removes, then reply ONLY with the JSON."
    )

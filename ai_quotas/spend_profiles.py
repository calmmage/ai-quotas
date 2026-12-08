"""Profile-aware spend discovery across local homes, extra roots, and AGY logs.

Discovers per-account session roots across default CLI homes, ``~/.<p>-profiles/*``,
Orca managed account dirs, and optional ``[spend] extra_roots`` configured in
``~/.config/ai-quotas/config.toml`` (e.g. synced multi-machine chat mirrors).
Also parses Antigravity CLI ``transcript.jsonl`` step token usage. Stdlib-only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_quotas import config
from ai_quotas.accounts import normalize_account, pinned_account
from ai_quotas.adapters import claude as claude_adapter
from ai_quotas.adapters import codex as codex_adapter
from ai_quotas.core import parse_ts
from ai_quotas.token_pricing import score_turn


@dataclass(frozen=True)
class SpendSource:
    """One directory of session logs attributed to ``(provider, account, node)``."""

    provider: str
    root: Path
    pattern: str
    account: str | None
    node: str = "local"


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _iso(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    dt = parse_ts(value.strip())
    return dt.isoformat(timespec="seconds") if dt else value.strip()


def _claude_default_email(base: Path) -> str | None:
    """Resolve email for ``~/.claude`` from ``~/.claude.json`` or config pin."""
    found = claude_adapter.home_email(base)
    if found:
        return found
    sibling = base.parent / ".claude.json"
    if sibling.is_file():
        try:
            raw = json.loads(sibling.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            raw = None
        if isinstance(raw, dict):
            oauth = raw.get("oauthAccount")
            if isinstance(oauth, dict):
                found = normalize_account(oauth.get("emailAddress") or oauth.get("email"))
                if found:
                    return found
    return pinned_account("claude")


def _label_email_map() -> dict[str, str]:
    """Reverse ``[account_labels]`` plus email local-parts for slug matching."""
    out: dict[str, str] = {}
    for email, label in config.account_labels().items():
        norm = normalize_account(email)
        if not norm:
            continue
        out[label.strip().lower()] = norm
        out[norm.split("@", 1)[0]] = norm
    return out


def _configured_profile_email(provider: str, slug: str) -> str | None:
    """Lookup ``[spend.profile_accounts.<provider>]`` override by profile slug."""
    table = config.section("spend").get("profile_accounts")
    if not isinstance(table, dict):
        return None
    prov_map = table.get(provider)
    if not isinstance(prov_map, dict):
        return None
    for key in (slug, slug.removesuffix("-raw")):
        found = normalize_account(prov_map.get(key))
        if found:
            return found
    return None


def _resolve_slug_email(
    provider: str,
    slug: str,
    local_map: dict[tuple[str, str], str],
    labels: dict[str, str],
) -> str | None:
    clean = slug.strip().lower()
    base = clean.removesuffix("-raw")
    for candidate in (
        _configured_profile_email(provider, clean),
        local_map.get((provider, clean)),
        local_map.get((provider, base)),
        labels.get(clean),
        labels.get(base),
    ):
        if candidate:
            return candidate
    if clean in {"default", "raw", "meta"}:
        return local_map.get((provider, "default")) or pinned_account(provider)
    return None


def _scan_base_home(
    base: Path,
    *,
    node: str,
    providers: tuple[str, ...],
    local_map: dict[tuple[str, str], str],
    labels: dict[str, str],
) -> list[SpendSource]:
    out: list[SpendSource] = []
    if "grok" in providers:
        grok_dir = base / ".grok" / "sessions"
        if grok_dir.is_dir():
            acct = _resolve_slug_email("grok", "default", local_map, labels)
            out.append(SpendSource("grok", grok_dir, "updates.jsonl", acct, node))
    if "claude" in providers:
        out.extend(_scan_claude_base(base, node, local_map, labels))
    if "codex" in providers:
        out.extend(_scan_codex_base(base, node, local_map, labels))
    if "agy" in providers:
        out.extend(_scan_agy_base(base, node, local_map, labels))
    return out


def _scan_claude_base(
    base: Path,
    node: str,
    local_map: dict[tuple[str, str], str],
    labels: dict[str, str],
) -> list[SpendSource]:
    out: list[SpendSource] = []
    default_home = base / ".claude"
    if (default_home / "projects").is_dir():
        acct = (
            _claude_default_email(default_home)
            if node == "local"
            else _resolve_slug_email("claude", "default", local_map, labels)
        )
        if acct and node == "local":
            local_map[("claude", "default")] = acct
        out.append(SpendSource("claude", default_home / "projects", "*.jsonl", acct, node))
    profiles = base / ".claude-profiles"
    if profiles.is_dir():
        for child in sorted(profiles.iterdir()):
            if not child.is_dir() or not (child / "projects").is_dir():
                continue
            slug = child.name.lower()
            acct = claude_adapter.home_email(child) or _resolve_slug_email(
                "claude", slug, local_map, labels
            )
            if acct and node == "local":
                local_map[("claude", slug)] = acct
            out.append(SpendSource("claude", child / "projects", "*.jsonl", acct, node))
    if node == "local":
        orca = base / "Library" / "Application Support" / "orca" / "claude-accounts"
        if orca.is_dir():
            for auth in sorted(orca.glob("*/auth")):
                if (auth / "projects").is_dir():
                    acct = claude_adapter.home_email(auth)
                    out.append(SpendSource("claude", auth / "projects", "*.jsonl", acct, node))
    return out


def _scan_codex_base(
    base: Path,
    node: str,
    local_map: dict[tuple[str, str], str],
    labels: dict[str, str],
) -> list[SpendSource]:
    out: list[SpendSource] = []
    default_home = base / ".codex"
    if (default_home / "sessions").is_dir():
        acct = codex_adapter.home_email(default_home) or _resolve_slug_email(
            "codex", "default", local_map, labels
        )
        if acct and node == "local":
            local_map[("codex", "default")] = acct
        out.append(SpendSource("codex", default_home / "sessions", "rollout-*.jsonl", acct, node))
    profiles = base / ".codex-profiles"
    if profiles.is_dir():
        for child in sorted(profiles.iterdir()):
            if not child.is_dir() or not (child / "sessions").is_dir():
                continue
            slug = child.name.lower()
            acct = codex_adapter.home_email(child) or _resolve_slug_email(
                "codex", slug, local_map, labels
            )
            if acct and node == "local":
                local_map[("codex", slug)] = acct
            out.append(SpendSource("codex", child / "sessions", "rollout-*.jsonl", acct, node))
    if node == "local":
        orca = base / "Library" / "Application Support" / "orca" / "codex-accounts"
        if orca.is_dir():
            for home in sorted(orca.glob("*/home")):
                if (home / "sessions").is_dir():
                    acct = codex_adapter.home_email(home)
                    out.append(SpendSource("codex", home / "sessions", "rollout-*.jsonl", acct, node))
    return out


def _scan_agy_base(
    base: Path,
    node: str,
    local_map: dict[tuple[str, str], str],
    labels: dict[str, str],
) -> list[SpendSource]:
    out: list[SpendSource] = []
    default_brain = base / ".gemini" / "antigravity-cli" / "brain"
    if default_brain.is_dir():
        acct = _resolve_slug_email("agy", "default", local_map, labels)
        if acct and node == "local":
            local_map[("agy", "default")] = acct
        out.append(SpendSource("agy", default_brain, "transcript.jsonl", acct, node))
    profiles = base / ".agy-profiles"
    if profiles.is_dir():
        for child in sorted(profiles.iterdir()):
            brain = child / ".gemini" / "antigravity-cli" / "brain"
            if not brain.is_dir():
                continue
            slug = child.name.lower()
            acct = _resolve_slug_email("agy", slug, local_map, labels)
            if acct and node == "local":
                local_map[("agy", slug)] = acct
            out.append(SpendSource("agy", brain, "transcript.jsonl", acct, node))
    return out


def discover_sources(
    *,
    home: Path | None = None,
    providers: tuple[str, ...] = ("grok", "claude", "codex", "agy"),
    include_extra_roots: bool = True,
) -> list[SpendSource]:
    """Discover all local profile homes plus configured ``[spend] extra_roots``."""
    base = (home or Path.home()).expanduser()
    local_map: dict[tuple[str, str], str] = {}
    labels = _label_email_map()
    sources = _scan_base_home(
        base, node="local", providers=providers, local_map=local_map, labels=labels
    )
    if include_extra_roots:
        extras = config.section("spend").get("extra_roots")
        if isinstance(extras, list):
            for raw in extras:
                if not isinstance(raw, str) or not raw.strip():
                    continue
                extra_base = Path(raw).expanduser()
                if not extra_base.is_dir():
                    continue
                sources.extend(
                    _scan_base_home(
                        extra_base,
                        node=extra_base.name,
                        providers=providers,
                        local_map=local_map,
                        labels=labels,
                    )
                )
    return sources


def is_agy_excluded_model(model: str | None) -> bool:
    """Exclude Antigravity's Claude and GPT models from spend tracking."""
    low = (model or "").strip().lower()
    return bool(low) and "gemini" not in low and any(
        tok in low for tok in ("claude", "gpt", "opus", "sonnet")
    )


def parse_agy_transcript(
    path: Path,
    session_id: str,
    *,
    account: str | None = None,
    node: str = "local",
) -> list[dict[str, Any]]:
    """Parse Antigravity CLI ``transcript.jsonl`` step token counters."""
    rows: list[dict[str, Any]] = []
    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return rows
    with fh:
        for idx, line in enumerate(fh):
            if '"input_tokens"' not in line and '"output_tokens"' not in line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            uncached_in = _int(obj.get("input_tokens"))
            cached = _int(obj.get("cache_read_tokens"))
            out_tok = _int(obj.get("output_tokens"))
            total = uncached_in + cached + out_tok
            if total <= 0:
                continue
            model = obj.get("model") if isinstance(obj.get("model"), str) else None
            if is_agy_excluded_model(model):
                continue
            val = score_turn(
                "agy",
                model,
                uncached_in=uncached_in,
                cached_in=cached,
                output=out_tok,
            )
            step = obj.get("step_index")
            turn_id = f"step-{step}" if step is not None else f"line-{idx}"
            rows.append(
                {
                    "kind": "turn",
                    "provider": "agy",
                    "account": account,
                    "node": node,
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "ts": _iso(obj.get("created_at")),
                    "input_tokens": uncached_in,
                    "uncached_input_tokens": uncached_in,
                    "cache_write_tokens": 0,
                    "cached_tokens": cached,
                    "output_tokens": out_tok,
                    "reasoning_tokens": None,
                    "total_tokens": total,
                    "model_calls": 1,
                    "api_ms": None,
                    "cost_usd": None,
                    "api_equiv_usd": val.api_equiv_usd,
                    "flagship_equiv_tokens": val.flagship_equiv_tokens,
                    "model": model,
                    "source": "agy/transcript.jsonl#step",
                }
            )
    return rows

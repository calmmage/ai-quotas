"""Offline unit tests for model API pricing & flagship-token normalization."""

from __future__ import annotations

from pathlib import Path

from ai_quotas import config
from ai_quotas.token_pricing import flagship_unit_for, rates_for, score_turn


def test_claude_opus_sonnet_haiku_cache_valuation():
    opus = score_turn(
        "claude",
        "claude-opus-4-6",
        uncached_in=100_000,
        cache_write_5m=200_000,
        cache_write_1h=100_000,
        cached_in=1_000_000,
        output=50_000,
    )
    # 0.1*5 + 0.2*6.25 + 0.1*10 + 1.0*0.5 + 0.05*25 = 0.5 + 1.25 + 1.0 + 0.5 + 1.25 = 4.50
    assert abs(opus.api_equiv_usd - 4.50) < 1e-6
    assert opus.flagship_unit == "Opus-eq"
    # $4.50 / ($5 / 1M) = 900,000 Opus-eq tokens
    assert opus.flagship_equiv_tokens == 900_000

    sonnet = score_turn("claude", "claude-sonnet-4-6", uncached_in=1_000_000, output=0)
    haiku = score_turn("claude", "claude-haiku-4-5", uncached_in=1_000_000, output=0)
    assert sonnet.api_equiv_usd > haiku.api_equiv_usd
    assert sonnet.flagship_equiv_tokens == 600_000


def test_codex_grok_and_agy_valuation():
    codex = score_turn(
        "codex",
        "gpt-5.4",
        uncached_in=500_000,
        cached_in=1_000_000,
        output=100_000,
    )
    # 0.5*2.5 + 1.0*0.25 + 0.1*15.0 = 1.25 + 0.25 + 1.50 = 3.00
    assert abs(codex.api_equiv_usd - 3.00) < 1e-6
    assert codex.flagship_unit == "Sol-eq"
    assert codex.flagship_equiv_tokens == 1_200_000

    grok_native = score_turn("grok", "grok-4", uncached_in=10_000, native_cost_usd=1.20)
    assert abs(grok_native.api_equiv_usd - 1.20) < 1e-6
    assert grok_native.flagship_unit == "Grok-eq"
    # $1.20 / ($2.00 / 1M) = 600,000 Grok-eq tokens
    assert grok_native.flagship_equiv_tokens == 600_000

    grok_fallback = score_turn("grok", "grok-4", uncached_in=1_000_000)
    assert abs(grok_fallback.api_equiv_usd - 2.00) < 1e-6

    agy = score_turn("agy", "gemini-2.5-pro", uncached_in=1_000_000, output=100_000)
    # 1.0*2.00 + 0.1*12.0 = 3.20
    assert abs(agy.api_equiv_usd - 3.20) < 1e-6
    assert agy.flagship_unit == "Gemini-Pro-eq"
    assert flagship_unit_for("gemini") == "Gemini-Pro-eq"


def test_config_token_pricing_override(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[token_pricing."custom-model"]\nuncached_in = 8.0\noutput = 32.0\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("AI_QUOTAS_CONFIG", str(cfg))
    config._cache = None
    r = rates_for("claude", "custom-model-v1")
    assert r.uncached_in == 8.0
    assert r.output == 32.0

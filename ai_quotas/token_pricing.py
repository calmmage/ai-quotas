"""API list-rate token normalization into API-$ equivalent and flagship tokens.

Raw token totals are ~90–96% prompt-cache reads and mix fast/cheap models with
flagship models. Weighting uncached input, cache writes (5m vs 1h), cache reads,
and output tokens by per-model API list rates yields:

- ``api_equiv_usd``: API dollar equivalent for the turn (or native ``cost_usd``
  when reported by the vendor, e.g. Grok ``costUsdTicks``).
- ``flagship_equiv_tokens``: ``api_equiv_usd / flagship_uncached_input_rate``,
  providing a provider-native flagship token unit (``Opus-eq``, ``Sol-eq``,
  ``Grok-eq``, ``Gemini-Pro-eq``).

Rates can be overridden under ``[token_pricing.<model_pattern>]`` in
``~/.config/ai-quotas/config.toml``. Stdlib-only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ai_quotas import config


@dataclass(frozen=True)
class ModelRates:
    """USD per 1,000,000 tokens for each token class."""

    uncached_in: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float


@dataclass(frozen=True)
class TurnValuation:
    """Normalized value of one harvested agent turn."""

    api_equiv_usd: float
    flagship_equiv_tokens: int
    flagship_unit: str


# (flagship_unit_label, flagship_uncached_input_usd_per_1m)
_PROVIDER_FLAGSHIP: dict[str, tuple[str, float]] = {
    "claude": ("Opus-eq", 5.0),
    "codex": ("Sol-eq", 2.5),
    "grok": ("Grok-eq", 2.0),
    "agy": ("Gemini-Pro-eq", 2.0),
    "gemini": ("Gemini-Pro-eq", 2.0),
}

# Ordered (substring_pattern, ModelRates) per provider; last entry is provider default.
_DEFAULT_RATES: dict[str, tuple[tuple[str, ModelRates], ...]] = {
    "claude": (
        ("opus", ModelRates(5.0, 6.25, 10.0, 0.50, 25.0)),
        ("haiku", ModelRates(1.0, 1.25, 2.0, 0.10, 5.0)),
        ("fable", ModelRates(3.0, 3.75, 6.0, 0.30, 15.0)),
        ("sonnet", ModelRates(3.0, 3.75, 6.0, 0.30, 15.0)),
        ("", ModelRates(3.0, 3.75, 6.0, 0.30, 15.0)),
    ),
    "codex": (
        ("astra", ModelRates(0.5, 0.5, 0.5, 0.05, 3.0)),
        ("mini", ModelRates(0.5, 0.5, 0.5, 0.05, 3.0)),
        ("sol", ModelRates(2.5, 2.5, 2.5, 0.25, 15.0)),
        ("", ModelRates(2.5, 2.5, 2.5, 0.25, 15.0)),
    ),
    "grok": (
        ("fast", ModelRates(0.5, 0.5, 0.5, 0.05, 2.0)),
        ("", ModelRates(2.0, 2.0, 2.0, 0.20, 8.0)),
    ),
    "agy": (
        ("neon", ModelRates(0.5, 0.5, 0.5, 0.05, 3.0)),
        ("flash", ModelRates(0.5, 0.5, 0.5, 0.05, 3.0)),
        ("carbon", ModelRates(2.0, 2.0, 2.0, 0.20, 12.0)),
        ("hydrogen", ModelRates(2.0, 2.0, 2.0, 0.20, 12.0)),
        ("pro", ModelRates(2.0, 2.0, 2.0, 0.20, 12.0)),
        ("", ModelRates(2.0, 2.0, 2.0, 0.20, 12.0)),
    ),
}
_DEFAULT_RATES["gemini"] = _DEFAULT_RATES["agy"]

_FALLBACK_RATES = ModelRates(2.0, 2.0, 2.0, 0.20, 10.0)


def canonical_provider(provider: str | None) -> str:
    p = str(provider or "").strip().lower()
    if p in {"antigravity", "google"}:
        return "agy"
    return p


def flagship_meta(provider: str | None) -> tuple[str, float]:
    """Return ``(unit_label, flagship_uncached_in_per_1m)``."""
    return _PROVIDER_FLAGSHIP.get(canonical_provider(provider), ("Flagship-eq", 2.0))


def flagship_unit_for(provider: str | None) -> str:
    return flagship_meta(provider)[0]


def _rate_from_override(raw: dict[str, Any], base: ModelRates) -> ModelRates:
    def _pick(key: str, default: float) -> float:
        val = raw.get(key)
        return float(val) if isinstance(val, (int, float)) and val >= 0 else default

    uncached = _pick("uncached_in", base.uncached_in)
    return ModelRates(
        uncached_in=uncached,
        cache_write_5m=_pick("cache_write_5m", base.cache_write_5m),
        cache_write_1h=_pick("cache_write_1h", base.cache_write_1h),
        cache_read=_pick("cache_read", base.cache_read),
        output=_pick("output", base.output),
    )


def rates_for(provider: str | None, model: str | None) -> ModelRates:
    """Resolve USD/1M-token rates for ``(provider, model)`` with config overrides."""
    prov = canonical_provider(provider)
    model_key = str(model or "").strip().lower()
    base = _FALLBACK_RATES
    for pattern, candidate in _DEFAULT_RATES.get(prov, ()):
        if not pattern or pattern in model_key:
            base = candidate
            break
    overrides = config.section("token_pricing")
    if isinstance(overrides, dict) and overrides:
        for pat, raw in overrides.items():
            if not isinstance(raw, dict):
                continue
            key = str(pat).strip().lower()
            if key and (key in (model_key, prov) or key in model_key):
                return _rate_from_override(raw, base)
    return base


def score_turn(
    provider: str | None,
    model: str | None,
    *,
    uncached_in: int = 0,
    cache_write_5m: int = 0,
    cache_write_1h: int = 0,
    cached_in: int = 0,
    output: int = 0,
    native_cost_usd: float | None = None,
) -> TurnValuation:
    """Score one turn into ``api_equiv_usd`` and ``flagship_equiv_tokens``."""
    unit, flagship_in = flagship_meta(provider)
    if native_cost_usd is not None and native_cost_usd > 0:
        usd = float(native_cost_usd)
    else:
        r = rates_for(provider, model)
        usd = (
            max(0, int(uncached_in)) * r.uncached_in
            + max(0, int(cache_write_5m)) * r.cache_write_5m
            + max(0, int(cache_write_1h)) * r.cache_write_1h
            + max(0, int(cached_in)) * r.cache_read
            + max(0, int(output)) * r.output
        ) / 1_000_000.0
    flagship_tokens = round(usd * 1_000_000.0 / flagship_in) if flagship_in > 0 else 0
    return TurnValuation(
        api_equiv_usd=round(usd, 8),
        flagship_equiv_tokens=int(flagship_tokens),
        flagship_unit=unit,
    )

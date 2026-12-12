"""Bounded, independently invalidated projections of the spend ledger.

A block is derived from at most 8192 consecutive turn IDs. The cache and its
invalidation triggers live in the same SQLite transaction domain as the turns.
The final reader sees one snapshot, even if a harvest invalidates a block
between warmup and rendering.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import numpy as np

from ai_quotas import config, spend_profiles, token_pricing
from ai_quotas.storage import SPEND_PROJECTION
from ai_quotas.token_pricing import score_turn

from . import prep
from .prep import SpendIndex, _spend_providers_for

BLOCK_SHIFT = 13
BLOCK = 1 << BLOCK_SHIFT
FIELDS = ("epoch", "order", "tokens", "uncached", "write", "cached", "output",
          "cost", "api", "flagship", "weekly")
DTYPE = np.dtype([(f, "<f8" if f in {"epoch", "cost", "api", "weekly"} else "<i8") for f in FIELDS])


def _valuation(e, provider, score):
    return score(provider, e[10], uncached_in=e[3], cache_write_5m=e[4],
                 cached_in=e[5], output=e[6], native_cost_usd=e[7])


def _numeric(e, provider, order, score):
    tok = e[2] or 0
    api, flagship, weekly = e[8], e[9], e[8]
    if tok > 0 and (api is None or flagship is None):
        value = _valuation(e, "agy" if provider == "gemini" else provider, score)
        api, flagship = value.api_equiv_usd, value.flagship_equiv_tokens
        if weekly is None:
            weekly = _valuation(e, provider, score).api_equiv_usd if provider == "gemini" else api
    return (e[0], order, tok, *e[3:7], np.nan if e[7] is None else e[7],
            api or 0, flagship or 0, max(0, weekly or 0) if tok > 0 else 0)


class Totals(NamedTuple):
    tokens: int
    cost_usd: float
    priced_turns: int
    weekly_api: float
    raw: int
    uncached: int
    writes: int
    cached: int
    output: int
    api_usd: float
    flagship: int
    first_order: int


@lru_cache(maxsize=96)
def _decode(packed):
    return np.frombuffer(zlib.decompress(packed), dtype=DTYPE)


def _summary(arr):
    """Additive statistics; daily strips include zero/negative-token turns."""
    tokens = arr["tokens"]
    cost = arr["cost"]
    positive = tokens > 0
    eligible = arr if positive.all() else arr[positive]
    values = [int(eligible[f].sum()) for f in ("tokens", "uncached", "write", "cached", "output")]
    return Totals(int(tokens.sum()), float(np.nansum(cost)), int(np.count_nonzero(~np.isnan(cost))),
            float(arr["weekly"].sum()), *values, float(eligible["api"].sum()),
            int(eligible["flagship"].sum()), int(eligible["order"].min()) if len(eligible) else 0)


class TurnChunk:
    __slots__ = ("first", "last", "packed", "stats")

    def __init__(self, first, last, stats, packed):
        self.first, self.last, self.stats, self.packed = first, last, stats, packed

    def within(self, start, end, inclusive):
        if self.last < start or (self.first > end if inclusive else self.first >= end):
            return None
        if start <= self.first and (self.last <= end if inclusive else self.last < end):
            return self.stats
        arr = _decode(self.packed)
        epochs = arr["epoch"]
        lo = epochs.searchsorted(start)
        hi = epochs.searchsorted(end, side="right" if inclusive else "left")
        return _summary(arr[lo:hi]) if lo < hi else None


def _build(conn, block):
    cursor = conn.execute(SPEND_PROJECTION + " WHERE id >= ? AND id < ? ORDER BY id",
                          (block * BLOCK, (block + 1) * BLOCK))
    # Use the same legacy-token reconstruction and model exclusion as JSONL.
    names = tuple(d[0] for d in cursor.description)
    rows = SpendIndex(dict(zip(names, row, strict=True)) for row in cursor)
    score = lru_cache(maxsize=1024)(score_turn)
    groups = defaultdict(list)
    for provider, entries in rows._by.items():
        for order, entry in enumerate(entries):
            groups[provider, entry[1], entry[10]].append(_numeric(entry, provider, block * BLOCK + order, score))
    result = []
    for key, values in groups.items():
        arr = np.array(values, dtype=DTYPE)
        arr = arr[np.argsort(arr["epoch"], kind="stable")]
        for i in range(0, len(arr), 256):
            part = arr[i:i + 256]
            chunk = TurnChunk(float(part["epoch"][0]), float(part["epoch"][-1]),
                              _summary(part), zlib.compress(part.tobytes(), 1))
            result.append((key, chunk))
    return result


def _install(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS dash_spend_blocks "
                 "(block INTEGER PRIMARY KEY, version TEXT, groups_json TEXT, turns BLOB)")
    for event, refs in (("insert", ["new"]), ("delete", ["old"]), ("update", ["old", "new"])):
        ids = ", ".join(f"({r}.id >> {BLOCK_SHIFT})" for r in refs)
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS dash_spend_{event} AFTER {event} ON spend_turns "
                     f"BEGIN DELETE FROM dash_spend_blocks WHERE block IN ({ids}); END")


def _missing(conn, version):
    # One primary-key seek per occupied block, even for sparse imports.
    rows = conn.execute(f"""
        WITH RECURSIVE occupied(block) AS (
            SELECT min(id) >> {BLOCK_SHIFT} FROM spend_turns
            UNION ALL
            SELECT (SELECT min(id) >> {BLOCK_SHIFT} FROM spend_turns
                    WHERE id >= (occupied.block + 1) * {BLOCK})
            FROM occupied WHERE block IS NOT NULL
        )
        SELECT block FROM occupied WHERE block IS NOT NULL
        EXCEPT SELECT block FROM dash_spend_blocks WHERE version=?
    """, (version,))
    return [block for block, in rows]


def _warm(conn, version):
    with conn:
        _install(conn)
    for block in _missing(conn, version):
        # A writer racing this snapshot can prevent promotion. The final read
        # builds a missed block in memory. Earlier committed blocks survive.
        with conn:
            conn.execute("BEGIN")
            groups = _build(conn, block)
            header = json.dumps([(k, c.first, c.last, c.stats, len(c.packed)) for k, c in groups])
            packed = b"".join(c.packed for _, c in groups)
            conn.execute("INSERT OR REPLACE INTO dash_spend_blocks VALUES(?,?,?,?)",
                         (block, version, header, packed))


def _unpack(header, packed):
    offset = 0
    for key, first, last, summary, length in json.loads(header):
        yield tuple(key), TurnChunk(first, last, Totals(*summary), packed[offset:offset + length])
        offset += length


def from_database(path: Path):
    # A new pricing table, model exclusion, projection or normalization rule
    # must also revalue turns harvested before the change.
    digest = hashlib.sha256(SPEND_PROJECTION.encode())
    for source in (__file__, prep.__file__, spend_profiles.__file__, token_pricing.__file__):
        digest.update(Path(source).read_bytes())
    digest.update(json.dumps(config.section("token_pricing"), default=str).encode())
    version = digest.hexdigest()
    uri = path.resolve().as_uri()
    if not path.is_file():
        return SpendIndex([])
    # Older schemas use the existing column/payload compatibility reader.
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as conn:
        try:
            conn.execute(SPEND_PROJECTION + " LIMIT 0")
        except sqlite3.OperationalError:
            return None
    try:
        with closing(sqlite3.connect(uri + "?mode=rw", uri=True, timeout=1)) as conn:
            _warm(conn, version)
    except sqlite3.OperationalError as exc:
        if "malformed json" in str(exc).lower():
            return None  # the old basic-column reader accepts damaged payloads
        if (exc.sqlite_errorcode & 0xff) not in {
            sqlite3.SQLITE_READONLY, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
            sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_FULL, sqlite3.SQLITE_PERM,
        }:
            raise
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        groups = defaultdict(list)
        cached = conn.execute("SELECT 1 FROM sqlite_master WHERE name='dash_spend_blocks'").fetchone()
        if cached:
            for header, data in conn.execute(
                    "SELECT groups_json,turns FROM dash_spend_blocks WHERE version=? ORDER BY block", (version,)):
                for key, arr in _unpack(header, data):
                    groups[key].append(arr)
            missing = _missing(conn, version)
        else:
            missing = (r[0] for r in conn.execute(f"SELECT DISTINCT id >> {BLOCK_SHIFT} FROM spend_turns"))
        for block in missing:
            for key, arr in _build(conn, block):
                groups[key].append(arr)
    return ColumnSpend(groups)


class Scope:
    def __init__(self, groups):
        self.groups = groups

    def __bool__(self):
        return bool(self.groups)

    @property
    def first_epoch(self):
        return min((chunk.first for _, _, chunk in self.groups), default=None)

    def slices(self, start, end, *, inclusive=False):
        for provider, model, chunk in self.groups:
            stats = chunk.within(start, end, inclusive)
            if stats is not None:
                yield provider, model, stats

    def daily(self, start, end):
        tokens = count = cached = output = 0
        cost = 0.0
        for _, _, stats in self.slices(start, end):
            tokens += stats.tokens
            cached += stats.cached
            output += stats.output
            cost += stats.cost_usd
            count += stats.priced_turns
        return {"tokens": tokens, "cost_usd": cost, "cost_n": count, "cached": cached, "output": output}

    def weekly(self, start, end):
        return sum(stats.weekly_api for _, _, stats in self.slices(start, end))

    def window(self, start, end):
        totals = dict.fromkeys(("raw", "uncached", "cw", "cached", "out", "api_usd", "flagship"), 0.)
        models = {}
        for prov, model, stats in self.slices(start, end, inclusive=True):
            for key, value in zip(totals, stats[4:11], strict=True):
                totals[key] += value
            if model and stats.raw > 0:
                order = (prov != "agy", stats.first_order)
                weight, first = models.get(model, (0, order))
                models[model] = weight + stats.raw, min(first, order)
        top = min(models, key=lambda m: (-models[m][0], models[m][1])) if models else None
        share = models[top][0] / totals["raw"] if top else 0.
        return totals, (top, share)


class ColumnSpend:
    """The plot reader; apply the primary/null account fallback per provider."""

    def __init__(self, groups):
        self.groups = groups

    def for_vendor(self, vendor, *, account=None, is_primary=True):
        groups = []
        for prov in _spend_providers_for(vendor):
            acct = (account or "").strip().lower() or None
            all_accounts = acct is None
            if acct and is_primary and not any(p == prov and a == acct for p, a, _ in self.groups):
                acct = None
            for (p, a, model), arrays in self.groups.items():
                if p == prov and (all_accounts or a == acct):
                    groups.extend((p, model, arr) for arr in arrays)
        return Scope(groups)

    def weekly_scope(self):
        return Scope([(p, m, arr) for (p, _, m), arrays in self.groups.items() for arr in arrays])

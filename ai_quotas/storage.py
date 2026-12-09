"""SQLite-backed runtime storage with bounded JSONL compatibility/imports."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 5
_SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_SNAPSHOT_SOURCE = "coalesce(json_extract(payload_json, '$.source'), '')"
_SNAPSHOT_TIME = """julianday(CASE
    WHEN json_extract(payload_json, '$.quota_source') IN ('codex_rollout', 'orca_cache')
      OR json_extract(payload_json, '$.individual_cap')
    THEN CASE WHEN julianday(json_extract(payload_json, '$.observed_at')) IS NOT NULL
              THEN json_extract(payload_json, '$.observed_at') ELSE ts END
    ELSE ts END)"""


def is_database(path: str | Path) -> bool:
    return Path(path).suffix.lower() in _SQLITE_SUFFIXES


def _json(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    created = not path.exists()
    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    _ensure_schema(conn)
    if created:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return conn


@contextmanager
def _database(path: Path):
    conn = _connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema {current} is newer than supported {SCHEMA_VERSION}"
        )
    if current < 1:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS quota_samples (
                id INTEGER PRIMARY KEY,
                ts TEXT,
                provider TEXT,
                quota_window TEXT,
                used_percent REAL,
                resets_at TEXT,
                plan TEXT,
                status TEXT,
                reason TEXT,
                limit_value REAL,
                used_value REAL,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS quota_samples_lookup
                ON quota_samples(provider, quota_window, ts);
            CREATE INDEX IF NOT EXISTS quota_samples_ts
                ON quota_samples(ts);

            CREATE TABLE IF NOT EXISTS spend_turns (
                id INTEGER PRIMARY KEY,
                turn_key TEXT NOT NULL UNIQUE,
                ts TEXT,
                provider TEXT,
                session_id TEXT,
                turn_id TEXT,
                total_tokens INTEGER,
                cost_usd REAL,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS spend_turns_lookup
                ON spend_turns(provider, session_id, ts);
            CREATE INDEX IF NOT EXISTS spend_turns_ts
                ON spend_turns(ts);

            CREATE TABLE IF NOT EXISTS harvest_files (
                path TEXT PRIMARY KEY,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                n_new INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS app_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS legacy_import_rows (
                kind TEXT NOT NULL,
                source_path TEXT NOT NULL,
                line_number INTEGER NOT NULL,
                row_sha256 TEXT NOT NULL,
                imported_at TEXT NOT NULL,
                PRIMARY KEY(kind, source_path, line_number)
            );
            """
        )
    if current < 2:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS reset_credits (
                id INTEGER PRIMARY KEY,
                ts TEXT,
                provider TEXT,
                credit_id TEXT,
                status TEXT,
                granted_at TEXT,
                expires_at TEXT,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS reset_credits_lookup
                ON reset_credits(provider, credit_id, ts);
            CREATE INDEX IF NOT EXISTS reset_credits_ts
                ON reset_credits(ts);
            """
        )
    if current < 3:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS boosts (
                id INTEGER PRIMARY KEY,
                boost_key TEXT NOT NULL UNIQUE,
                provider TEXT,
                quota_window TEXT,
                percent REAL,
                starts_at TEXT,
                ends_at TEXT,
                first_seen_ts TEXT,
                last_seen_ts TEXT,
                raw_text TEXT,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS boosts_lookup
                ON boosts(provider, quota_window, last_seen_ts);
            """
        )
    if current < 4:
        # Source of every row: vendor login (email) and sampling device.
        # payload_json stays the source of truth; old rows keep NULL here.
        for table in ("quota_samples", "reset_credits"):
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            for column in ("account", "device"):
                if column not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS quota_samples_account
                ON quota_samples(provider, account);
            CREATE INDEX IF NOT EXISTS reset_credits_account
                ON reset_credits(provider, account);
            """
        )
    if current < 5:
        have = {r[1] for r in conn.execute("PRAGMA table_info(spend_turns)")}
        for column, col_type in (
            ("account", "TEXT"),
            ("node", "TEXT"),
            ("model", "TEXT"),
            ("uncached_input_tokens", "INTEGER"),
            ("cache_write_tokens", "INTEGER"),
            ("cached_tokens", "INTEGER"),
            ("output_tokens", "INTEGER"),
            ("api_equiv_usd", "REAL"),
            ("flagship_equiv_tokens", "INTEGER"),
        ):
            if column not in have:
                conn.execute(f"ALTER TABLE spend_turns ADD COLUMN {column} {col_type}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS spend_turns_account "
            "ON spend_turns(provider, account, ts)"
        )
    # An additive performance index; the data schema stays compatible with
    # already-running samplers and dashboards.
    conn.execute(f"""CREATE INDEX IF NOT EXISTS quota_samples_snapshot
        ON quota_samples(provider, account, quota_window, status,
                         {_SNAPSHOT_SOURCE}, {_SNAPSHOT_TIME} DESC, id DESC)""")
    if current < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)",
            ("schema_version", str(SCHEMA_VERSION)),
        )
        conn.commit()


def ensure_database(path: str | Path) -> Path:
    p = Path(path).expanduser()
    with _database(p):
        pass
    return p


def schema_version(path: str | Path) -> int:
    p = Path(path).expanduser()
    if not p.is_file():
        return 0
    with _database(p) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def integrity_check(path: str | Path) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        return "missing"
    with _database(p) as conn:
        return str(conn.execute("PRAGMA integrity_check").fetchone()[0])


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
    return out


def _payloads(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    # One JSON decoder memo per batch shares repeated field names. Never hold a
    # second, database-sized list of raw strings alongside the decoded history.
    out = []
    while batch := cursor.fetchmany(512):
        try:
            rows = json.loads("[" + ",".join(row[0] for row in batch) + "]")
            if len(rows) == len(batch):
                out.extend(row for row in rows if isinstance(row, dict))
                continue
        except json.JSONDecodeError:
            pass
        for (raw,) in batch:
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                out.append(row)
    return out


def _load_table(path: Path, table: str) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    with _database(path) as conn:
        return _payloads(conn.execute(f"SELECT payload_json FROM {table} ORDER BY id"))


def sample_provider_histories(path: Path):
    """Read one provider at a time from one snapshot. agy determines Orca visibility."""
    with _database(path) as conn:
        conn.execute("BEGIN")
        providers = conn.execute("SELECT DISTINCT provider FROM quota_samples "
                                 "ORDER BY provider IS 'agy' DESC, provider").fetchall()
        if any(provider is None for (provider,) in providers):
            # An import without projected provider names still has its JSON.
            yield _payloads(conn.execute("SELECT payload_json FROM quota_samples ORDER BY id"))
            return
        for (provider,) in providers:
            yield _payloads(conn.execute("SELECT payload_json FROM quota_samples "
                                         "WHERE provider IS ? ORDER BY id", (provider,)))


def load_samples(
    path: str | Path,
    *,
    latest_only: bool = False,
    since: datetime | None = None,
    windows: Iterable[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    p = Path(path).expanduser()
    if since is not None and is_database(p):
        if not p.is_file():
            return []
        # Stored timestamps carry the sampler's offset. Widen the indexed
        # text bound by a day, then filter by observation time in core.
        day = datetime.fromtimestamp(since.timestamp() - 86400, timezone.utc).date().isoformat()
        pairs = list(windows) if windows else []
        with closing(sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05)) as conn:
            if pairs:
                conds = " OR ".join("(provider = ? AND quota_window = ?)" for _ in pairs)
                params: list[Any] = [day, *(x for pair in pairs for x in pair), day]
                rows = conn.execute(
                    f"SELECT payload_json FROM quota_samples WHERE ts >= ? AND (({conds}) "
                    "OR id IN (SELECT MAX(id) FROM quota_samples WHERE ts >= ? GROUP BY provider, account)) "
                    "ORDER BY ts, id",
                    params,
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT payload_json FROM quota_samples WHERE ts >= ? ORDER BY ts, id", (day,),
                ).fetchall()
        return [json.loads(raw) for (raw,) in rows]
    if latest_only and is_database(p):
        if not p.is_file():
            return []
        # Keep successes and failures from each sampler separately so the
        # normal owned-source preference and failure fallback still apply.
        # Compare observation times, including cached rollout provenance.
        with closing(sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'quota_samples_snapshot'").fetchone():
                # Install the additive index once on existing stores, through
                # the usual schema owner. Following reads remain read-only.
                with _database(p):
                    pass
            found = conn.execute(f"""
                WITH series AS (
                    SELECT DISTINCT provider, account, quota_window, status,
                                    {_SNAPSHOT_SOURCE} AS source
                    FROM quota_samples
                )
                SELECT payload_json FROM quota_samples WHERE id IN (
                    SELECT (SELECT id FROM quota_samples
                            WHERE provider IS s.provider AND account IS s.account
                              AND quota_window IS s.quota_window AND status IS s.status
                              AND {_SNAPSHOT_SOURCE} = s.source
                            ORDER BY {_SNAPSHOT_TIME} DESC, id DESC LIMIT 1)
                    FROM series AS s
                ) ORDER BY id
            """).fetchall()
        return [json.loads(raw) for (raw,) in found]
    return _load_table(p, "quota_samples") if is_database(p) else _load_jsonl(p)


def load_spend(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path).expanduser()
    return _load_table(p, "spend_turns") if is_database(p) else _load_jsonl(p)


def load_spend_columns(path: str | Path) -> list[dict[str, Any]] | None:
    """``ts``, ``provider``, ``total_tokens``, ``cost_usd`` without parsing payloads.

    Plot generation only totals those fields. Reading them as columns skips a
    JSON parse of every turn. ``None`` means this is not a database, or the
    table is not there yet, so the caller loads full rows. A missing file
    returns an empty list and is not created.
    """
    p = Path(path).expanduser()
    if not is_database(p):
        return None
    if not p.is_file():
        return []
    uri = p.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        try:
            found = conn.execute(
                "SELECT ts, provider, total_tokens, cost_usd FROM spend_turns"
            ).fetchall()
        except sqlite3.OperationalError:
            return None
    finally:
        conn.close()
    return [
        {"ts": ts, "provider": provider, "total_tokens": tok, "cost_usd": cost}
        for ts, provider, tok, cost in found
    ]


SPEND_PROJECTION = """
SELECT ts, provider, account,
       COALESCE(model, json_extract(payload_json, '$.model')) AS model,
       total_tokens,
       uncached_input_tokens,
       cache_write_tokens,
       COALESCE(cached_tokens, json_extract(payload_json, '$.cached_tokens')) AS cached_tokens,
       COALESCE(output_tokens, json_extract(payload_json, '$.output_tokens')) AS output_tokens,
       cost_usd, api_equiv_usd, flagship_equiv_tokens,
       CASE WHEN uncached_input_tokens IS NULL
            THEN json_extract(payload_json, '$.input_tokens') END AS input_tokens
FROM spend_turns
"""


def load_spend_enriched(path: str | Path) -> list[dict[str, Any]] | None:
    """Fast per-turn spend columns including account and API-$ / flagship values."""
    p = Path(path).expanduser()
    if not is_database(p):
        return None
    if not p.is_file():
        return []
    uri = p.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        try:
            found = conn.execute(SPEND_PROJECTION).fetchall()
        except sqlite3.OperationalError:
            return None
    finally:
        conn.close()
    return [
        {
            "ts": r[0],
            "provider": r[1],
            "account": r[2],
            "model": r[3],
            "total_tokens": r[4],
            "uncached_input_tokens": r[5],
            "cache_write_tokens": r[6],
            "cached_tokens": r[7],
            "output_tokens": r[8],
            "cost_usd": r[9],
            "api_equiv_usd": r[10],
            "flagship_equiv_tokens": r[11],
            **({"input_tokens": r[12]} if r[12] is not None else {}),
        }
        for r in found
    ]


RESET_CREDITS_JSONL_SUFFIX = ".reset-credits.jsonl"


def reset_credits_jsonl_path(samples: Path) -> Path:
    """Legacy JSONL sibling for reset-credit rows (fixtures / --samples)."""
    return samples.with_name(samples.stem + RESET_CREDITS_JSONL_SUFFIX)


def account_reset_rows(path: Path, provider: str, account: str, source: str) -> list[dict[str, Any]]:
    """Read one login's observed inventories without loading its usage history."""
    if not is_database(path):
        return [r for r in _load_jsonl(reset_credits_jsonl_path(path))
                if r.get("provider") == provider and r.get("account") == account and r.get("source") == source]
    if not path.is_file():
        return []
    with _database(path) as conn:
        rows = conn.execute(
            "SELECT payload_json FROM reset_credits WHERE provider=? AND account=? "
            "AND json_extract(payload_json, '$.source')=? ORDER BY id", (provider, account, source),
        ).fetchall()
    return [json.loads(row[0]) for row in rows]


def load_reset_credits(path: str | Path) -> list[dict[str, Any]]:
    """Credit rows; banner grants already redeemed read as "none" answers."""
    from ai_quotas.reset_credits import is_assumed, retire_redeemed

    p = Path(path).expanduser()
    if is_database(p):
        rows = _load_table(p, "reset_credits")
    else:
        rows = _load_jsonl(reset_credits_jsonl_path(p))
    assumed = [r for r in rows if r.get("status") == "available" and is_assumed(r)]
    if not assumed:
        return rows
    since = min(str(r.get("ts") or "") for r in assumed)
    providers = sorted({str(r.get("provider")) for r in assumed})
    scopes = sorted({str(r.get("scope") or "week") for r in assumed})
    return retire_redeemed(rows, _quota_rows_since(p, providers, since, scopes=scopes))


def _quota_rows_since(
    p: Path,
    providers: list[str],
    since: str,
    *,
    scopes: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Quota rows of ``providers`` from ``since`` (ISO text) on — for refill evidence."""
    if not is_database(p):
        return [r for r in _load_jsonl(p) if r.get("provider") in providers]
    if not p.is_file():
        return []
    pmarks = ",".join("?" for _ in providers)
    params: list[Any] = [*providers]
    win_clause = ""
    if scopes:
        wmarks = ",".join("?" for _ in scopes)
        win_clause = f"AND quota_window IN ({wmarks}) "
        params.extend(scopes)
    params.append(since[:10])
    with _database(p) as conn:
        found = conn.execute(
            f"SELECT ts, provider, quota_window, status, used_percent, resets_at, "
            f"COALESCE(account, json_extract(payload_json, '$.account')) "
            f"FROM quota_samples WHERE provider IN ({pmarks}) {win_clause}"
            "AND status = 'ok' AND used_percent IS NOT NULL "
            "AND ts >= ? ORDER BY id",
            params,
        ).fetchall()
    return [
        {
            "ts": row[0],
            "provider": row[1],
            "window": row[2],
            "status": row[3],
            "used_percent": row[4],
            "resets_at": row[5],
            "account": row[6],
        }
        for row in found
    ]


_RESET_INSERT = """
    INSERT INTO reset_credits(
        ts, provider, credit_id, status, granted_at, expires_at, account,
        device, payload_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def append_reset_credits(path: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    p = Path(path).expanduser()
    materialized = list(rows)
    if not materialized:
        return 0
    if not is_database(p):
        target = reset_credits_jsonl_path(p)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            for row in materialized:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return len(materialized)
    with _database(p) as conn:
        conn.executemany(_RESET_INSERT, (_reset_values(row) for row in materialized))
    return len(materialized)


def _reset_values(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row.get("ts"),
        row.get("provider"),
        row.get("credit_id"),
        row.get("status"),
        row.get("granted_at"),
        row.get("expires_at"),
        row.get("account"),
        row.get("device"),
        _json(row),
    )


BOOSTS_JSONL_SUFFIX = ".boosts.jsonl"


def boosts_jsonl_path(samples: Path) -> Path:
    """Legacy JSONL sibling for boost rows (fixtures / --samples)."""
    return samples.with_name(samples.stem + BOOSTS_JSONL_SUFFIX)


def load_boosts(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path).expanduser()
    if is_database(p):
        return _load_table(p, "boosts")
    return _load_jsonl(boosts_jsonl_path(p))


def _boost_payload(row: dict[str, Any], *, ts: str) -> dict[str, Any]:
    payload = dict(row)
    payload.setdefault("kind", "boost")
    payload["ts"] = ts
    if "window" not in payload and payload.get("quota_window"):
        payload["window"] = payload["quota_window"]
    return payload


def upsert_boosts(path: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    """Insert or extend last_seen_ts. Returns number of rows touched (insert+update)."""
    from ai_quotas.boosts import identity_key

    p = Path(path).expanduser()
    materialized = [row for row in rows if isinstance(row, dict)]
    if not materialized:
        return 0
    if not is_database(p):
        target = boosts_jsonl_path(p)
        existing = _load_jsonl(target)
        by_key: dict[str, dict[str, Any]] = {}
        for row in existing:
            by_key[identity_key(row)] = row
        touched = 0
        for row in materialized:
            ts = str(row.get("ts") or "")
            payload = _boost_payload(row, ts=ts)
            key = identity_key(payload)
            prev = by_key.get(key)
            if prev is None:
                payload["first_seen_ts"] = payload.get("first_seen_ts") or ts
                payload["last_seen_ts"] = ts
                payload.setdefault("starts_at", payload["first_seen_ts"])
                by_key[key] = payload
                touched += 1
            else:
                prev["last_seen_ts"] = ts
                if payload.get("raw_text"):
                    prev["raw_text"] = payload["raw_text"]
                prev["ts"] = ts
                touched += 1
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as fh:
            for row in by_key.values():
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return touched
    touched = 0
    with _database(p) as conn:
        for row in materialized:
            ts = str(row.get("ts") or "")
            payload = _boost_payload(row, ts=ts)
            key = identity_key(payload)
            provider = payload.get("provider")
            window = payload.get("window") or payload.get("quota_window")
            percent = payload.get("percent")
            ends_at = payload.get("ends_at")
            raw_text = payload.get("raw_text")
            existing = conn.execute(
                "SELECT first_seen_ts, starts_at, payload_json FROM boosts WHERE boost_key = ?",
                (key,),
            ).fetchone()
            if existing is None:
                first = payload.get("first_seen_ts") or ts
                starts = payload.get("starts_at") or first
                payload["first_seen_ts"] = first
                payload["last_seen_ts"] = ts
                payload["starts_at"] = starts
                conn.execute(
                    """
                    INSERT INTO boosts(
                        boost_key, provider, quota_window, percent, starts_at,
                        ends_at, first_seen_ts, last_seen_ts, raw_text, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key,
                        provider,
                        window,
                        percent,
                        starts,
                        ends_at,
                        first,
                        ts,
                        raw_text,
                        _json(payload),
                    ),
                )
            else:
                try:
                    prev_payload = json.loads(existing["payload_json"])
                except json.JSONDecodeError:
                    prev_payload = {}
                if not isinstance(prev_payload, dict):
                    prev_payload = {}
                prev_payload.update(payload)
                prev_payload["first_seen_ts"] = existing["first_seen_ts"]
                prev_payload["last_seen_ts"] = ts
                prev_payload["starts_at"] = existing["starts_at"] or existing["first_seen_ts"]
                if raw_text:
                    prev_payload["raw_text"] = raw_text
                conn.execute(
                    """
                    UPDATE boosts SET
                        last_seen_ts = ?,
                        raw_text = COALESCE(?, raw_text),
                        payload_json = ?
                    WHERE boost_key = ?
                    """,
                    (ts, raw_text, _json(prev_payload), key),
                )
            touched += 1
    return touched


def load_spend_keys(path: str | Path) -> set[str]:
    p = Path(path).expanduser()
    if not is_database(p):
        return {
            spend_turn_key(row)
            for row in _load_jsonl(p)
            if row.get("turn_id")
        }
    if not p.is_file():
        return set()
    with _database(p) as conn:
        return {
            str(row[0])
            for row in conn.execute("SELECT turn_key FROM spend_turns").fetchall()
        }


def _sample_values(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row.get("ts"),
        row.get("provider"),
        row.get("window"),
        row.get("used_percent"),
        row.get("resets_at"),
        row.get("plan"),
        row.get("status"),
        row.get("reason"),
        row.get("limit"),
        row.get("used"),
        row.get("account"),
        row.get("device"),
        _json(row),
    )


_SAMPLE_INSERT = """
    INSERT INTO quota_samples(
        ts, provider, quota_window, used_percent, resets_at, plan, status,
        reason, limit_value, used_value, account, device, payload_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def append_samples(path: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    p = Path(path).expanduser()
    materialized = list(rows)
    if not is_database(p):
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            for row in materialized:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return len(materialized)
    with _database(p) as conn:
        conn.executemany(_SAMPLE_INSERT, (_sample_values(row) for row in materialized))
    return len(materialized)


def spend_turn_key(row: dict[str, Any]) -> str:
    return f"{row.get('provider')}\0{row.get('session_id')}\0{row.get('turn_id')}"


def _insert_spend(conn: sqlite3.Connection, row: dict[str, Any]) -> bool:
    before = conn.total_changes
    key = spend_turn_key(row)
    payload = _json(row)
    conn.execute(
        """
        INSERT OR IGNORE INTO spend_turns(
            turn_key, ts, provider, session_id, turn_id, total_tokens,
            cost_usd, account, node, model, uncached_input_tokens,
            cache_write_tokens, cached_tokens, output_tokens,
            api_equiv_usd, flagship_equiv_tokens, payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            key,
            row.get("ts"),
            row.get("provider"),
            row.get("session_id"),
            row.get("turn_id"),
            row.get("total_tokens"),
            row.get("cost_usd"),
            row.get("account"),
            row.get("node"),
            row.get("model"),
            row.get("uncached_input_tokens"),
            row.get("cache_write_tokens"),
            row.get("cached_tokens"),
            row.get("output_tokens"),
            row.get("api_equiv_usd"),
            row.get("flagship_equiv_tokens"),
            payload,
        ),
    )
    if conn.total_changes > before:
        return True
    if row.get("api_equiv_usd") is not None or row.get("account") is not None:
        conn.execute(
            """
            UPDATE spend_turns SET
                total_tokens = COALESCE(?, total_tokens),
                cost_usd = COALESCE(?, cost_usd),
                account = COALESCE(?, account),
                node = COALESCE(?, node),
                model = COALESCE(?, model),
                uncached_input_tokens = COALESCE(?, uncached_input_tokens),
                cache_write_tokens = COALESCE(?, cache_write_tokens),
                cached_tokens = COALESCE(?, cached_tokens),
                output_tokens = COALESCE(?, output_tokens),
                api_equiv_usd = COALESCE(?, api_equiv_usd),
                flagship_equiv_tokens = COALESCE(?, flagship_equiv_tokens),
                payload_json = ?
            WHERE turn_key = ?
              AND (api_equiv_usd IS NULL OR (account IS NULL AND ? IS NOT NULL))
            """,
            (
                row.get("total_tokens"),
                row.get("cost_usd"),
                row.get("account"),
                row.get("node"),
                row.get("model"),
                row.get("uncached_input_tokens"),
                row.get("cache_write_tokens"),
                row.get("cached_tokens"),
                row.get("output_tokens"),
                row.get("api_equiv_usd"),
                row.get("flagship_equiv_tokens"),
                payload,
                key,
                row.get("account"),
            ),
        )
    return False


def append_spend(path: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    p = Path(path).expanduser()
    materialized = list(rows)
    if not is_database(p):
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            for row in materialized:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return len(materialized)
    added = 0
    with _database(p) as conn:
        for row in materialized:
            added += int(_insert_spend(conn, row))
    return added


def load_harvest_cursor(path: str | Path) -> dict[str, Any]:
    p = Path(path).expanduser()
    if not is_database(p):
        if not p.is_file():
            return {"files": {}}
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"files": {}}
        return raw if isinstance(raw, dict) else {"files": {}}
    if not p.is_file():
        return {"files": {}}
    with _database(p) as conn:
        rows = conn.execute(
            "SELECT path, mtime_ns, size, n_new, updated_at FROM harvest_files"
        ).fetchall()
        updated = conn.execute(
            "SELECT value FROM app_metadata WHERE key = 'harvest_updated_at'"
        ).fetchone()
        pver = conn.execute(
            "SELECT value FROM app_metadata WHERE key = 'harvest_parser_version'"
        ).fetchone()
    files_map: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry: dict[str, Any] = {
            "mtime_ns": int(row["mtime_ns"]),
            "size": int(row["size"]),
            "n_new": int(row["n_new"]),
        }
        upd = str(row["updated_at"] or "")
        if "|pv=" in upd:
            entry["pv"] = upd.rsplit("|pv=", 1)[1]
        files_map[str(row["path"])] = entry
    return {
        "files": files_map,
        "updated_at": str(updated[0]) if updated else None,
        "parser_version": str(pver[0]) if pver else None,
        "dest": str(p),
    }


def save_harvest_cursor(path: str | Path, cursor: dict[str, Any]) -> None:
    p = Path(path).expanduser()
    dirty = cursor.pop("_dirty_paths", None)
    if not is_database(p):
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(cursor, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(p)
        return
    files = cursor.get("files") or {}
    keys = [k for k in dirty if k in files] if dirty is not None else list(files.keys())
    base_updated = str(cursor.get("updated_at") or "")
    with _database(p) as conn:
        for source in keys:
            raw = files.get(source)
            if not isinstance(raw, dict):
                continue
            pv = raw.get("pv")
            row_updated = f"{base_updated}|pv={pv}" if pv else (cursor.get("updated_at"))
            conn.execute(
                """
                INSERT INTO harvest_files(path, mtime_ns, size, n_new, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    mtime_ns=excluded.mtime_ns,
                    size=excluded.size,
                    n_new=excluded.n_new,
                    updated_at=excluded.updated_at
                """,
                (
                    str(source),
                    int(raw.get("mtime_ns") or 0),
                    int(raw.get("size") or 0),
                    int(raw.get("n_new") or 0),
                    row_updated,
                ),
            )
        if cursor.get("updated_at"):
            conn.execute(
                "INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)",
                ("harvest_updated_at", str(cursor["updated_at"])),
            )
        if cursor.get("parser_version"):
            conn.execute(
                "INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)",
                ("harvest_parser_version", str(cursor["parser_version"])),
            )


def _fingerprint_query(conn: sqlite3.Connection, kind: str) -> tuple[Any, ...]:
    table = "quota_samples" if kind == "samples" else "spend_turns"
    row = conn.execute(f"SELECT count(*), max(id) FROM {table}").fetchone()
    if kind == "samples":
        # reset-credit / boost rows land a moment after the quota rows of
        # the same tick; the dash must regenerate for them too.
        extra = conn.execute("SELECT count(*), max(id) FROM reset_credits").fetchone()
        boosts = conn.execute("SELECT count(*), max(id) FROM boosts").fetchone()
        return (
            "sqlite",
            int(row[0]),
            int(row[1] or 0),
            int(extra[0]),
            int(extra[1] or 0),
            int(boosts[0]),
            int(boosts[1] or 0),
        )
    return ("sqlite", int(row[0]), int(row[1] or 0))


def fingerprint(path: str | Path, *, kind: str = "samples") -> tuple[Any, ...] | None:
    p = Path(path).expanduser()
    if not p.is_file():
        return None
    if not is_database(p):
        stat = p.stat()
        return ("file", int(stat.st_mtime_ns), int(stat.st_size))
    # Read-only fast path: avoids WAL/schema PRAGMAs and write locks on polls.
    try:
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        try:
            return _fingerprint_query(conn, kind)
        finally:
            conn.close()
    except sqlite3.OperationalError:
        pass
    with _database(p) as conn:
        return _fingerprint_query(conn, kind)


def _legacy_seen(
    conn: sqlite3.Connection,
    *,
    kind: str,
    source: str,
    line_number: int,
    row_sha256: str,
) -> str:
    existing = conn.execute(
        """
        SELECT row_sha256 FROM legacy_import_rows
        WHERE kind = ? AND source_path = ? AND line_number = ?
        """,
        (kind, source, line_number),
    ).fetchone()
    if existing is None:
        return "new"
    return "same" if str(existing[0]) == row_sha256 else "changed"


def import_jsonl(
    database: str | Path,
    source: str | Path,
    *,
    kind: str,
) -> dict[str, Any]:
    if kind not in {"samples", "spend"}:
        raise ValueError("kind must be 'samples' or 'spend'")
    db = Path(database).expanduser()
    src = Path(source).expanduser().resolve()
    report: dict[str, Any] = {
        "kind": kind,
        "source": str(src),
        "imported": 0,
        "skipped": 0,
        "rejected": 0,
    }
    if not src.is_file():
        report["missing"] = True
        return report
    imported_at = _now_iso()
    with _database(db) as conn, src.open("rb") as fh:
        for line_number, raw_line in enumerate(fh, 1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            digest = hashlib.sha256(stripped).hexdigest()
            seen = _legacy_seen(
                conn,
                kind=kind,
                source=str(src),
                line_number=line_number,
                row_sha256=digest,
            )
            if seen == "same":
                report["skipped"] += 1
                continue
            if seen == "changed":
                report["rejected"] += 1
                continue
            try:
                obj = json.loads(stripped)
            except (UnicodeDecodeError, json.JSONDecodeError):
                report["rejected"] += 1
                continue
            if not isinstance(obj, dict):
                report["rejected"] += 1
                continue
            if kind == "samples":
                conn.execute(_SAMPLE_INSERT, _sample_values(obj))
                inserted = True
            else:
                inserted = _insert_spend(conn, obj)
            conn.execute(
                """
                INSERT INTO legacy_import_rows(
                    kind, source_path, line_number, row_sha256, imported_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (kind, str(src), line_number, digest, imported_at),
            )
            report["imported" if inserted else "skipped"] += 1
    return report


def import_spool_file(database: str | Path, source: str | Path, *, key: str) -> dict[str, Any]:
    """Import one sampler spool file (docs/SAMPLERS.md). Every line once.

    Rows of all grains share the file and are routed by ``kind``. ``key`` is
    the file's spool-relative name (``<device>/<login>/<day>.jsonl``), so the
    same file reached through another inbox path is not imported twice. A
    trailing line without a newline is a write in progress: left for the next
    run. An unchanged file (size + mtime) is skipped without reading it.
    """
    db = Path(database).expanduser()
    src = Path(source).expanduser()
    report: dict[str, Any] = {"source": key, "imported": 0, "skipped": 0, "rejected": 0}
    try:
        stat = src.stat()
    except OSError:
        report["missing"] = True
        return report
    signature = f"{stat.st_size}:{stat.st_mtime_ns}"
    meta_key = f"spool:{key}"
    boosts: list[dict[str, Any]] = []
    with _database(db) as conn:
        prev = conn.execute("SELECT value FROM app_metadata WHERE key = ?", (meta_key,)).fetchone()
        if prev is not None and str(prev[0]) == signature:
            report["unchanged"] = True
            return report
        lines = src.read_bytes().split(b"\n")
        partial = bool(lines[-1].strip())
        imported_at = _now_iso()
        for line_number, raw_line in enumerate(lines[:-1], 1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            digest = hashlib.sha256(stripped).hexdigest()
            seen = _legacy_seen(
                conn, kind="spool", source=key, line_number=line_number, row_sha256=digest
            )
            if seen != "new":
                report["skipped" if seen == "same" else "rejected"] += 1
                continue
            try:
                obj = json.loads(stripped)
            except (UnicodeDecodeError, json.JSONDecodeError):
                obj = None
            if not isinstance(obj, dict):
                report["rejected"] += 1
                continue
            kind = obj.get("kind")
            if kind == "reset_credit":
                conn.execute(_RESET_INSERT, _reset_values(obj))
            elif kind == "boost":
                boosts.append(obj)
            else:
                conn.execute(_SAMPLE_INSERT, _sample_values(obj))
            conn.execute(
                """
                INSERT INTO legacy_import_rows(
                    kind, source_path, line_number, row_sha256, imported_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("spool", key, line_number, digest, imported_at),
            )
            report["imported"] += 1
        if partial:
            report["partial"] = True
        else:
            conn.execute(
                "INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)",
                (meta_key, signature),
            )
    if boosts:
        upsert_boosts(db, boosts)
    return report


def import_cursor(database: str | Path, source: str | Path) -> dict[str, Any]:
    src = Path(source).expanduser().resolve()
    report: dict[str, Any] = {
        "kind": "cursor",
        "source": str(src),
        "imported": 0,
        "updated": 0,
        "skipped": 0,
    }
    if not src.is_file():
        report["missing"] = True
        return report
    cursor = load_harvest_cursor(src)
    files = cursor.get("files") or {}
    existing = load_harvest_cursor(database).get("files") or {}
    if isinstance(files, dict) and isinstance(existing, dict):
        for path, value in files.items():
            if path not in existing:
                report["imported"] += 1
            elif existing[path] == value:
                report["skipped"] += 1
            else:
                report["updated"] += 1
    save_harvest_cursor(database, cursor)
    return report


def row_counts(path: str | Path) -> dict[str, int]:
    p = Path(path).expanduser()
    if not p.is_file() or not is_database(p):
        return {
            "samples": 0,
            "spend": 0,
            "harvest_files": 0,
            "reset_credits": 0,
            "boosts": 0,
        }
    with _database(p) as conn:
        return {
            "samples": int(conn.execute("SELECT count(*) FROM quota_samples").fetchone()[0]),
            "spend": int(conn.execute("SELECT count(*) FROM spend_turns").fetchone()[0]),
            "harvest_files": int(conn.execute("SELECT count(*) FROM harvest_files").fetchone()[0]),
            "reset_credits": int(conn.execute("SELECT count(*) FROM reset_credits").fetchone()[0]),
            "boosts": int(conn.execute("SELECT count(*) FROM boosts").fetchone()[0]),
        }

"""Permanent, money-free learning evidence that survives principal resets.

Only resolved binary labels, point-in-time candidate probes and settled trial
observations live here. No cash balance, unsettled position, PnL ledger, loss
latch or promotion state is ever copied into these tables.
"""

import json
import time

LOOKBACK = 86400
CHUNK = 150
OVERLAP = 7200
ROUND_KEYS = ("slug", "end", "closed", "minutes", "coin", "label", "id", "condition", "tokens")
FILL_KEYS = ("id", "condition", "token", "side", "qty", "prob")


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS learning_rounds(
        slug TEXT PRIMARY KEY, ends BIGINT NOT NULL, minutes INTEGER NOT NULL,
        closed BIGINT NOT NULL, payload TEXT NOT NULL, origin TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS learning_rounds_closed ON learning_rounds(closed)")
    db.execute("""CREATE TABLE IF NOT EXISTS learning_probes(
        strategy TEXT NOT NULL, slug TEXT NOT NULL, phase INTEGER NOT NULL,
        opened BIGINT NOT NULL, market_id TEXT NOT NULL, condition_id TEXT NOT NULL,
        token TEXT NOT NULL, side TEXT NOT NULL, regime TEXT NOT NULL,
        raw DOUBLE PRECISION NOT NULL, candidate DOUBLE PRECISION NOT NULL,
        cost DOUBLE PRECISION NOT NULL, qty INTEGER NOT NULL, origin TEXT NOT NULL,
        PRIMARY KEY(strategy,slug,phase))""")
    db.execute("CREATE INDEX IF NOT EXISTS learning_probes_time ON learning_probes(opened)")
    db.execute("""CREATE TABLE IF NOT EXISTS learning_fills(
        strategy TEXT NOT NULL, slug TEXT NOT NULL, opened BIGINT NOT NULL,
        closed BIGINT NOT NULL, market_id TEXT NOT NULL, condition_id TEXT NOT NULL,
        token TEXT NOT NULL, side TEXT NOT NULL, raw DOUBLE PRECISION NOT NULL,
        qty INTEGER NOT NULL, cost DOUBLE PRECISION NOT NULL,
        has_decision INTEGER NOT NULL, origin TEXT NOT NULL,
        PRIMARY KEY(strategy,slug,opened))""")
    db.execute("CREATE INDEX IF NOT EXISTS learning_fills_time ON learning_fills(opened,closed)")


def _rows(db, sql, args=()):
    try:
        return db.execute(sql, args, many=True)
    except Exception as exc:
        # A fresh round may not yet have all journal tables recreated.
        text = str(exc)
        if "does not exist" in text or "no such table" in text:
            return []
        raise


def _insert(db, table, columns, rows):
    cols = ",".join(columns)
    marks = "(" + ",".join("?" for _ in columns) + ")"
    for i in range(0, len(rows), CHUNK):
        chunk = rows[i : i + CHUNK]
        values = ",".join(marks for _ in chunk)
        args = tuple(v for row in chunk for v in row)
        db.execute(f"INSERT INTO {table}({cols}) VALUES {values} ON CONFLICT DO NOTHING", args)


def sync(db, at=None, source=None, table_prefix="", report=True):
    """Incrementally copy settled learning evidence from a journal into permanent tables."""
    setup(db)
    full = bool(source or table_prefix)
    schema = (source + ".") if source else ""
    prefix = table_prefix
    origin = source or "public"
    now = int(at if at is not None else time.time())
    mark = db.get("learning:synced", {}) if not full else {}

    def since(key):
        if full:
            return -1
        if key not in mark:
            return now - 2 * LOOKBACK
        return min(int(mark[key]), now) - OVERLAP

    rounds = []
    round_max = int(mark.get("rounds", 0))
    sql = f"SELECT slug,ends,minutes,closed,payload FROM {schema}{prefix}rapid_rounds WHERE closed IS NOT NULL AND closed>=?"
    for slug, ends, minutes, closed, data in _rows(db, sql, (since("rounds"),)):
        m = json.loads(data)
        if (
            m.get("label") not in (0, 1)
            or not all(k in m for k in ROUND_KEYS)
            or not m["end"] <= closed
        ):
            continue
        compact = {k: m[k] for k in ROUND_KEYS}
        compact["id"] = str(compact["id"])
        compact["closed"] = int(closed)
        rounds.append(
            (slug, int(ends), int(minutes), int(closed), json.dumps(compact, allow_nan=False), origin)
        )
        round_max = max(round_max, int(closed))
    _insert(db, "learning_rounds", ("slug", "ends", "minutes", "closed", "payload", "origin"), rounds)

    fills = []
    fill_max = int(mark.get("fills", 0))
    sql = (
        f"SELECT strategy,identity,opened,closed,cost,details FROM {schema}{prefix}lab_trades "
        "WHERE closed IS NOT NULL AND substr(strategy,1,6)='trial_' AND closed>=?"
    )
    for key, slug, opened, closed, cost, data in _rows(db, sql, (since("fills"),)):
        r = json.loads(data)
        decision = r.get("decision") if isinstance(r.get("decision"), dict) else None
        raw = decision.get("raw") if decision else r.get("prob")
        if raw is None or not all(k in r for k in FILL_KEYS) or r["qty"] <= 0 or not 0 < cost <= 10:
            continue
        fills.append(
            (
                key,
                slug,
                int(opened),
                int(closed),
                str(r["id"]),
                r["condition"],
                r["token"],
                r["side"],
                float(raw),
                int(r["qty"]),
                float(cost),
                int(bool(decision)),
                origin,
            )
        )
        fill_max = max(fill_max, int(closed))
    _insert(
        db,
        "learning_fills",
        (
            "strategy", "slug", "opened", "closed", "market_id", "condition_id",
            "token", "side", "raw", "qty", "cost", "has_decision", "origin",
        ),
        fills,
    )

    probes = []
    probe_max = int(mark.get("probes", 0))
    sql = (
        f"SELECT strategy,slug,phase,opened,market_id,condition_id,token,side,regime,raw,candidate,cost,qty "
        f"FROM {schema}{prefix}rapid_probes WHERE opened>=?"
    )
    for key, slug, phase, opened, mid, condition, token, side, regime, raw, candidate, cost, qty in _rows(
        db, sql, (since("probes"),)
    ):
        probes.append(
            (
                key, slug, int(phase), int(opened), str(mid), condition, token, side,
                regime, float(raw), float(candidate), float(cost), int(qty), origin,
            )
        )
        probe_max = max(probe_max, int(opened))
    _insert(
        db,
        "learning_probes",
        (
            "strategy", "slug", "phase", "opened", "market_id", "condition_id",
            "token", "side", "regime", "raw", "candidate", "cost", "qty", "origin",
        ),
        probes,
    )

    if not full and (rounds or fills or probes):
        db.put(
            "learning:synced",
            dict(rounds=round_max, fills=fill_max, probes=probe_max),
        )
    if not report:
        return None
    return {
        "origin": origin,
        "rounds": db.execute("SELECT count(*) FROM learning_rounds WHERE origin=?", (origin,))[0],
        "fills": db.execute("SELECT count(*) FROM learning_fills WHERE origin=?", (origin,))[0],
        "probes": db.execute("SELECT count(*) FROM learning_probes WHERE origin=?", (origin,))[0],
    }

"""Dedicated paper worker. No wallet, credentials or trading API."""

import logging
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import directional, experiments, feed, rapid, rapid_models, spot_lead, trial_policy, venues
from .rapid_stream import Stream, reason
from .store import Store

log = logging.getLogger(__name__)


def markets_for(names):
    return feed.read(
        feed.GAMMA + "/markets",
        [("closed", "false"), ("limit", len(names))] + [("slug", slug) for slug in names],
    )


def directory(expected):
    markets = {}
    for raw in markets_for(expected):
        try:
            market = rapid.discover(raw, expected)
            if market:
                markets[market["slug"]] = dict(market, oracle=raw.get("resolutionSource"))
        except (ValueError, KeyError, TypeError):
            continue
    return markets


def candidate(m, books, x, now, trained):
    fit, stats = trained
    p = rapid_models.predict(fit, x)
    leg = rapid.choose(m, books, now, p)
    return dict(at=now, x=x, p=p, model=stats["using"], leg=leg, ts=[books[t]["ts"] for t in m["tokens"]])


def confirm(m, idea, books, now, summary, fresh=None, *, min_edge=rapid.MIN_EDGE):
    """One attempt per interval. A signal without a fill remains a labelled observation."""
    order = idea["leg"]
    if not order:
        return None, "费率未知" if m["rate"] is None else "净优势或深度不足"
    if summary["block"]:
        return None, summary["block"]
    if now >= m["end"] - 15 or now - idea["at"] > 12:
        return None, "已过复核窗口"
    if any(books[t]["ts"] <= ts for t, ts in zip(m["tokens"], idea["ts"])):
        return None, "等待新报价"
    if not fresh or fresh["at"] < idea["at"] + 1 or not 0 <= now - fresh["at"] <= 2:
        return None, "预测失效"
    if not usable(m, books, now) or fresh["model"] != idea["model"]:
        return None, "行情或模型变更"
    new = rapid.choose(m, books, now, fresh["p"], min_edge)
    if not new or new["side"] != order["side"] or new["cost"] / new["qty"] > order["cost"] / order["qty"] + 1e-9:
        return None, "复核价格或优势变化"
    if new["cost"] > summary["capacity"]:
        return None, "剩余风险额度不足"
    return dict(new, opened=int(now)), "模拟成交"


def forward_ok(rows):
    # One signal per time bucket. All outcomes must be known before validating.
    used = set()
    results = []
    for end, closed, raw in rows:
        if closed is None:
            return False
        if end in used:
            continue
        used.add(end)
        import json

        r = json.loads(raw)
        o = r["shadow"]
        results.append(o["qty"] * (r["label"] if o["side"] == "Up" else 1 - r["label"]) - o["cost"])
    if len(used) < 60 or len({(e + 28800) // 86400 for e in used}) < 14:
        return False
    import statistics

    return statistics.mean(results) > 2 * statistics.stdev(results) / len(results) ** 0.5


class RapidStore(Store):
    """Keep a single connection for the dedicated writer, including its session lock."""

    connection = None

    def execute(self, sql, args=(), *, many=False):
        if not self.dsn:
            return super().execute(sql, args, many=many)
        import psycopg

        with self.lock:
            if self.connection is None:
                self.connection = psycopg.connect(self.dsn, autocommit=True, connect_timeout=6)
                if not self.connection.execute("SELECT pg_try_advisory_lock(73514058)").fetchone()[0]:
                    self.connection.close()
                    raise RuntimeError("Another rapid worker is already active")
            try:
                with self.connection.execute(sql.replace("?", "%s"), args) as cur:
                    if cur.description:
                        return cur.fetchall() if many else cur.fetchone()
            except psycopg.OperationalError as exc:
                # Force a fresh read of the committed ledger after any connection loss.
                raise SystemExit("Rapid database connection lost") from exc


class Engine:
    def __init__(self, db, stream):
        self.db = db
        self.ledger = rapid.Journal(db)
        self.trials = experiments.FastTrials(db, confirm)
        self.spot = spot_lead.Feed()
        self.spot_lead = spot_lead.SpotLead()
        self.stream = stream
        self.markets = {}
        self.rest = {}
        self.ideas = {}
        self.history = {}
        self.errors = {}
        self.paused = True
        self.fits = {m: rapid_models.train([]) for m in rapid.MINUTES}
        self.trained = {}
        self.reviewed = 0

        self.due = {}
        self.jobs = {}
        self.checks = {}
        self.next_check = {}
        self.check_errors = {}
        self.resolver = ThreadPoolExecutor(max_workers=3)
        self.pool = ThreadPoolExecutor(max_workers=5)

    def job(self, key, now, every, call, done):
        # Never overlap the same poll; one slow feed cannot block settlement or the socket.
        pending = self.jobs.get(key)
        if pending and pending.done():
            del self.jobs[key]
            try:
                result = pending.result()
                done(result)
                self.errors.pop(key, None)
            except Exception as exc:
                self.errors[key] = reason(exc)
                log.warning("%s %s", key, self.errors[key])
                if key.startswith("训练"):
                    self.due[key] = now + 180
        if key not in self.jobs and now >= self.due.get(key, 0) and call:
            self.due[key] = now + every
            self.jobs[key] = self.pool.submit(call)

    def settle(self, now):
        # The closed directory can lag individual markets. Query the stored ID,
        # then verify the slug, condition, tokens and resolution before crediting.
        for slug, future in list(self.checks.items()):
            if not future.done():
                continue
            del self.checks[slug]
            try:
                raw = future.result()
                if raw.get("slug") != slug:
                    raise ValueError("market mismatch")
                if self.ledger.settle(raw, now):
                    self.next_check.pop(slug, None)
                self.reviewed = int(now)
                self.check_errors.pop(slug, None)
            except Exception as exc:
                self.check_errors[slug] = reason(exc)
        if self.check_errors:
            self.errors["结算"] = f"{len(self.check_errors)} 场待重试，{next(iter(self.check_errors.values()))}"
        else:
            self.errors.pop("结算", None)
        due = sorted(
            (
                r
                for r in self.ledger.pending.values()
                if r["end"] <= now and self.next_check.get(r["slug"], 0) <= now and r["slug"] not in self.checks
            ),
            key=lambda r: (not r["order"], self.next_check.get(r["slug"], 0), r["end"]),
        )
        for r in due[: max(0, 3 - len(self.checks))]:
            slug = r["slug"]
            self.next_check[slug] = now + 10
            url = feed.GAMMA + "/markets/" + str(int(r["id"]))
            self.checks[slug] = self.resolver.submit(feed.read, url)

    def discover(self, now):
        expected = rapid.slots(now)
        old = set(self.markets) - set(expected)
        for slug in old:
            self.markets.pop(slug)
            self.ideas.pop(slug, None)
            self.history.pop(slug, None)
        if old:
            self.due["目录"] = 0

        def accept(rows):
            self.markets.update({s: m for s, m in rows.items() if s in expected})
            if not self.markets:
                raise ValueError("empty directory")

        self.job(
            "目录", now, 8, (lambda: directory(expected)) if len(self.markets) < len(expected) else None, accept
        )
        self.stream.watch(self.markets.values())
        return expected

    def train(self, now):
        for m in rapid.MINUTES:
            # Avoid two native trainers allocating memory at the same time.
            if any(k.startswith("训练") and k != "训练" + str(m) for k in self.jobs):
                continue

            def accept(result, m=m):
                (fit, stats), (refits, diagnostics) = result
                self.trials.validation[m] = diagnostics
                stats["verified"] = False
                if fit:
                    rows = self.db.execute(
                        """SELECT ends,closed,payload FROM rapid_rounds
                        WHERE minutes=? AND policy=? AND ends BETWEEN ? AND ? ORDER BY ends,slug""",
                        (m, stats["using"], int(now) - 90 * 86400, int(now) - 3600),
                        many=True,
                    )
                    stats["verified"] = forward_ok(rows)
                self.fits[m] = fit, stats
                self.trained[m] = int(time.time())
                self.trials.models[m] = self.trained[m], refits

            def fit_both(m=m):
                # Same single-worker queue for all native fits. Strict validation
                # retains its own one-observation journal and promotion criteria.
                strict = rapid_models.train(self.ledger.samples(m))
                try:
                    samples = directional.samples(self.db, m, time.time())
                    comparison = directional.train(samples)
                except Exception as exc:
                    log.warning("Directional fit skipped: %s", reason(exc))
                    comparison = {}, dict(reason="分时训练暂不可用", failed=True)
                return strict, comparison

            self.job("训练" + str(m), now, 600, fit_both, accept)

    def quotes(self, now):
        live, err = self.stream.read()
        if err:
            self.errors["推送"] = err
        elif live:
            self.errors.pop("推送", None)
        missing = [m for m in self.markets.values() if not usable(m, live, now)]

        def accept(rows):
            self.rest = rows
            if not rows:
                raise ValueError("no snapshots")

        self.job("备用行情", now, 4, (lambda: feed.books(missing)) if missing else None, accept)
        if not missing:
            self.errors.pop("备用行情", None)
        if self.markets and not any(
            usable(m, live, now) or usable(m, self.rest, now) for m in self.markets.values()
        ):
            self.errors["时效"] = "无新鲜双边行情，自动重连及补采中"
        else:
            self.errors.pop("时效", None)
        return live

    def observe(self, m, books, now, row):
        slug = m["slug"]
        if slug in self.ledger.pending:
            r = self.ledger.pending[slug]
            row.update(
                p=r["p"],
                status=r["status"],
                order=r["order"],
                model=r["model"],
                imbalance=r["x"][2],
                momentum=r["x"][4],
            )
            return
        if self.paused:
            row["status"] = "已暂停"
            return
        x = rapid.features(m, books, now, self.history.setdefault(slug, []))
        if now >= m["end"] - 20:
            row["status"] = "临近截止"
            return
        if x is None:
            row["status"] = "积累 30 秒盘口"
            return
        row.update(imbalance=x[2], momentum=x[4])
        if slug not in self.ideas:
            self.ideas[slug] = candidate(m, books, x, now, self.fits[m["minutes"]])

        idea = self.ideas[slug]
        row.update(p=idea["p"], model=idea["model"], status="等待新报价")
        if now - idea["at"] < 1:
            return
        summary = self.ledger.summary(now)
        now = time.time()
        if not usable(m, books, now) or now >= m["end"] - 15:
            return
        horizon = m["minutes"]
        fit, stats = self.fits[horizon]
        fresh = candidate(m, books, x, now, (fit, stats))
        order, status = confirm(m, idea, books, time.time(), summary, fresh)
        if status == "等待新报价":
            return
        r = {k: m[k] for k in ("slug", "id", "tokens", "condition", "end", "coin", "minutes")}
        r.update({k: fresh[k] for k in ("x", "at", "model", "p")})
        row.update(p=fresh["p"], model=fresh["model"])
        if order:
            if fit and now - self.trained.get(horizon, 0) < 1200:
                r.update(policy=stats["using"], shadow=order)
            if self.db.get("retired:fast" + str(horizon), False):
                order, status = None, "策略已淘汰 · 仅观察"
            elif not (fit and stats.get("verified") and r.get("policy")):
                order, status = None, "尚未验证 · 仅观察"
            elif any(v.get("order") and v["end"] == m["end"] for v in self.ledger.pending.values()):
                order, status = None, "同一截止时间已有仓位"
        r.update(status=status, order=order)
        if self.ledger.record(r):
            row.update(status=status, order=order)
        else:
            row["status"] = "暂停或已记录"

    def tick(self, now):
        self.settle(now)
        expected = self.discover(now)
        self.job("现货", now, 2, self.spot.refresh, self.spot.accept)
        self.job("现货基准", now, 30, lambda: self.spot_lead.prepare(expected), lambda _: None)
        self.train(now)
        publish = now >= self.due.get("发布", 0)
        if publish:
            self.due["发布"] = now + 5
            self.paused = bool(
                self.db.execute(
                    "SELECT 1 FROM snapshots WHERE name IN ('paused','rapid_paused') AND payload='true'"
                )
            )
        self.job("实验复盘", now, 60,
                 lambda: trial_policy.load(self.db, int(now), experiments.FAST), self.trials.review)
        self.trials.refresh(expected, self.paused)
        live = self.quotes(now)
        rows = []
        marks = {}
        for slug, (coin, minutes, start) in expected.items():
            row = dict(slug=slug, coin=coin, minutes=minutes, end=start + minutes * 60, status="等待目录")
            rows.append(row)
            m = self.markets.get(slug)
            if not m:
                continue
            if slug in self.ledger.pending:
                previous = self.ledger.pending[slug]
                row.update(
                    p=previous["p"], order=previous["order"], model=previous["model"], status=previous["status"]
                )
            if usable(m, live, now):
                books, source = live, "WebSocket"
            elif usable(m, self.rest, now):
                books, source = self.rest, "REST"
            else:
                if slug not in self.ledger.pending:
                    row.update(status="暂无新鲜双边报价")
                continue
            up, down = [books[t] for t in m["tokens"]]
            row.update(source=source, up=up["asks"][0][0], down=down["asks"][0][0], stamp=min(up["ts"], down["ts"]))
            marks.update({t: books[t] for t in m["tokens"]})
            venues.observe(m, books)
            self.observe(m, books, now, row)
            if not self.paused and self.trials.policy is not None:
                try:
                    self.trials.observe(m, books, now)
                except Exception as exc:
                    log.warning("Experiment skipped: %s", reason(exc))
            if not self.paused:
                try:
                    self.spot_lead.observe(self.db, m, books, now, self.spot)
                except Exception as exc:
                    log.warning("Spot lead skipped: %s", reason(exc))
        self.db.stream_markets = dict(self.markets)
        self.db.stream_marks = marks
        if publish:
            self.spot_lead.publish(self.db)
            self.db.put(
                "rapid",
                dict(
                    at=int(now),
                    mode="paper",
                    trials=self.trials.snapshot(),
                    rows=rows,
                    errors=self.errors,
                    models={m: dict(stats, at=self.trained.get(m)) for m, (_, stats) in self.fits.items()},
                    reviewed=self.reviewed,
                    pending=len(self.ledger.pending),
                    account=self.ledger.summary(now),
                ),
            )

    def run(self, stop):
        try:
            while not stop.is_set():
                try:
                    self.tick(time.time())
                except Exception:
                    log.exception("Rapid tick failed; keep previous snapshot")
                    stop.wait(4)
                stop.wait(1)
        finally:
            self.stream.ends.set()
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.resolver.shutdown(wait=False, cancel_futures=True)


def usable(m, books, now):
    pair = [books.get(t) for t in m["tokens"]]
    return (
        all(
            b
            and b["asks"]
            and b["bids"]
            and 0 < b["bids"][0][0] < b["asks"][0][0] < 1
            and 0 < b["minimum"] <= 1e6
            and -1 <= now - b["ts"] <= 6
            for b in pair
        )
        and abs(pair[0]["ts"] - pair[1]["ts"]) <= 3
    )


def main():
    logging.basicConfig(level=logging.INFO)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    from . import lab

    db = RapidStore()
    engine = Engine(db, Stream())
    pairs = lab.start(db, stop)
    try:
        engine.run(stop)
    finally:
        pairs.stream.ends.set()


if __name__ == "__main__":
    main()

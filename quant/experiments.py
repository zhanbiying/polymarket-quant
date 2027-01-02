"""Forward-only simulations. No permission to promote a strict strategy."""

import json
import logging
import time
from collections import Counter

from . import directional, feed, lab, model, rapid, signals, spot_lead, trial_policy, trial_risk
from .rapid_stream import reason

log = logging.getLogger(__name__)
MODELS = {"momentum": "盘口动量", "lgb": "LightGBM", "cat": "CatBoost"}
FAST = {f"trial_{k}_{m}": f"{name} · {m} 分钟" for m in rapid.MINUTES for k, name in MODELS.items()}
WEATHER = {"wx04": 0.04, "wx12": 0.12}
ORDINARY = {"天气": "prob_weather", "经济": "prob_economy"}
NAMES = {
    **FAST,
    **spot_lead.KEYS,
    "logic": "全市场组合逻辑",
    "fair15": "公允价值 · 15 分钟",
    "fair5": "公允价值 · 5 分钟",
    "adaptive":"自适应做市",
    "horizon": "跨周期配对",
    "wx04": "气象 · 4%",
    "wx12": "气象 · 12%",
    "prob_weather": "普通实验 · 天气",
    "prob_economy": "普通实验 · 经济",
}
EDGE = trial_policy.EDGE


class FastTrials:
    """Recheck a new idea on changed books, with at most one fill per model and slug."""

    def __init__(self, db, confirm):
        self.db = db
        self.confirm = confirm
        self.models = {}
        self.validation = {}
        self.sampled = set()
        self.history = {}
        self.ideas = {}
        self.filled = {}
        self.seen = set()
        self.last_check = {}
        self.policy = None
        trial_policy.setup(db)
        self.due = {}
        self.counts = {key: Counter() for key in FAST}
        self.last = {}
        self.active = set()

    def refresh(self, expected, paused):
        active = set(expected)
        if active != self.active:
            self.history = {s: v for s, v in self.history.items() if s in active}
            self.due = {s: v for s, v in self.due.items() if s[0] in active}
            self.ideas = {s: v for s, v in self.ideas.items() if s[0] in active}
            self.filled = {
                (slug, key): json.loads(data)["side"]
                for key, slug, data in self.db.execute(
                    "SELECT strategy,identity,details FROM lab_trades WHERE closed IS NULL", many=True
                )
                if key in FAST and slug in active
            }
            self.seen = set()
            if active:
                placeholders = ",".join("?" for _ in active)
                self.seen.update(
                    self.db.execute(
                        f"SELECT slug,strategy,phase FROM rapid_probes WHERE slug IN ({placeholders})",
                        tuple(active),
                        many=True,
                    )
                )
            self.sampled = {pair for pair in self.sampled if pair[0] in active}
            self.active = active
        if paused:
            self.ideas.clear()
            self.history.clear()

    def review(self, policy):
        self.policy = policy
        self.db.trial_risk = policy.risk
        self.ideas.clear()  # both quotes must be judged by the same policy
        self.db.put("lab:trialReview", dict(policy.report(FAST), trials=self.snapshot(), training=self.validation))

    def observe(self, m, books, now):
        slug, minutes = m["slug"], m["minutes"]
        if not m["start"] <= now < m["end"] - 20:
            return
        x = rapid.features(m, books, now, self.history.setdefault(slug, []))
        if x is None:
            return
        minute = int(now - m["start"]) // 60
        vectors = directional.features(m, books, x)
        if (slug, minute) not in self.sampled and now < m["end"] - 20:
            directional.sample(self.db, m, now, vectors)
            self.sampled.add((slug, minute))
        if self.policy is None:
            self.review(trial_policy.load(self.db, int(now), FAST))
        if not 0 <= now - self.policy.at <= trial_policy.MAX_AGE:
            self.ideas.clear()
            for code in MODELS:
                self.last[f"trial_{code}_{minutes}"] = "等待更新复盘"
            return
        if now >= m["end"] - 20:
            return
        phase = trial_policy.window(now - m["start"])
        trained, models = self.models.get(minutes, (0, {}))
        choices = []
        for code, name in MODELS.items():
            key = f"trial_{code}_{minutes}"
            identity = slug, key
            if (*identity, phase) in self.seen or now < self.due.get(identity, 0):
                continue
            generation = 0 if code == "momentum" else trained
            if code != "momentum" and (name not in models or not 0 <= now - trained < 1200):
                self.last[key] = "等待有效训练" if name in models else "积累分时样本"
                if self.validation.get(minutes, {}).get("failed"):
                    self.last[key] = "分时训练暂不可用"
                self.ideas.pop(identity, None)
                continue
            old = self.ideas.get(identity)
            stamps = [books[t]["ts"] for t in m["tokens"]]
            if old and (now - old["at"] > 12 or generation != old["generation"] or old["minute"] != minute):
                self.ideas.pop(identity)
                old = None
            if old and (now - old["at"] < 1 or any(t <= v for t, v in zip(stamps, old["ts"]))):
                continue
            if code == "momentum":
                up = rapid.baseline(x)
                p = (up, 1 - up)
            else:
                p = directional.probabilities(models[name], vectors)
            if not old:
                self.counts[key]["evaluated"] += 1
                leg = rapid.choose(m, books, now, p, EDGE)
                if not leg:
                    self.due[identity] = now + 10
                    self.last[key] = "优势或深度不足"
                    continue
                self.ideas[identity] = dict(
                    at=now, p=p, model=name, leg=leg, ts=stamps, generation=generation, minute=minute
                )
                self.last[key] = "等待双边新报价"
                continue
            self.ideas.pop(identity)
            self.due[identity] = now + 10
            checked = time.time()
            order, status = self.confirm(
                m,
                old,
                books,
                checked,
                dict(block="", capacity=10),
                dict(at=now, model=name, p=p),
                min_edge=EDGE,
            )
            self.last[key] = status
            if (not order or checked >= m["end"] - 20 or int(checked - m["start"]) // 60 != minute
                    or checked - self.policy.at > trial_policy.MAX_AGE or (generation and checked - generation >= 1200)):
                self.counts[key]["rejected"] += 1
                self.last[key] = status if not order else "入场复核已过期"
                continue
            idx = order["side"] == "Down"
            first = self.policy.decide(key, phase, order["side"], old["p"][idx])
            decision = self.policy.decide(key, phase, order["side"], p[idx])
            self.last_check[key] = dict(decision, side=order["side"], coin=m["coin"], checked=int(checked))
            # Preserve the raw counterfactual even after an earlier fill, rejection or duplicate.
            if not trial_policy.save(self.db, key, checked, m, order, decision):
                self.last[key] = "已采样或暂停"
                continue
            self.seen.add((*identity, phase))
            self.counts[key]["probes"] += 1
            if identity in self.filled:
                self.last[key] = "已成交，仅比较时段"
                continue
            first_edge = first["adjusted"] - old["leg"]["cost"] / old["leg"]["qty"]
            edge = decision["adjusted"] - order["cost"] / order["qty"]
            if min(first_edge, edge) < decision["required"]:
                if min(first_edge, edge) < EDGE:
                    blocked = "校准后优势不足"
                elif decision["timing"] >= decision["context"]:
                    blocked = "入场时段表现偏弱"
                else:
                    blocked = "当前行情下表现偏弱"
                self.last[key] = blocked
                self.counts[key]["filtered"] += 1
                continue
            if first_edge * old["leg"]["qty"] < trial_risk.MIN_EV:
                self.last[key] = "首次报价预期收益不足"
                self.counts[key]["filtered"] += 1
                continue
            scores = self.validation.get(minutes, {}).get("scores", {}).get(name, {})
            passed = scores.get(order["side"], {}).get(str(minute), {}).get("passed", False)
            reason = trial_risk.check(
                self.db, key, m, books, checked, order, decision["adjusted"],
                qualified=code == "momentum" or passed,
            )
            if reason:
                self.last[key] = reason
                self.counts[key]["filtered"] += 1
                continue
            details = dict(
                order,
                slug=slug,
                id=m["id"],
                title=m["title"],
                condition=m["condition"],
                tokens=m["tokens"],
                end=m["end"],
                coin=m["coin"],
                minutes=minutes,
                model=name,
                prob=decision["adjusted"],
                edge=edge,
                decision=decision,
                trained=generation,
                first=old["at"],
            )
            choices.append((edge - decision["required"], key, details))

        # Keep the largest remaining margin on simultaneous confirmations. A
        # prior fill remains binding on later ticks and across worker restarts.
        for _, key, order in sorted(choices, key=lambda v: (-v[0], v[1])):
            if any(self.filled.get((slug, other)) == order["side"] for other in self.policy.linked[key]):
                self.last[key] = "过滤同场同向重复"
                self.counts[key]["duplicates"] += 1
                continue
            at = time.time()
            if (
                at - now > 2
                or at - order["first"] > 12
                or at >= m["end"] - 20
                or int(at - m["start"]) // 60 != minute
                or at - self.policy.at > trial_policy.MAX_AGE
                or (order["trained"] and at - order["trained"] >= 1200)
                or any(not -1 <= at - books[t]["ts"] <= 6 for t in m["tokens"])
            ):
                self.last[key] = "入场复核已过期"
                continue
            if lab.record(self.db, key, slug, at, order["cost"], order):
                self.filled[slug, key] = order["side"]
                self.counts[key]["filled"] += 1
                self.last[key] = "模拟成交"
            else:
                self.last[key] = "暂停、重复或达到上限"

    def snapshot(self):
        return {
            k: dict(c, status=self.last.get(k, "积累盘口"), check=self.last_check.get(k))
            for k, c in self.counts.items()
        }


def settle_fast(db):
    """Reuse the identity-checked result, with a direct fallback for missing observations."""
    rows = db.execute(
        """SELECT t.strategy,t.identity,t.cost,t.details,r.payload
        FROM lab_trades t LEFT JOIN rapid_rounds r ON r.slug=t.identity AND r.closed IS NOT NULL
        WHERE t.closed IS NULL
          AND (substr(t.strategy,1,6)='trial_' OR substr(t.strategy,1,10)='spot_lead_')
        ORDER BY t.opened""",
        many=True,
    )
    errors = []
    fetched = {}
    for key, slug, cost, data, closed in rows:
        leg = json.loads(data)
        now = time.time()
        if now < leg["end"]:
            continue
        try:
            if closed:
                result = json.loads(closed)
                if any(leg[k] != result.get(k) for k in ("id", "condition", "tokens", "slug", "end")):
                    raise ValueError("wrong resolution identity")
                up = result["label"]
            else:
                if now - leg["end"] < 60:
                    continue
                if slug not in fetched:
                    fetched[slug] = feed.read(feed.GAMMA + "/markets/" + str(int(leg["id"])))
                up = rapid.label(leg, fetched[slug])
            if up in (0, 0.5, 1):
                value = up if leg["side"] == "Up" else 1 - up
                lab.settle(db, key, slug, time.time(), leg["qty"] * value - cost)
        except Exception as exc:
            errors.append(reason(exc))
    lab.publish(db, "trialClose", error=errors[0] if errors else None)


def regular(db):
    """Evaluate each category on its own ledger without bypassing V3 validation."""
    errors = []
    checks = {}
    for group, key in ORDINARY.items():
        try:
            stats = checks[key] = dict(status="等待有效训练", evaluated=0, filled=0)
            mfit = db.get("model:" + group, {})
            now = time.time()
            if mfit.get("version") != 2 or "slope" not in mfit or not 0 <= now - mfit.get("updated", 0) < 86400:
                continue
            stats.update(status="等待符合期限的市场")
            rows = feed.page(group=group, start=int(now + 72000), end=int(now + 100800), limit=40)[0]
            rows = [m for m in rows if m["sides"] == ["Yes", "No"]]
            if rows:
                stats.update(status="等待新报价")
            books = feed.books(rows) if rows else {}
            for m in rows:
                now = time.time()
                if not 72000 <= m["end"] - now <= 100800 or now - mfit["updated"] >= 86400:
                    continue
                y, n = (books.get(t) for t in m["tokens"])
                if not y or not n or not y["bids"] or not y["asks"] or abs(y["ts"] - n["ts"]) > 3:
                    continue
                if not -1 <= now - y["ts"] <= 6 or not -1 <= now - n["ts"] <= 6:
                    continue
                if not all(b["asks"] and b["bids"] and 0 < b["bids"][0][0] < b["asks"][0][0] < 1 for b in (y, n)):
                    continue
                stats["evaluated"] += 1
                if not stats["filled"]:
                    stats.update(status="优势或深度不足")
                mid = (y["bids"][0][0] + y["asks"][0][0]) / 2
                p = model.predict(mfit, mid)
                for i, prob in enumerate((p, 1 - p)):
                    leg = signals.quote(m, i, books, now, 5)
                    if leg and prob - leg["cost"] / 5 >= 0.02:
                        placed = lab.record(
                            db, key, m["event"], now, leg["cost"], dict(leg, prob=prob, trained=mfit["updated"])
                        )
                        stats["filled"] += int(placed)
                        stats.update(status="本批有成交" if stats["filled"] else "暂停、重复或达到上限")
                        break
        except Exception as exc:
            checks[key] = dict(status="数据源重试中")
            errors.append(reason(exc))
    lab.publish(db, "regularTrials", rows=checks, error=errors[0] if errors else None)

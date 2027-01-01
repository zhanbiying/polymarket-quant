"""Point-in-time forecasts for contracts resolved by airport METAR observations."""

from urllib.error import HTTPError
import math
import re
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit, parse_qs
from . import feed, lab, signals
from .rapid_stream import reason

STATIONS = "https://aviationweather.gov/api/data/stationinfo"
RUNS = "https://single-runs-api.open-meteo.com/v1/forecast"
MODELS = ("gfs_global", "icon_global", "ecmwf_ifs025")


def contract(raw):
    src = urlsplit(raw.get("resolutionSource") or "")
    station = parse_qs(src.query).get("ids", [""])[0]
    if (
        src.hostname != "aviationweather.gov"
        or src.path != "/api/data/metar"
        or not re.fullmatch("[A-Z0-9]{4}", station)
    ):
        return
    title = raw["question"].lower()
    if not title.startswith("will the highest temperature"):
        return
    day = re.search(r" on ([A-Za-z]+ [0-9]{1,2})\?", title)
    band = re.fullmatch(
        r"(-?\d+)(?:-(-?\d+))?°([FC])( or higher| or below)?", raw.get("groupItemTitle", "").strip()
    )
    if not day or not band:
        return
    m = feed.market(raw, "天气")
    if not m or m["sides"] != ["Yes", "No"]:
        return
    target = datetime.fromtimestamp(m["end"], timezone.utc).date()
    if target.strftime("%B %d").replace(" 0", " ").lower() != day[1]:
        return
    lo = int(band[1]) - 0.5 if band[4] != " or below" else None
    hi = int(band[2] or band[1]) + 0.5 if band[4] != " or higher" else None
    if band[3] == "F":
        lo = (lo - 32) / 1.8 if lo is not None else None
        hi = (hi - 32) / 1.8 if hi is not None else None
    return dict(m, station=station, date=str(target), lo=lo, hi=hi, cut=m["end"] - 86400)


def forecast(m):
    rows = feed.read(STATIONS, {"ids": m["station"], "format": "json"})
    loc = next(r for r in rows if r.get("icaoId") == m["station"])
    try:
        return read_run(m, loc, 2)
    except HTTPError as e:
        if e.code != 400:
            raise
    # A member can be late in the archive. Only fall back to an earlier cycle.
    return read_run(m, loc, 3)


def read_run(m, loc, lead):
    run = str(date.fromisoformat(m["date"]) - timedelta(days=lead)) + "T00:00"
    if feed.epoch(run + "Z") + 12 * 3600 > min(m["cut"], time.time()):
        raise ValueError("future forecast")
    obj = feed.read(
        RUNS,
        dict(
            latitude=loc["lat"],
            longitude=loc["lon"],
            models=",".join(MODELS),
            run=run,
            hourly="temperature_2m",
            timezone="auto",
            forecast_days=5,
        ),
    )
    series = obj["hourly"]
    hours = [i for i, t in enumerate(series["time"]) if t[:10] == m["date"]]
    maxima = {}
    for name in MODELS:
        key = "temperature_2m_" + name
        if key not in series:
            continue
        xs = [series[key][i] for i in hours]
        if len(xs) >= 23 and all(x is not None and -90 < x < 65 for x in xs):
            maxima[name] = max(xs)
    if len(maxima) < 2:
        raise ValueError("incomplete forecast")
    return dict(maxima=maxima, run=run, zone=obj["timezone"])


def probability(m, fc):
    xs = list(fc["maxima"].values())
    d = statistics.NormalDist(statistics.mean(xs), max(1.5, statistics.pstdev(xs)))
    return round((1 if m["hi"] is None else d.cdf(m["hi"])) - (0 if m["lo"] is None else d.cdf(m["lo"])), 6)


def contracts(closed, cursor=""):
    now = int(time.time())
    params = dict(
        tag_id=feed.TAGS["天气"],
        order="endDate",
        ascending="false" if closed else "true",
        limit=100,
        closed=str(closed).lower(),
        end_date_max=feed.iso(now if closed else now + 72 * 3600),
    )
    if cursor:
        params["after_cursor"] = cursor
    if not closed:
        params.update(active="true", end_date_min=feed.iso(now + 20 * 3600))
    data = feed.read(feed.GAMMA + "/markets/keyset", params)
    out = []
    for raw in data["markets"]:
        try:
            m = contract(raw)
            if not m:
                continue
            if closed:
                y = feed.resolution(raw)
                if not y or y[0] not in [0, 1] or feed.epoch(raw["startDate"]) >= m["cut"]:
                    continue
                m.update(label=y[0], known=feed.epoch(raw["closedTime"]))
                if m["known"] > now:
                    continue
            elif (
                not raw.get("acceptingOrders")
                or not raw.get("enableOrderBook")
                or raw.get("closed")
                or raw.get("archived")
                or raw.get("tradingEligible") is False
            ):
                continue
            out.append(m)
        except (ValueError, KeyError, IndexError, TypeError):
            continue
    return out, data.get("next_cursor") or ""


def replay(db):
    state = db.get("training:wx-history", {})
    rows, cursor = contracts(True, state.get("cursor", ""))
    cache = state.get("cache", {})
    # Retain independent station-days and a matched market benchmark.
    groups = {}
    for m in rows:
        groups.setdefault(m["station"] + m["date"], []).append(m)
    issues = []
    for k, group in list(groups.items())[:4]:
        if k in cache:
            continue
        try:
            fc = forecast(group[0])
        except Exception as exc:
            issues.append(reason(exc))
            continue
        for m in sorted(group, key=lambda m: -probability(m, fc))[:3]:
            try:
                past = feed.historical(m)
            except Exception as exc:
                issues.append(reason(exc))
                break
            if not past:
                continue
            p = probability(m, fc)
            cache[k] = dict(
                id=m["id"],
                date=m["date"],
                title=m["title"],
                label=m["label"],
                p=p,
                mid=past["price"],
                run=fc["run"],
                cut=m["cut"],
                station=m["station"],
            )
            break
        if k in cache:
            db.put("training:wx-history", dict(cache=cache, cursor=state.get("cursor", "")))
    cache = dict(sorted(cache.items(), key=lambda t: t[1]["cut"], reverse=True)[:800])
    db.put("training:wx-history", dict(cache=cache, cursor=cursor if len(cache) < 800 else ""))
    scores = list(cache.values())

    def brier(key):
        return round(statistics.mean((r[key] - r["label"]) ** 2 for r in scores), 5) if scores else None

    lab.publish(
        db,
        "history",
        n=len(scores),
        error=issues[0] if issues else None,
        brier=brier("p"),
        market=brier("mid"),
        rows=scores[:5],
    )


def live(db):
    markets, _ = contracts(False)
    cache = db.get("training:wx-fc", {})
    cache = {k: v for k, v in cache.items() if v["end"] > time.time()}
    issues = []
    out = []
    requested = set()
    for m in markets:
        key = m["station"] + m["date"]
        if key not in cache and key not in requested and len(requested) < 4:
            requested.add(key)
            try:
                cache[key] = dict(forecast(m), end=m["end"])
            except Exception as exc:
                issues.append(reason(exc))
        if key in cache:
            out.append(dict(m, p=probability(m, cache[key]), fc=cache[key]))
    db.put("training:wx-fc", cache)
    rows = []
    if out:
        books = feed.books(out[:40])
        for m in out[:40]:
            now = time.time()
            legs = [(p, signals.quote(m, i, books, now, 5)) for i, p in enumerate((m["p"], 1 - m["p"]))]
            good = [(p - o["cost"] / 5, o) for p, o in legs if o]
            edge, o = max(good, key=lambda q: q[0]) if good else (None, None)
            rows.append(
                dict(
                    title=m["title"],
                    station=m["station"],
                    p=m["p"],
                    run=m["fc"]["run"],
                    n=len(m["fc"]["maxima"]),
                    side=o["side"] if o else None,
                    edge=edge,
                )
            )
            if edge is not None and 20 * 3600 <= m["end"] - now <= 28 * 3600:
                from .experiments import WEATHER

                for key, threshold in {"weather": 0.08, **WEATHER}.items():
                    if edge >= threshold:
                        lab.record(
                            db,
                            key,
                            m["station"] + m["date"],
                            now,
                            o["cost"],
                            dict(
                                o,
                                prob=m["p"] if o["side"] == "Yes" else 1 - m["p"],
                                fc=m["fc"],
                                edge=edge,
                                threshold=threshold,
                            ),
                        )
    lab.publish(
        db,
        "weather",
        rows=sorted(rows, key=lambda z: z["edge"] if z["edge"] is not None else -1, reverse=True)[:8],
        total=len(markets),
        covered=len(rows),
        error=issues[0] if issues else None,
        **lab.summary(db, "weather"),
    )

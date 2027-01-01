"""Public Polymarket data only. No trading routes, wallet or signing code."""

import gzip
import threading
from http.client import HTTPSConnection, HTTPException
import json
import re
import ssl
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from http.client import IncompleteRead, RemoteDisconnected
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, Request, build_opener

import certifi

GAMMA = "https://gamma-api.polymarket.com"
DATA = "https://data-api.polymarket.com/v2"
BOOKS = "https://clob.polymarket.com/books"
TAGS = {"天气": 84, "经济": 100328}
CTX = ssl.create_default_context(cafile=certifi.where())


def read(url, params=None, payload=None):
    if params:
        url += "?" + urlencode(params)
    if payload is not None and url != BOOKS:
        raise ValueError("仅允许批量查询订单簿")
    request = Request(
        url,
        json.dumps(payload).encode() if payload else None,
        {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Content-Type": "application/json",
            "User-Agent": "PolymarketQuant/0.1 paper-research",
        },
    )
    for attempt in range(2):
        try:
            with build_opener(HTTPSHandler(context=CTX)).open(request, timeout=6 if payload else 11) as resp:
                # Socket timeouts reset after each packet. Bound slow but continuous transfers too.
                deadline = time.monotonic()+45
                chunks = bytearray()
                while chunk := resp.read1(65536):
                    if time.monotonic()>deadline or len(chunks)>16*1024*1024:
                        raise TimeoutError("response budget exceeded")
                    chunks.extend(chunk)
                if resp.headers.get("Content-Encoding") == "gzip":
                    return json.loads(gzip.decompress(chunks))
                return json.loads(chunks)
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt:
                raise
        except (TimeoutError, URLError, IncompleteRead, RemoteDisconnected, ConnectionError):
            if attempt:
                raise
        time.sleep(0.4)


def epoch(s):
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def array(v):
    return json.loads(v) if isinstance(v, str) else v


def market(m, group=""):
    tokens = array(m.get("clobTokenIds") or [])
    sides = array(m.get("outcomes") or [])
    if (
        len(sides) != 2
        or len(tokens) != 2
        or tokens[0] == tokens[1]
        or not all(isinstance(t, str) and t.isdigit() for t in tokens)
    ):
        return None
    fee = m.get("feeSchedule") or {}
    rate = 0 if m.get("feesEnabled") is False else None
    if (
        rate is None
        and fee.get("exponent") == 1
        and isinstance(fee.get("rate"), (float, int))
        and 0 <= fee["rate"] <= 1
    ):
        rate = fee["rate"]
    event = (m.get("events") or [{}])[0]
    named = (m.get("groupItemTitle") or "").strip()
    neg = (
        m.get("negRisk") is True
        and event.get("negRisk") is True
        and sides == ["Yes", "No"]
        and not m.get("negRiskOther")
        and named
        and not re.search(r"other|placeholder|unnamed|^team [a-z]$", named, re.I)
    )
    key = m.get("onchainEventId") or m.get("negRiskMarketID") or event.get("negRiskMarketID")
    return dict(
        id=str(m["id"]),
        title=m["question"],
        tokens=tokens,
        minimum=float(m.get("orderMinSize") or 0),
        sides=sides,
        condition=m["conditionId"],
        event=str(event.get("id") or m["id"]),
        slug=event.get("slug", ""),
        end=epoch(m["endDate"]),
        rate=rate,
        volume=float(m.get("volume24hr") or 0),
        category=group,
        neg=key if neg and event.get("id") else None,
        outcome=named,
    )


def page(cursor="", group="", closed=False, start=None, end=None, limit=100, order="volume24hr"):
    params = {
        "limit": limit,
        "closed": str(closed).lower(),
        "order": "endDate" if closed else order,
        "ascending": "false",
    }
    if not closed:
        params["active"] = "true"
    if cursor:
        params["after_cursor"] = cursor
    if group:
        params["tag_id"] = TAGS[group]
    if start:
        params["end_date_min"] = iso(start)
    if end:
        params["end_date_max"] = iso(end)
    result = read(GAMMA + "/markets/keyset", params)
    rows = []
    for raw in result["markets"]:
        try:
            item = market(raw, group)
            if item is None:
                continue
            if closed:
                value = resolution(raw)
                if value is None or value[0] not in (0, 1) or not raw.get("closedTime"):
                    continue
                item.update(label=value[0], known=epoch(raw["closedTime"]))
            elif (
                raw.get("closed")
                or raw.get("archived")
                or not raw.get("acceptingOrders")
                or not raw.get("enableOrderBook")
                or raw.get("tradingEligible") is False
            ):
                continue
            rows.append(item)
        except (ValueError, TypeError, IndexError, KeyError, AttributeError):
            continue
    return rows, result.get("next_cursor") or "", len(result["markets"])


def resolution(raw):
    if not raw.get("closed") or "resolved" not in (
        raw.get("resolutionStatus"),
        raw.get("umaResolutionStatus"),
    ):
        return None
    values = [float(v) for v in array(raw.get("outcomePrices") or [])]
    if values in ([0, 1], [1, 0], [0.5, 0.5]):
        return values


def payout(leg):
    raw = read(GAMMA + "/markets/" + str(int(leg["id"])))
    values = resolution(raw)
    if not values or raw.get("conditionId") != leg["condition"]:
        return None
    return values[array(raw["clobTokenIds"]).index(leg["token"])]


def books(markets):
    wanted = {token: m["condition"] for m in markets for token in m["tokens"]}
    result = {}
    tokens = list(wanted)
    for pos in range(0, len(tokens), 100):
        raw = batch(tokens[pos : pos + 100])
        for row in raw:
            if not isinstance(row, dict) or not row.get("asset_id"):
                continue
            token = row["asset_id"]
            if token not in wanted or row.get("market") != wanted[token]:
                continue
            try:
                levels = {}
                for name in ("asks", "bids"):
                    pairs = [(float(p["price"]), float(p["size"])) for p in row[name]]
                    levels[name] = sorted(
                        [(p, q) for p, q in pairs if 0 < p < 1 and 0 < q < 1e12], reverse=name == "bids"
                    )[:15]
                if levels["asks"] and levels["bids"] and levels["bids"][0][0] >= levels["asks"][0][0]:
                    continue
                result[token] = dict(
                    ts=int(row["timestamp"]) / 1000, minimum=float(row["min_order_size"]), **levels
                )
            except (ValueError, TypeError, KeyError):
                continue
    return result


def historical(item):
    # Use only a complete hour bucket known at least 24 h before expiry.
    cutoff = item["end"] - 86400
    if item["known"] <= cutoff or item["sides"] != ["Yes", "No"]:
        return None
    bucket = 10800 if time.time() - cutoff > 85 * 86400 else 3600
    payload = read(
        DATA + "/prices-history",
        {
            "token_id": item["tokens"][0],
            "start": cutoff - 2 * bucket,
            "end": cutoff,
            "bucket_seconds": bucket,
        },
    )
    points = [
        (p["timestamp"], float(p["price"]))
        for p in payload["data"]
        if 0 < p["resolution_seconds"] <= bucket
        and cutoff - 2 * bucket <= p["timestamp"]
        and p["timestamp"] + p["resolution_seconds"] <= cutoff
        and 0 < float(p["price"]) < 1
    ]
    if not points:
        return None
    return {
        **{k: item[k] for k in ("id", "event", "known", "label", "category")},
        "at": cutoff,
        "price": max(points)[1],
    }


def leaderboard(limit=10):
    return read(DATA + "/leaderboard", {"time_period": "month", "limit": limit})["data"]


def wallet(row, *, trades=True):
    addr = row["user_id"]
    if not re.fullmatch("0x[0-9a-fA-F]{40}", addr):
        raise ValueError("无效的公开地址")
    history = read(DATA + "/user-pnl", {"user": addr, "interval": "1m", "fidelity": "1d"})
    points = sorted(
        (p["timestamp"], float(p["position_pnl"]))
        for p in history["data"]["points"]
        if p.get("position_pnl") is not None
    )
    peak, dd = float("-inf"), 0
    for _, amount in points:
        peak = max(peak, amount)
        dd = max(dd, peak - amount)
    changes = [b[1] - a[1] for a, b in zip(points, points[1:])]
    recent = read(DATA + "/trades", {"user": addr, "limit": 5})["data"] if trades else []
    return dict(
        address=addr,
        name=row.get("user_name") or addr[:10],
        rank=row["rank"],
        pnl=row["pnl"],
        volume=row["volume"],
        drawdown=dd if changes else None,
        positive=sum(x > 0 for x in changes),
        days=len(changes),
        trades=[
            {k: t.get(k) for k in ("title", "price", "side", "outcome", "size", "timestamp")}
            for t in recent
            if t.get("proxy_wallet", "").lower() == addr.lower()
        ],
    )


def single_book(token):
    try:
        return read("https://clob.polymarket.com/book", {"token_id": token})
    except (HTTPError, OSError, ValueError):
        return None


_pool = threading.local()


def book_request(tokens):
    """Reuse a TLS connection per polling thread and request compressed public CLOB books only."""
    payload=json.dumps([{"token_id":t} for t in tokens])
    for attempt in range(2):
        if getattr(_pool,"conn",None) is None:
            _pool.conn=HTTPSConnection("clob.polymarket.com",timeout=10,context=CTX)
        try:
            _pool.conn.request("POST","/books",body=payload,headers={
                "Content-Type":"application/json","Accept-Encoding":"gzip","User-Agent":"PolymarketQuant/0.1 paper-research"})
            r=_pool.conn.getresponse()
            data=r.read()
            if r.status!=200:
                raise HTTPError(BOOKS,r.status,r.reason,r.headers,None)
            return json.loads(gzip.decompress(data) if r.getheader("Content-Encoding")=="gzip" else data)
        except HTTPError:
            raise
        except (HTTPException,OSError,ValueError):
            _pool.conn.close()
            _pool.conn=None
            if attempt:
                raise


def batch(tokens):
    from concurrent.futures import ThreadPoolExecutor

    try:
        return book_request(tokens)
    except HTTPError as error:
        if error.code not in (400, 404, 405, 502, 503, 504):
            raise
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(single_book, tokens[:12]))

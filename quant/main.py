import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles

from . import evidence, feed, ledger
from .store import Store
from .worker import Worker


def application(store=None, run=True):
    @asynccontextmanager
    async def lifespan(app):
        app.state.db = store or Store()
        app.state.worker = Worker(app.state.db)
        if run:
            app.state.worker.start()
        try:
            yield
        finally:
            app.state.worker.close()

    app = FastAPI(title="Polymarket Quant · 模拟研究", lifespan=lifespan)

    @app.get("/api/health")
    def health():
        app.state.db.get("cycle")
        return {"mode": "paper"}

    @app.get("/api/state")
    def snapshot():
        db = app.state.db.dashboard()
        now = int(time.time())
        keys = ("全市场", "热门", "天气", "经济", "天气训练", "经济训练", "钱包", "结算")
        return dict(
            mode="paper",
            now=now,
            paused=db.get("paused", False),
            latest=db.get("latest"),
            cycle={k: v for k, v in db.get("cycle", {}).items() if k != "cursor"},
            stats=db.get("stats", {}),
            history=db.get("history", []),
            health={k: db.get("health:" + k) for k in keys},
            market=[r for r in db.get("opportunities", []) if now - r["at"] < 300],
            models={g: db.get("model:" + g, {}) for g in feed.TAGS},
            evidence=evidence.report(db.get("trial:orders", {}), now),
            focus={g: db.get("focus:" + g, {}) for g in feed.TAGS},
            wallets=db.get("wallets", {}),
            account=ledger.summary(db.get("ledger", ledger.empty()), now),
        )

    @app.post("/api/control/{action}")
    def change(action: str, request: Request):
        if (
            request.headers.get("x-paper-control") != "1"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            raise HTTPException(403)
        worker = app.state.worker
        with worker.control:
            if action in ("pause", "resume"):
                worker.store.put("paused", action == "pause")
            elif action == "refresh":
                if time.monotonic() - worker.last_refresh < 10:
                    raise HTTPException(429)
                worker.last_refresh = time.monotonic()
                worker.wake.set()
            else:
                raise HTTPException(404)
        return {"mode": "paper", "action": action}

    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="dashboard")
    return app


app = application()

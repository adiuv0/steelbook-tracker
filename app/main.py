"""Web UI, JSON API and the background scheduler."""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import config, news, shops, storage
from .db import DB
from .jobs import Tracker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("steelbook")

settings = config.load()
db = DB(settings.db_path)
tracker = Tracker(settings, db)
# Checked once: a container's mounts cannot change while it runs.
data_storage = storage.check(settings.data_dir)
if data_storage.persistent is False:
    log.warning("DATA IS NOT BEING KEPT: %s. Purchased and hidden marks will be lost when the "
                "container is updated. Map %s to a folder on the server (see the README).",
                data_storage.detail, settings.data_dir)
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))
background: set[asyncio.Task] = set()  # keeps manually started scans from being garbage-collected


def _seconds_until(hhmm: str, now: datetime | None = None) -> float:
    """Seconds until the next HH:MM in local time; anything unreadable means 09:00."""
    now = now or datetime.now()
    try:
        hour, minute = (int(x) for x in hhmm.split(":"))
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        target = now.replace(hour=9, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def scan_loop():
    if settings.run_on_start:
        await asyncio.sleep(5)
        await tracker.run_scan()
    while True:
        try:
            delay = tracker.next_scan_delay()
        except Exception:  # e.g. the database is briefly locked; the loop must survive
            log.exception("could not work out the next scan time")
            delay = settings.poll_hours * 3600
        await asyncio.sleep(delay)
        await tracker.run_scan()


async def shop_loop():
    """The shops take one quick request each (or one page in a browser), so they are read
    more often than Blu-ray.com.

    The tracker keeps a time for each shop (a shop that said "too many requests" comes
    round again sooner than the rest, and no sooner than it should), so this only
    sleeps until the next one is due.
    """
    if not tracker.shops:
        return
    while True:
        try:
            delay = tracker.next_shop_delay()
        except Exception:  # e.g. the database is briefly locked; the loop must survive
            log.exception("could not work out the next shop read")
            delay = tracker.shop_poll_minutes * 60
        await asyncio.sleep(delay)
        await tracker.run_shops(due_only=True)


async def digest_loop():
    while True:
        await asyncio.sleep(_seconds_until(settings.digest_time))
        try:
            log.info(await tracker.send_digest())
        except Exception:
            log.exception("digest failed")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [asyncio.create_task(loop()) for loop in (scan_loop, shop_loop, digest_loop)]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Steelbook Tracker", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

VIEWS = [
    ("upcoming", "Upcoming"),
    ("preorder", "Preorder live"),
    ("purchased", "Purchased"),
    ("duplicates", "Duplicates"),
    ("hidden", "Hidden"),
    ("all", "All"),
]


def _counts(today: str) -> dict:
    """What each view holds: Blu-ray.com's entries, and the shops' where a view has those."""
    counts = db.counts(today)
    for view in ("purchased", "duplicates"):
        counts[view] += len(db.shop_entries(view, (shop.key for shop in tracker.shops)))
    return counts


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, view: str = "upcoming"):
    today = date.today().isoformat()
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "view": view,
            "views": VIEWS,
            "releases": db.list_releases(view, today),
            "shop_entries": db.shop_entries(view, (shop.key for shop in tracker.shops)),
            "counts": _counts(today),
            "health": db.health(),
            "last_run": tracker.last_run,
            "last_result": tracker.last_result,
            "scanning": tracker.lock.locked(),
            "today": today,
            "notifications_configured": bool(settings.ha_webhook_url),
            "data_persistent": data_storage.persistent,
            "data_dir": str(settings.data_dir),
            "shops": tracker.shops,
            "shop_counts": db.shop_counts(),
            "shop_items": db.shop_in_stock(shop.key for shop in tracker.shops),
            "shop_names": {shop.key: shop.name for shop in tracker.shops},
            "all_shop_names": {shop.key: shop.name for shop in shops.SHOPS},
            "shop_poll_minutes": tracker.shop_poll_minutes,
            "shop_reader": tracker.reader_name,
            "last_shop_run": tracker.last_shop_run,
            "last_shop_result": tracker.last_shop_result,
            "shops_checking": tracker.shop_lock.locked(),
            "shops_quiet": tracker.shops_quiet(),
            "news": {"name": news.NAME, "url": news.SITE_URL} if settings.news_enabled else None,
            "headlines": db.recent_headlines() if settings.news_enabled else [],
        },
    )


class Flag(BaseModel):
    value: bool


@app.post("/api/releases/{rid}/{flag}")
async def set_flag(rid: int, flag: str, body: Flag):
    if flag not in {"purchased", "hidden", "wanted"}:
        raise HTTPException(404)
    if db.get_release(rid) is None:
        raise HTTPException(404)
    db.set_flag(rid, flag, body.value)
    return {"id": rid, flag: body.value}


@app.post("/api/shops/{shop}/{pid}/{flag}")
async def set_shop_flag(shop: str, pid: int, flag: str, body: Flag):
    if flag not in {"purchased", "wanted"} or db.get_shop_item(shop, pid) is None:
        raise HTTPException(404)
    db.set_shop_flag(shop, pid, flag, body.value)
    return {"shop": shop, "id": pid, flag: body.value}


@app.get("/api/releases")
async def api_releases(view: str = "upcoming"):
    rows = db.list_releases(view, date.today().isoformat())
    return [dict(r) for r in rows]


@app.get("/api/summary")
async def api_summary():
    """Small payload for Home Assistant REST sensors."""
    today = date.today().isoformat()
    upcoming = db.list_releases("upcoming", today)
    next_up = next((r for r in upcoming if r["release_date"]), None)
    return {
        **_counts(today),
        "next_title": next_up["title"] if next_up else None,
        "next_date": next_up["release_date"] if next_up else None,
        "last_run": tracker.last_run,
        "last_shop_run": tracker.last_shop_run,
        "scanning": tracker.lock.locked(),
        "shops_checking": tracker.shop_lock.locked(),
        "shop_reader": tracker.reader_name,  # "feed", or "browser" (SHOP_READER)
        # Set while no shop is asked because one of them turned the tracker away.
        "shops_left_alone_until": quiet[0].isoformat() if (quiet := tracker.shops_quiet()) else None,
        "sources_failing": sum(1 for h in db.health() if h["fail_count"] > 0),
        "notifications_configured": bool(settings.ha_webhook_url),
        # False: the database is not on a mapped folder and will not survive an update.
        "data_persistent": data_storage.persistent,
    }


async def _scan_everything() -> None:
    await asyncio.gather(tracker.run_scan(), tracker.run_shops())


@app.post("/api/scan")
async def api_scan():
    if tracker.lock.locked():
        return JSONResponse({"status": "already running"}, status_code=409)
    task = asyncio.create_task(_scan_everything())
    background.add(task)
    task.add_done_callback(background.discard)
    return {"status": "started"}


@app.post("/api/digest")
async def api_digest():
    return {"status": await tracker.send_digest(force=True)}


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(HERE / "static" / "icon.png", media_type="image/png")


@app.get("/healthz")
async def healthz():
    return {"ok": True}

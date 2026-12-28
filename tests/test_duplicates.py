"""One "purchased" mark covers the film: its other entries, at Blu-ray.com or a shop, stay quiet.

The titles are ones Blu-ray.com, the shops and HD Report really used in autumn 2026.
"""

import json
import sqlite3
from dataclasses import replace

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import app.main as main
from app import config
from app.db import DB
from app.jobs import Tracker
from app.match import Bought, Film, film

HA = "http://ha.local:8123/api/webhook/steelbooks"
TODAY = "2026-10-11"


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    s = replace(config.load(), ha_webhook_url=HA)
    return Tracker(s, DB(s.db_path))


def add(db, rid: int, title: str, *, edition=None, year=None, studio=None, **fields) -> None:
    db.insert_release({"id": rid, "title": title, "edition": edition, "studio": studio, "year": year,
                       "release_date": "2026-12-15", "url": f"https://www.blu-ray.com/movies/x/{rid}/"},
                      seeding=False)
    with db.conn() as c:
        for key, value in {"is_steelbook": 1, **fields}.items():
            c.execute(f"UPDATE releases SET {key}=? WHERE id=?", (value, rid))


def shop_item(pid: int, title: str, studio: str | None = None, available: bool = True) -> dict:
    return {"id": pid, "title": title, "url": f"https://www.gruv.com/products/{pid}", "studio": studio,
            "price": "$37.95", "available": available, "preorder": False, "image": None,
            "published": "2026-10-01T09:00:00+00:00"}


def list_at(db, shop: str, *items: dict, quiet: bool = False) -> None:
    db.apply_shop_items(shop, list(items), quiet=quiet, realert_before="2026-01-01")


def ids(rows) -> set[int]:
    return {r["id"] for r in rows}


# --- telling which film an entry is about -----------------------------------

@pytest.mark.parametrize(("title", "name"), [
    ("Wildwood 4K", "wildwood"),
    ("Wildwood - Limited Edition Steelbook 4K Ultra HD + Blu-ray (Limited Edition 4K Ultra HD Steelbook + Blu-ray)",
     "wildwood"),
    ("The 'Burbs 4K", "the burbs"),
    ("Burbs, The (4K Ultra HD Steelbook)", "the burbs"),
    ("Dog Day Afternoon Collectors' Edition (Limited Edition4K Ultra HD Steelbook + Digital)", "dog day afternoon"),
    ("Raw Deal 4K 40th Anniversary SteelBook®", "raw deal"),
    ("Reservoir Dogs 4K SteelBook® Reprint - Mr. Pink Edition", "reservoir dogs"),
    ("Any Given Sunday: Director's Cut 4K", "any given sunday"),
    ("The Big Combo (Standard Edition) (3-Disc Steelbook Variant A) (4K Ultra HD + Blu-ray) EXCLUSIVE",
     "the big combo"),
    ("Joker: Folie À Deux (Limited Edition Steelbook)", "joker folie a deux"),
    ("4K SteelBook: Akira", "akira"),
    ("4K", ""),
])
def test_titles_are_cut_down_to_the_films_name(title, name):
    assert film(title).name == name


@pytest.mark.parametrize(("one", "other"), [
    ("Dune: Part Two 4K", "Dune (Part 2) [4K Steelbook]"),
    ("Star Trek IV: The Voyage Home 4K", "Star Trek 4: The Voyage Home (4K UHD Steelbook)"),
    ("Guardians of the Galaxy Vol. 2 4K", "Guardians of the Galaxy, Volume II (4K Steelbook)"),
    ("House of the Dragon: The Complete Third Season 4K", "House of the Dragon (Season 3) (4K Ultra HD Steelbook)"),
    ("Fast & Furious 4K", "Fast and Furious (Steelbook) (4K Ultra HD)"),
])
def test_spellings_of_one_film_are_the_same(one, other):
    assert film(one).name == film(other).name != ""


@pytest.mark.parametrize(("one", "other"), [
    ("Dune 4K", "Dune: Part Three (Limited Edition 4K Steelbook + Blu-ray + Digital)"),
    ("Dune 4K", "Dune Trilogy (Limited Edition Library Case 4K Steelbook + Bluray + Digital)"),
    ("Die Hard 4K", "Die Hard 2 4K"),
    ("Hostel 4K", "Hostel Parts I & II (20th Anniversary Edition) (Limited Edition 4K Steelbook Collection)"),
    ("Back to the Future 4K", "Back to the Future (The Ultimate Trilogy 4K Steelbook)"),
    ("The Matrix 4K", "The Matrix (4-Film Collection 4K Steelbook)"),
    ("The Lord of the Rings: The Rings of Power - Season 1 4K",
     "The Lord of the Rings: The Rings of Power - Season 2 4K"),
    ("The Last of Us (The Complete First Season) (4K Steelbook)",
     "The Last of Us: The Complete Second Season (Limited Edition 4K Ultra HD Steelbook)"),
    ("Batman 4K", "The Batman (Limited Edition 4K Ultra HD Steelbook + Blu-ray)"),
])
def test_sequels_seasons_and_box_sets_are_not_the_same(one, other):
    assert film(one).name != film(other).name


def test_same_name_is_another_film_when_year_studio_or_a_remake_says_so():
    dune_1984 = film("Dune 4K", "Limited Edition", "1984", "Arrow")
    mine = Bought([(dune_1984, "Dune 4K")], [dune_1984])
    assert mine.entry(film("Dune 4K", None, "1984", "Arrow")) == "Dune 4K"
    assert mine.entry(film("Dune 4K", None, "1985", "Other")) == "Dune 4K"  # sources differ by a year
    assert mine.entry(film("Dune 4K", None, "2021", "Warner Bros.")) is None
    # A shop gives no year. Another studio means there's a doubt; no studio at all doesn't.
    assert mine.entry(film("Dune (4K Ultra HD Steelbook)", studio="Warner Bros.")) is None
    assert mine.entry(film("Dune (4K Ultra HD Steelbook)")) == "Dune 4K"
    # Once the tracker knows of both films, a bare "Dune" could be either.
    both = Bought([(dune_1984, "Dune 4K")], [dune_1984, film("Dune 4K", None, "2021", "Warner Bros.")])
    assert both.entry(film("Dune (4K Ultra HD Steelbook)")) is None
    assert both.entry(film("Dune (1984) (4K Ultra HD Steelbook)")) == "Dune 4K"


def test_labels_of_one_house_are_one_studio():
    assert film("Clayface", studio="DC Studios").studio == film("Clayface 4K", studio="Warner Bros.").studio
    assert film("Wildwood", studio="Shout! Factory").studio == film("Wildwood 4K", studio="Shout Factory").studio


def test_entry_without_a_name_matches_nothing():
    assert Bought([(Film(""), "4K")], []).entry(Film("")) is None


@pytest.mark.parametrize(("headline", "about_a_bought_film"), [
    ("Wildwood 4k UHD, Blu-ray, DVD & SteelBook Release Dates & Artwork Revealed", True),
    ("Wildwood (2026) Is Up For Pre-order On 4k UHD, Blu-ray, & Digital Plus A Limited SteelBook", True),
    ("A.I. Artificial Intelligence Is Now Available On 4k Blu-ray In SteelBook Edition", True),
    ("Wildwood (1971) Is Releasing On 4k", False),
    ("Wildwood, Backrooms, & More New 4k Blu-ray Releases This Week!", False),
    ("Dune: Part 3 Is Up For Pre-order On 4k UHD, Blu-ray, Digital, DVD Plus SteelBook", False),
    ("Dune Trilogy Library Case SteelBook Is Up For Pre-order", False),
    ("Arcane Season 2 Is Now Available On 4k Blu-ray", False),
    ("Arcane Season 1 Is Now Available On 4k Blu-ray", True),
])
def test_headlines_about_a_bought_film(headline, about_a_bought_film):
    own = [film("Wildwood 4K", None, "2026"), film("A.I. Artificial Intelligence 4K", None, "2001"),
           film("Dune 4K", None, "1984"), film("Arcane: Season One 4K")]
    assert (Bought([(f, f.name) for f in own], own).headline(headline) is not None) is about_a_bought_film


# --- what reaches the phone -------------------------------------------------

def test_other_blu_ray_entries_of_a_bought_film_send_nothing(tracker):
    """The Hunger Games had a Walmart and an Amazon entry; the owner had to mark each."""
    db = tracker.db
    title = "The Hunger Games: Sunrise on the Reaping 4K"
    add(db, 1, title, year="2026", exclusive="Walmart")
    add(db, 2, title, year="2026", exclusive="Amazon", preorder=1)
    add(db, 3, title, year="2026", restock_pending=1)
    add(db, 4, "Wildwood 4K", year="2026", preorder=1, restock_pending=1)
    assert ids(db.pending_preorder_alerts()) == {2, 4} and ids(db.pending_restock_alerts()) == {3, 4}

    db.set_flag(1, "purchased", True)
    assert ids(db.pending_preorder_alerts()) == {4} and ids(db.pending_restock_alerts()) == {4}
    assert ids(db.list_releases("upcoming", TODAY)) == {4}
    assert {r["id"]: r["bought_as"] for r in db.list_releases("duplicates", TODAY)} == {2: title, 3: title}
    assert db.counts(TODAY) == {"upcoming": 1, "preorder": 1, "purchased": 1, "duplicates": 2, "hidden": 0,
                                "unverified": 0, "total": 4}

    db.set_flag(2, "wanted", True)  # a different steelbook after all
    assert ids(db.pending_preorder_alerts()) == {2, 4}
    assert ids(db.list_releases("upcoming", TODAY)) == {2, 4}

    db.set_flag(1, "purchased", False)  # nothing was written to the others: they are back
    assert ids(db.pending_restock_alerts()) == {3, 4}


async def test_shop_listing_of_a_bought_film_sends_nothing(tracker):
    db = tracker.db
    add(db, 1, "The Wolfman 4K", edition="Collector's Edition", year="2010", studio="Shout Factory", purchased=1)
    add(db, 2, "Dracula 4K", year="2025", studio="Vertical Entertainment", purchased=1)
    list_at(db, "gruv", shop_item(9, "Something Else (4K Ultra HD Steelbook)"), quiet=True)
    list_at(db, "gruv",
            shop_item(10, "The Wolfman (Limited Edition 4K Ultra HD Steelbook + Blu-ray)", "Shout! Factory"),
            shop_item(11, "Dracula (4K Ultra HD Steelbook + Blu-ray)", "Universal"))
    # Universal's Dracula is another film than the one that was bought.
    assert ids(db.pending_shop_alerts(["gruv"])) == {11}
    assert ids(db.shop_in_stock(["gruv"])) == {11}
    assert ids(db.shop_entries("duplicates", ["gruv"])) == {10}
    assert db.shop_entries("duplicates", ["mvd"]) == []

    db.set_shop_flag("gruv", 10, "wanted", True)
    assert ids(db.pending_shop_alerts(["gruv"])) == {10, 11}


def test_film_bought_at_a_shop_covers_its_other_entries(tracker):
    """A shop's listing can be marked too: most of what the shops sell has no card."""
    db = tracker.db
    add(db, 1, "Clerks II 4K", year="2006", studio="Lionsgate Films", preorder=1)
    list_at(db, "gruv", shop_item(9, "Something Else (4K Ultra HD Steelbook)"), quiet=True)
    list_at(db, "gruv", shop_item(10, "Clerks 2 (4K Ultra HD Steelbook)", "Lionsgate"))
    list_at(db, "lionsgate", shop_item(20, "Clerks II 4K SteelBook®"))
    db.set_shop_flag("lionsgate", 20, "purchased", True)
    assert db.pending_shop_alerts(["gruv", "lionsgate"]) == [] == db.pending_preorder_alerts()
    assert ids(db.shop_entries("purchased", [])) == {20}
    list_at(db, "lionsgate", shop_item(20, "Clerks II 4K SteelBook®", available=False))
    assert db.get_shop_item("lionsgate", 20)["purchased"] == 1  # the next read keeps the mark


async def test_digest_leaves_out_what_is_about_a_bought_film(tracker):
    db = tracker.db
    add(db, 1, "Wildwood 4K", edition="Limited Edition", year="2026", purchased=1)  # bought before the digest
    add(db, 2, "Wildwood 4K", year="2026", exclusive="Walmart")
    add(db, 3, "Clayface 4K", year="2026")
    for n, title in enumerate(("Wildwood Is Up For Pre-order On 4k UHD", "Clayface Is Up For Pre-order On 4k UHD")):
        db.insert_headline({"id": str(n), "title": title, "url": "https://hd-report.com/", "published": None},
                           digest_sent=False)
    with respx.mock() as router:
        ha = router.post(HA).respond(200)
        await tracker.send_digest()
        digest = json.loads(ha.calls[0].request.content)
        assert digest["count"] == 1
        assert "Clayface 4K" in digest["message"] and "Wildwood" not in digest["message"]
        # They were dropped, not put off: taking the mark off doesn't announce old news.
        db.set_flag(1, "purchased", False)
        assert await tracker.send_digest() == "Nothing new for the digest."


async def test_digest_with_nothing_but_bought_films_is_not_sent(tracker):
    add(tracker.db, 1, "Wildwood 4K", year="2026", purchased=1)
    with respx.mock(assert_all_called=False) as router:
        ha = router.post(HA).mock(return_value=httpx.Response(200))
        assert await tracker.send_digest() == "Nothing new for the digest."
        assert not ha.called


# --- the page ---------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "db", DB(tmp_path / "web.db"))
    return TestClient(main.app)


def test_page_shows_duplicates_with_the_reason_and_a_way_back(client):
    add(main.db, 1, "Wildwood 4K", edition="Limited Edition", year="2026", studio="Shout Factory")
    add(main.db, 2, "Wildwood 4K", year="2026", studio="Shout Factory", exclusive="Walmart", preorder=1)
    list_at(main.db, "gruv", shop_item(10, "Wildwood (4K Ultra HD Steelbook)", "Shout! Factory"))
    before = client.get("/").text
    assert "Duplicates (" not in before and 'data-api="/api/shops/gruv/10"' in before

    client.post("/api/releases/1/purchased", json={"value": True})
    summary = client.get("/api/summary").json()
    assert (summary["upcoming"], summary["purchased"], summary["duplicates"]) == (0, 1, 2)
    upcoming = client.get("/").text
    assert "Duplicates (2)" in upcoming and 'data-api="/api/shops/gruv/10"' not in upcoming
    page = client.get("/", params={"view": "duplicates"}).text
    assert page.count("You bought Wildwood 4K, so this one sends no alerts.") == 2
    assert page.count('<button data-flag="wanted" data-value="1">Alert me anyway</button>') == 2

    assert client.post("/api/releases/2/wanted", json={"value": True}).json() == {"id": 2, "wanted": True}
    client.post("/api/shops/gruv/10/wanted", json={"value": True})
    page = client.get("/").text
    assert "Duplicates (" not in page and "asked for alerts on this one too" in page and "Stop alerts" in page


def test_shop_listing_can_be_marked_purchased(client):
    list_at(main.db, "gruv", shop_item(10, "Twister (Limited Edition 4K UHD Steelbook)"))
    r = client.post("/api/shops/gruv/10/purchased", json={"value": True})
    assert r.json() == {"shop": "gruv", "id": 10, "purchased": True}
    assert client.get("/api/summary").json()["purchased"] == 1
    page = client.get("/", params={"view": "purchased"}).text
    assert "Twister" in page and "✓ Purchased" in page
    for path in ("/api/shops/gruv/11/purchased", "/api/shops/nowhere/10/purchased", "/api/shops/gruv/10/hidden"):
        assert client.post(path, json={"value": True}).status_code == 404


def test_database_from_before_this_keeps_its_marks(tmp_path):
    path = tmp_path / "old.db"
    db = DB(path)
    add(db, 1, "Wildwood 4K", purchased=1)
    list_at(db, "gruv", shop_item(10, "Wildwood (4K Ultra HD Steelbook)"))
    with sqlite3.connect(path) as c:
        for table, column in (("releases", "wanted"), ("shop_items", "wanted"), ("shop_items", "purchased")):
            c.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db = DB(path)
    assert ids(db.list_releases("purchased", TODAY)) == {1}
    assert ids(db.shop_entries("duplicates", ["gruv"])) == {10}

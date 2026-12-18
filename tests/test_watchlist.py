"""The watchlist (/api/watchlist) and what keeps it in step: adopting a
suggestion and logging a watch."""
import asyncio

import pytest

import database
from routers import suggestions as suggestions_router
from routers import watchlist
from services import tmdb as tmdb_service
from tests.test_series_log import SERIES, entry as episodes

FILM = {"tmdb_id": 900, "media_type": "movie"}
# The whole entry for film 900 of the fake catalogue, apart from id and day.
NEW_FILM = {
    "tmdb_id": 900, "media_type": "movie", "title": "New Film", "title_zh": "新片",
    "title_en": "New Film", "original_title": "New Film", "poster_path": "/new.jpg",
    "release_year": 2026, "directors": ["Director One"], "overview": "An overview.",
    "note": None, "from_suggestion": False, "from_name": None, "from_note": None,
}
SUGGESTION_KEYS = {
    "id", "tmdb_id", "title", "media_type", "poster_path", "note", "submitter_name", "status", "created_at",
}


def listed(client):
    return client.get("/api/watchlist").json()["items"]


def stored_days(db):
    """The day of every entry as the site's time zone sees it, newest first."""
    return [row[0] for row in db(
        "SELECT (created_at AT TIME ZONE 'Asia/Taipei')::date::text FROM watchlist ORDER BY created_at DESC, id DESC"
    )]


@pytest.fixture
def add_suggestion(db):
    """Insert a suggestion as the public form would have; returns its id."""

    def add(tmdb_id=900, title="Suggested", *, media_type="movie", poster_path="/suggested.jpg",
            note="看這部", name="阿哲", public_credit=True, status="new", created_at=None):
        return db(
            "INSERT INTO suggestions (tmdb_id, title, media_type, poster_path, note, submitter_name, "
            "public_credit, status, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, NOW())) "
            "RETURNING id",
            (tmdb_id, title, media_type, poster_path, note, name, public_credit, status, created_at),
        )[0][0]

    return add


@pytest.fixture
def set_status(client, admin_headers):
    def patch(suggestion_id, status):
        response = client.patch(f"/api/suggestions/{suggestion_id}", json={"status": status}, headers=admin_headers)
        assert response.status_code == 200
        assert set(response.json()) == SUGGESTION_KEYS
        assert response.json()["status"] == status
        return response.json()

    return patch


@pytest.fixture
def tmdb_down(monkeypatch):
    async def unreachable(tmdb_id, media_type="movie"):
        raise OSError("connection refused")

    monkeypatch.setattr(tmdb_service, "get_media_details", unreachable)


# ---------------------------------------------------------------------------
# Reading and adding
# ---------------------------------------------------------------------------

def test_reading_is_public_and_changes_are_admin_only(app_db, client, admin_headers, fake_tmdb, db):
    assert client.get("/api/watchlist").status_code == 200
    assert client.get("/api/watchlist").json() == {"items": []}
    entry_id = client.post("/api/watchlist", json=FILM, headers=admin_headers).json()["id"]

    for headers in ({}, {"Authorization": "Bearer not-a-token"}):
        assert client.post("/api/watchlist", json={"tmdb_id": 950, "media_type": "tv"}, headers=headers).status_code == 403
        assert client.patch(f"/api/watchlist/{entry_id}", json={"note": "x"}, headers=headers).status_code == 403
        assert client.delete(f"/api/watchlist/{entry_id}", headers=headers).status_code == 403
        assert [item["id"] for item in client.get("/api/watchlist", headers=headers).json()["items"]] == [entry_id]
    assert db("SELECT tmdb_id, note FROM watchlist") == [(900, None)]


def test_adding_a_title_copies_what_the_catalogue_says(client, admin_headers, fake_tmdb, db):
    response = client.post("/api/watchlist", json={**FILM, "note": "  找一天看  "}, headers=admin_headers)
    assert response.status_code == 201
    created = response.json()
    assert created == {"id": created["id"], **NEW_FILM, "note": "找一天看", "created_on": stored_days(db)[0]}
    # Key order is part of what the client was promised.
    assert list(created) == [
        "id", "tmdb_id", "media_type", "title", "title_zh", "title_en", "original_title", "poster_path",
        "release_year", "directors", "overview", "note", "from_suggestion", "from_name", "from_note", "created_on",
    ]
    assert listed(client) == [created]


def test_the_day_is_the_one_in_taipei(client, admin_headers, fake_tmdb, db):
    client.post("/api/watchlist", json=FILM, headers=admin_headers)
    # Half past midnight on the 18th in Taipei is still the 17th in UTC.
    db("UPDATE watchlist SET created_at = '2026-12-17 16:30:00+00'")
    assert listed(client)[0]["created_on"] == "2026-12-18"
    db("UPDATE watchlist SET created_at = '2026-12-17 15:59:59+00'")
    assert listed(client)[0]["created_on"] == "2026-12-17"


def test_details_the_catalogue_lacks_are_null(app_db, client, admin_headers, fake_tmdb):
    fake_tmdb[901] = {"tmdb_id": 901, "title": "Bare", "release_date": "", "directors": [], "overview": ""}
    created = client.post("/api/watchlist", json={"tmdb_id": 901, "media_type": "movie"}, headers=admin_headers).json()
    assert (created["title"], created["poster_path"]) == ("Bare", None)
    for key in ("title_zh", "title_en", "original_title", "release_year", "overview", "note"):
        assert created[key] is None, key
    assert created["directors"] == []


def test_a_series_is_a_different_title_from_the_film_with_its_number(app_db, client, admin_headers, fake_tmdb):
    fake_tmdb[950] = SERIES
    series = client.post("/api/watchlist", json={"tmdb_id": 950, "media_type": "tv"}, headers=admin_headers)
    assert series.status_code == 201
    assert (series.json()["media_type"], series.json()["directors"], series.json()["release_year"]) == (
        "tv", ["Showrunner"], 2026,
    )
    film = client.post("/api/watchlist", json={"tmdb_id": 950, "media_type": "movie"}, headers=admin_headers)
    assert film.status_code == 201
    assert film.json()["id"] != series.json()["id"]


def test_newest_first(client, admin_headers, fake_tmdb, db):
    for tmdb_id in (901, 902, 903):
        fake_tmdb[tmdb_id] = {**fake_tmdb[900], "tmdb_id": tmdb_id, "title": f"Film {tmdb_id}"}
        client.post("/api/watchlist", json={"tmdb_id": tmdb_id, "media_type": "movie"}, headers=admin_headers)
    assert [item["tmdb_id"] for item in listed(client)] == [903, 902, 901]
    # By when it was added, not by id.
    db("UPDATE watchlist SET created_at = NOW() + INTERVAL '1 hour' WHERE tmdb_id = 901")
    assert [item["tmdb_id"] for item in listed(client)] == [901, 903, 902]


def test_adding_a_title_twice_returns_the_first_entry_untouched(client, admin_headers, fake_tmdb, monkeypatch, db):
    first = client.post("/api/watchlist", json={**FILM, "note": "first"}, headers=admin_headers).json()

    async def no_lookup(tmdb_id, media_type="movie"):
        raise AssertionError("a title already waiting must not be looked up again")

    monkeypatch.setattr(tmdb_service, "get_media_details", no_lookup)
    again = client.post("/api/watchlist", json={**FILM, "note": "second"}, headers=admin_headers)
    assert again.status_code == 200
    assert again.json() == first
    assert db("SELECT note FROM watchlist") == [("first",)]


def test_a_logged_title_is_not_listed_and_cannot_be_added(client, admin_headers, fake_tmdb, add_film, db):
    client.post("/api/watchlist", json=FILM, headers=admin_headers)
    review_id = add_film(900, "Seen")
    assert listed(client) == []
    refused = client.post("/api/watchlist", json=FILM, headers=admin_headers)
    assert refused.status_code == 409
    # Reading leaves the row alone: once the entry is deleted the title is waiting again.
    client.delete(f"/api/reviews/{review_id}", headers=admin_headers)
    assert [item["tmdb_id"] for item in listed(client)] == [900]
    assert client.post("/api/watchlist", json=FILM, headers=admin_headers).status_code == 200


def test_a_title_never_on_the_list_is_refused_once_logged(client, admin_headers, fake_tmdb, add_film, db):
    add_film(900, "Seen")
    assert client.post("/api/watchlist", json=FILM, headers=admin_headers).status_code == 409
    assert db("SELECT COUNT(*) FROM watchlist") == [(0,)]
    # The series stored under another number does not stand in for the film.
    add_film(901, "A series", media_type="tv")
    fake_tmdb[901] = {**fake_tmdb[900], "tmdb_id": 901}
    assert client.post("/api/watchlist", json={"tmdb_id": 901, "media_type": "movie"}, headers=admin_headers).status_code == 201
    assert client.post("/api/watchlist", json={"tmdb_id": 901, "media_type": "tv"}, headers=admin_headers).status_code == 409


def test_a_title_with_only_a_deleted_entry_can_be_added(client, admin_headers, fake_tmdb, add_film):
    add_film(900, "Gone", deleted=True)
    assert client.post("/api/watchlist", json=FILM, headers=admin_headers).status_code == 201
    assert [item["tmdb_id"] for item in listed(client)] == [900]


def test_a_title_the_catalogue_cannot_give_is_a_502(client, admin_headers, fake_tmdb, monkeypatch, db):
    unknown = client.post("/api/watchlist", json={"tmdb_id": 404404, "media_type": "movie"}, headers=admin_headers)
    assert unknown.status_code == 502

    async def unreachable(tmdb_id, media_type="movie"):
        raise OSError("connection refused")

    monkeypatch.setattr(tmdb_service, "get_media_details", unreachable)
    assert client.post("/api/watchlist", json=FILM, headers=admin_headers).status_code == 502
    assert db("SELECT COUNT(*) FROM watchlist") == [(0,)]


def test_add_is_validated(app_db, client, admin_headers, fake_tmdb, db):
    for bad in (
        {},
        {"tmdb_id": 900},
        {"media_type": "movie"},
        {"tmdb_id": 0, "media_type": "movie"},
        {"tmdb_id": "nine hundred", "media_type": "movie"},
        {"tmdb_id": 900, "media_type": "book"},
        {**FILM, "note": "長" * 301},
    ):
        assert client.post("/api/watchlist", json=bad, headers=admin_headers).status_code == 422, bad
    assert db("SELECT COUNT(*) FROM watchlist") == [(0,)]
    assert client.post("/api/watchlist", json={**FILM, "note": "長" * 300}, headers=admin_headers).status_code == 201


# ---------------------------------------------------------------------------
# Note and removal
# ---------------------------------------------------------------------------

def test_the_note_can_be_set_and_cleared(client, admin_headers, fake_tmdb, db):
    created = client.post("/api/watchlist", json=FILM, headers=admin_headers).json()
    url = f"/api/watchlist/{created['id']}"

    response = client.patch(url, json={"note": "  和朋友一起看 "}, headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {**created, "note": "和朋友一起看"}
    assert listed(client) == [response.json()]

    for empty in ("", "   ", None):
        client.patch(url, json={"note": "again"}, headers=admin_headers)
        cleared = client.patch(url, json={"note": empty}, headers=admin_headers)
        assert cleared.status_code == 200
        assert cleared.json() == created
        assert db("SELECT note FROM watchlist") == [(None,)]


def test_note_errors(client, admin_headers, fake_tmdb, db):
    entry_id = client.post("/api/watchlist", json={**FILM, "note": "kept"}, headers=admin_headers).json()["id"]
    url = f"/api/watchlist/{entry_id}"
    assert client.patch("/api/watchlist/999999", json={"note": "x"}, headers=admin_headers).status_code == 404
    # A body without the note would otherwise read as "clear it".
    for bad in ({}, {"note": "長" * 301}, {"note": 5}):
        assert client.patch(url, json=bad, headers=admin_headers).status_code == 422, bad
    assert db("SELECT note FROM watchlist") == [("kept",)]
    assert client.patch(url, json={"note": "長" * 300}, headers=admin_headers).status_code == 200


def test_removing_an_entry(client, admin_headers, fake_tmdb, add_suggestion, db):
    untouched = add_suggestion(901, status="adopted")
    entry_id = client.post("/api/watchlist", json=FILM, headers=admin_headers).json()["id"]
    response = client.delete(f"/api/watchlist/{entry_id}", headers=admin_headers)
    assert response.status_code == 204
    assert response.content == b""
    assert listed(client) == []
    assert client.delete(f"/api/watchlist/{entry_id}", headers=admin_headers).status_code == 404
    assert db("SELECT id, status FROM suggestions") == [(untouched, "adopted")]


def test_removing_an_adopted_title_dismisses_its_suggestion(client, admin_headers, fake_tmdb, add_suggestion, set_status, db):
    suggestion_id = add_suggestion()
    other = add_suggestion(901, status="adopted")
    set_status(suggestion_id, "adopted")
    entry_id = listed(client)[0]["id"]

    assert client.delete(f"/api/watchlist/{entry_id}", headers=admin_headers).status_code == 204
    assert db("SELECT id, status FROM suggestions ORDER BY id") == [(suggestion_id, "dismissed"), (other, "adopted")]
    assert db("SELECT COUNT(*) FROM watchlist") == [(0,)]


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

def test_a_suggestion_records_whether_its_sender_was_told_it_would_be_public(app_db, client, monkeypatch, db):
    async def no_alert(**kwargs):
        return None

    monkeypatch.setattr(suggestions_router, "send_discord_alert", no_alert)
    told = client.post("/api/suggestions", json={"title": "A", "tmdb_id": 900, "public_credit": True})
    untold = client.post("/api/suggestions", json={"title": "B", "tmdb_id": 901})
    assert (told.status_code, untold.status_code) == (201, 201)
    # The response is what it was before the column existed.
    assert set(told.json()) == set(untold.json()) == SUGGESTION_KEYS
    assert db("SELECT title, public_credit FROM suggestions ORDER BY id") == [("A", True), ("B", False)]
    assert client.post("/api/suggestions", json={"title": "C", "public_credit": "perhaps"}).status_code == 422


def test_adopting_a_suggestion_adds_its_title(client, admin_headers, fake_tmdb, add_suggestion, set_status, db):
    suggestion_id = add_suggestion(title="what the visitor typed")
    set_status(suggestion_id, "adopted")

    (item,) = listed(client)
    # The details are the catalogue's, not the visitor's wording.
    assert item == {
        "id": item["id"], **NEW_FILM,
        "from_suggestion": True, "from_name": "阿哲", "from_note": "看這部", "created_on": stored_days(db)[0],
    }
    assert db("SELECT suggestion_id FROM watchlist") == [(suggestion_id,)]
    # Adopting it again changes nothing.
    set_status(suggestion_id, "adopted")
    assert listed(client) == [item]


def test_name_and_note_stay_private_unless_the_sender_was_told(client, admin_headers, fake_tmdb, add_suggestion, set_status, db):
    fake_tmdb[901] = {**fake_tmdb[900], "tmdb_id": 901}
    set_status(add_suggestion(900, public_credit=False), "adopted")
    set_status(add_suggestion(901, public_credit=True, name=None, note=None), "adopted")

    anonymous, untold = listed(client)
    assert (untold["tmdb_id"], untold["from_suggestion"], untold["from_name"], untold["from_note"]) == (
        900, True, None, None,
    )
    assert (anonymous["tmdb_id"], anonymous["from_suggestion"], anonymous["from_name"], anonymous["from_note"]) == (
        901, True, None, None,
    )
    # The flag is read when the list is, so it is the suggestion's current one.
    db("UPDATE suggestions SET public_credit = TRUE WHERE tmdb_id = 900")
    assert (listed(client)[1]["from_name"], listed(client)[1]["from_note"]) == ("阿哲", "看這部")


def test_adopting_still_works_when_the_catalogue_is_unreachable(client, admin_headers, tmdb_down, add_suggestion, set_status, db):
    suggestion_id = add_suggestion(title="全面啟動", media_type="tv")
    set_status(suggestion_id, "adopted")

    (item,) = listed(client)
    assert item == {
        "id": item["id"], "tmdb_id": 900, "media_type": "tv",
        "title": "全面啟動", "title_zh": None, "title_en": None, "original_title": None,
        "poster_path": "/suggested.jpg", "release_year": None, "directors": [], "overview": None,
        "note": None, "from_suggestion": True, "from_name": "阿哲", "from_note": "看這部",
        "created_on": stored_days(db)[0],
    }


def test_adopting_does_not_wait_long_for_the_catalogue(client, admin_headers, monkeypatch, add_suggestion, set_status):
    async def stuck(tmdb_id, media_type="movie"):
        await asyncio.sleep(30)

    monkeypatch.setattr(tmdb_service, "get_media_details", stuck)
    monkeypatch.setattr(watchlist, "ADOPT_LOOKUP_TIMEOUT", 0.05)
    set_status(add_suggestion(), "adopted")
    assert [(item["title"], item["title_zh"]) for item in listed(client)] == [("Suggested", None)]


def test_adopting_adds_nothing_without_a_tmdb_id_or_for_a_logged_title(client, admin_headers, fake_tmdb, add_film, add_suggestion, set_status, db):
    set_status(add_suggestion(None, "Only a name"), "adopted")
    add_film(900, "Seen")
    set_status(add_suggestion(900), "adopted")
    assert db("SELECT COUNT(*) FROM watchlist") == [(0,)]
    assert db("SELECT status FROM suggestions ORDER BY id") == [("adopted",), ("adopted",)]


def test_adopting_leaves_a_title_already_waiting_as_it_is(client, admin_headers, fake_tmdb, add_suggestion, set_status, db):
    mine = client.post("/api/watchlist", json={**FILM, "note": "my own pick"}, headers=admin_headers).json()
    suggestion_id = add_suggestion()
    set_status(suggestion_id, "adopted")
    assert listed(client) == [mine]
    assert db("SELECT suggestion_id FROM watchlist") == [(None,)]

    # Not linked, so taking the adoption back, or deleting the suggestion, does not remove it.
    set_status(suggestion_id, "dismissed")
    assert listed(client) == [mine]
    assert client.delete(f"/api/suggestions/{suggestion_id}", headers=admin_headers).status_code == 204
    assert listed(client) == [mine]


def test_adopting_only_asks_the_catalogue_when_it_will_add_the_title(client, admin_headers, fake_tmdb, add_film, add_suggestion, set_status, monkeypatch):
    asked = []

    async def details(tmdb_id, media_type="movie"):
        asked.append((tmdb_id, media_type))
        return dict(fake_tmdb[900])

    monkeypatch.setattr(tmdb_service, "get_media_details", details)
    add_film(901, "Seen")
    set_status(add_suggestion(901), "adopted")           # logged
    set_status(add_suggestion(None), "adopted")          # no TMDB id
    set_status(add_suggestion(902), "dismissed")         # not an adoption
    assert asked == []
    first = add_suggestion(900, media_type="tv")
    set_status(first, "adopted")
    assert asked == [(900, "tv")]
    set_status(first, "adopted")                         # already waiting
    set_status(add_suggestion(900, media_type="tv"), "adopted")
    assert asked == [(900, "tv")]


def test_a_title_logged_or_added_during_the_lookup_is_not_added_again(client, admin_headers, fake_tmdb, add_film, add_suggestion, db):
    # What adoption_fields() prepared before the other request got there first.
    def prepared(tmdb_id, suggestion_id):
        return {
            "tmdb_id": tmdb_id, "media_type": "movie", "title": "Prepared", "title_zh": None, "title_en": None,
            "original_title": None, "poster_path": None, "release_year": None, "directors": [], "overview": None,
            "note": None, "suggestion_id": suggestion_id,
        }

    def add(fields):
        with database.db_conn() as conn, conn.cursor() as cur:
            watchlist.add_for_suggestion(cur, fields)

    logged, waiting = add_suggestion(901), add_suggestion(900)
    add_film(901, "Seen")
    mine = client.post("/api/watchlist", json={**FILM, "note": "mine"}, headers=admin_headers).json()

    add(prepared(901, logged))
    add(prepared(900, waiting))
    assert db("SELECT tmdb_id, title, note, suggestion_id FROM watchlist") == [(900, "New Film", "mine", None)]
    assert listed(client) == [mine]

    add(prepared(902, None))
    assert db("SELECT tmdb_id, title FROM watchlist ORDER BY id") == [(900, "New Film"), (902, "Prepared")]


@pytest.mark.parametrize("status", ["new", "dismissed"])
def test_taking_an_adoption_back_removes_the_title(client, admin_headers, fake_tmdb, add_suggestion, set_status, db, status):
    fake_tmdb[901] = {**fake_tmdb[900], "tmdb_id": 901}
    suggestion_id = add_suggestion()
    set_status(suggestion_id, "adopted")
    set_status(add_suggestion(901), "adopted")
    assert len(listed(client)) == 2

    set_status(suggestion_id, status)
    assert [item["tmdb_id"] for item in listed(client)] == [901]
    assert db("SELECT tmdb_id FROM watchlist") == [(901,)]


def test_deleting_an_adopted_suggestion_removes_the_title(client, admin_headers, fake_tmdb, add_suggestion, set_status, db):
    suggestion_id = add_suggestion()
    set_status(suggestion_id, "adopted")
    assert client.delete(f"/api/suggestions/{suggestion_id}", headers=admin_headers).status_code == 204
    assert db("SELECT COUNT(*) FROM watchlist") == [(0,)]
    assert db("SELECT COUNT(*) FROM suggestions") == [(0,)]
    assert client.delete(f"/api/suggestions/{suggestion_id}", headers=admin_headers).status_code == 404


@pytest.mark.parametrize("how", ["new", "dismissed", "delete"])
def test_the_title_passes_to_the_earliest_other_adopted_suggestion(client, admin_headers, fake_tmdb, add_suggestion, set_status, db, how):
    first = add_suggestion(name="first", note="note 1")
    later = add_suggestion(name="later", note="note 2", created_at="2026-12-10 00:00:00+00")
    # Sent before `later` although it has the higher id.
    earlier = add_suggestion(name="earlier", note="note 3", created_at="2026-12-05 00:00:00+00")
    # Same number, but the series; and the same film, not adopted.
    add_suggestion(media_type="tv", status="adopted", created_at="2026-12-01 00:00:00+00")
    add_suggestion(name="not adopted", created_at="2026-12-01 00:00:00+00")
    for suggestion_id in (first, later, earlier):
        set_status(suggestion_id, "adopted")
    (item,) = listed(client)
    assert item["from_name"] == "first"
    client.patch(f"/api/watchlist/{item['id']}", json={"note": "mine"}, headers=admin_headers)

    if how == "delete":
        assert client.delete(f"/api/suggestions/{first}", headers=admin_headers).status_code == 204
    else:
        set_status(first, how)
    (passed_on,) = listed(client)
    assert passed_on == {**item, "note": "mine", "from_name": "earlier", "from_note": "note 3"}
    assert db("SELECT suggestion_id FROM watchlist") == [(earlier,)]

    # Then to the one after it, and with nobody left it goes.
    set_status(earlier, "dismissed")
    assert listed(client)[0]["from_name"] == "later"
    set_status(later, "new")
    assert listed(client) == []


def test_suggestion_changes_still_report_what_is_missing(app_db, client, admin_headers, fake_tmdb):
    assert client.patch("/api/suggestions/999999", json={"status": "adopted"}, headers=admin_headers).status_code == 404
    assert client.patch("/api/suggestions/999999", json={"status": "dismissed"}, headers=admin_headers).status_code == 404
    assert client.delete("/api/suggestions/999999", headers=admin_headers).status_code == 404
    assert client.patch("/api/suggestions/1", json={"status": "adopted"}).status_code == 403


# ---------------------------------------------------------------------------
# Logging a watch
# ---------------------------------------------------------------------------

def test_logging_a_new_title_takes_it_off_the_watchlist(client, admin_headers, fake_tmdb, add_suggestion, set_status, db):
    fake_tmdb[950] = SERIES
    suggestion_id = add_suggestion()
    set_status(suggestion_id, "adopted")
    client.post("/api/watchlist", json={"tmdb_id": 900, "media_type": "tv"}, headers=admin_headers)
    client.post("/api/watchlist", json={"tmdb_id": 950, "media_type": "tv"}, headers=admin_headers)
    assert db("SELECT COUNT(*) FROM watchlist") == [(3,)]

    response = client.post("/api/log", json={"tmdb_id": 900, "watched_date": "2026-12-17"}, headers=admin_headers)
    assert response.status_code == 201
    assert response.json() == {"review_id": response.json()["review_id"], "created": True, "watch_count": 1}
    # Only the film went; the series with its number is another title.
    assert db("SELECT tmdb_id, media_type FROM watchlist ORDER BY id") == [(900, "tv"), (950, "tv")]
    # The suggestion that brought it in was right, and stays adopted.
    assert db("SELECT status FROM suggestions") == [("adopted",)]

    series = client.post("/api/log", json=episodes("2026-12-17", 1, 2), headers=admin_headers)
    assert series.status_code == 201
    assert db("SELECT tmdb_id, media_type FROM watchlist") == [(900, "tv")]


def test_logging_a_title_already_in_the_library_takes_it_off_too(client, admin_headers, fake_tmdb, add_film, db):
    review_id = add_film(900, "Known", watched=("2026-01-01",))
    series_id = add_film(950, "A Series", media_type="tv")
    # Left behind by a title that was logged through the full editor.
    db("INSERT INTO watchlist (tmdb_id, media_type, title) VALUES (900, 'movie', 'Known'), (950, 'tv', 'A Series')")

    response = client.post("/api/log", json={"tmdb_id": 900, "watched_date": "2026-12-17"}, headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {"review_id": review_id, "created": False, "watch_count": 2}
    assert db("SELECT tmdb_id FROM watchlist") == [(950,)]

    response = client.post("/api/log", json=episodes("2026-12-17", 1, 2), headers=admin_headers)
    assert response.json() == {"review_id": series_id, "created": False, "watch_count": 1}
    assert db("SELECT COUNT(*) FROM watchlist") == [(0,)]


def test_a_refused_log_leaves_the_watchlist_alone(client, admin_headers, fake_tmdb, add_film, db):
    add_film(900, "Gone", deleted=True)
    client.post("/api/watchlist", json=FILM, headers=admin_headers)
    assert client.post("/api/log", json={"tmdb_id": 900, "watched_date": "2026-12-17"}, headers=admin_headers).status_code == 409
    assert db("SELECT tmdb_id FROM watchlist") == [(900,)]


def test_a_watchlist_failure_does_not_fail_the_log(monkeypatch):
    """The watch is stored first; tidying the watchlist afterwards may not turn that into an error."""
    from routers import watchlist

    def broken():
        raise RuntimeError("database is away")

    monkeypatch.setattr(watchlist, "db_conn", broken)
    watchlist.remove_title(843, "movie")

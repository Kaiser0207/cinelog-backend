"""POST /api/log (quick diary entry) and GET /api/colors/swatches."""
from services import poster_colors

ENTRY = {"tmdb_id": 900, "watched_date": "2026-12-17"}


def test_logging_a_new_film_creates_a_bare_entry(client, admin_headers, fake_tmdb, db):
    response = client.post("/api/log", json={**ENTRY, "overall_score": 8.5}, headers=admin_headers)
    assert response.status_code == 201
    review_id = response.json()["review_id"]
    assert response.json() == {"review_id": review_id, "created": True, "watch_count": 1}

    assert db("SELECT review_text, overall_score, emotion, color_override FROM reviews") == [(None, 8.5, None, None)]
    title, title_zh, title_en, original, backdrops, stored, palette = db(
        "SELECT title, title_zh, title_en, original_title, backdrops, poster_colors, color_palette FROM movies"
    )[0]
    assert (title, title_zh, title_en, original) == ("New Film", "新片", "New Film", "New Film")
    assert backdrops == ["/b1.jpg", "/b2.jpg"]
    assert palette == ["#112233", "#445566", "#778899"]
    assert stored["v"] == 1 and len(stored["swatches"]) == 6

    item = client.get("/api/library").json()["items"][0]
    assert (item["id"], item["has_review"], item["total_score"], item["scores"]) == (review_id, False, 8.5, None)
    assert item["watch_dates"] == ["2026-12-17"]
    assert (item["directors"], item["cast"], item["title_zh"]) == (["Director One"], ["Actor One"], "新片")
    assert item["colors"] == poster_colors.vivid(stored["body"], stored["foot"])
    assert client.get(f"/api/reviews/{review_id}").json()["has_review"] is False


def test_logging_an_existing_film_only_adds_the_date(client, admin_headers, fake_tmdb, add_film, db):
    review_id = add_film(900, "Known", scores=(None,) * 6, overall=6.0, watched=("2026-01-01",))
    again = {"tmdb_id": 900, "watched_date": "2026-12-17", "overall_score": 1.0, "color_override": "#010203"}

    response = client.post("/api/log", json=again, headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {"review_id": review_id, "created": False, "watch_count": 2}
    # The same day is not recorded twice.
    assert client.post("/api/log", json=again, headers=admin_headers).json()["watch_count"] == 2

    assert db("SELECT overall_score, color_override FROM reviews") == [(6.0, None)]
    assert db("SELECT title FROM movies") == [("Known",)]
    assert db("SELECT watched_date::text FROM watch_history ORDER BY 1") == [("2026-01-01",), ("2026-12-17",)]


def test_film_with_only_a_deleted_entry_must_be_restored_first(client, admin_headers, fake_tmdb, add_film, db):
    review_id = add_film(900, deleted=True)
    response = client.post("/api/log", json=ENTRY, headers=admin_headers)
    assert response.status_code == 409
    assert "restore" in response.json()["detail"]
    assert db("SELECT COUNT(*) FROM reviews") == [(1,)]

    client.post(f"/api/reviews/{review_id}/restore", headers=admin_headers)
    assert client.post("/api/log", json=ENTRY, headers=admin_headers).json() == {
        "review_id": review_id, "created": False, "watch_count": 1,
    }


def test_only_films_can_be_logged(client, admin_headers, fake_tmdb, add_film, db):
    add_film(900, "A series", media_type="tv")
    response = client.post("/api/log", json=ENTRY, headers=admin_headers)
    assert response.status_code == 409
    assert db("SELECT title, media_type FROM movies") == [("A series", "tv")]


def test_colour_choice_is_validated_against_the_swatches(client, admin_headers, fake_tmdb, db):
    rejected = client.post("/api/log", json={**ENTRY, "color_override": "#010203"}, headers=admin_headers)
    assert rejected.status_code == 422
    assert db("SELECT COUNT(*) FROM reviews") == [(0,)]

    offered = client.get("/api/colors/swatches?poster_path=/new.jpg", headers=admin_headers).json()
    pick = offered["swatches"][3]["hex"]
    created = client.post("/api/log", json={**ENTRY, "color_override": pick}, headers=admin_headers)
    assert created.status_code == 201
    colours = client.get("/api/library").json()["items"][0]["colors"]
    assert colours == offered["swatches"][3]["colors"]
    assert (colours["c"], colours["manual"]) == (pick, True)


def test_log_errors(app_db, client, admin_headers, fake_tmdb):
    assert client.post("/api/log", json=ENTRY).status_code == 403
    assert client.post("/api/log", json={"tmdb_id": 404404, "watched_date": "2026-12-17"}, headers=admin_headers).status_code == 404
    for bad in ({"tmdb_id": 900}, {**ENTRY, "watched_date": "17/12/2026"}, {**ENTRY, "overall_score": 11}, {**ENTRY, "color_override": "red"}):
        assert client.post("/api/log", json=bad, headers=admin_headers).status_code == 422


def test_swatches_for_a_poster_not_in_the_library(app_db, client, admin_headers, fake_tmdb):
    payload = client.get("/api/colors/swatches?poster_path=/new.jpg", headers=admin_headers).json()
    assert set(payload) == {"auto", "swatches"}
    assert payload["auto"]["manual"] is False
    assert len(payload["swatches"]) == 6
    assert payload["swatches"][0]["hex"] == payload["auto"]["c"]
    assert payload["swatches"][0]["colors"] == {**payload["auto"], "manual": True}
    for swatch in payload["swatches"]:
        assert set(swatch) == {"hex", "colors"}
        assert swatch["colors"]["c"] == swatch["hex"] and swatch["colors"]["manual"] is True
    assert {"#112233", "#445566", "#778899"} <= {swatch["hex"] for swatch in payload["swatches"]}


def test_swatches_use_stored_colours_without_downloading(client, admin_headers, add_film, monkeypatch):
    stored = poster_colors.build((200, 30, 40), (20, 60, 180), ["#0f3154"])
    add_film(1, poster_path="/kept.jpg", poster_colors=stored)

    def no_network(url, **kwargs):
        raise AssertionError("stored colours must not trigger a download")

    monkeypatch.setattr(poster_colors, "_download_image_bytes", no_network)
    payload = client.get("/api/colors/swatches?poster_path=/kept.jpg", headers=admin_headers).json()
    assert [swatch["hex"] for swatch in payload["swatches"]] == stored["swatches"]
    assert payload["auto"] == poster_colors.vivid((200, 30, 40), (20, 60, 180))


def test_swatches_errors(app_db, client, admin_headers, monkeypatch):
    assert client.get("/api/colors/swatches?poster_path=/x.jpg").status_code == 403
    for bad in ("x.jpg", "/a/b.jpg", "https://evil.example/x.jpg"):
        assert client.get("/api/colors/swatches", params={"poster_path": bad}, headers=admin_headers).status_code == 422

    def offline(url, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(poster_colors, "_download_image_bytes", offline)
    payload = client.get("/api/colors/swatches?poster_path=/x.jpg", headers=admin_headers).json()
    assert payload == {"auto": poster_colors.NEUTRAL, "swatches": []}

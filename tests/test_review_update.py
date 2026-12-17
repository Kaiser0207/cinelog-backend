"""PUT /api/reviews/{id}: omitted vs null for the three optional-clear fields,
colour validation, draft cleanup, and the extra keys on a single review."""
import json

from services import poster_colors

PAIR = ((200, 30, 40), (20, 60, 180))
STORED = poster_colors.build(*PAIR, ["#112233", "#445566"])
PREVIEW = {
    "url": "https://audio-ssl.itunes.apple.com/itunes-assets/a/b.m4a",
    "itunes_id": 123,
    "name": "Theme",
    "artist": "Composer",
    "album": "Soundtrack",
    "apple_url": "https://music.apple.com/tw/album/x/1?i=123",
    "artwork": "https://is1-ssl.mzstatic.com/image/thumb/a/100x100bb.jpg",
}


def test_omitted_fields_are_kept_and_explicit_nulls_clear(add_film, client, admin_headers, fake_tmdb):
    review_id = add_film(1, scores=(None,) * 6, overall=7.0, poster_colors=STORED, cast=("A",))
    swatch = STORED["swatches"][1]
    url = f"/api/reviews/{review_id}"

    body = client.put(url, json={"color_override": swatch, "preview": PREVIEW}, headers=admin_headers).json()
    assert body["overall_score"] == 7.0
    assert body["color_override"] == swatch
    assert body["colors"]["c"] == swatch and body["colors"]["manual"] is True
    assert body["preview"] == PREVIEW

    body = client.put(url, json={"review_text": "改了內文"}, headers=admin_headers).json()
    assert (body["overall_score"], body["color_override"], body["preview"]) == (7.0, swatch, PREVIEW)
    assert body["total_score"] == 7.0

    body = client.put(
        url, json={"overall_score": None, "color_override": None, "preview": None}, headers=admin_headers
    ).json()
    assert (body["overall_score"], body["color_override"], body["preview"]) == (None, None, None)
    assert body["total_score"] is None
    assert body["colors"] == poster_colors.vivid(*PAIR)
    assert body["review_text"] == "改了內文"


def test_original_editor_payload_behaves_as_before(add_film, client, admin_headers, fake_tmdb):
    # The original editor always sends overall_score, null for films.
    review_id = add_film(1, scores=(8, 8, 8, 8, 8, 8), overall=6.0, cast=("A",))
    payload = {
        "review_text": "text", "review_font": "Outfit", "emotion": 9, "pacing": 9, "acting": 9,
        "cinematography": 9, "soundtrack": 9, "story": 9, "overall_score": None,
        "watch_dates": ["2026-03-01"], "ai_related_movies": [], "cast_info": [], "season_reviews": [],
        "episode_scores": [],
    }
    body = client.put(f"/api/reviews/{review_id}", json=payload, headers=admin_headers).json()
    assert body["overall_score"] is None
    assert body["total_score"] == 9.0
    assert body["watch_dates"] == ["2026-03-01"]


def test_colour_must_be_one_of_the_swatches(add_film, client, admin_headers, db, fake_tmdb):
    review_id = add_film(1, poster_colors=STORED, cast=("A",))
    url = f"/api/reviews/{review_id}"

    rejected = client.put(url, json={"color_override": "#010203", "review_text": "x"}, headers=admin_headers)
    assert rejected.status_code == 422
    assert db("SELECT color_override, review_text FROM reviews WHERE id = %s", (review_id,)) == [(None, "A review.")]
    assert client.put(url, json={"color_override": "blue"}, headers=admin_headers).status_code == 422

    accepted = client.put(url, json={"color_override": STORED["swatches"][2].upper()}, headers=admin_headers)
    assert accepted.status_code == 200
    assert accepted.json()["color_override"] == STORED["swatches"][2]


def test_saved_colour_stays_acceptable(add_film, client, admin_headers, db, fake_tmdb):
    review_id = add_film(1, poster_colors=STORED, cast=("A",))
    db("UPDATE reviews SET color_override = '#010203' WHERE id = %s", (review_id,))
    response = client.put(
        f"/api/reviews/{review_id}", json={"color_override": "#010203", "review_text": "y"}, headers=admin_headers
    )
    assert response.status_code == 200
    assert response.json()["colors"]["c"] == "#010203"


def test_preview_must_point_at_apple(add_film, client, admin_headers, fake_tmdb):
    review_id = add_film(1, cast=("A",))
    for url in ("https://example.com/x.m4a", "http://audio-ssl.itunes.apple.com/x.m4a"):
        response = client.put(
            f"/api/reviews/{review_id}", json={"preview": {"url": url}}, headers=admin_headers
        )
        assert response.status_code == 422


def test_saving_a_review_removes_its_draft(add_film, client, admin_headers, db, fake_tmdb):
    review_id = add_film(1, cast=("A",))
    db("INSERT INTO review_drafts (key, payload) VALUES (%s, '{}'), ('new:77', '{}')", (f"review:{review_id}",))
    assert client.put(f"/api/reviews/{review_id}", json={"review_text": "saved"}, headers=admin_headers).status_code == 200
    assert db("SELECT key FROM review_drafts") == [("new:77",)]


def test_update_requires_admin_and_an_existing_review(add_film, client, admin_headers, fake_tmdb):
    review_id = add_film(1, cast=("A",))
    assert client.put(f"/api/reviews/{review_id}", json={"review_text": "x"}).status_code == 403
    gone = add_film(2, deleted=True, cast=("A",))
    assert client.put(f"/api/reviews/{gone}", json={"color_override": "#010203"}, headers=admin_headers).status_code == 404


def test_single_review_has_the_added_keys(add_film, client, db):
    first = add_film(1, "First", created_at="2026-01-01T00:00:00+00", text=None)
    second = add_film(
        2, "Second", created_at="2026-02-01T00:00:00+00", poster_colors=STORED, featured=True
    )
    db(
        "UPDATE movies SET title_zh = '第二部', title_en = 'Second', original_title = 'Zweite', "
        "backdrops = %s WHERE tmdb_id = 2",
        (json.dumps([f"/b{i}.jpg" for i in range(12)]),),
    )
    db("UPDATE reviews SET preview = %s WHERE id = %s", (json.dumps(PREVIEW), second))

    body = client.get(f"/api/reviews/{second}").json()
    assert body["movie"]["title"] == "Second"
    assert (body["movie"]["title_zh"], body["movie"]["title_en"], body["movie"]["original_title"]) == (
        "第二部", "Second", "Zweite",
    )
    assert body["movie"]["backdrops"] == [f"/b{i}.jpg" for i in range(10)]
    assert body["colors"] == poster_colors.vivid(*PAIR)
    assert body["color_override"] is None
    assert body["preview"] == PREVIEW
    assert (body["has_review"], body["is_featured"], body["catalog_number"]) == (True, True, 2)

    bare = client.get(f"/api/reviews/{first}").json()
    assert bare["movie"]["title_zh"] is None and bare["movie"]["backdrops"] == []
    assert bare["colors"] == poster_colors.NEUTRAL
    assert (bare["has_review"], bare["is_featured"], bare["catalog_number"], bare["preview"]) == (False, False, 1, None)
    catalog = {item["id"]: item["catalog_number"] for item in client.get("/api/reviews/catalog").json()["items"]}
    assert catalog == {first: 1, second: 2}

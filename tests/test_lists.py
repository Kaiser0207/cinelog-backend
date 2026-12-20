"""Lists: reviews from the library and titles that are not logged, /api/lists."""
import pytest

from conftest import poster_bytes
from services import poster_colors

NOT_A_TOKEN = {"Authorization": "Bearer not-a-token"}


def items_of(*pairs):
    return [{"review_id": review_id, "note": note} for review_id, note in pairs]


@pytest.fixture
def save(client, admin_headers):
    """PUT a whole list; returns the response."""

    def put(list_id, title="A list", description="", items=()):
        body = {"title": title, "description": description, "items": list(items)}
        return client.put(f"/api/lists/{list_id}", json=body, headers=admin_headers)

    return put


@pytest.fixture
def make_list(client, admin_headers, save):
    """Create a list holding the given reviews; returns its id."""

    def make(title, *review_ids):
        list_id = client.post("/api/lists", json={"title": title}, headers=admin_headers).json()["id"]
        if review_ids:
            assert save(list_id, title, "", items_of(*((review_id, "") for review_id in review_ids))).status_code == 200
        return list_id

    return make


def today(db):
    return db("SELECT (NOW() AT TIME ZONE 'Asia/Taipei')::date::text")[0][0]


def stored(db):
    return db("SELECT list_id, review_id, note FROM list_items ORDER BY list_id, position, review_id")


def test_a_new_list_is_empty(client, admin_headers, db):
    response = client.post("/api/lists", json={"title": "  2026 年度十佳 ", "description": " 一句說明 "}, headers=admin_headers)
    assert response.status_code == 201
    created = response.json()
    assert created == {
        "id": created["id"], "title": "2026 年度十佳", "description": "一句說明", "updated_on": today(db), "items": [],
    }
    assert list(created) == ["id", "title", "description", "updated_on", "items"]

    plain = client.post("/api/lists", json={"title": "No description"}, headers=admin_headers).json()
    assert plain["description"] == ""
    assert db("SELECT title, description FROM lists ORDER BY sort_order") == [
        ("2026 年度十佳", "一句說明"), ("No description", ""),
    ]


def test_reading_is_public_and_changes_are_admin_only(client, admin_headers, add_film, make_list, db):
    review_id = add_film(1)
    list_id = make_list("Favourites", review_id)
    body = {"title": "Changed", "description": "", "items": []}

    for headers in ({}, NOT_A_TOKEN):
        assert client.get("/api/lists", headers=headers).status_code == 200
        assert client.get(f"/api/lists/{list_id}", headers=headers).status_code == 200
        assert client.post("/api/lists", json={"title": "Mine"}, headers=headers).status_code == 403
        assert client.put(f"/api/lists/{list_id}", json=body, headers=headers).status_code == 403
        assert client.delete(f"/api/lists/{list_id}", headers=headers).status_code == 403
    assert db("SELECT title FROM lists") == [("Favourites",)]
    assert stored(db) == [(list_id, review_id, "")]


def test_saving_replaces_the_whole_list(client, admin_headers, add_film, save, db):
    first, second, third = add_film(1), add_film(2), add_film(3)
    list_id = client.post("/api/lists", json={"title": "Draft", "description": "old"}, headers=admin_headers).json()["id"]
    db("UPDATE lists SET updated_at = '2020-01-01 00:00:00+00'")
    assert client.get("/api/lists", headers=admin_headers).json()["items"][0]["updated_on"] == "2020-01-01"

    response = save(list_id, " Top three ", " in order ", items_of((third, " 最好的一部 "), (first, ""), (second, "second")))
    assert response.status_code == 200
    saved = response.json()
    assert saved == {
        "id": list_id, "title": "Top three", "description": "in order", "updated_on": today(db),
        "items": items_of((third, "最好的一部"), (first, ""), (second, "second")),
    }
    assert client.get("/api/lists").json() == {"items": [saved]}

    # A second save reorders, drops and rewrites; nothing of the first is left.
    reordered = save(list_id, "Top two", "", items_of((second, "now first"), (third, "")))
    assert reordered.json()["items"] == items_of((second, "now first"), (third, ""))
    assert (reordered.json()["title"], reordered.json()["description"]) == ("Top two", "")
    assert stored(db) == [(list_id, second, "now first"), (list_id, third, "")]

    assert save(list_id, "Top two", "", []).json()["items"] == []
    assert stored(db) == []


def test_the_day_of_the_last_save_is_the_one_in_taipei(client, admin_headers, add_film, make_list, db):
    list_id = make_list("A", add_film(1))
    # Half past midnight on the 18th in Taipei is still the 17th in UTC.
    db("UPDATE lists SET updated_at = '2026-12-17 16:30:00+00'")
    assert client.get(f"/api/lists/{list_id}").json()["updated_on"] == "2026-12-18"
    db("UPDATE lists SET updated_at = '2026-12-17 15:59:59+00'")
    assert client.get(f"/api/lists/{list_id}").json()["updated_on"] == "2026-12-17"


def test_lists_keep_the_order_they_were_made_in(client, admin_headers, add_film, make_list, save, db):
    review_id = add_film(1)
    # Ids and names that would sort the other way.
    db("SELECT setval('lists_id_seq', 50)")
    first = make_list("Zebra", review_id)
    db("SELECT setval('lists_id_seq', 10)")
    second = make_list("Apple", review_id)
    third = make_list("Mango", review_id)
    assert (first, second) == (51, 11)
    assert [item["id"] for item in client.get("/api/lists").json()["items"]] == [first, second, third]

    # Saving a list again does not move it.
    save(first, "Zebra", "", items_of((review_id, "")))
    save(third, "Aardvark", "", items_of((review_id, "")))
    assert [item["title"] for item in client.get("/api/lists").json()["items"]] == ["Zebra", "Apple", "Aardvark"]

    # A new one goes last even after an earlier one is gone.
    client.delete(f"/api/lists/{third}", headers=admin_headers)
    fourth = make_list("Last", review_id)
    assert [item["id"] for item in client.get("/api/lists").json()["items"]] == [first, second, fourth]


def test_an_empty_list_is_only_shown_to_the_admin(client, admin_headers, add_film, make_list):
    review_id = add_film(1)
    filled = make_list("Filled", review_id)
    empty = make_list("Empty")
    also_filled = make_list("Also filled", review_id)

    for headers in ({}, NOT_A_TOKEN):
        assert [item["id"] for item in client.get("/api/lists", headers=headers).json()["items"]] == [filled, also_filled]
        assert client.get(f"/api/lists/{empty}", headers=headers).status_code == 404
    everything = client.get("/api/lists", headers=admin_headers).json()["items"]
    assert [item["id"] for item in everything] == [filled, empty, also_filled]
    assert everything[1]["items"] == []
    assert client.get(f"/api/lists/{empty}", headers=admin_headers).status_code == 200


def test_one_list_says_where_it_stands_among_those_the_caller_sees(client, admin_headers, add_film, make_list):
    review_id = add_film(1)
    filled = make_list("Filled", review_id)
    empty = make_list("Empty")
    also_filled = make_list("Also filled", review_id)

    public = client.get(f"/api/lists/{also_filled}").json()
    assert public == {
        **client.get("/api/lists").json()["items"][1], "position": 2, "total": 2,
    }
    assert list(public) == ["id", "title", "description", "updated_on", "items", "position", "total"]
    first = client.get(f"/api/lists/{filled}").json()
    assert (first["position"], first["total"]) == (1, 2)

    # The admin also counts the empty one.
    positions = [
        (client.get(f"/api/lists/{list_id}", headers=admin_headers).json()["position"],
         client.get(f"/api/lists/{list_id}", headers=admin_headers).json()["total"])
        for list_id in (filled, empty, also_filled)
    ]
    assert positions == [(1, 3), (2, 3), (3, 3)]


def test_only_the_single_list_carries_position_and_total(client, admin_headers, add_film, save):
    review_id = add_film(1)
    created = client.post("/api/lists", json={"title": "A"}, headers=admin_headers).json()
    saved = save(created["id"], "A", "", items_of((review_id, ""))).json()
    listed = client.get("/api/lists").json()["items"][0]
    for payload in (created, saved, listed):
        assert set(payload) == {"id", "title", "description", "updated_on", "items"}


def test_a_deleted_review_is_left_out_and_returns_when_restored(client, admin_headers, add_film, save, db):
    kept, gone, last = add_film(1), add_film(2), add_film(3)
    list_id = client.post("/api/lists", json={"title": "Three"}, headers=admin_headers).json()["id"]
    save(list_id, "Three", "", items_of((kept, "a"), (gone, "b"), (last, "c")))

    client.delete(f"/api/reviews/{gone}", headers=admin_headers)
    assert client.get(f"/api/lists/{list_id}").json()["items"] == items_of((kept, "a"), (last, "c"))
    assert client.get("/api/lists", headers=admin_headers).json()["items"][0]["items"] == items_of((kept, "a"), (last, "c"))

    client.post(f"/api/reviews/{gone}/restore", headers=admin_headers)
    assert client.get(f"/api/lists/{list_id}").json()["items"] == items_of((kept, "a"), (gone, "b"), (last, "c"))


def test_a_save_made_while_a_review_is_deleted_does_not_lose_it(client, admin_headers, add_film, save, db):
    kept, gone, last = add_film(1), add_film(2), add_film(3)
    list_id = client.post("/api/lists", json={"title": "Three"}, headers=admin_headers).json()["id"]
    save(list_id, "Three", "", items_of((kept, "a"), (gone, "b"), (last, "c")))
    client.delete(f"/api/reviews/{gone}", headers=admin_headers)

    # The editor saves what it was shown, which does not include the deleted one.
    response = save(list_id, "Three", "", items_of((kept, "a"), (last, "edited")))
    assert response.json()["items"] == items_of((kept, "a"), (last, "edited"))

    client.post(f"/api/reviews/{gone}/restore", headers=admin_headers)
    restored = client.get(f"/api/lists/{list_id}").json()["items"]
    assert {"review_id": gone, "note": "b"} in restored
    assert len(restored) == 3
    # And it can then be taken out like any other.
    assert save(list_id, "Three", "", items_of((kept, "a"))).json()["items"] == items_of((kept, "a"))
    assert stored(db) == [(list_id, kept, "a")]


def test_a_list_whose_reviews_are_all_deleted_is_hidden_like_an_empty_one(client, admin_headers, add_film, make_list):
    review_id, other = add_film(1), add_film(2)
    list_id = make_list("One film", review_id)
    make_list("Another", other)
    client.delete(f"/api/reviews/{review_id}", headers=admin_headers)

    assert client.get(f"/api/lists/{list_id}").status_code == 404
    assert [item["title"] for item in client.get("/api/lists").json()["items"]] == ["Another"]
    seen = client.get(f"/api/lists/{list_id}", headers=admin_headers).json()
    assert (seen["items"], seen["position"], seen["total"]) == ([], 1, 2)

    client.post(f"/api/reviews/{review_id}/restore", headers=admin_headers)
    assert client.get(f"/api/lists/{list_id}").json()["items"] == items_of((review_id, ""))


def test_the_same_review_can_be_in_several_lists(client, admin_headers, add_film, make_list, db):
    review_id = add_film(1)
    first, second = make_list("A", review_id), make_list("B", review_id)
    assert stored(db) == [(first, review_id, ""), (second, review_id, "")]


def test_removing_a_review_or_a_list_for_good_takes_its_items_along(client, admin_headers, add_film, make_list, db):
    kept, removed = add_film(1), add_film(2)
    first, second = make_list("A", kept, removed), make_list("B", removed, kept)

    db("DELETE FROM reviews WHERE id = %s", (removed,))
    assert stored(db) == [(first, kept, ""), (second, kept, "")]

    response = client.delete(f"/api/lists/{first}", headers=admin_headers)
    assert response.status_code == 204
    assert response.content == b""
    assert stored(db) == [(second, kept, "")]
    assert client.get(f"/api/lists/{first}", headers=admin_headers).status_code == 404
    assert client.delete(f"/api/lists/{first}", headers=admin_headers).status_code == 404
    # The review itself is not affected by its list going.
    assert db("SELECT id, is_deleted FROM reviews") == [(kept, False)]


def test_missing_lists(app_db, client, admin_headers, save):
    assert client.get("/api/lists/999999").status_code == 404
    assert client.get("/api/lists/999999", headers=admin_headers).status_code == 404
    assert save(999999).status_code == 404
    assert client.delete("/api/lists/999999", headers=admin_headers).status_code == 404
    assert client.get("/api/lists").json() == {"items": []}


def test_title_and_description_limits(client, admin_headers, add_film, make_list, save, db):
    list_id = make_list("Kept", add_film(1))
    before = (db("SELECT title, description, updated_at FROM lists"), stored(db))

    for title in ("", "   ", "長" * 61, None, 7):
        assert client.post("/api/lists", json={"title": title}, headers=admin_headers).status_code == 422, title
        assert save(list_id, title).status_code == 422, title
    assert client.post("/api/lists", json={}, headers=admin_headers).status_code == 422
    for description in ("長" * 301, None):
        body = {"title": "ok", "description": description}
        assert client.post("/api/lists", json=body, headers=admin_headers).status_code == 422, description
        assert save(list_id, "ok", description).status_code == 422, description
    assert (db("SELECT title, description, updated_at FROM lists"), stored(db)) == before

    # The limits count what is left once the surrounding blanks are gone.
    accepted = client.post(
        "/api/lists", json={"title": "  " + "長" * 60 + "  ", "description": " " + "長" * 300 + " "}, headers=admin_headers,
    )
    assert accepted.status_code == 201
    assert (len(accepted.json()["title"]), len(accepted.json()["description"])) == (60, 300)
    assert save(list_id, "長" * 60, "長" * 300).status_code == 200


def test_a_save_must_carry_every_part_of_the_list(client, admin_headers, add_film, make_list, db):
    review_id = add_film(1)
    list_id = make_list("Kept", review_id)
    whole = {"title": "Kept", "description": "", "items": items_of((review_id, ""))}
    for missing in ("title", "description", "items"):
        body = {key: value for key, value in whole.items() if key != missing}
        assert client.put(f"/api/lists/{list_id}", json=body, headers=admin_headers).status_code == 422, missing
    assert stored(db) == [(list_id, review_id, "")]
    # An item's line may be left out; it is then empty.
    assert client.put(
        f"/api/lists/{list_id}", json={**whole, "items": [{"review_id": review_id}]}, headers=admin_headers,
    ).json()["items"] == items_of((review_id, ""))


def test_items_are_validated(client, admin_headers, add_film, make_list, save, db):
    first, second = add_film(1), add_film(2)
    deleted = add_film(3, deleted=True)
    list_id = make_list("Kept", first)
    before = (db("SELECT title, description, updated_at FROM lists"), stored(db))

    for bad in (
        items_of((first, "長" * 201)),                 # line too long
        items_of((first, ""), (second, ""), (first, "again")),   # the same review twice
        items_of((first, ""), (999999, "")),          # no such review
        items_of((first, ""), (deleted, "")),         # deleted review
        [{"note": "no review"}],
        items_of((0, "")),
        items_of((first, None)),
        "not a list",
    ):
        assert save(list_id, "Changed", "changed", bad).status_code == 422, bad
    # A refused save changes nothing, not even the name.
    assert (db("SELECT title, description, updated_at FROM lists"), stored(db)) == before

    assert save(list_id, "Kept", "", items_of((first, "長" * 200))).status_code == 200
    assert "review 999999" in save(list_id, "Kept", "", items_of((999999, ""))).json()["detail"]


def test_a_list_holds_at_most_200_titles(client, admin_headers, make_list, save, db):
    db("INSERT INTO movies (tmdb_id, title) SELECT n, 'Film ' || n FROM generate_series(1, 201) AS n")
    db("INSERT INTO reviews (movie_id) SELECT id FROM movies ORDER BY id")
    review_ids = [row[0] for row in db("SELECT id FROM reviews ORDER BY id")]
    list_id = make_list("Long")

    assert save(list_id, "Long", "", items_of(*((review_id, "") for review_id in review_ids))).status_code == 422
    assert stored(db) == []
    # Sent newest first, to show the order is the one given rather than the ids'.
    response = save(list_id, "Long", "", items_of(*((review_id, "") for review_id in reversed(review_ids[:200]))))
    assert response.status_code == 200
    assert [item["review_id"] for item in response.json()["items"]] == review_ids[:200][::-1]


def test_the_lists_can_be_put_in_another_order(client, admin_headers, add_film, make_list, db):
    review_id = add_film(1)
    first, second, third = make_list("First", review_id), make_list("Second", review_id), make_list("Third", review_id)
    db("UPDATE lists SET updated_at = '2020-01-01 00:00:00+00'")

    response = client.put("/api/lists/order", json={"ids": [third, first, second]}, headers=admin_headers)
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [third, first, second]
    assert [item["id"] for item in client.get("/api/lists").json()["items"]] == [third, first, second]
    one = client.get(f"/api/lists/{first}").json()
    assert (one["position"], one["total"]) == (2, 3)
    # Moving a list is not editing it.
    assert {item["updated_on"] for item in client.get("/api/lists").json()["items"]} == {"2020-01-01"}

    # A new list still goes to the end.
    fourth = make_list("Fourth", review_id)
    assert [item["id"] for item in client.get("/api/lists").json()["items"]] == [third, first, second, fourth]


def test_an_order_must_name_every_list_once(client, admin_headers, add_film, make_list):
    review_id = add_film(1)
    first, second = make_list("First", review_id), make_list("Second", review_id)
    before = [item["id"] for item in client.get("/api/lists").json()["items"]]

    for ids in ([first], [first, second, 999], [second, 999]):
        assert client.put("/api/lists/order", json={"ids": ids}, headers=admin_headers).status_code == 409
    assert client.put("/api/lists/order", json={"ids": [first, first, second]}, headers=admin_headers).status_code == 422
    assert client.put("/api/lists/order", json={}, headers=admin_headers).status_code == 422
    assert [item["id"] for item in client.get("/api/lists").json()["items"]] == before


def test_ordering_is_admin_only_and_counts_empty_lists(client, admin_headers, add_film, make_list):
    review_id = add_film(1)
    full = make_list("Full", review_id)
    empty = make_list("Empty")
    for headers in ({}, NOT_A_TOKEN):
        assert client.put("/api/lists/order", json={"ids": [empty, full]}, headers=headers).status_code == 403

    # The empty list visitors cannot see still has to be placed.
    assert client.put("/api/lists/order", json={"ids": [full]}, headers=admin_headers).status_code == 409
    response = client.put("/api/lists/order", json={"ids": [empty, full]}, headers=admin_headers)
    assert [item["id"] for item in response.json()["items"]] == [empty, full]
    assert [item["id"] for item in client.get("/api/lists").json()["items"]] == [full]


# ---------------------------------------------------------------------------
# Titles that are not logged
# ---------------------------------------------------------------------------

def title(tmdb_id, note="", media_type="movie"):
    return {"tmdb_id": tmdb_id, "media_type": media_type, "note": note}


def review(review_id, note=""):
    return {"review_id": review_id, "note": note}


@pytest.fixture
def save_titles(client, admin_headers):
    """PUT a whole list the way an editor that shows titles does."""

    def put(list_id, items, title="A list", description=""):
        body = {"title": title, "description": description, "items": list(items), "with_titles": True}
        return client.put(f"/api/lists/{list_id}", json=body, headers=admin_headers)

    return put


@pytest.fixture
def new_list(client, admin_headers):
    return lambda name="Seen": client.post("/api/lists", json={"title": name}, headers=admin_headers).json()["id"]


def titles_stored(db):
    return db("SELECT list_id, tmdb_id, media_type, position, note FROM list_titles ORDER BY list_id, position")


def film_900():
    """What the API shows for fake_tmdb's film 900 put on a list."""
    return {
        "tmdb_id": 900, "media_type": "movie", "title": "New Film", "title_zh": "新片", "title_en": "New Film",
        "original_title": "New Film", "poster_path": "/new.jpg", "backdrop_path": "/bd.jpg", "release_year": 2026,
        "directors": ["Director One"], "genres": ["劇情"],
        # The colours a film gets when it is logged, from the same poster.
        "colors": poster_colors.colors_for(poster_colors.build(*poster_colors.extract_pair(poster_bytes()))),
    }


def test_a_title_that_is_not_logged_is_listed_with_what_tmdb_says(client, add_film, save_titles, new_list, fake_tmdb, db):
    first, second = add_film(1), add_film(2)
    list_id = new_list()
    response = save_titles(list_id, [review(first), title(900, " 看過，沒寫 "), review(second, "x")])
    assert response.status_code == 200
    expected = [review(first), {"film": film_900(), "note": "看過，沒寫"}, review(second, "x")]
    assert response.json()["items"] == expected
    assert expected[1]["film"]["colors"] != poster_colors.NEUTRAL
    assert client.get(f"/api/lists/{list_id}").json()["items"] == expected
    assert titles_stored(db) == [(list_id, 900, "movie", 1, "看過，沒寫")]
    assert stored(db) == [(list_id, first, ""), (list_id, second, "x")]


def test_a_list_of_titles_alone_is_shown_to_visitors(client, save_titles, new_list, fake_tmdb, db):
    list_id = new_list()
    assert save_titles(list_id, [title(900)]).status_code == 200
    for headers in ({}, NOT_A_TOKEN):
        assert [item["id"] for item in client.get("/api/lists", headers=headers).json()["items"]] == [list_id]


def test_saving_again_keeps_a_title_without_asking_tmdb(add_film, save_titles, new_list, fake_tmdb, db):
    review_id = add_film(1)
    list_id = new_list()
    film = save_titles(list_id, [title(900, "a"), review(review_id)]).json()["items"][0]["film"]

    fake_tmdb.clear()  # TMDB would fail now; it is not asked again.
    again = save_titles(list_id, [review(review_id), title(900, "b")])
    assert again.status_code == 200
    assert again.json()["items"] == [review(review_id), {"film": film, "note": "b"}]
    assert titles_stored(db) == [(list_id, 900, "movie", 1, "b")]

    # Left out of a save, it is gone.
    assert save_titles(list_id, [review(review_id)]).json()["items"] == [review(review_id)]
    assert titles_stored(db) == []


def test_a_title_tmdb_cannot_read_saves_nothing(client, add_film, save_titles, new_list, fake_tmdb, db):
    review_id = add_film(1)
    list_id = new_list()
    save_titles(list_id, [review(review_id, "kept")], title="Before")
    assert save_titles(list_id, [title(901)], title="After").status_code == 502
    assert client.get(f"/api/lists/{list_id}").json()["title"] == "Before"
    assert stored(db) == [(list_id, review_id, "kept")]
    assert titles_stored(db) == []
    # An unknown list says so before TMDB is asked.
    assert save_titles(9999, [title(901)]).status_code == 404


def test_a_title_logged_later_reads_as_its_review(client, admin_headers, add_film, save_titles, new_list, fake_tmdb, db):
    other = add_film(1)
    list_id = new_list()
    unlogged = save_titles(list_id, [review(other), title(900, "沒寫的那部")]).json()["items"][1]

    logged = add_film(900)
    assert client.get(f"/api/lists/{list_id}").json()["items"] == [review(other), review(logged, "沒寫的那部")]

    # Deleted again: back to the title as it was put on the list.
    db("UPDATE reviews SET is_deleted = TRUE WHERE id = %s", (logged,))
    assert client.get(f"/api/lists/{list_id}").json()["items"][1] == unlogged
    db("UPDATE reviews SET is_deleted = FALSE WHERE id = %s", (logged,))

    # The editor saves what it was shown, and the title becomes an ordinary item.
    shown = client.get(f"/api/lists/{list_id}", headers=admin_headers).json()["items"]
    assert save_titles(list_id, shown).json()["items"] == [review(other), review(logged, "沒寫的那部")]
    assert titles_stored(db) == []
    assert stored(db) == [(list_id, other, ""), (list_id, logged, "沒寫的那部")]


def test_a_title_already_logged_is_saved_as_its_review(add_film, save_titles, new_list, fake_tmdb, db):
    logged = add_film(900)
    list_id = new_list()
    response = save_titles(list_id, [title(900, "first"), review(logged, "second")])
    assert response.json()["items"] == [review(logged, "first")]
    assert stored(db) == [(list_id, logged, "first")]
    assert titles_stored(db) == []


def test_a_series_title_is_not_the_film_with_the_same_tmdb_id(client, add_film, save_titles, new_list, fake_tmdb):
    list_id = new_list()
    assert save_titles(list_id, [title(900, media_type="tv")]).status_code == 200
    add_film(900)  # the film, not the series
    assert client.get(f"/api/lists/{list_id}").json()["items"][0]["film"]["media_type"] == "tv"


def test_a_review_is_shown_once_when_a_logged_title_is_also_listed(client, add_film, new_list, db):
    logged = add_film(900)
    list_id = new_list()
    db("INSERT INTO list_items (list_id, review_id, position, note) VALUES (%s, %s, 2, 'later')", (list_id, logged))
    db(
        "INSERT INTO list_titles (list_id, tmdb_id, media_type, title, position, note) "
        "VALUES (%s, 900, 'movie', 'New Film', 0, 'earlier')",
        (list_id,),
    )
    assert client.get(f"/api/lists/{list_id}").json()["items"] == [review(logged, "earlier")]


def test_a_page_that_does_not_show_titles_cannot_drop_them(add_film, save, save_titles, new_list, fake_tmdb, db):
    review_id = add_film(1)
    list_id = new_list()
    save_titles(list_id, [title(900), review(review_id)])
    # An older page saves reviews only, without with_titles.
    assert save(list_id, "A list", "", items_of((review_id, ""))).status_code == 409
    assert titles_stored(db) == [(list_id, 900, "movie", 0, "")]
    assert stored(db) == [(list_id, review_id, "")]


@pytest.mark.parametrize("items", [
    [{"review_id": 1, "tmdb_id": 900, "media_type": "movie"}],
    [{"note": "neither"}],
    [{"tmdb_id": 900}],
    [{"review_id": 1, "media_type": "movie"}],
    [{"tmdb_id": 900, "media_type": "film"}],
    [title(900), title(900, "again")],
])
def test_an_item_is_one_review_or_one_title(add_film, save_titles, new_list, fake_tmdb, db, items):
    add_film(1)
    list_id = new_list()
    assert save_titles(list_id, items).status_code == 422
    assert titles_stored(db) == []


def test_the_same_tmdb_id_as_a_film_and_as_a_series_are_two_titles(save_titles, new_list, fake_tmdb, db):
    list_id = new_list()
    assert save_titles(list_id, [title(900), title(900, media_type="tv")]).status_code == 200
    assert titles_stored(db) == [(list_id, 900, "movie", 0, ""), (list_id, 900, "tv", 1, "")]

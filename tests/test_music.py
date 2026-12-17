"""Track previews: candidate search and repair of expired preview URLs."""
import json

import httpx
import pytest

from routers import music
from services import itunes

OLD_URL = "https://audio-ssl.itunes.apple.com/itunes-assets/old/preview.m4a"
NEW_URL = "https://audio-ssl.itunes.apple.com/itunes-assets/new/preview.m4a"
PREVIEW = {
    "url": OLD_URL, "itunes_id": 5, "name": "Theme", "artist": "Composer", "album": "OST",
    "apple_url": "https://music.apple.com/us/album/ost/1?i=5", "artwork": "https://is1-ssl.mzstatic.com/a/100x100bb.jpg",
}


def track(track_id, url, **extra):
    return {
        "trackId": track_id, "trackName": f"Track {track_id}", "artistName": "Composer", "collectionName": "OST",
        "previewUrl": url, "trackViewUrl": f"https://music.apple.com/tw/album/ost/1?i={track_id}",
        "artworkUrl100": "https://is1-ssl.mzstatic.com/a/100x100bb.jpg", "trackTimeMillis": 123000, **extra,
    }


@pytest.fixture
def apple(monkeypatch):
    """Route the iTunes client to a handler the test supplies."""
    state = {"handler": lambda request: httpx.Response(500), "requests": []}
    real_client = httpx.AsyncClient

    def client(**kwargs):
        def handle(request):
            state["requests"].append(request)
            return state["handler"](request)

        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(itunes.httpx, "AsyncClient", client)
    return state


def test_preview_search_merges_storefronts_without_duplicates(client, admin_headers, apple):
    def handler(request):
        assert request.url.path == "/search"
        assert request.url.params["term"] == "Theme Composer"
        if request.url.params["country"] == "tw":
            results = [track(1, "https://a/1.m4a"), track(2, "https://a/2.m4a"), track(3, None), track(1, "https://a/1.m4a")]
        else:
            results = [track(1, "https://a/1-us.m4a"), track(4, "https://a/2.m4a"), track(5, "https://a/5.m4a")]
        return httpx.Response(200, json={"results": results})

    apple["handler"] = handler
    response = client.get("/api/music/preview-search", params={"name": " Theme ", "artist": "Composer"}, headers=admin_headers)
    candidates = response.json()["candidates"]
    assert [(c["itunes_id"], c["country"]) for c in candidates] == [(1, "tw"), (2, "tw"), (5, "us")]
    assert candidates[0] == {
        "itunes_id": 1, "name": "Track 1", "artist": "Composer", "album": "OST", "url": "https://a/1.m4a",
        "apple_url": "https://music.apple.com/tw/album/ost/1?i=1",
        "artwork": "https://is1-ssl.mzstatic.com/a/100x100bb.jpg", "duration_ms": 123000, "country": "tw",
    }
    assert [request.url.params["country"] for request in apple["requests"]] == ["tw", "us"]


def test_preview_search_limits_and_failures(client, admin_headers, apple):
    assert client.get("/api/music/preview-search?name=x").status_code == 403
    assert client.get("/api/music/preview-search", headers=admin_headers).status_code == 422

    apple["handler"] = lambda request: httpx.Response(
        200, json={"results": [track(i, f"https://a/{request.url.params['country']}{i}.m4a") for i in range(1, 26)]}
    )
    assert len(client.get("/api/music/preview-search?name=x", headers=admin_headers).json()["candidates"]) == 12

    apple["handler"] = lambda request: (
        httpx.Response(503) if request.url.params["country"] == "tw" else httpx.Response(200, json={"results": [track(9, "https://a/9.m4a")]})
    )
    assert [c["itunes_id"] for c in client.get("/api/music/preview-search?name=x", headers=admin_headers).json()["candidates"]] == [9]

    apple["handler"] = lambda request: httpx.Response(503)
    assert client.get("/api/music/preview-search?name=x", headers=admin_headers).status_code == 502


@pytest.fixture
def review(add_film, db):
    review_id = add_film(1)
    db("UPDATE reviews SET preview = %s WHERE id = %s", (json.dumps(PREVIEW), review_id))
    return review_id


def stored_preview(db, review_id):
    return db("SELECT preview FROM reviews WHERE id = %s", (review_id,))[0][0]


def test_working_preview_is_left_alone(review, client, apple, db):
    apple["handler"] = lambda request: httpx.Response(200)
    response = client.post(f"/api/reviews/{review}/preview/refresh")
    assert response.json() == {"preview": PREVIEW, "refreshed": False}
    assert [(request.method, str(request.url)) for request in apple["requests"]] == [("HEAD", OLD_URL)]
    assert stored_preview(db, review) == PREVIEW


def test_dead_preview_is_replaced_by_id_lookup(review, client, apple, db):
    def handler(request):
        if request.url.host == "audio-ssl.itunes.apple.com":
            return httpx.Response(404)
        assert request.url.path == "/lookup" and request.url.params["id"] == "5"
        if request.url.params["country"] != "us":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"results": [track(5, NEW_URL, trackName="Theme (Remastered)")]})

    apple["handler"] = handler
    payload = client.post(f"/api/reviews/{review}/preview/refresh").json()
    assert payload["refreshed"] is True
    assert (payload["preview"]["url"], payload["preview"]["itunes_id"], payload["preview"]["name"]) == (NEW_URL, 5, "Theme (Remastered)")
    assert set(payload["preview"]) == set(PREVIEW)
    assert stored_preview(db, review) == payload["preview"]
    # The storefront in the stored Apple Music link is tried first; nothing is searched.
    lookups = [request for request in apple["requests"] if request.url.path == "/lookup"]
    assert lookups[0].url.params["country"] == "us"
    assert not [request for request in apple["requests"] if request.url.path == "/search"]


def test_head_refusal_falls_back_to_a_one_byte_get(review, client, apple, db):
    def handler(request):
        if request.method == "HEAD":
            return httpx.Response(405)
        assert request.headers["range"] == "bytes=0-0"
        return httpx.Response(206)

    apple["handler"] = handler
    assert client.post(f"/api/reviews/{review}/preview/refresh").json()["refreshed"] is False
    assert [request.method for request in apple["requests"]] == ["HEAD", "GET"]


@pytest.mark.parametrize("failure", ["server_error", "timeout", "lookup_empty", "lookup_same_url"])
def test_preview_is_kept_when_death_or_replacement_is_not_certain(failure, review, client, apple, db):
    def handler(request):
        if request.url.host == "audio-ssl.itunes.apple.com":
            if failure == "server_error":
                return httpx.Response(500)
            if failure == "timeout":
                raise httpx.ConnectTimeout("slow", request=request)
            return httpx.Response(404)
        results = [track(5, OLD_URL)] if failure == "lookup_same_url" else []
        return httpx.Response(200, json={"results": results})

    apple["handler"] = handler
    assert client.post(f"/api/reviews/{review}/preview/refresh").json() == {"preview": PREVIEW, "refreshed": False}
    assert stored_preview(db, review) == PREVIEW


def test_previews_that_cannot_be_refreshed_make_no_requests(add_film, db, client, apple):
    none = add_film(1)
    no_id = add_film(2)
    foreign = add_film(3)
    without_id = {key: value for key, value in PREVIEW.items() if key != "itunes_id"}
    elsewhere = {**PREVIEW, "url": "https://internal.example/secret"}
    db("UPDATE reviews SET preview = %s WHERE id = %s", (json.dumps(without_id), no_id))
    db("UPDATE reviews SET preview = %s WHERE id = %s", (json.dumps(elsewhere), foreign))

    assert client.post(f"/api/reviews/{none}/preview/refresh").json() == {"preview": None, "refreshed": False}
    assert client.post(f"/api/reviews/{no_id}/preview/refresh").json() == {"preview": without_id, "refreshed": False}
    assert client.post(f"/api/reviews/{foreign}/preview/refresh").json() == {"preview": elsewhere, "refreshed": False}
    assert apple["requests"] == []


def test_refresh_errors(review, add_film, client, apple, monkeypatch):
    assert client.post("/api/reviews/99999/preview/refresh").status_code == 404
    assert client.post(f"/api/reviews/{add_film(2, deleted=True)}/preview/refresh").status_code == 404
    monkeypatch.setattr(music, "check_rate_limit", lambda *args, **kwargs: False)
    assert client.post(f"/api/reviews/{review}/preview/refresh").status_code == 429

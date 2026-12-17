"""Choosing a song's clip without a person: only when one candidate is safely that song."""
import httpx
import pytest

from routers import admin
from services import itunes
from services.itunes import confident_match
from tests.test_music import apple, track  # noqa: F401 - `apple` is a fixture


def clip(clip_id, name, album, artist="Composer"):
    return {"itunes_id": clip_id, "name": name, "artist": artist, "album": album, "url": f"https://a/{clip_id}.m4a"}


def picked(candidates, song, *titles):
    match = confident_match(candidates, song, titles)
    return match["itunes_id"] if match else None


def test_the_name_alone_is_not_enough():
    # Another film's cue of the same name comes first in the catalogue's answer.
    candidates = [
        clip(1, "Revelations", "One Life (Original Motion Picture Soundtrack)"),
        clip(2, "Revelations", "Verity (Original Motion Picture Soundtrack)"),
        clip(3, "Rejuvenation", "Verity (Original Motion Picture Soundtrack)"),
    ]
    assert picked(candidates, "Revelations", "Verity") == 2
    # A song the film borrowed sits on no album that names the film: left to a person.
    queen = [clip(1, "I Want To Break Free", "The Works (Deluxe Edition)"), clip(2, "I Want To Break Free", "Greatest Hits")]
    assert picked(queen, "I Want To Break Free", "Hexed") is None
    assert picked([], "Revelations", "Verity") is None
    assert picked(candidates, "", "Verity") is None


def test_another_version_of_the_song_is_not_the_song():
    album = "Jim Queen (Bande originale du film)"
    assert picked([clip(1, "La Pride (Instrumental)", album), clip(2, "La Pride", album)], "La Pride", "Jim Queen") == 2
    # Only the instrumental is on offer: nothing is picked rather than the wrong one.
    assert picked([clip(1, "La Pride (Instrumental)", album)], "La Pride", "Jim Queen") is None
    ost = "Forgotten Island (Original Motion Picture Soundtrack)"
    mixes = [
        clip(1, "A Parallel World (from Forgotten Island)", "A Parallel World (from Forgotten Island) - Single"),
        clip(2, "A Parallel World", ost),
        clip(3, "A Parallel World (Amping Mix) [feat. Lea Salonga]", ost),
        clip(4, "A Parallel World (Originally Performed by BINI) [Karaoke Version]", "A Parallel World - Single"),
    ]
    # The chosen song is the mix: the plain song is not it, the mix with a guest credit is.
    assert picked(mixes, "A Parallel World (Amping Mix)", "Forgotten Island") == 3
    # The plain song was chosen: the candidate with exactly that name wins over the one with a credit added.
    assert picked(mixes, "A Parallel World", "Forgotten Island") == 2
    assert picked(mixes[:1] + mixes[2:], "A Parallel World", "Forgotten Island") == 1


def test_credits_and_spelling_do_not_hide_the_song():
    # Spotify writes the source after a dash, the catalogue in brackets.
    nieve = [clip(1, "La Nieve (Original song from the film La Bola Negra)", "La Nieve (Original song from the film La Bola Negra) - Single")]
    assert picked(nieve, "La Nieve - Original song from the film La Bola Negra", "LA BOLA NEGRA") == 1
    draw = [clip(1, "Draw You Out", "The Hunger Games: Sunrise on the Reaping - The Album")]
    assert picked(draw, "Draw You Out - From The Hunger Games: Sunrise on the Reaping - The Album", "The Hunger Games: Sunrise on the Reaping") == 1
    pain = [clip(1, "Pain Is The Heart of Love (feat. Paul Buchanan)", "Teenage Sex and Death at Camp Miasma (Soundtrack Score Selections)")]
    assert picked(pain, "Pain is the Heart of Love", "Teenage Sex and Death at Camp Miasma") == 1
    # The Taiwanese storefront gives the composer's name in Chinese: the artist is not what decides.
    portals = [clip(1, "Portals", "Avengers: Endgame (Original Motion Picture Soundtrack)", artist="亞倫・席維斯崔"), clip(2, "Portals Theme (Cover Version)", "The Alan Silvestri Collection (Cover Version)")]
    assert picked(portals, "Portals", "復仇者聯盟：終局之戰", "Avengers: Endgame") == 1
    accents = [clip(1, "Muad’Dib", "Dune: Part Three (Original Motion Picture Soundtrack)")]
    assert picked(accents, "Muad'Dib", None, "Dune: Part Three") == 1


def test_the_same_recording_listed_twice_is_one_and_short_titles_match_nothing():
    twice = [clip(1, "One Without", "Aftersun (Original Motion Picture Soundtrack)"), clip(2, "One Without", "Aftersun (Original Motion Picture Soundtrack)")]
    assert picked(twice, "One Without", "Aftersun") == 1
    two_albums = [clip(1, "Theme", "Aftersun (Original Motion Picture Soundtrack)"), clip(2, "Theme", "Aftersun (Deluxe)")]
    assert picked(two_albums, "Theme", "Aftersun") is None
    # "Up" is inside "Upside Down", and as a word it is in too many album names to mean the film.
    assert picked([clip(1, "Married Life", "Up (Original Soundtrack)")], "Married Life", "Up") is None
    assert picked([clip(1, "Theme", "Supernova")], "Theme", "Nova") is None


@pytest.fixture(autouse=True)
def _forget_matches():
    admin._clip_matches.clear()
    yield
    admin._clip_matches.clear()


def catalogue(apple, by_term):
    """Answer each search with the tracks listed for its words (the US storefront adds nothing)."""
    def handler(request):
        results = by_term.get(request.url.params["term"], []) if request.url.params["country"] == "tw" else []
        return httpx.Response(200, json={"results": results})
    apple["handler"] = handler


def song(db, review_id, track_id, name, artist):
    db(
        "UPDATE reviews SET spotify_track_id = %s, spotify_track_name = %s, spotify_artist_name = %s WHERE id = %s",
        (track_id, name, artist, review_id),
    )


def test_the_editor_is_told_which_clip_is_safely_the_song(client, admin_headers, add_film, db, apple):
    review_id = add_film(1, "Verity")
    catalogue(apple, {"Revelations Volker Bertelmann": [
        track(1, "https://a/1.m4a", trackName="Revelations", collectionName="One Life (Original Motion Picture Soundtrack)"),
        track(2, "https://a/2.m4a", trackName="Revelations", collectionName="Verity (Original Motion Picture Soundtrack)"),
    ]})
    ask = {"name": "Revelations", "artist": "Volker Bertelmann"}
    plain = client.get("/api/music/preview-search", params=ask, headers=admin_headers).json()
    assert [c["itunes_id"] for c in plain["candidates"]] == [1, 2] and plain["suggested"] is None
    told = client.get("/api/music/preview-search", params={**ask, "song": "Revelations", "review_id": review_id}, headers=admin_headers).json()
    assert told["suggested"] == 2
    # Another film, or a review that is not there: no suggestion, the candidates all the same.
    other = add_film(2, "Something Else")
    for rid in (other, 999999):
        answer = client.get("/api/music/preview-search", params={**ask, "song": "Revelations", "review_id": rid}, headers=admin_headers).json()
        assert answer["suggested"] is None and len(answer["candidates"]) == 2


def test_fill_in_takes_the_safe_clips_and_names_the_rest(client, admin_headers, add_film, db, apple):
    sure = add_film(1, "Verity", created_at="2026-01-03T00:00:00+00")
    unsure = add_film(2, "Hexed", created_at="2026-01-02T00:00:00+00")
    silent = add_film(3, "No Song", created_at="2026-01-01T00:00:00+00")
    song(db, sure, "sp-sure", "Revelations", "Volker Bertelmann, Someone Else")
    song(db, unsure, "sp-unsure", "I Want To Break Free - Remastered 2011", "Queen")
    catalogue(apple, {
        "Revelations Volker Bertelmann": [
            track(1, "https://a/1.m4a", trackName="Revelations", collectionName="One Life (Original Motion Picture Soundtrack)"),
            track(2, "https://a/2.m4a", trackName="Revelations", collectionName="Verity (Original Motion Picture Soundtrack)"),
        ],
        "I Want To Break Free Queen": [track(3, "https://a/3.m4a", trackName="I Want To Break Free", collectionName="The Works")],
    })
    url = "/api/admin/backfill?fields=previews"

    preview = client.post(url, headers=admin_headers).json()
    assert preview["dry_run"] is True
    assert [(c["review_id"], c["field"], c["value"]["itunes_id"]) for c in preview["changes"]] == [(sure, "preview", 2)]
    assert set(preview["changes"][0]["value"]) == {"url", "itunes_id", "name", "artist", "album", "apple_url", "artwork"}
    assert preview["errors"] == [{"review_id": unsure, "title": "Hexed", "field": "previews", "error": "no clip is safely this song"}]
    assert db("SELECT COUNT(*) FROM reviews WHERE preview IS NOT NULL") == [(0,)]
    asked = len(apple["requests"])
    assert asked == 4  # two songs, two storefronts each; the film without a song asks nothing

    # The write stores what the dry run showed and asks the catalogue nothing more.
    written = client.post(url + "&dry_run=0", headers=admin_headers).json()
    assert [c["review_id"] for c in written["changes"]] == [sure]
    assert len(apple["requests"]) == asked
    assert db("SELECT id, preview->>'itunes_id' FROM reviews ORDER BY id") == [(sure, "2"), (unsure, None), (silent, None)]
    assert {item["id"]: item["has_music"] for item in client.get("/api/library").json()["items"]} == {sure: True, unsure: False, silent: False}

    # Nothing is left that can be filled; the unsure one is still named.
    again = client.post(url, headers=admin_headers).json()
    assert again["changes"] == [] and [e["review_id"] for e in again["errors"]] == [unsure]


def test_fill_in_looks_up_a_few_songs_a_run_and_stops_when_the_catalogue_is_down(client, admin_headers, add_film, db, apple, monkeypatch):
    monkeypatch.setattr(admin, "PREVIEW_LOOKUPS_PER_RUN", 2)
    ids = []
    for number in range(1, 5):
        ids.append(add_film(number, f"Film {number}", created_at=f"2026-01-0{number}T00:00:00+00"))
        song(db, ids[-1], f"sp-{number}", f"Cue {number}", "Composer")
    catalogue(apple, {f"Cue {n} Composer": [track(n, f"https://a/{n}.m4a", trackName=f"Cue {n}", collectionName=f"Film {n} (Soundtrack)")] for n in range(1, 5)})
    url = "/api/admin/backfill?fields=previews"

    first = client.post(url, headers=admin_headers).json()
    # Newest first: two looked up, two put off to the next run.
    assert [c["review_id"] for c in first["changes"]] == [ids[3], ids[2]]
    assert [(e["review_id"], e["error"]) for e in first["errors"]] == [(ids[1], "clip lookup postponed to the next run"), (ids[0], "clip lookup postponed to the next run")]
    second = client.post(url, headers=admin_headers).json()
    assert [c["review_id"] for c in second["changes"]] == [ids[3], ids[2], ids[1], ids[0]] and second["errors"] == []

    admin._clip_matches.clear()
    apple["handler"] = lambda request: httpx.Response(503)
    down = client.post(url + "&dry_run=0", headers=admin_headers).json()
    assert down["changes"] == [] and down["errors"] == [{"review_id": None, "field": "previews", "error": "preview search is unavailable"}]
    assert len([r for r in apple["requests"][-2:]]) == 2 and db("SELECT COUNT(*) FROM reviews WHERE preview IS NOT NULL") == [(0,)]

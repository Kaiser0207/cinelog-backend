"""Link-preview image, crawler page and RSS feed."""
import io
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from PIL import Image

from conftest import poster_bytes
from routers import share
from services import og_image, poster_colors

STORED = poster_colors.build((200, 30, 40), (20, 60, 180))


def test_share_page_is_escaped_meta_tags_and_does_not_redirect(add_film, db, client):
    review_id = add_film(
        1, "Resident Evil", scores=(9, 10, 9, 10, 9.5, 8.5),
        text='他說 "<script>alert(1)</script>" & 就走了。' + "很長的內文。" * 40,
    )
    db("UPDATE movies SET title_zh = %s WHERE tmdb_id = 1", ('惡靈"古堡"<b>',))

    response = client.get(f"/share/review/{review_id}", follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "location" not in response.headers
    page = response.text
    assert "<script>" not in page and "<b>" not in page and 'http-equiv' not in page
    assert '<meta property="og:title" content="惡靈&quot;古堡&quot;&lt;b&gt; · 9.4">' in page
    assert 'content="他說 &quot;&lt;script&gt;alert(1)&lt;/script&gt;&quot; &amp; 就走了。' in page
    assert f'<meta property="og:url" content="https://cinerooms.vercel.app/review/{review_id}">' in page
    assert f'/og/review/{review_id}.png?v=' in page
    assert '<meta property="og:image" content="http' in page
    assert '<meta name="twitter:card" content="summary_large_image">' in page
    for name in ("og:title", "og:description", "og:image", "og:url"):
        assert page.count(f'property="{name}"') == 1
    description = page.split('property="og:description" content="')[1].split('"')[0]
    assert len(description) < 400 and description.endswith("…")


def test_share_page_fallbacks_and_missing_reviews(add_film, client, monkeypatch):
    bare = add_film(1, "Only Logged", scores=(None,) * 6, text=None, overview="The overview.")
    deleted = add_film(2, deleted=True)
    monkeypatch.setattr(share, "SITE_URL", "https://example.test")
    monkeypatch.setenv("PUBLIC_API_URL", "https://api.example.test/")

    page = client.get(f"/share/review/{bare}").text
    assert '<meta property="og:title" content="Only Logged">' in page
    assert '<meta property="og:description" content="The overview.">' in page
    assert f'content="https://example.test/review/{bare}"' in page
    assert f'content="https://api.example.test/og/review/{bare}.png?v=' in page
    assert client.get(f"/share/review/{deleted}").status_code == 404
    assert client.get("/share/review/99999").status_code == 404


def test_og_image_is_a_cached_1200x630_png(add_film, db, client, admin_headers, monkeypatch, fake_tmdb):
    review_id = add_film(1, "Resident Evil", scores=(9, 10, 9, 10, 9.5, 8.5), poster_path="/p.jpg", poster_colors=STORED, cast=("A",))
    downloads, renders = [], []
    real_render = og_image.render

    def download(url, **kwargs):
        downloads.append(url)
        return poster_bytes()

    def render(**kwargs):
        renders.append(kwargs)
        return real_render(**kwargs)

    monkeypatch.setattr(share, "_download_image_bytes", download)
    monkeypatch.setattr(og_image, "render", render)

    response = client.get(f"/og/review/{review_id}.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(response.content)) as image:
        assert (image.format, image.size) == ("PNG", (1200, 630))
        # The block is the film's main colour.
        assert image.convert("RGB").getpixel((400, 30)) == poster_colors.parse_hex(poster_colors.vivid((200, 30, 40), (20, 60, 180))["c"])
    assert downloads == ["https://image.tmdb.org/t/p/w500/p.jpg"]
    assert (renders[0]["title"], renders[0]["score"], renders[0]["catalog_number"], renders[0]["year"]) == ("Resident Evil", 9.4, 1, "2026")

    assert client.get(f"/og/review/{review_id}.png").content == response.content
    assert len(renders) == 1

    # An edit (new updated_at) or a different colour invalidates the cached image.
    client.put(f"/api/reviews/{review_id}", json={"color_override": STORED["swatches"][1]}, headers=admin_headers)
    recoloured = client.get(f"/og/review/{review_id}.png")
    assert len(renders) == 2 and recoloured.content != response.content
    assert renders[1]["colors"]["c"] == STORED["swatches"][1]


def test_og_image_without_score_title_or_poster(add_film, client, monkeypatch):
    def offline(url, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(share, "_download_image_bytes", offline)
    plain = add_film(1, "國寶", scores=(None,) * 6, text=None, poster_path="/p.jpg")
    no_poster = add_film(2, "No Poster", poster_path=None)
    for review_id in (plain, no_poster):
        response = client.get(f"/og/review/{review_id}.png")
        assert response.status_code == 200
        with Image.open(io.BytesIO(response.content)) as image:
            assert image.size == (1200, 630)
    assert client.get("/og/review/99999.png").status_code == 404
    monkeypatch.setattr(share, "check_rate_limit", lambda *args, **kwargs: False)
    assert client.get(f"/og/review/{plain}.png").status_code == 429


def test_only_latin_titles_are_drawn():
    assert og_image.latin_text("國寶", None, "") is None
    assert og_image.latin_text(None, "千と千尋", "Spirited  Away") == "Spirited Away"
    assert og_image.latin_text("Amélie’s — “Café”…") == "Amélie's - \"Café\"..."
    image = og_image.render(
        colors=poster_colors.NEUTRAL, title="Everything Everywhere All at Once and Then Some More Words",
        catalog_number=7, year="2022", score=10.0, poster=b"not an image",
    )
    with Image.open(io.BytesIO(image)) as decoded:
        assert decoded.size == og_image.SIZE


def test_rss_lists_the_newest_written_reviews(add_film, db, client, monkeypatch):
    monkeypatch.setattr(share, "SITE_URL", "https://example.test")
    first = add_film(1, "Tom & Jerry <3", text="A & B < C. " * 30, created_at="2026-01-01T12:00:00+00")
    second = add_film(2, "Second", created_at="2026-02-01T12:00:00+00")
    db("UPDATE movies SET title_zh = '第二部' WHERE tmdb_id = 2")
    add_film(3, "Only logged", text="  ", created_at="2026-03-01T12:00:00+00")
    add_film(4, "Deleted", deleted=True, created_at="2026-04-01T12:00:00+00")
    series = add_film(5, "Series", media_type="tv", text=None, created_at="2026-05-01T12:00:00+00")
    db("""UPDATE reviews SET season_reviews = '[{"season_number": 1, "review_text": "第一季"}]' WHERE id = %s""", (series,))

    response = client.get("/rss.xml")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/rss+xml")
    channel = ET.fromstring(response.content).find("channel")
    assert channel.findtext("title") == "CINEROOMS"
    assert channel.findtext("link") == "https://example.test"
    items = channel.findall("item")
    assert [item.findtext("title") for item in items] == ["Series", "第二部", "Tom & Jerry <3"]
    assert [item.findtext("link") for item in items] == [f"https://example.test/review/{i}" for i in (series, second, first)]
    assert items[2].findtext("guid") == f"https://example.test/review/{first}"
    assert items[2].findtext("description").startswith("A & B < C.")
    assert parsedate_to_datetime(items[2].findtext("pubDate")).isoformat() == "2026-01-01T12:00:00+00:00"


def test_rss_is_capped_at_thirty(add_film, client):
    for index in range(1, 34):
        add_film(index, f"Film {index:02d}", created_at=f"2026-01-{index:02d}T00:00:00+00" if index <= 31 else f"2026-02-{index - 31:02d}T00:00:00+00")
    items = ET.fromstring(client.get("/rss.xml").content).find("channel").findall("item")
    assert len(items) == 30
    assert items[0].findtext("title") == "Film 33" and items[-1].findtext("title") == "Film 04"

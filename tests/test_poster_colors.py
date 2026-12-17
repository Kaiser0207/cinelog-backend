"""Poster colours: the display rules against the reviewed reference set, and
the sampling, swatch and hand-picked-colour logic."""
import io
import json
import re
from pathlib import Path

import pytest
from PIL import Image

from services import poster_colors as pc

REFERENCE = json.loads((Path(__file__).parent / "fixtures" / "vivid_expected.json").read_text(encoding="utf-8"))
SEED = json.loads((Path(__file__).parent.parent / "data" / "poster_pairs_seed.json").read_text(encoding="utf-8"))


def numbers(css):
    return tuple(int(n) for n in re.findall(r"\d+", css))


def reference_rgb(css):
    """The RGB a browser paints for one of the reference CSS colours."""
    mixed = re.fullmatch(r"color-mix\(in srgb, (.+) (\d+)%, #000\)", css)
    if mixed:
        return tuple(pc._round(v * int(mixed.group(2)) / 100) for v in reference_rgb(mixed.group(1)))
    hsl = re.fullmatch(r"hsl\((\d+) (\d+)% (\d+)%\)", css)
    if hsl:
        return pc._from_hsl(int(hsl.group(1)), int(hsl.group(2)) / 100, int(hsl.group(3)) / 100)
    return pc.parse_hex(css)


@pytest.mark.parametrize("film", REFERENCE["films"], ids=lambda film: str(film["id"]))
def test_vivid_matches_the_reviewed_colours(film):
    body, foot = (numbers(css) for css in REFERENCE["pairs"][str(film["id"])])
    colours = pc.vivid(body, foot)
    for key in ("c", "ct", "ca", "cat", "cf", "cft"):
        assert re.fullmatch(r"#[0-9a-f]{6}", colours[key])
        difference = max(abs(a - b) for a, b in zip(reference_rgb(film[key]), pc.parse_hex(colours[key])))
        assert difference <= 2, (key, film[key], colours[key])
    hue = re.match(r"hsl\((\d+)", film["c"])
    assert colours["h"] == int(hue.group(1)) % 360
    assert 0 <= colours["h"] <= 359 and colours["manual"] is False


def test_seed_file_holds_the_reviewed_pair_of_every_film():
    assert len(SEED["pairs"]) == len(REFERENCE["pairs"]) == 40
    reviewed = sorted((numbers(body), numbers(foot)) for body, foot in REFERENCE["pairs"].values())
    seeded = sorted((tuple(pair["body"]), tuple(pair["foot"])) for pair in SEED["pairs"].values())
    assert seeded == reviewed
    tmdb_id, pair = next(iter(SEED["pairs"].items()))
    assert pc.seed_pair(int(tmdb_id)) == (tuple(pair["body"]), tuple(pair["foot"]))
    assert pc.seed_pair(-1) is None


def test_neutral_colours_for_films_without_a_poster():
    assert pc.colors_for(None) == pc.NEUTRAL
    assert pc.colors_for({"body": "junk"}) == pc.NEUTRAL
    assert (pc.NEUTRAL["c"], pc.NEUTRAL["ct"], pc.NEUTRAL["ca"], pc.NEUTRAL["cat"], pc.NEUTRAL["h"]) == (
        "#d9d7d2", "#0d0d0d", "#0d0d0d", "#f6f5f1", 0,
    )
    assert pc.colors_for(None) is not pc.NEUTRAL


def test_grey_poster_gets_a_pale_block_and_a_real_accent():
    # Warm grey body, pale cream foot: neither is strong enough to be the block.
    colours = pc.vivid((150, 146, 140), (250, 247, 240))
    assert colours["c"] == "#d9d7d4" and colours["ct"] == pc.INK
    assert colours["ca"] == pc.to_hex(pc._from_hsl(42, 0.8, 0.42)) == "#c18d15"
    assert (colours["cf"], colours["cft"]) == (colours["ca"], pc.PAPER)
    # A strong second colour takes over as the block instead.
    assert 215 <= pc.vivid((128, 128, 128), (20, 60, 180))["h"] <= 230
    lone = pc.vivid((128, 128, 128), (90, 90, 90))
    assert lone["ca"] == pc.INK and lone["cft"] == pc.PAPER


def test_skin_tones_lose_to_the_other_colour():
    skin, blue = (190, 140, 100), (40, 70, 150)
    assert pc.vivid(skin, blue)["h"] == pc.vivid(blue, skin)["h"]
    assert 200 <= pc.vivid(skin, blue)["h"] <= 240


def image_bytes(*blocks, size=(200, 300)):
    """Blocks aligned to the 20x30 sampling grid, so sampled colours are exact."""
    image = Image.new("RGB", size, blocks[0][0])
    for colour, box in blocks[1:]:
        image.paste(colour, box)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_extract_pair_finds_the_two_hues():
    red, blue = (200, 30, 40), (20, 60, 180)
    assert pc.extract_pair(image_bytes((red, None), (blue, (120, 0, 200, 300)))) == (red, blue)
    assert pc.extract_pair(image_bytes((red, None), (blue, (50, 0, 200, 300)))) == (blue, red)
    # A hue 30 degrees away is the same family, not a second colour.
    orange = (200, 90, 30)
    body, foot = pc.extract_pair(image_bytes((red, None), (orange, (120, 0, 200, 300))))
    assert body == red and foot == pc._shade(red, 0.55)


def test_extract_pair_ignores_near_black_and_handles_one_colour():
    # Mostly black with a small teal area: the teal is what the poster is about.
    teal = (20, 160, 150)
    body, foot = pc.extract_pair(image_bytes(((5, 5, 5), None), (teal, (0, 0, 30, 40))))
    assert body == teal
    # One colour only: the foot is the same colour pushed the other way in lightness.
    assert foot == pc._shade(teal, -0.6) == (8, 64, 60)
    dark_red = (120, 10, 20)
    assert pc.extract_pair(image_bytes((dark_red, None))) == (dark_red, pc._shade(dark_red, 0.55))
    assert pc.extract_pair(image_bytes(((0, 0, 0), None))) is None
    with pytest.raises(Exception):
        pc.extract_pair(b"not an image")


def test_swatches_are_unique_and_capped_at_six():
    body, foot = (200, 30, 40), (20, 60, 180)
    palette = ["#2E090A", "#514146", "#232B30", "#7A757A", "#C8C8CA"]
    swatches = pc.swatches(body, foot, palette)
    assert len(swatches) == 6 == len(set(swatches))
    assert swatches[0] == pc.vivid(body, foot)["c"]
    assert swatches[1] == pc.to_hex(pc._tuned_main(body))
    assert swatches[2:] == [colour.lower() for colour in palette[:4]]
    # Without a palette the pair itself fills in, and duplicates collapse.
    short = pc.swatches(body, foot, ["#2E090A", "#2e090a", "bad"])
    assert short[2] == "#2e090a" and len(short) == len(set(short)) and len(short) <= 6
    assert pc.build(body, foot, palette) == {
        "v": 1, "body": [200, 30, 40], "foot": [20, 60, 180], "swatches": swatches,
    }


def test_hand_picked_colour():
    body, foot = (200, 30, 40), (20, 60, 180)
    stored = pc.build(body, foot, ["#0F3154", "#F2E8A0"])
    auto = pc.vivid(body, foot)

    same = pc.colors_for(stored, auto["c"].upper())
    assert same == {**auto, "manual": True}

    dark = pc.colors_for(stored, "#0f3154")
    assert (dark["c"], dark["ct"], dark["manual"]) == ("#0f3154", pc.PAPER, True)
    assert dark["h"] == pc._round(pc._hsl(pc.parse_hex("#0f3154"))[0])
    # The accent is the poster colour furthest in hue (the red), lightened for a dark block.
    assert pc._hsl(pc.parse_hex(dark["ca"]))[2] >= 0.6 and dark["cat"] == pc.INK
    assert (dark["cf"], dark["cft"]) == (dark["ca"], dark["cat"])

    light = pc.colors_for(stored, "#f2e8a0")
    assert (light["ct"], light["cat"]) == (pc.INK, pc.PAPER)
    assert pc._hsl(pc.parse_hex(light["ca"]))[2] <= 0.33

    # Nothing to contrast with: a darkened foot and plain ink.
    alone = pc.colors_for(None, "#e0523f")
    assert (alone["c"], alone["ca"], alone["cft"], alone["manual"]) == ("#e0523f", pc.INK, pc.PAPER, True)
    assert pc.colors_for(stored, "not-a-colour") == auto


def test_override_validation():
    stored = pc.build((200, 30, 40), (20, 60, 180), ["#0F3154"])
    assert pc.is_allowed_override("#0f3154", stored)
    assert not pc.is_allowed_override("#010203", stored)
    assert pc.is_allowed_override("#010203", stored, current="#010203")
    assert not pc.is_allowed_override("#010203", None)
    # Rows stored without swatches fall back to the ones their pair gives.
    assert pc.is_allowed_override(pc.vivid((200, 30, 40), (20, 60, 180))["c"], {"body": [200, 30, 40], "foot": [20, 60, 180]})


def test_poster_path_validation():
    assert pc.is_poster_path("/lVXZnG5oCJNsQlThZUgUg7EJPHU.jpg")
    for bad in ("lVX.jpg", "/a/b.jpg", "/../etc/passwd", "/x.jpg?y=1", "https://evil.example/x.jpg", "", None):
        assert not pc.is_poster_path(bad)
    assert pc.poster_url("/x.jpg") == "https://image.tmdb.org/t/p/w92/x.jpg"


def test_compute_never_raises(monkeypatch):
    def fail(url, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(pc, "_download_image_bytes", fail)
    assert pc.compute("/x.jpg") == (None, None)
    assert pc.compute("not-a-path", ["#111111"]) == (None, ["#111111"])

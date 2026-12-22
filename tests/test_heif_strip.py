"""The HEIC cleaner keeps the primary picture's coded data untouched and nothing else.

``build`` writes HEIC files the way phones do (grids, thumbnails, gain maps, motion video),
independently of the module's own writer, around the coded picture of a real fixture.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from parser_runner.heif import heif_clean, strip_heif

FIXTURE = (Path(__file__).parent / "fixtures" / "phone_photo_gps.heic").read_bytes()
SECRET = b"51.5007N 0.1246W taken at home"


def box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return (len(body) + 8).to_bytes(4, "big") + kind + body


def u16(value: int) -> bytes:
    return value.to_bytes(2, "big")


def u32(value: int) -> bytes:
    return value.to_bytes(4, "big")


def nal(kind: int, payload: bytes, layer: int = 0) -> bytes:
    unit = bytes([kind << 1 | layer >> 5, (layer & 31) << 3 | 1]) + payload
    return u32(len(unit)) + unit


FIRST = b"\x80"  # the bit that marks the first slice of a picture
SLICE = nal(20, FIRST + b"coded picture data") + nal(20, b"\0its second slice")
SEI = nal(39, SECRET)


def hvcc(*arrays: tuple[int, bytes], profile: int = 1) -> bytes:
    body = bytes([1, profile]) + bytes(19) + b"\x0f"  # four-byte unit lengths
    parts = [bytes([kind]) + u16(1) + u16(len(nal(kind, data)) - 4) for kind, data in arrays]
    units = [nal(kind, data)[4:] for kind, data in arrays]
    joined = b"".join(a + b for a, b in zip(parts, units, strict=True))
    return box(b"hvcC", body, bytes([len(arrays)]), joined)


def ispe(width: int, height: int) -> bytes:
    return box(b"ispe", bytes(4), u32(width), u32(height))


HVCC = hvcc((32, b"vps"), (33, b"sps"), (34, b"pps"))
BASE = [HVCC, ispe(64, 32)]


def build(items, *, primary=1, refs=(), extra=(), brand=b"heic", essential=()) -> bytes:
    """``items``: {id: (type, data, [property box, ...])}; ``refs``: (type, from, [to, ...])."""
    props = [prop for _, _, own in items.values() for prop in own]
    ipma, at = [], 0
    for item_id, (_, _, own) in items.items():
        marks = [
            i + 1 | (0x80 if props[i][4:8] in essential else 0) for i in range(at, at + len(own))
        ]
        ipma.append(u16(item_id) + bytes([len(own), *marks]))
        at += len(own)
    ftyp = box(b"ftyp", brand, bytes(4), b"mif1", brand)

    def meta(offset: int) -> bytes:
        places = []
        for item_id, (_, data, _) in items.items():
            places.append(u16(item_id) + u16(0) + u16(1) + u32(offset) + u32(len(data)))
            offset += len(data)
        infes = [
            box(b"infe", b"\x02\0\0\0", u16(item_id), u16(0), kind, SECRET + b"\0")
            for item_id, (kind, _, _) in items.items()
        ]
        iref = [box(kind, u16(src), u16(len(to)), *map(u16, to)) for kind, src, to in refs]
        return box(
            b"meta",
            bytes(4),
            box(b"hdlr", bytes(8), b"pict", bytes(12), SECRET + b"\0"),
            box(b"pitm", bytes(4), u16(primary)),
            box(b"iloc", bytes(4), b"\x44\0", u16(len(items)), *places),
            box(b"iinf", bytes(4), u16(len(items)), *infes),
            box(b"iref", bytes(4), *iref),
            box(b"iprp", box(b"ipco", *props), box(b"ipma", bytes(4), u32(len(items)), *ipma)),
        )

    start = len(ftyp) + len(meta(0)) + 8
    return (
        ftyp + meta(start) + box(b"mdat", *(item[1] for item in items.values())) + b"".join(extra)
    )


def grid(rows: int, columns: int, width: int, height: int) -> bytes:
    return bytes([0, 0, rows - 1, columns - 1]) + u16(width) + u16(height)


def stripped(data: bytes) -> tuple[bytes, int, int]:
    output, width, height = strip_heif(data)
    assert heif_clean(output)
    assert not heif_clean(data)
    assert SECRET not in output
    return output, width, height


def test_a_real_encoder_file_keeps_only_its_coded_picture():
    output, width, height = strip_heif(FIXTURE)
    assert (width, height) == (128, 64)
    for marker in (b"TestPhoneMaker", b"xmpmeta", b"Exif", b"thmb"):
        assert marker in FIXTURE and marker not in output
    coded = output[output.index(b"mdat") + 4 :]
    assert coded and coded in FIXTURE  # the picture itself is copied, never re-encoded
    assert heif_clean(output) and not heif_clean(FIXTURE)


def test_an_iphone_style_grid_keeps_its_tiles_and_drops_everything_else():
    tiles = {
        n: (b"hvc1", nal(20, FIRST + b"tile %d" % n), [HVCC, ispe(64, 64)]) for n in range(1, 5)
    }
    gain = box(b"auxC", bytes(4), b"urn:com:apple:photo:2020:aux:hdrgainmap\0")
    items = tiles | {
        10: (b"grid", grid(2, 2, 100, 120), [ispe(100, 120), box(b"irot", b"\x01")]),
        11: (b"hvc1", nal(20, FIRST + SECRET), [HVCC, ispe(32, 32)]),
        12: (b"hvc1", nal(20, FIRST + SECRET), [HVCC, ispe(32, 32), gain]),
        13: (b"Exif", SECRET, []),
        14: (b"mime", SECRET, []),
        15: (b"hvc1", nal(20, FIRST + SECRET), [HVCC, ispe(64, 32)]),
    }
    refs = [
        (b"dimg", 10, [1, 2, 3, 4]),
        (b"thmb", 11, [10]),
        (b"auxl", 12, [10]),
        (b"cdsc", 13, [10]),
        (b"cdsc", 14, [10]),
    ]
    motion = [box(b"mpvd", SECRET), box(b"uuid", SECRET), box(b"free", SECRET), b"\0" + SECRET]
    data = build(items, primary=10, refs=refs, extra=motion, essential=(b"irot", b"hvcC"))
    output, width, height = stripped(data)
    assert (width, height) == (120, 100)  # irot is kept, so the picture stays upright
    assert output.endswith(b"mdat" + b"".join(item[1] for item in tiles.values()))
    assert output.count(b"infe") == 5 and b"irot\x01" in output


def test_free_text_units_and_unknown_properties_are_dropped():
    config = hvcc((32, b"vps"), (33, b"sps"), (34, b"pps"), (39, SECRET))
    description = box(b"udes", bytes(4), SECRET)
    data = build({1: (b"hvc1", SEI + SLICE + nal(48, SECRET), [config, ispe(64, 32), description])})
    output, _, _ = stripped(data)
    assert output.endswith(b"mdat" + SLICE)
    assert HVCC in output


def test_colour_and_ten_bit_brand_are_kept():
    icc = box(b"colr", b"prof", u32(140), bytes(32), b"acsp", bytes(100))
    config = hvcc((33, b"sps"), profile=2)
    output, _, _ = stripped(
        build({1: (b"hvc1", SLICE, [config, ispe(64, 32), icc])}, brand=b"heix")
    )
    assert icc[8:] in output and output[8:12] == b"heix"


def test_text_in_place_of_a_colour_profile_is_dropped():
    for text in (SECRET, u32(200) + bytes(32) + b"acsp" + bytes(160) + SECRET):
        stripped(build({1: (b"hvc1", SLICE, [*BASE, box(b"colr", b"prof", text)])}))


def test_a_small_encoder_crop_is_kept():
    clap = box(b"clap", *map(u32, (63, 1, 31, 1, 0, 2, 0, 2)))
    output, _, _ = stripped(build({1: (b"hvc1", SLICE, [*BASE, clap])}, essential=(b"clap",)))
    assert clap in output


WIDE = [HVCC, ispe(640, 320)]
CROP = box(b"clap", *map(u32, (100, 1, 320, 1, 0, 2, 0, 2)))
PAIR = {1: (b"hvc1", SLICE, BASE), 2: (b"hvc1", SLICE, BASE)}


def aux(kind: bytes) -> bytes:
    second = (b"hvc1", SLICE, [*BASE, box(b"auxC", bytes(4), kind)])
    return build({1: PAIR[1], 2: second}, refs=[(b"auxl", 2, [1])])


REFUSED = {
    "avif": build({1: (b"av01", b"data", [box(b"av1C", b"cfg!"), ispe(64, 32)])}, brand=b"avif"),
    "sequence": build({1: (b"hvc1", SLICE, BASE)}, extra=[box(b"moov", b"")]),
    "two metas": build({1: (b"hvc1", SLICE, BASE)}, extra=[box(b"meta", bytes(4))]),
    "real crop": build({1: (b"hvc1", SLICE, [*WIDE, CROP])}, essential=(b"clap",)),
    "alpha": aux(b"urn:mpeg:hevc:2015:auxid:1\0"),
    "alpha on the picture itself": build(
        {1: (b"hvc1", SLICE, [*BASE, box(b"auxC", bytes(4), b"urn:mpeg:hevc:2015:auxid:1")])}
    ),
    "second layer": build({1: (b"hvc1", SLICE + nal(1, FIRST + SECRET, layer=1), BASE)}),
    "alpha without a terminator": aux(b"urn:mpeg:hevc:2015:auxid:1"),
    "alpha by its other name": aux(b"urn:mpeg:mpegB:cicp:systems:auxiliary:alpha\0data"),
    "oversized auxiliary type": aux(bytes(300)),
    "auxiliary picture of no stated type": build(PAIR, refs=[(b"auxl", 2, [1])]),
    "crop by grid size": build(
        {
            1: (b"hvc1", SLICE, [HVCC, ispe(512, 512)]),
            3: (b"grid", grid(1, 1, 200, 100), [ispe(200, 100)]),
        },
        primary=3,
        refs=[(b"dimg", 3, [1])],
    ),
    "unknown essential property": build(
        {1: (b"hvc1", SLICE, [*BASE, box(b"lsel", b"\0\0")])}, essential=(b"lsel",)
    ),
    "too many pixels": build({1: (b"hvc1", SLICE, [HVCC, ispe(10_000, 5_001)])}),
    "no slices": build({1: (b"hvc1", SEI, BASE)}),
    "truncated unit": build({1: (b"hvc1", SLICE[:-1], BASE)}),
    "second picture": build({1: (b"hvc1", SLICE + SLICE, BASE)}),
    "oversized decoder configuration": build(
        {1: (b"hvc1", SLICE, [hvcc((39, bytes(20_000))), ispe(64, 32)])}
    ),
    "grid of itself": build(
        {1: PAIR[1], 3: (b"grid", grid(1, 2, 128, 32), [ispe(128, 32)])},
        primary=3,
        refs=[(b"dimg", 3, [3, 1])],
    ),
    "grid hiding most of one large tile": build(
        {
            1: (b"hvc1", SLICE, [HVCC, ispe(4032, 3024)]),
            3: (b"grid", grid(1, 1, 99, 99), [ispe(99, 99)]),
        },
        primary=3,
        refs=[(b"dimg", 3, [1])],
    ),
    "crop of a tiny picture": build(
        {1: (b"hvc1", SLICE, [*BASE, box(b"clap", *map(u32, (1, 1, 1, 1, 0, 2, 0, 2)))])}
    ),
    "text as channel depths": build(
        {1: (b"hvc1", SLICE, [*BASE, box(b"pixi", bytes(4), bytes([len(SECRET)]), SECRET)])}
    ),
    "missing primary": build({1: (b"hvc1", SLICE, BASE)}, primary=9),
    "overlay": build(
        {**PAIR, 3: (b"iovl", b"x", BASE[1:])}, primary=3, refs=[(b"dimg", 3, [1, 2])]
    ),
    "grid hiding whole tiles": build(
        {**PAIR, 3: (b"grid", grid(1, 2, 64, 32), [ispe(64, 32)])},
        primary=3,
        refs=[(b"dimg", 3, [1, 2])],
    ),
    "grid short of tiles": build(
        {**PAIR, 3: (b"grid", grid(2, 2, 128, 64), [ispe(128, 64)])},
        primary=3,
        refs=[(b"dimg", 3, [1, 2])],
    ),
}
REASONS = {
    "avif": "codec",
    "sequence": "sequence",
    "two metas": "sequence",
    "real crop": "crop",
    "alpha": "transparency",
    "alpha on the picture itself": "transparency",
    "second layer": "layered",
    "alpha without a terminator": "transparency",
    "alpha by its other name": "transparency",
    "oversized auxiliary type": "auxiliary",
    "auxiliary picture of no stated type": "auxiliary",
    "crop by grid size": "heif grid",
    "unknown essential property": "property",
    "too many pixels": "picture size",
    "no slices": "coded data",
    "truncated unit": "bounds",
    "crop of a tiny picture": "crop",
    "text as channel depths": "property",
    "second picture": "coded data",
    "oversized decoder configuration": "decoder configuration",
    "grid of itself": "codec",
    "grid hiding most of one large tile": "heif grid",
    "missing primary": "codec",
    "overlay": "codec",
    "grid hiding whole tiles": "heif grid",
    "grid short of tiles": "heif grid",
}


@pytest.mark.parametrize("name", REFUSED)
def test_what_cannot_be_cleaned_is_refused(name):
    with pytest.raises(ValueError, match=REASONS[name]):
        strip_heif(REFUSED[name])
    assert not heif_clean(REFUSED[name])


def test_every_truncation_and_byte_change_is_refused_or_clean():
    """Malformed input never escapes as another exception, and never yields unclean output."""
    clean, _, _ = strip_heif(FIXTURE)
    for source in (FIXTURE, clean):
        for at in range(len(source)):
            for data in (source[:at], source[:at] + bytes([source[at] ^ 0xFF]) + source[at + 1 :]):
                try:
                    output, _, _ = strip_heif(data)
                except ValueError:
                    continue
                assert heif_clean(output)


def test_a_clean_file_with_anything_added_is_not_clean():
    clean, _, _ = strip_heif(FIXTURE)
    assert not heif_clean(clean + box(b"free", SECRET))
    assert not heif_clean(clean + b"\0")
    assert not heif_clean(clean.replace(b"pict" + bytes(4), b"pict" + SECRET[:4]))

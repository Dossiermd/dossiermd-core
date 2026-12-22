"""Lossless metadata strip for HEIC photos: a pure byte walk, no decoder and no codec library.

A HEIC file is a box container around HEVC-coded pictures. ``strip_heif`` writes a NEW file that
holds the primary picture and nothing else: its coded data (or its grid of tiles) and the few
properties needed to show it. Everything not on an allowlist here is left behind: EXIF and GPS,
XMP, maker data, thumbnails, depth and gain maps, further pictures, a motion photo's video,
descriptions, padding, and free-text (SEI) units inside the coded picture. The pixels are never
decoded, so they do not change. Orientation is a HEIC property of its own (``irot``/``imir``) and
is kept; the EXIF tag is not used by HEIC.

The output is canonical: stripping it again gives the same bytes. ``heif_clean`` uses that, so a
file passes only when every byte in it is one this module would have written.

Refused (``ValueError``), never passed on: AVIF and other codecs, image sequences, pictures with
transparency, crops that keep the hidden pixels in the file, and anything malformed. The size the
container declares must be the size the HEVC stream declares. The kept slices and parameter sets
are copied as they are: checking what is inside them needs a decoder.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass, field

from parser_runner.contract import STRIP_MAX_INPUT_BYTES, STRIP_MAX_OUTPUT_BYTES, STRIP_MAX_PIXELS

# Work limits far above any real photo (a 48 MP iPhone photo has 192 tiles, about 250 items).
_MAX_ENTRIES = 4096
_MAX_ASSOCIATIONS = 4 * _MAX_ENTRIES
_MAX_TILES = 1024
_MAX_EXTENTS = 64
_MAX_PARAMETER_SETS = 64
_MAX_UNITS = 16_384
_MAX_HIDDEN = 512  # phones cut a photo into 512-pixel tiles and pad the last row and column
_MAX_PROPERTIES = 127
_MAX_PROFILE_BYTES = 1024 * 1024
_MAX_CONFIG_BYTES = 16 * 1024
_MAX_AUX_BYTES = 256

#: Properties kept, with their exact body size. ``colr`` and ``hvcC`` have their own rules.
_PROPERTY_SIZES = {
    b"ispe": 12,
    b"irot": 1,
    b"imir": 1,
    b"clap": 32,
    b"pasp": 8,
    b"clli": 4,
    b"mdcv": 24,
}
#: The auxiliary types that mean transparency (ISO/IEC 23008-12 and 23091-2).
_ALPHA = (
    b"urn:mpeg:hevc:2015:auxid:1",
    b"urn:mpeg:avc:2015:auxid:1",
    b"urn:mpeg:mpegB:cicp:systems:auxiliary:alpha",
)


@dataclass
class _Item:
    kind: bytes
    data: bytes = b""
    #: (essential, property type, property body), in the file's order: transforms apply in it.
    properties: list[tuple[bool, bytes, bytes]] = field(default_factory=list)

    def body(self, kind: bytes) -> bytes:
        found = [body for _, name, body in self.properties if name == kind]
        if len(found) != 1:
            raise ValueError("heif property")
        return found[0]


def _cut(data: bytes, start: int, size: int) -> bytes:
    if start < 0 or size < 0 or start + size > len(data):
        raise ValueError("heif bounds")
    return data[start : start + size]


def _uint(data: bytes, start: int, size: int) -> int:
    return int.from_bytes(_cut(data, start, size), "big")


def _boxes(data: bytes, start: int = 0) -> Iterator[tuple[bytes, int, int]]:
    """(type, body start, end) of each box, which together must fill ``data`` exactly."""
    count = 0
    while start < len(data):
        count += 1
        size, kind, header = _uint(data, start, 4), _cut(data, start + 4, 4), 8
        if size == 1:
            size, header = _uint(data, start + 8, 8), 16
        elif size == 0:
            size = len(data) - start
        if count > _MAX_ENTRIES or size < header or start + size > len(data):
            raise ValueError("heif box")
        yield kind, start + header, start + size
        start += size


def _meta_boxes(data: bytes) -> dict[bytes, bytes]:
    """The boxes of ``meta`` that are read here; ``hdlr``, ``free`` and the rest are not."""
    found: dict[bytes, bytes] = {}
    for kind, begin, end in _boxes(data, 4):
        if kind in (b"pitm", b"iloc", b"iinf", b"iref", b"iprp", b"idat"):
            if kind in found:
                raise ValueError("heif duplicate box")
            found[kind] = data[begin:end]
    return found


def _item_kinds(iinf: bytes) -> dict[int, bytes]:
    kinds: dict[int, bytes] = {}
    for kind, begin, end in _boxes(iinf, 6 if _uint(iinf, 0, 1) == 0 else 8):
        entry = iinf[begin:end]
        version = _uint(entry, 0, 1)
        if kind != b"infe" or version not in (2, 3):
            raise ValueError("heif item entry")
        wide = 2 if version == 2 else 4
        item_id = _uint(entry, 4, wide)
        if item_id in kinds or _uint(entry, 4 + wide, 2):  # a second value means encrypted
            raise ValueError("heif item entry")
        kinds[item_id] = _cut(entry, 6 + wide, 4)
    return kinds


def _references(iref: bytes) -> list[tuple[bytes, int, list[int]]]:
    wide = 2 if _uint(iref, 0, 1) == 0 else 4
    found, total = [], 0
    for kind, begin, end in _boxes(iref, 4):
        entry = iref[begin:end]
        count = _uint(entry, wide, 2)
        total += count
        if total > _MAX_ENTRIES:
            raise ValueError("heif references")
        targets = [_uint(entry, wide + 2 + wide * index, wide) for index in range(count)]
        found.append((kind, _uint(entry, 0, wide), targets))
    return found


def _associations(iprp: bytes) -> dict[int, list[tuple[bool, bytes, bytes]]]:
    """Each item's properties. Unknown ones are included; the caller filters."""
    store: list[tuple[bytes, bytes]] = []
    tables = []
    for kind, begin, end in _boxes(iprp):
        if kind == b"ipco":
            if store:
                raise ValueError("heif properties")
            ipco = iprp[begin:end]
            # Equal bodies become one object, so looking one up never compares megabytes again.
            bodies: dict[bytes, bytes] = {}
            for name, first, last in _boxes(ipco):
                body = ipco[first:last]
                store.append((name, bodies.setdefault(body, body)))
        elif kind == b"ipma":
            tables.append(iprp[begin:end])
    found: dict[int, list[tuple[bool, bytes, bytes]]] = {}
    total = 0
    for table in tables:
        wide = 2 if _uint(table, 0, 1) == 0 else 4
        step = 2 if _uint(table, 3, 1) & 1 else 1
        at = 8
        if _uint(table, 4, 4) > _MAX_ENTRIES:
            raise ValueError("heif associations")
        for _ in range(_uint(table, 4, 4)):
            item_id, count = _uint(table, at, wide), _uint(table, at + wide, 1)
            at += wide + 1
            total += count + 1
            if item_id in found or total > _MAX_ASSOCIATIONS:
                raise ValueError("heif associations")
            found[item_id] = []
            for _ in range(count):
                value = _uint(table, at, step)
                at += step
                top = 0x80 << (8 * (step - 1))
                index = value & (top - 1)
                if index == 0:
                    continue
                if index > len(store):
                    raise ValueError("heif associations")
                found[item_id].append((bool(value & top), *store[index - 1]))
    return found


def _item_data(data: bytes, iloc: bytes, idat: bytes, wanted: set[int]) -> dict[int, bytes]:
    version = _uint(iloc, 0, 1)
    if version > 2:
        raise ValueError("heif location version")
    sizes = _uint(iloc, 4, 2)
    offset_size, length_size, base_size = sizes >> 12, sizes >> 8 & 15, sizes >> 4 & 15
    index_size = sizes & 15 if version else 0
    if any(size not in (0, 4, 8) for size in (offset_size, length_size, base_size, index_size)):
        raise ValueError("heif location sizes")
    wide = 4 if version == 2 else 2
    count, at = _uint(iloc, 6, wide), 6 + wide
    if count > _MAX_ENTRIES:
        raise ValueError("heif locations")
    found: dict[int, bytes] = {}
    total = 0
    for _ in range(count):
        item_id = _uint(iloc, at, wide)
        at += wide
        method = 0
        if version:
            method = _uint(iloc, at, 2) & 15
            at += 2
        reference, base = _uint(iloc, at, 2), _uint(iloc, at + 2, base_size)
        extents = _uint(iloc, at + 2 + base_size, 2)
        at += 4 + base_size
        step = index_size + offset_size + length_size
        if item_id not in wanted:
            at += extents * step
            continue
        if item_id in found or reference or method > 1 or not 1 <= extents <= _MAX_EXTENTS:
            raise ValueError("heif location")
        source, parts = idat if method else data, []
        for _ in range(extents):
            offset = base + _uint(iloc, at + index_size, offset_size)
            length = _uint(iloc, at + index_size + offset_size, length_size)
            at += step
            total += length
            if not length or total > STRIP_MAX_INPUT_BYTES:
                raise ValueError("heif location")
            parts.append(_cut(source, offset, length))
        found[item_id] = b"".join(parts)
    if set(found) != wanted:
        raise ValueError("heif location missing")
    return found


def _decoder_config(body: bytes) -> bytes:
    """``hvcC`` with its parameter sets (VPS, SPS, PPS) only: SEI arrays can hold any text."""
    if len(body) > _MAX_CONFIG_BYTES:
        raise ValueError("heif decoder configuration")
    arrays, at, total = [], 23, 0
    for _ in range(_uint(body, 22, 1)):
        head, count = _uint(body, at, 1), _uint(body, at + 1, 2)
        total += count
        if total > _MAX_PARAMETER_SETS:
            raise ValueError("heif decoder configuration")
        start = at
        at += 3
        for _ in range(count):
            size = _uint(body, at, 2)
            if size < 2 or _cut(body, at + 2, size)[0] >> 1 & 63 != head & 63:
                raise ValueError("heif decoder configuration")
            at += 2 + size
        if count and head & 63 in (32, 33, 34):
            arrays.append(body[start:at])
    if at != len(body):
        raise ValueError("heif decoder configuration")
    return _cut(body, 0, 22) + bytes([len(arrays)]) + b"".join(arrays)


def _coded_picture(data: bytes, length_size: int, limit: int) -> tuple[bytes, int]:
    """The coded slices of the base layer, and how many units were read. Every other unit is
    dropped (an ``hvc1`` item has its parameter sets in ``hvcC``); a second picture, or a second
    layer, is refused."""
    kept: list[bytes] = []
    at, units = 0, 0
    while at < len(data):
        size = _uint(data, at, length_size)
        unit = _cut(data, at, length_size + size)
        at += length_size + size
        units += 1
        if size < 2 or units > limit:
            raise ValueError("heif coded data")
        first, second = unit[length_size], unit[length_size + 1]
        kind, layer = first >> 1 & 63, (first & 1) << 5 | second >> 3
        if first & 0x80:
            raise ValueError("heif coded data")
        if layer and kind < 32:  # a second layer can be transparency
            raise ValueError("heif layered picture")
        if kind <= 9 or 16 <= kind <= 21:
            # The first bit of a slice says "first slice of a picture".
            if (_uint(unit, length_size + 2, 1) >> 7) != (not kept):
                raise ValueError("heif coded data")
            kept.append(unit)
    if not kept:
        raise ValueError("heif coded data")
    return b"".join(kept), units


def _property(kind: bytes, body: bytes) -> bytes | None:
    """The body to keep, or None for a property this module does not know."""
    if kind == b"hvcC":
        return _decoder_config(body)
    if kind == b"pixi":
        channels = body[5:]
        if len(channels) != _uint(body, 4, 1) or not 1 <= len(channels) <= 4 or max(channels) > 16:
            raise ValueError("heif property")
        return bytes(4) + body[4:]
    if kind == b"colr" and len(body) > _MAX_PROFILE_BYTES:
        raise ValueError("heif property size")
    if kind == b"colr" and body[:4] in (b"prof", b"rICC"):
        profile = _uint(body, 4, 4)
        if body[40:44] != b"acsp" or not 128 <= profile <= len(body) - 4:
            return b""  # not an ICC profile: viewers ignore it, and it could be any text
        return body[: 4 + profile]
    if kind == b"colr" and body[:4] == b"nclx" and len(body) == 11:
        return body
    if kind == b"auxC":
        raise ValueError("heif transparency")
    if kind not in _PROPERTY_SIZES:
        return None
    if _PROPERTY_SIZES[kind] != len(body):
        raise ValueError("heif property")
    if kind in (b"irot", b"imir"):
        return bytes([body[0] & (3 if kind == b"irot" else 1)])
    return bytes(4) + body[4:] if kind == b"ispe" else body


def _kept_properties(
    found: list[tuple[bool, bytes, bytes]], seen: dict[tuple[bytes, bytes], bytes | None]
) -> list[tuple[bool, bytes, bytes]]:
    """``seen`` holds the result for every property met so far: tiles share theirs, and a copy
    of a large colour profile for each of them would not fit in memory."""
    kept = []
    for essential, kind, body in found:
        if (kind, body) not in seen:
            seen[kind, body] = _property(kind, body)
        clean = seen[kind, body]
        if clean is None and essential:
            raise ValueError("heif property")
        if clean:
            kept.append((essential, kind, clean))
    names = [kind for _, kind, _ in kept]
    # A picture may carry two colour descriptions (an ICC profile and nclx); never two others.
    if any(names.count(kind) > (2 if kind == b"colr" else 1) for kind in names):
        raise ValueError("heif duplicate property")
    return kept


def _stream_size(config: bytes) -> tuple[int, int]:
    """The picture size the HEVC stream itself declares, from the one sequence parameter set of
    a cleaned ``hvcC`` (ITU-T H.265, 7.3.2.2). Its crop may hide only encoder padding."""
    sets, at = [], 23
    for _ in range(config[22]):
        kind, count = config[at] & 63, _uint(config, at + 1, 2)
        at += 3
        for _ in range(count):
            size = _uint(config, at, 2)
            if kind == 33:
                sets.append(config[at + 2 : at + 2 + size])
            at += 2 + size
    if len(sets) != 1 or sets[0][0] & 1 or sets[0][1] >> 3:
        raise ValueError("heif sequence parameters")
    # The size is near the front: 256 bytes is far more than the fields before it can take.
    body = sets[0][2:258].replace(b"\0\0\3", b"\0\0")
    bits, at = "".join(f"{byte:08b}" for byte in body), 0

    def read(count: int) -> int:
        nonlocal at
        at += count
        if at > len(bits):
            raise ValueError("heif sequence parameters")
        return int(bits[at - count : at], 2)

    def number() -> int:  # ue(v)
        zeros = 0
        while not read(1):
            zeros += 1
        return (1 << zeros) - 1 + (read(zeros) if zeros else 0)

    read(4)
    layers = read(3)
    read(1 + 96)  # nesting flag, general profile, tier and level
    present = [(read(1), read(1)) for _ in range(layers)]
    if layers:
        read(2 * (8 - layers))
    for profile, level in present:
        if profile:
            read(88)
        if level:
            read(8)
    number()
    chroma = number()
    if chroma > 3 or (chroma == 3 and read(1)):  # separate colour planes: not a photo
        raise ValueError("heif sequence parameters")
    coded = number(), number()
    crop = [number() for _ in range(4)] if read(1) else [0, 0, 0, 0]
    hidden = (
        (crop[0] + crop[1]) * (2 if chroma in (1, 2) else 1),
        (crop[2] + crop[3]) * (2 if chroma == 1 else 1),
    )
    if max(hidden) >= 64:
        raise ValueError("heif crop")
    return coded[0] - hidden[0], coded[1] - hidden[1]


def _size(item: _Item) -> tuple[int, int]:
    body = item.body(b"ispe")
    width, height = _uint(body, 4, 4), _uint(body, 8, 4)
    if not width or not height or width * height > STRIP_MAX_PIXELS:
        raise ValueError("heif picture size")
    return width, height


def _check_crop(item: _Item) -> None:
    """A crop (``clap``) leaves the hidden pixels in the file. Only the few rows and columns an
    encoder adds to reach its block size may be hidden, and less than is shown; a real crop is
    refused. The crop comes before any rotation (ISO/IEC 23000-22), so its sides are ``ispe``'s."""
    turned = False
    for _, kind, body in item.properties:
        turned = turned or kind == b"irot"
        if kind == b"clap":
            if turned:
                raise ValueError("heif crop")
            for full, at in zip(_size(item), (0, 8), strict=True):
                shown, unit = _uint(body, at, 4), _uint(body, at + 4, 4)
                if not unit or not max(full - 64, full / 2) * unit < shown <= full * unit:
                    raise ValueError("heif crop")
                # The offset of the crop's centre is signed, and stays inside the picture.
                offset = int.from_bytes(body[at + 16 : at + 20], "big", signed=True)
                scale = _uint(body, at + 20, 4)
                if not scale or 2 * abs(offset) * unit > (full * unit - shown) * scale:
                    raise ValueError("heif crop")


def _box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return (8 + len(body)).to_bytes(4, "big") + kind + body


def _write(items: list[_Item], tiles: list[int]) -> bytes:
    """The one file layout this module produces. Item 1 is the primary picture; ``tiles`` are
    the item numbers of its grid, in order (empty for a single coded picture)."""
    store: dict[tuple[bytes, bytes], int] = {}
    associations = []
    for number, item in enumerate(items, 1):
        indexes = []
        for essential, kind, body in item.properties:
            index = store.setdefault((kind, body), len(store) + 1)
            indexes.append(index | (0x80 if essential else 0))
        if len(store) > _MAX_PROPERTIES:
            raise ValueError("heif properties")
        associations.append(number.to_bytes(2, "big") + bytes([len(indexes), *indexes]))
    count = len(items).to_bytes(2, "big")
    # Main and Main Still Picture profiles are "heic"; anything richer (10-bit) is "heix".
    config = items[-1].body(b"hvcC")
    brand = b"heic" if config[1] & 31 in (1, 3) else b"heix"
    ftyp = _box(b"ftyp", brand, bytes(4), b"mif1", brand)
    entries = [
        _box(
            b"infe",
            b"\x02\x00\x00" + (b"\x01" if number > 1 else b"\x00"),  # tiles are hidden items
            number.to_bytes(2, "big") + b"\x00\x00" + item.kind + b"\x00",
        )
        for number, item in enumerate(items, 1)
    ]
    grid = items[0].data if tiles else b""

    def meta(offset: int) -> bytes:
        places = []
        for number, item in enumerate(items, 1):
            inline = item.kind == b"grid"
            start = 0 if inline else offset
            places.append(
                number.to_bytes(2, "big")
                + (b"\x00\x01" if inline else b"\x00\x00")
                + b"\x00\x00\x00\x01"
                + start.to_bytes(4, "big")
                + len(item.data).to_bytes(4, "big")
            )
            offset += 0 if inline else len(item.data)
        parts = [
            _box(b"hdlr", bytes(8), b"pict", bytes(13)),
            _box(b"pitm", bytes(4), b"\x00\x01"),
            _box(b"iloc", b"\x01\x00\x00\x00\x44\x00", count, *places),
            _box(b"iinf", bytes(4), count, *entries),
        ]
        if tiles:
            targets = b"".join(tile.to_bytes(2, "big") for tile in tiles)
            dimg = _box(b"dimg", b"\x00\x01", len(tiles).to_bytes(2, "big"), targets)
            parts.append(_box(b"iref", bytes(4), dimg))
        parts.append(
            _box(
                b"iprp",
                _box(b"ipco", *(_box(kind, body) for kind, body in store)),
                _box(b"ipma", bytes(4), len(items).to_bytes(4, "big"), *associations),
            )
        )
        if tiles:
            parts.append(_box(b"idat", grid))
        return _box(b"meta", bytes(4), *parts)

    start = len(ftyp) + len(meta(0)) + 8
    coded = [item.data for item in items if item.kind != b"grid"]
    return ftyp + meta(start) + _box(b"mdat", *coded)


def strip_heif(data: bytes) -> tuple[bytes, int, int]:
    """The primary picture alone, with its upright width and height."""
    if not data or len(data) > STRIP_MAX_INPUT_BYTES:
        raise ValueError("heif size")
    top = []
    with suppress(ValueError):  # some phones append data that is not a box; it is dropped
        for kind, begin, end in _boxes(data):
            if kind in (b"moov", b"meta"):
                top.append((kind, begin, end))
    if [kind for kind, _, _ in top] != [b"meta"]:
        raise ValueError("heif image sequence")
    meta = _meta_boxes(data[top[0][1] : top[0][2]])
    try:
        pitm, iloc, iinf, iprp = (meta[k] for k in (b"pitm", b"iloc", b"iinf", b"iprp"))
    except KeyError:
        raise ValueError("heif boxes") from None
    primary = _uint(pitm, 4, 2 if _uint(pitm, 0, 1) == 0 else 4)
    kinds, associations = _item_kinds(iinf), _associations(iprp)
    references = _references(meta[b"iref"]) if b"iref" in meta else []

    sources: list[int] = []
    if kinds.get(primary) == b"grid":
        derived = [
            ids for kind, item_id, ids in references if (kind, item_id) == (b"dimg", primary)
        ]
        if len(derived) != 1 or not 1 <= len(derived[0]) <= _MAX_TILES:
            raise ValueError("heif grid")
        sources = derived[0]
    kept = list(dict.fromkeys([primary, *sources]))
    if any(kinds.get(item_id) != b"hvc1" for item_id in sources or kept):
        raise ValueError("heif codec")
    auxiliary = {
        item_id
        for kind, item_id, targets in references
        if kind == b"auxl" and not set(targets).isdisjoint(kept)
    }
    for item_id in auxiliary:
        # Dropping transparency would show pixels the photo hides. Other kinds (depth, gain maps)
        # are only dropped; one that does not say what it is may be transparency.
        names = [body for _, kind, body in associations.get(item_id, []) if kind == b"auxC"]
        if len(names) != 1 or len(names[0]) > _MAX_AUX_BYTES:
            raise ValueError("heif auxiliary picture")
        if names[0][4:].split(b"\0")[0] in _ALPHA:
            raise ValueError("heif transparency")

    payloads = _item_data(data, iloc, meta.get(b"idat", b""), set(kept))
    items, units = [], 0
    seen: dict[tuple[bytes, bytes], bytes | None] = {}
    for item_id in kept:
        item = _Item(
            kinds[item_id], payloads[item_id], _kept_properties(associations.get(item_id, []), seen)
        )
        if item.kind != b"grid":
            config = item.body(b"hvcC")
            item.data, read = _coded_picture(item.data, (config[21] & 3) + 1, _MAX_UNITS - units)
            units += read
            if _stream_size(config) != _size(item):
                raise ValueError("heif picture size")
        _check_crop(item)
        items.append(item)
    width, height = _size(items[0])
    if sources:
        items[0].data = _grid(
            items[0].data, len(sources), (width, height), [_size(i) for i in items[1:]]
        )
    output = _write(items, [kept.index(item_id) + 1 for item_id in sources])
    if len(output) > STRIP_MAX_OUTPUT_BYTES:
        raise ValueError("heif output size")
    turns = sum(body[0] for _, kind, body in items[0].properties if kind == b"irot")
    return (output, height, width) if turns & 1 else (output, width, height)


def _grid(body: bytes, count: int, size: tuple[int, int], tiles: list[tuple[int, int]]) -> bytes:
    """The grid description, checked: it may hide only the padding of its last row and column,
    which is less than one tile and less than is shown."""
    wide = 4 if _uint(body, 1, 1) & 1 else 2
    rows, columns = _uint(body, 2, 1) + 1, _uint(body, 3, 1) + 1
    shown = _uint(body, 4, wide), _uint(body, 4 + wide, wide)
    if _uint(body, 0, 1) or rows * columns != count or shown != size or len(set(tiles)) != 1:
        raise ValueError("heif grid")
    for total, tile, number in zip(size, tiles[0], (columns, rows), strict=True):
        if not 0 <= tile * number - total < min(tile, _MAX_HIDDEN, total):
            raise ValueError("heif grid")
    return b"\x00" + bytes([wide == 4]) + body[2 : 4 + 2 * wide]


def heif_clean(data: bytes) -> bool:
    """True only for a file this module wrote, byte for byte."""
    try:
        return strip_heif(data)[0] == data
    except ValueError:
        return False

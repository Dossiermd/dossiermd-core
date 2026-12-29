"""An archive's readings are staged on disk: the same rows as from lists, in bounded memory."""

import json
import random
import tracemalloc

import pytest

from app.export.staged_readings import FIELDS, StagedReadings


def _row(rng, number):
    row = dict.fromkeys(FIELDS)
    row |= {
        "id": f"id-{number}",
        "member_id": rng.choice(["a", "b"]),
        "metric_type": rng.choice(["heart_rate", "other"]),
        "custom_metric": rng.choice([None, "", 'Ünit \u2028 "x"\n', "Zinc"]),
        "measured_at": f"2026-01-{rng.randint(1, 28):02d}T00:00:00+00:00",
        "value": rng.choice([6.0, 0.1 + 0.2, 1e300, -0.0, 7]),
        "notes": rng.choice([None, "</script>", "a\n  b"]),
        "canonical_version": 4,
    }
    return row


def _reference(rows, packed):
    packed_writers = {copy_of for _, copy_of, _ in packed}
    kept = [r for r in rows if not (r[1] and r[1] in packed_writers)]
    own = {same_as for _, _, same_as in kept if same_as}
    kept += [r for r in packed if r[2] not in own]
    return sorted(
        (row for row, _, _ in kept),
        key=lambda r: (
            r["member_id"],
            r["metric_type"],
            r["custom_metric"] or "",
            r["measured_at"],
        ),
    )


@pytest.mark.parametrize("size", [0, 1, 400])
def test_staged_readings_equal_the_same_rows_in_a_list(size):
    rng = random.Random(size)  # noqa: S311
    rows, packed = [], []
    for number in range(size):
        copied = rng.random() < 0.4
        rows.append(
            (
                _row(rng, number),
                ("writer", rng.randint(0, 200)) if copied else (),
                () if copied else ("atom", rng.randint(0, 200)),
            )
        )
        packed.append(
            (
                _row(rng, number + size),
                ("writer", rng.randint(0, 200)),
                ("atom", rng.randint(0, 200)),
            )
        )
    expected = _reference(rows, packed)
    staged = StagedReadings()
    try:
        staged.add(rows, packed=False)
        staged.add(packed, packed=True)
        staged.finish()
        assert len(staged) == len(expected)
        assert list(staged) == expected == list(staged)
        assert b"".join(staged.json()) == json.dumps(expected, indent=2).encode()
        assert size < 400 or len(expected) < 2 * size
    finally:
        staged.close()


def test_a_long_history_is_not_held_in_memory():
    rng = random.Random(1)  # noqa: S311
    staged = StagedReadings()
    tracemalloc.start()
    try:
        staged.add(((_row(rng, i), ("writer", i), ("atom", i)) for i in range(60_000)), packed=True)
        staged.finish()
        total = sum(len(piece) for piece in staged.json())
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        staged.close()
    assert total > 25 * 2**20
    assert peak < 6 * 2**20

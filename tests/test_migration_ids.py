"""Guard the Alembic revision chain's shape (pure AST, no database).

Why this exists: ``alembic_version.version_num`` is ``VARCHAR(32)``. A revision id longer than
that applies every DDL statement of its migration and then fails the version stamp on
PostgreSQL — ``value too long for type character varying(32)`` — so ``alembic upgrade head``
dies on every fresh database. SQLite does not enforce the length, so the unit suite never
noticed: ``0157_document_extraction_reviewed`` (33 characters) reached master and was caught
only by the pre-push migration hook at the next merge.

The house invariants checked here: every id fits the column, every file is named after its
revision id, and the chain is strictly linear with one head (re-parent a colliding migration,
never ``alembic merge`` — a merge point breaks ``downgrade -10``).
"""

from __future__ import annotations

import ast
from pathlib import Path

_VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"
_VERSION_NUM_MAX = 32


def _revisions() -> dict[str, tuple[str, str | None]]:
    """file stem -> (revision, down_revision) for every migration."""
    out: dict[str, tuple[str, str | None]] = {}
    for path in sorted(_VERSIONS.glob("*.py")):
        values: dict[str, object] = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(target, ast.Name) and target.id in ("revision", "down_revision"):
                    values[target.id] = ast.literal_eval(node.value)
        revision = values.get("revision")
        assert isinstance(revision, str), f"{path.name} has no string `revision`"
        down = values.get("down_revision")
        assert down is None or isinstance(down, str), f"{path.name}: down_revision is not a str"
        out[path.stem] = (revision, down)
    return out


def test_every_revision_id_fits_the_version_column() -> None:
    too_long = {rev: len(rev) for rev, _ in _revisions().values() if len(rev) > _VERSION_NUM_MAX}
    assert not too_long, (
        f"revision ids longer than alembic_version.version_num (VARCHAR({_VERSION_NUM_MAX})) "
        f"fail the version stamp on PostgreSQL: {too_long}"
    )


def test_every_file_is_named_after_its_revision() -> None:
    mismatched = {stem: rev for stem, (rev, _) in _revisions().items() if stem != rev}
    assert not mismatched, f"file stem != revision id: {mismatched}"


def test_the_chain_is_linear_with_one_head() -> None:
    revisions = _revisions().values()
    ids = {rev for rev, _ in revisions}
    parents = [down for _, down in revisions if down is not None]
    assert len(parents) == len(set(parents)), "two migrations share a down_revision (a split)"
    assert set(parents) <= ids, f"down_revision points nowhere: {set(parents) - ids}"
    heads = ids - set(parents)
    assert len(heads) == 1, f"expected one head, found {sorted(heads)}"

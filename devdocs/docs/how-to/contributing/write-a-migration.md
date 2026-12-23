---
title: "Write a database migration"
sidebar_label: "Write a migration"
sidebar_position: 7
description: "Add an Alembic migration that applies cleanly to a fresh database and to an existing one, and stays reversible."
---

# Write a database migration

Every schema change needs an Alembic migration in
[migrations/versions/](gh:migrations/versions/): a new table, column, index, constraint or
native enum value. Use this guide to write one that applies cleanly in every situation it meets.

:::warning[A model change without a migration fails silently in development]
In development, with `DM_AUTO_CREATE_SCHEMA=true`, the API applies the migrations when it
starts (`_apply_migrations` in [app/main.py](gh:app/main.py#_apply_migrations)). If you add a column to a model and
forget the migration, an existing dev database does not get the column, and the error appears
later and somewhere else. In production the operator runs `python -m app.cli migrate` during an upgrade.
:::

## Rules the repository enforces

| Rule | Why | Enforced by |
| --- | --- | --- |
| The revision id is the file name without `.py`. By convention it has the form `NNNN_short_name` | ids sort in order and are easy to find | [tests/test_migration_ids.py](gh:tests/test_migration_ids.py) |
| The revision id is at most 32 characters | `alembic_version.version_num` is `VARCHAR(32)`; a longer id applies all its DDL and then fails to stamp the version on PostgreSQL, so `upgrade head` dies on every fresh database. SQLite does not check the length | `tests/test_migration_ids.py` |
| The chain is linear, with one head | a merge revision breaks `alembic downgrade -10` | `tests/test_migration_ids.py` |
| Every DDL statement in `upgrade()` is idempotent | see the next section | [tests/test_migrations_idempotent.py](gh:tests/test_migrations_idempotent.py) |
| Every model column exists after `upgrade head` | catches a forgotten migration | [scripts/check_schema_drift.py](gh:scripts/check_schema_drift.py), run by hand after `upgrade head` |
| The last 10 migrations downgrade and upgrade again | an upgrade can be rolled back | `scripts/check_migrations.sh`, run by the pre-push hook |

## Why every migration must be idempotent

The baseline, [0001_core_baseline.py](gh:migrations/versions/0001_core_baseline.py), builds the
core schema from a fixed SQL file, not from the current models. The rule dates from the earlier
baseline, which built the schema from the current models, so a migration ran over tables that
already had its change. The idempotency test still enforces it, and it keeps a migration safe to
re-run by hand.

So every statement in `upgrade()` must tolerate an object that already exists. The plain
operations that `alembic revision --autogenerate` writes (`op.add_column`, `op.create_table`,
`op.create_index`, `op.alter_column` and others) do not, and the idempotency test rejects them.
Write guarded SQL through `op.execute` instead:

```python
def upgrade() -> None:
    op.execute(
        "ALTER TABLE supplements ADD COLUMN IF NOT EXISTS "
        "tracks_supply BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE supplements DROP COLUMN IF EXISTS tracks_supply")
```

Tables and indexes follow the same pattern: `CREATE TABLE IF NOT EXISTS …` and
`CREATE INDEX IF NOT EXISTS …`.

The test also rejects `CREATE TABLE`, `CREATE INDEX`, `ADD COLUMN` and `ADD VALUE` without
`IF NOT EXISTS`, and any `CREATE TYPE`. Use the same
constraint and index names as the model, so the two paths build the same schema.

## Enums

Alembic's autogenerate does not detect a value added to a PostgreSQL native enum. You have two
options:

- **Store the enum as text.** Declare the column with `Enum(..., native_enum=False)`, as
  high-churn enums such as `AuditAction` and `AdminRole` do. A new value then needs no migration
  at all. Prefer this for any enum that will grow.
- **Add the value by hand** to a native enum:

  ```python
  op.execute("ALTER TYPE eventstatus ADD VALUE IF NOT EXISTS 'missed'")
  ```

  Never `CREATE TYPE` in a migration. The baseline already creates every type from the models.

## Steps

1. Change the model in `app/models/`.

2. Find the current head and its revision id:

   ```bash
   ls migrations/versions/*.py | tail -1
   ```

   The newest file is the head, for example `0001_core_baseline.py`. Your migration's
   number is the next one.

3. Generate a draft with the next number as the revision id. Autogenerate compares the models with
   a database at head, so point `DM_DATABASE_URL` at a migrated PostgreSQL:

   ```bash
   alembic revision --autogenerate --rev-id 0002_short_name -m "what the migration does"
   ```

   Keep the id to 32 characters or fewer. Alembic sets `down_revision` to the head and adds the
   message to the file name.

4. Rename the file to the revision id, for example `migrations/versions/0002_short_name.py`. The
   file name and the `revision` value must match.

5. Rewrite the draft. Autogenerate also reports differences your change did not cause, such as
   custom index names, JSON against JSONB, and `pg_trgm` indexes it cannot compare; delete those.
   Replace every remaining builder operation in `upgrade()` with guarded SQL through
   `op.execute`, as above. Add any native enum values by hand. Write the module docstring: what
   the migration does and why. For a small change, writing the file by hand from the template in
   [migrations/script.py.mako](gh:migrations/script.py.mako) is often quicker.

6. Write `downgrade()` so it undoes `upgrade()`, also with `IF EXISTS` guards.

7. If the migration needs PostgreSQL-only SQL (`pg_trgm`, partial indexes), check the
   dialect and skip or adapt the statement on SQLite, as some existing migrations do with
   `if bind.dialect.name == "postgresql":`.

8. Run the fast checks:

   ```bash
   pytest tests/test_migration_ids.py tests/test_migrations_idempotent.py
   ```

   Both pass.

9. Apply the whole chain to a fresh PostgreSQL and round-trip the last 10 migrations. The script
   builds the API image and uses a throwaway Compose project, so it never touches your dev
   database. It needs Docker and a `.env`:

   ```bash
   ./scripts/check_migrations.sh
   ```

   The script prints `OK: migrations apply cleanly on a fresh database.` and then the
   downgrade round-trip result. The pre-push hook runs the same script when your push changes
   `migrations/`.

10. If the migration moves or rewrites data, or adds constraints that matter for security, add a
   PostgreSQL test that upgrades to your revision, downgrades one step and upgrades again on a
   disposable database. The files named `tests/test_*_migration_pg.py` follow this pattern.

## When two branches add a migration at once

If `main` gained a migration while your branch was open, both may claim the same
`down_revision`, and `tests/test_migration_ids.py` fails with "two migrations share a
down_revision". Renumber your migration and
point its `down_revision` at the new head. Do not use `alembic merge`: a merge revision breaks the
linear chain and the downgrade round-trip.

## Seeding rows

A migration can also seed data, for example the row for a feature flag that launches switched
off. Use `INSERT … ON CONFLICT … DO UPDATE` or `DO NOTHING` so the statement is safe to run
twice. See
[Ship a feature on every client](ship-a-feature-on-every-client.md#feature-flag-if-the-feature-launches-switched-off).

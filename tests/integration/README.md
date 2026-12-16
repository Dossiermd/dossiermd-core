# Integration test suite — critical path per feature

This package is the **cohesive, end-to-end critical-path suite**: for **every** patient
and operator feature, one *happy-path* test that drives the real ASGI app (HTTP in →
routing → auth → ORM → crypto → HTTP out) over the in-memory SQLite harness
(`tests/conftest.py`'s `client` fixture). It is the fast smoke layer that catches
cross-cutting breakage and documents each feature's minimal working flow in one place.

Deeper edge-case coverage stays in the per-feature `tests/test_*.py` files — this suite
does not replace them; it guarantees the *main* flow of each feature works together.

## Layout (72 tests, grouped by domain)

| File | Features (one critical path each) |
| --- | --- |
| `test_identity.py` | auth (register/login/refresh/logout, change-password), devices, users (profile/flags), units, members + tree, connections |
| `test_security.py` | 2FA/TOTP, passkeys (mgmt surface), recovery phrase, password reset, change-email, member links, account closure |
| `test_clinical.py` | records, family history, documents, uploads/zip, labs, immunizations, genetics, insurance, care team, episodes |
| `test_tracking_a.py` | measurements, doses + annotations, supplements, medications, sleep, nutrition, lifestyle, journal, stand test, data quality |
| `test_tracking_b.py` | exercise/workouts, assessments, cycle, pregnancy, newborn, treatment cycles |
| `test_scheduling_sharing.py` | calendar/events, notifications, triggers, sharing (SharedRecord), document share links, report links + builder, break-glass, caregiver, intake, search |
| `test_data_integrations.py` | data export/import, export jobs, portable archive, backup, integrations, health import (CSV), voice, developer API keys, `/api/v1`, travel, feedback, health/instance, assistant status |
| `test_admin_ops.py` | admin auth realm, admin surface, feature flags, audit log, observability, billing gating, demo session |

`helpers.py` provides `register()` → a ready `Ctx` (`.token/.h/.family_id/.self_member_id`)
and `add_member()`; all files build on it.

## Running

```bash
# fast image with pytest baked in (build once):
printf 'FROM dossiermd-api:latest\nRUN pip install --no-cache-dir pytest pytest-asyncio aiosqlite\n' \
  | docker build -q -t dossiermd-test:latest -f - .

# the whole critical-path suite:
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$(pwd):/srv" -w /srv dossiermd-test:latest \
  python -m pytest -q tests/integration/

# or, as part of the full backend suite:
docker compose run --rm -T -v "$(pwd):/srv" -w /srv api \
  sh -c "pip install -q --user pytest pytest-asyncio aiosqlite; python -m pytest -q tests/integration/"
```

No Postgres/Redis needed — the harness runs over in-memory SQLite, `redis` is `None`
(rate-limit/realtime no-op, fail-open), the AI sidecar is absent (assistant falls back to
extractive), and feature flags default **on** (a flag only gates once an operator creates
a row).

## Conventions for adding a feature

When you add a new feature (a new `app/api/*.py` surface or a major endpoint), add its
critical path here in the matching group file — create → act → observe the core effect —
copying the exact request/response shape from the feature's own `tests/test_*.py`. Skip a
step only with `pytest.skip("<concrete reason>")` (e.g. it needs the ARQ worker or the AI
sidecar), never a silent omission — and keep the feature listed in the module docstring.

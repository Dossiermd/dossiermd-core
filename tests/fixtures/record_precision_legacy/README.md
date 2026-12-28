# Record fixtures from before record date precision (frozen)

Synthetic, fictional data only. Captured on 2026-11-10 from the **unchanged tree before record
date precision** (a revision from before the public history, recorded as `pre-publication`),
before any model, writer,
serializer or migration edit for it.

Exact command (from the repo root, in the backend test image):

```bash
docker run --rm -u $(id -u):$(id -g) -v $PWD:/srv -w /srv -e HOME=/tmp -e PYTHONPATH=/srv \
  -e DM_AI_SERVICE_URL= -e DM_CAPTURE_RECORD_PRECISION_LEGACY=1 \
  -e DM_CAPTURE_SOURCE_REVISION=pre-publication \
  dossiermd-test:latest python -m pytest -p no:cacheprovider -q \
  tests/fixtures/record_precision_legacy/capture.py
```

`capture.py` is skipped unless `DM_CAPTURE_RECORD_PRECISION_LEGACY=1`, and refuses to run once the
precision columns exist, so these bytes can never be regenerated with new writers.

| File | Writer (pre-precision) |
|---|---|
| `export.json` | `app.export.exporter.export_family(fmt="json")` |
| `portable.zip` | `app.export.portable.build_portable_archive` (operator export actor) |

Records (one synthetic person): an exact January day (`2015-01-01`), an approximate day
(`2020-04-03`), an undated note, a coded condition with details and an end date, and a private
original (`exclude_from_processing`). `provenance.json` carries the expected decoded records, the
pre-precision source-module SHA-256 digests and the payload digests. Verify with
`sha256sum --check tests/fixtures/record_precision_legacy/SHA256SUMS` from the repo root.

Legacy shapes these pin: readable JSON omits coding, details and `ended_on`; nothing carries
`date_precision`/`occurred_year`.

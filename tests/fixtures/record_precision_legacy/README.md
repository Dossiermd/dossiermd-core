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

**Re-encrypted once, 2026-12-14 (ADR-0067).** The field context gained the column name
(`record:<id>|title_ciphertext`), so every `*_ciphertext` value in `backup-v1.json` and
`backup-v2.zip` was decrypted under its old `record:<id>` context and encrypted again under the
new one, with the same family key (opened with the recovery phrase). Nothing else in either file
changed: the legacy shapes these files pin are intact. `provenance.json` and `SHA256SUMS` carry
the new digests.

| File | Writer (pre-precision) |
|---|---|
| `backup-v1.json` | `app.backup.archive.create_backup` (legacy v1 dict, `json.dumps(indent=1, sort_keys=True)`) |
| `backup-v2.zip` | `app.backup.archive.create_backup_archive` |
| `export.json` | `app.export.exporter.export_family(fmt="json")` |
| `portable.zip` | `app.export.portable.build_portable_archive` (operator export actor) |

Records (one synthetic person): an exact January day (`2015-01-01`), an approximate day
(`2020-04-03`), an undated note, a coded condition with details and an end date, and a private
original (`exclude_from_processing`). `provenance.json` carries the recovery phrase, the source KMS
key (the suite's zero key) and a different destination KMS key, the expected decoded records, the
pre-precision source-module SHA-256 digests and the payload digests. Verify with
`sha256sum --check tests/fixtures/record_precision_legacy/SHA256SUMS` from the repo root.

Legacy shapes these pin: v1 records omit `occurred_on_approximate`, `ended_on`, `details_ciphertext`
and the hereditary fields; readable JSON omits coding, details and `ended_on`; nothing carries
`date_precision`/`occurred_year`.

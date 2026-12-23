# Largest-family recovery corpus

Maintainers generate this input with `scripts/generate_backup_corpus.py --out <folder>` against a
disposable migrated database (`DM_TEST_DATABASE_URL`). The recovery nodes that consume it are listed
in [recovery-nodes.txt](recovery-nodes.txt).

All data is fictional, with UUIDv5 identities and **2026-01-15 12:00 UTC** data timestamps. The
family includes private records and an offloaded private original, scan state, raw/chunked readings,
a booked class, workout children, a stale explanation/source link, and a fictional connector. The
connector grant is deliberately never valid; recovery must disconnect it. No signup, external
service, mail, or patient data is used.

Master keys are **derived at test runtime**, not stored in `expected.json`:
`SHA256(UTF8("dossiermd/backup-corpus/synthetic/source-master/v1"))` and
`SHA256(UTF8("dossiermd/backup-corpus/synthetic/destination-master/v1"))`. Metadata contains those
public labels only. The recovery phrase is BIP39 over `SHA256(UTF8("largest/phrase"))`, and the
fixture DEK is SHA-256 over `dossiermd/backup-corpus/synthetic/largest/dek`. These are public test
inputs and must never protect real data. Production crypto retains its random nonces/salts, so the
bytes differ on every run and `expected.json` records their digest.

The generator emits `backup.zip` and `expected.json` for **exactly 10,737,418,240 aggregate decoded
bytes**, including the manifest, with **268,435,456-byte** full encrypted members and a final
partial member. It uses the current writer's seed graph and real family-bound encryption for
additional synthetic documents; it streams ZIP output, never retaining the document corpus in RAM.
`expected.json` records the production-profile ceilings (100,000 entries, 67,108,864 manifest bytes,
268,435,456 bytes/member, 10 GiB decoded), the actual inventory sizes, the expected row IDs and the
fictional medical plaintexts. Host controls scale this same accounting down; the loader refuses a
downsized control as largest-family proof. The source-only `source-blobs/` directory is disposable
and is never an input to recovery. Do not commit the 10-GiB corpus.

Provision `DM_TEST_LARGEST_BACKUP_CORPUS` in the operator gate. A missing corpus skips with an
explicit diagnosis, including strict PG/Redis runs; a malformed one always fails. Set
`DM_TEST_REQUIRE_BACKUP_CORPUS=1` to require it. Require the actual restore-runner runtime
acceptance with `DM_TEST_REQUIRE_RESTORE_RUNTIME=1`. The strict `--require-security-foundation` flag
requires PG/Redis evidence independently of these optional prerequisites. The two recovery nodes
have the `security_foundation` marker and run under the existing strict expression. Recovery uses a
fresh disposable migrated destination, the actual immutable runner image, and retained measurements
at `DM_TEST_RESTORE_EVIDENCE_DIR`. They also check readable JSON/FHIR and portable viewer shards.

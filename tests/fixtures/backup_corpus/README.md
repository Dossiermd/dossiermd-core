# Frozen recovery corpus

Maintainers generate these artifacts with `scripts/generate_backup_corpus.py
--mode pre-package` **inside a detached worktree at the last revision with the old
backup writers**, passing that revision as `--old-writer-revision`. The script reads that worktree's HEAD
directly, refuses an attached or wrong checkout, and uses that checkout's real
`create_backup` and `create_backup_archive` writers. The recovery
nodes that consume the corpus are listed in [recovery-nodes.txt](recovery-nodes.txt).

Copy only `v1.json`, `v2.zip`, and `expected.json` here after generation. Freeze
those bytes once; `expected.json` records the full source revision, SHA-256 of
each artifact, expected row IDs, link endpoints, fictional medical plaintexts,
recovery phrase, fixed data timestamp, and generation command. Historical v1
did not serialize link IDs: recovery checks the exact record/document endpoints
instead. v2 checks every archived table's IDs. The original private file is also
checked by SHA-256 after recovery and portable export. Capture v1 while its
source document is DB-backed (the old v1 writer reads that column directly),
then offload that same ciphertext for v2; the generator does both in order.

All data is fictional, with UUIDv5 identities and **2026-01-15 12:00 UTC** data
timestamps. The family includes private records and an offloaded private
original, scan state, raw/chunked readings, a booked class, workout children,
a stale explanation/source link, and an active fictional connector. The old
writer's connector grant is deliberately never valid; recovery must disconnect
it. No signup, external service, mail, or patient data is used.

Master keys are **derived at test runtime**, not stored in the manifest:
`SHA256(UTF8("dossiermd/backup-corpus/synthetic/source-master/v1"))` and
`SHA256(UTF8("dossiermd/backup-corpus/synthetic/destination-master/v1"))`. Metadata
contains those public labels only. The recovery phrase is BIP39 over
`SHA256(UTF8("pre-package/phrase"))` (or `"largest/phrase"`), and the fixture DEK
is SHA-256 over `dossiermd/backup-corpus/synthetic/<mode>/dek`. These are public test
inputs and must never protect real data. Production crypto retains its random
nonces/salts; family contents are deterministic, artifact bytes are frozen by
their captured digests rather than expected to reproduce byte-for-byte.

The separate `--mode largest` generator emits `backup.zip` and `expected.json`
for **exactly 10,737,418,240 aggregate decoded bytes**, including the manifest,
with **268,435,456-byte** full encrypted members and a final partial member.
It uses the current writer's seed graph and real family-bound encryption for
additional UUIDv5 synthetic documents; it streams ZIP output, never retaining
the document corpus in RAM. Its manifest records the production-profile ceilings
(100,000 entries, 67,108,864 manifest bytes, 268,435,456 bytes/member, 10 GiB
decoded) and actual inventory sizes. Host controls scale this same accounting
down; the release loader refuses a downsized control as largest-family proof.
The source-only `source-blobs/` directory is disposable and is never an input
to recovery. Do not commit the 10-GiB corpus.

Provision `DM_TEST_FROZEN_BACKUP_CORPUS` (optional override of this directory)
and `DM_TEST_LARGEST_BACKUP_CORPUS` in the operator gate. Missing artifacts skip
with an explicit diagnosis, including strict PG/Redis runs; malformed/present artifacts
always fail. Set `DM_TEST_REQUIRE_BACKUP_CORPUS=1` to require both inputs, or
`DM_TEST_REQUIRE_FROZEN_BACKUP_CORPUS=1` /
`DM_TEST_REQUIRE_LARGEST_BACKUP_CORPUS=1` individually. Require the actual restore-runner runtime
acceptance with `DM_TEST_REQUIRE_RESTORE_RUNTIME=1`. The strict
`--require-security-foundation` flag requires PG/Redis evidence independently of
these optional prerequisites. The six recovery
nodes have the `security_foundation` marker and run under the existing strict
expression. Recovery uses a fresh disposable migrated destination, the actual
immutable runner image, and retained measurements at
`DM_TEST_RESTORE_EVIDENCE_DIR`. They also check readable JSON/FHIR and portable viewer
shards.

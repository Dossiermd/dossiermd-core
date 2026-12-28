# DossierMD

Self-hostable, **encryption-first** medical & family-history tracker. API-first
(FastAPI + OpenAPI): one backend serves the web app, the native Android and iOS apps,
and the operator console.

## Run your own: keep it private, update from signed releases

There is no installer. You run DossierMD with Docker Compose from a checkout of this
repository. Two rules come before anything else.

**1. Never put it on the public internet.** We strongly advise against it. DossierMD holds health
records, and its sign-in and sign-up pages answer anyone who can reach them, so on the internet
anyone can use any fault found in it. Run it on your home network, and use a VPN such as Tailscale
or WireGuard when you are away.

- `docker-compose.yml` is for local use on your own computer. It binds ports 7400 to 7402 to
  `127.0.0.1` only and serves plain HTTP, with no TLS. To reach DossierMD from other devices on
  your network, follow the server install: it runs `compose.selfhost.yml`,
  which puts DossierMD behind HTTPS with production settings.
- Do not forward ports on your router to it, and do not edit the compose file to publish the
  ports on other interfaces: on Linux, Docker's port publishing bypasses host firewalls such as
  `ufw` and `firewalld`.
- [Keep your installation private](devdocs/docs/how-to/self-hosting/keep-your-installation-private.md)
  gives the steps: the private address and certificate, what works differently without the internet,
  and how to check from outside that nothing is reachable.
- [Install DossierMD on a server](devdocs/docs/how-to/self-hosting/install-on-a-server.md) is the
  full install for a family, with production settings and HTTPS.
- [Quick start on a server](devdocs/docs/how-to/self-hosting/quick-start-on-a-server.md) is the
  same install in four containers (DossierMD, its document reader, Postgres and Redis), for a
  small home server.

**Quick start:** the [quick-start builder](https://docs.dossiermd.com/quick-start) asks a few
questions in your browser and writes your server's `.env`, any Compose addition your choices
need and the commands to run, using the signed release images. Its default answers keep
the server private.

**2. Install and update only from a release you have checked.** Nothing updates an
installation by itself. You install and upgrade by hand, from a release tag, after checking its
signature.

The project's release workflow signs a map of each release (`release.json`: the tag, the commit
it names and the digest of every image it published) with [cosign](https://docs.sigstore.dev/cosign/system_config/installation/),
under the identity of that workflow at that tag, and attaches it to the release as
`release-envelope.zip`. To check one you need cosign 3 or later, `jq`, `unzip` and a clone of
this repository with the tags fetched (`git fetch --tags`). Download the asset with the GitHub
CLI as below, or from the release's page in a browser, into a folder outside the clone:

```bash
VERSION=v0.2.0   # the release you want
gh release download "$VERSION" --repo Dossiermd/dossiermd-core --pattern release-envelope.zip
unzip release-envelope.zip -d envelope
SOURCE_SHA=$(jq -r .source_sha envelope/release.json)
SIGNER=https://github.com/Dossiermd/dossiermd-core/.github/workflows/publish-release.yml@refs/tags/$VERSION
ISSUER=https://token.actions.githubusercontent.com

# The map was signed by the release workflow for that tag, at that commit:
cosign verify-blob --bundle envelope/release.sigstore.json \
  --certificate-identity "$SIGNER" --certificate-oidc-issuer "$ISSUER" \
  --certificate-github-workflow-repository Dossiermd/dossiermd-core \
  --certificate-github-workflow-ref "refs/tags/$VERSION" \
  --certificate-github-workflow-sha "$SOURCE_SHA" \
  envelope/release.json                      # prints: Verified OK

# The code you are about to build is that commit (run this one inside the clone):
git rev-parse "$VERSION^{commit}"            # must equal $SOURCE_SHA
```

If any check fails, do not use the release. Each release also publishes signed images for amd64
and arm64 at `ghcr.io/dossiermd/dossiermd-<name>`, which you can pull instead of building.
[Verify a release](devdocs/docs/how-to/security/verify-a-release.md) has the full steps, including
how to check an image.

[Upgrade to a new release](devdocs/docs/how-to/self-hosting/upgrade.md) is the full procedure
(back up first), and [Verify a release](devdocs/docs/how-to/security/verify-a-release.md)
explains every check.

## Why this exists / what's different

Medical data is among the most sensitive there is. This project treats
encryption and auditability as essential architecture, not a feature:

- **Per-family envelope encryption, with no standing key on the server.** Each
  family (tenant) has its own AES-256 keys. With the shipped settings
  (`DM_TNO_MODE=enforce`) the server stores no copy it can open: members' devices
  hold the keys and send the one a request needs, and sign-in never sends the
  password. It is not end-to-end encryption; the server decrypts while a key is in
  reach (ADR-0059). Families created under the older `compat` mode keep a key
  wrapped by the KMS master key.
- **Pluggable KMS.** Docker Compose keeps the master key in a separate `kms`
  container, so the api and worker never hold it; running the app outside Compose
  uses the `local` backend, which holds it in process
  ([Run the key service sidecar](devdocs/docs/how-to/self-hosting/run-the-kms-sidecar.md)).
- **Tiered data.** Every field is Tier 0 (operational, plaintext, indexable),
  Tier 1 (medical, encrypted, processable by audited workers), or Tier 2
  (private, encrypted, never processed).
- **An audited crypto boundary.** Decrypting family data is only possible
  through one code path, which records *who/what/when* on every key use.
- **Background AI that respects all of the above.** A RAG indexer and cron jobs
  run as audited *worker* principals, use **local** embedding/inference by
  default (no PHI egress), and skip Tier-2 records.
- **You own your data.** Readable **export** (JSON/FHIR) and encrypted, portable
  **backup** are first-class, and the portable archive includes a **built-in
  offline viewer app** — your record opens in any browser, forever, without us.
  One **recovery code** (shown once at signup) supplies the family's keys for
  account recovery and for a restore onto a fresh instance.
- **Built for everyone.** Progressive disclosure of complexity: a non-technical
  patient, a self-hoster, and a homelab enthusiast each get a fitting surface
  over one shared core. Crypto is never the price of entry.

Read these before contributing, then [`CONTRIBUTING.md`](CONTRIBUTING.md):
- [Design principles](devdocs/docs/explanation/design/design-principles.md) — progressive
  disclosure + backup/export as binding constraints.
- [`SECURITY.md`](SECURITY.md) — threat model and the deliberate trade-off
  between zero-knowledge and server-side processing.
- [Backup and erasure safeguards](devdocs/docs/explanation/security/backup-and-erasure-safeguards.md)
  — export vs backup, and the recovery-code mechanism.

## Quick start (Docker)

This starts a **development** stack to try DossierMD on your own computer, reachable from that
computer only. Do not use it for real records; for those, follow
[Install DossierMD on a server](devdocs/docs/how-to/self-hosting/install-on-a-server.md).

1. Get the code at a release tag (the newest is at the top of `git tag --sort=-v:refname`):

   ```bash
   git clone https://github.com/Dossiermd/dossiermd-core.git dossiermd
   cd dossiermd
   git checkout <tag>
   ```

   If the release has a `release-envelope.zip`, check it first, as under "Run your own" above.
   These steps match the current code; if a step does not fit an older tag, follow the README
   at that tag.

2. Create `.env` with generated secrets (needs Python 3):

   ```bash
   python3 scripts/make_env.py --dev
   ```

   It copies `.env.example` and fills in the master key, the JWT secret, the database password
   and the three key-service tokens. It starts nothing. `--dev` keeps the development settings
   this stack needs; without it the script writes production settings for a server, which
   refuse to start until you set your addresses, reverse proxy and email. The
   [tutorial](devdocs/docs/tutorials/run-locally.md#make-the-two-secrets) does the same by hand
   and explains each secret.

3. Start the stack:

   ```bash
   docker compose up --build
   ```

   On Linux, use Docker Engine 28.3.3 or later: earlier versions had faults that let other
   computers on the local network reach a port published on `127.0.0.1`.

4. In a second terminal, check what is published:

   ```bash
   docker compose ps
   ```

   Every entry with `->` in the `PORTS` column must start with `127.0.0.1:`. One that starts
   with `0.0.0.0:` or `[::]:` means something changed the published ports (for example a
   `docker-compose.override.yml`); stop the stack.

The web app and the console on 7401 and 7402 are built and served by the `edge` container, with
the same security headers as a server install. Document uploads need the parser runner, which
only `compose.selfhost.yml` starts.

- API: http://localhost:7400 (its `/docs` page is switched off)
- Patient web app: http://localhost:7401
- Operator console: http://localhost:7402 (a **separate** admin app — its own login)

The [tutorial](devdocs/docs/tutorials/run-locally.md) is the full walk-through: the first
account, the recovery phrase, and what does not work in this setup.

### Operator console (self-hosters)

Site administration — instance stats, the patient-user directory, **feature flags**
(turn features on/off for everyone, a subset of users/families, or by country), and
catalog imports — lives in a **separate app** (`admin/`) with its own login realm,
not in the patient app. Operators sign in with a password **and** a passkey. Create the
first operator (it asks for the password and writes a one-use passkey enrollment code to a
file in a directory only it can read; it never prints a secret):

```bash
docker compose exec worker sh -c 'mkdir -p -m 700 /tmp/operator'
docker compose exec worker python -m app.cli create-admin --email you@example.com \
  --enrollment-file /tmp/operator/enroll.txt
docker compose exec worker cat /tmp/operator/enroll.txt
```

Then open http://localhost:7402, sign in, enter the code and create the passkey.
[Create an operator account](devdocs/docs/how-to/self-hosting/create-an-operator-account.md)
has every step, including a lost passkey.

## Local dev (without Docker)

The committed hash locks are Linux-only and target Python 3.14 (amd64/arm64).
On macOS or Windows, prefer Docker; native development uses the unlocked fallback
`pip install -e ".[dev,s3]"` in a virtual environment. Do not use the Linux locks
on those platforms.

```bash
# Python 3.14 on Linux (amd64/arm64), with uv at pyproject.toml's required-version.
# Installs the committed hash lock (uv.lock) into .venv: the build backends first.
uv sync --locked --only-group build
uv sync --locked --extra dev --extra s3 --group build --no-build-isolation
source .venv/bin/activate
# Point DM_DATABASE_URL/DM_REDIS_URL at local services, set DM_MASTER_KEY.
uvicorn app.main:app --no-proxy-headers --no-access-log --reload
arq app.worker.main.WorkerSettings   # background worker, separate terminal
```

## Try it

Sign-up happens in the web app: with the shipped `DM_TNO_MODE=enforce`, the browser makes your
family's keys and never sends the password, so a plain `curl` to `/auth/register` is refused
with `opaque_required`. Create the account at http://localhost:7401/register, then make a
personal access token and call the public API as
[Make your first API call](devdocs/docs/tutorials/first-api-call.mdx) shows:

```bash
curl -s -H "Authorization: Bearer $DOSSIERMD_TOKEN" http://localhost:7400/api/v1/whoami
```

## Own your data

On **Your data**, choose **Download my archive** for a readable ZIP with original
files and an offline viewer, or **Download encrypted backup** for operator recovery.
Backup and export are always available; **Plan & limits** shows your current allowances.

In a family that holds its own keys, the app adds the words of your own journal to the
archive on your device, because the server cannot read them.

An optional archive passphrase is separate from your recovery phrase and cannot be
recovered if forgotten. A protected download opens on a computer with the
[unlock page](shared/dossiermd-unlock.html), which needs no internet and no DossierMD server:
save it from **Your data** and keep it with the file. An encrypted family backup
contains no login accounts and needs the **recovery phrase that matches that backup**.
An instance operator can restore it under a new master key; encrypted backups are
version-fragile. HTTP archive import is off by default; an operator's archive merge is additive and
is not encrypted-backup restore.

For recovery, security checks and version compatibility, follow
[Back up and restore](devdocs/docs/how-to/self-hosting/back-up-and-restore.md). Advanced JSON feeds include people,
relationships, medical records and document metadata; FHIR includes Patients and mapped
medical records. Neither includes original files or promises every modern domain.

The operator commands run in the `worker` container. Inside it only `/tmp` is writable.

```bash
# Operator readable export (JSON or FHIR), decrypted and audited. A zero-standing-key (tno_v3)
# family, the default, also needs its recovery phrase: "-" reads it from standard input.
# With no --out the export is printed, so the shell writes it to your computer;
# umask 077 keeps that file readable by you only.
(umask 077; docker compose exec -T worker python -m app.cli export --family <id> --format fhir \
  --recovery-code - < phrase.txt > my-data.fhir.json)
# Encrypted, restorable backup: write it under /tmp, copy it out, then delete it there
docker compose exec -T worker python -m app.cli backup --family <id> --out /tmp/backup.zip
docker compose exec -T worker cat /tmp/backup.zip > backup.zip
docker compose exec -T worker rm /tmp/backup.zip
# Restore: devdocs/docs/how-to/self-hosting/back-up-and-restore.md
```

## Tests

```bash
pytest                       # all
pytest tests/test_crypto.py  # encryption primitives only (no DB needed)
```

## Licence

DossierMD is source-available under the [PolyForm Shield License 1.0.0](LICENSE). You may use,
change and share it for any purpose except providing a product that competes with DossierMD,
such as running it as a service for other people. Self-hosting it for yourself, your family or
your own organisation's internal use is allowed. This is a summary; the licence text governs.
Contributions need a signed [Contributor License Agreement](CLA.md).
The decision is [ADR-0065](devdocs/docs/adr/0065-source-available-under-polyform-shield.md).

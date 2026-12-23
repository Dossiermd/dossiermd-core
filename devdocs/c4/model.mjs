// The hand-written half of the C4 model shown on
// docs/explanation/architecture/c4-model.mdx.
//
// scripts/c4-model.mjs joins this file with what it reads from the repository
// (docker-compose.yml, the Dockerfiles, the clients' package.json files and the source tree),
// and `npm run check:c4` fails when the two disagree. So this file holds only what the code
// cannot say for itself: names a reader will recognise, one or two sentences of purpose, and
// who talks to whom.
//
// What NOT to write here, because it is read from the code at build time:
//   - versions, image tags, ports, networks, profiles, file counts
//   - which Docker network a service sits on
//
// The rules the check enforces are listed at the top of scripts/c4-model.mjs. In short: every
// compose service, every top-level directory and every entry of app/ must be placed here or
// listed under `unmapped` with a reason; every path and every `evidence` string must exist; and
// a relation between two compose services must be possible on the networks compose gives them.
//
// Follow devdocs/STYLE.md for the wording: plain, exact, and nothing about how any hosted
// service is run.

/**
 * `evidence` entries are "path" (the path must exist) or "path::text" (the file must contain
 * the text). They tie a sentence to the code that makes it true.
 */

export const system = {
  id: "dossiermd",
  name: "DossierMD",
  summary:
    "A self-hostable medical and family-history tracker. One API serves the web app, the phone apps, the operator console, the public developer API and the assistant connector.",
  docs: "/explanation/architecture/overview",
};

export const people = [
  {
    id: "patient",
    name: "Patient or family member",
    summary:
      "Signs in to a family and keeps records for themselves and the people they look after. A caregiver is a family login with a role that decides what they can change.",
    context: "web, Android and iOS apps",
    docs: "/explanation/design/family-model",
    evidence: ["app/models/"],
  },
  {
    id: "recipient",
    name: "Clinician or other recipient",
    summary:
      "Receives a share link or a report and opens it in a browser without an account. The link is a capability token that the server stores only as a hash.",
    context: "a link, in a browser",
    docs: "/explanation/security/sharing-and-links",
    evidence: ["app/services/share_link.py::hash_token"],
  },
  {
    id: "operator",
    name: "Operator",
    summary:
      "Runs the deployment. Uses the separate operator console, which has its own accounts, and the command line on the server.",
    context: "console and command line",
    docs: "/explanation/architecture/operator-console",
    evidence: ["app/cli.py", "admin/"],
  },
];

export const externals = [
  {
    id: "scripts",
    name: "Scripts and Home Assistant",
    summary:
      "Programs the family runs themselves. They call the public developer API with a personal access token.",
    context: "/api/v1 with an access token",
    code: ["integrations/home-assistant/"],
    docs: "/explanation/architecture/public-api-and-mcp",
    evidence: ["app/api/v1/"],
  },
  {
    id: "assistants",
    name: "AI assistants",
    summary:
      "An assistant a person has connected through the Model Context Protocol. Off unless the operator turns the connector on.",
    context: "/api/v1/mcp, optional",
    optional: true,
    code: ["integrations/mcp/"],
    docs: "/explanation/architecture/public-api-and-mcp",
    evidence: ["app/mcp_patient/"],
  },
  {
    id: "health-stores",
    name: "Phone health stores",
    summary:
      "Health Connect on Android and HealthKit on iOS. The phone app reads them on the device and posts the readings to the API.",
    context: "read on the phone",
    docs: "/explanation/architecture/clients",
    evidence: [
      "android/app/src/main/java/com/dossiermd/health/HealthConnectManager.kt",
      "ios/DossierMD/Health/HealthKitManager.swift",
    ],
  },
  {
    id: "wearables",
    name: "Wearable and health clouds",
    summary:
      "Vendors the server pulls readings from over OAuth, once the operator has configured that vendor's client credentials.",
    context: "OAuth sync",
    optional: true,
    docs: "/explanation/architecture/outbound-connections",
    evidence: ["app/services/integration_registry.py", "app/services/connector_ingest.py"],
  },
  {
    id: "mail",
    name: "Email services",
    summary:
      "The SMTP relay the operator configures for invitations and notices, and, with Email in switched on, the mailbox or webhook that forwarded mail arrives through.",
    context: "SMTP out, forwarded mail in",
    docs: "/explanation/architecture/outbound-connections",
    evidence: ["app/services/email.py", "app/services/inbound_mail/"],
  },
  {
    id: "reference-data",
    name: "Public reference data",
    summary:
      "Food, supplement and medical-code catalogues, and coarse-grid weather when that sync is on. These requests carry no health data.",
    context: "catalogue downloads",
    docs: "/explanation/architecture/outbound-connections",
    evidence: ["app/services/catalog_releases.py", "app/config.py::weather_sync_enabled"],
  },
  {
    id: "breach-check",
    name: "Breached-password range service",
    summary:
      "Receives the first five characters of a password's SHA-1 hash when the breached-password check is on. Off by default.",
    context: "off by default",
    optional: true,
    docs: "/explanation/architecture/outbound-connections",
    evidence: ["app/services/password_hibp.py", "app/config.py::password_hibp_enabled"],
  },
  {
    id: "external-ai",
    name: "External AI provider",
    summary:
      "By default every model runs inside the deployment. An operator can point the assistant at an outside provider only by switching that on.",
    context: "off by default",
    optional: true,
    docs: "/explanation/security/ai-and-data-egress",
    evidence: ["app/services/ai_egress.py", "app/config.py::ai_external_enabled"],
  },
  {
    id: "object-storage",
    name: "S3-compatible storage",
    summary:
      "Optional. Holds encrypted files when the blob store is set to S3, the installation backup, and the write-once copy of the audit log.",
    context: "optional buckets",
    optional: true,
    docs: "/explanation/architecture/data-storage",
    evidence: [
      "app/config.py::blob_backend",
      "app/config.py::regional_backup_bucket",
      "app/config.py::audit_sink_s3_bucket",
    ],
  },
];

/**
 * Containers, in C4's sense: things that run or are deployed separately.
 *
 * `compose` names the service in docker-compose.yml that runs it. Its image, ports, networks and
 * profiles are read from there. `zone` places a container that compose does not run:
 * "clients" (on a person's device) or "apart" (a separate host, or started on demand).
 * `tech` is a short, version-free description; versions are read from the files in `versions`.
 */
export const containers = [
  {
    id: "web",
    name: "Web app",
    compose: "web",
    zone: "clients",
    shape: "device",
    tech: "React single-page app",
    versions: { packageJson: "web/package.json", deps: ["react", "vite"] },
    summary:
      "The patient app in a browser. The edge serves its static build; the compose file's dev profile runs it as a development server instead.",
    code: ["web/", "shared/"],
    docs: "/explanation/architecture/clients#the-web-app",
  },
  {
    id: "admin",
    name: "Operator console",
    compose: "admin",
    zone: "clients",
    shape: "device",
    tech: "React single-page app",
    versions: { packageJson: "admin/package.json", deps: ["react", "vite"] },
    summary:
      "A separate app for the people who run the deployment, with its own account table and token realm. It receives no family keys.",
    code: ["admin/"],
    docs: "/explanation/architecture/operator-console",
  },
  {
    id: "edge",
    name: "Edge proxy",
    compose: "edge",
    shape: "service",
    tech: "Caddy",
    summary:
      "Serves the built web app and operator console with their browser security headers, passes /api to the API and the recovery cancel links to the recovery service, and ends TLS on a server.",
    code: ["deploy/edge/"],
    docs: "/reference/services-and-ports#edge",
  },
  {
    id: "android",
    name: "Android app",
    zone: "clients",
    shape: "device",
    tech: "Kotlin, Jetpack Compose",
    summary:
      "The patient app on Android, with Wear OS. Keeps an encrypted offline copy and reads Health Connect on the device.",
    code: ["android/"],
    docs: "/explanation/architecture/clients#the-android-app",
    evidence: ["android/app/build.gradle.kts::compose"],
  },
  {
    id: "ios",
    name: "iOS app",
    zone: "clients",
    shape: "device",
    tech: "Swift, SwiftUI",
    summary:
      "The patient app on iOS, a port that keeps the Android app's names. Keeps an encrypted offline copy and reads HealthKit on the device.",
    code: ["ios/"],
    docs: "/explanation/architecture/clients#the-ios-app",
    evidence: ["ios/project.yml"],
  },
  {
    id: "viewer",
    name: "Offline archive viewer",
    zone: "clients",
    shape: "file",
    tech: "React, built into every archive",
    versions: { packageJson: "viewer/package.json", deps: ["react", "vite"] },
    summary:
      "A self-contained app inside every portable archive. It opens from a file, makes no network request and has no accounts.",
    code: ["viewer/", "app/export/viewer_assets/"],
    docs: "/explanation/architecture/offline-viewer",
  },
  {
    id: "api",
    name: "API",
    compose: "api",
    shape: "service",
    tech: "Python, FastAPI",
    summary:
      "The only process that answers clients. It checks who is asking, opens encrypted fields inside one audited boundary, and queues slower work.",
    code: ["app/", "Dockerfile", "pyproject.toml"],
    docs: "/explanation/architecture/backend",
    evidence: ["pyproject.toml::fastapi", "app/main.py"],
    components: true,
  },
  {
    id: "worker",
    name: "Worker",
    compose: "worker",
    shape: "service",
    tech: "Python, arq",
    summary:
      "The same code base as the API, run as a job worker. Takes queued jobs and runs the scheduled ones: connector syncs, indexing, scans, backups.",
    code: ["app/worker/", "app/tasks.py"],
    docs: "/explanation/architecture/background-jobs",
    evidence: ["pyproject.toml::arq", "docker-compose.yml::app.worker.main.WorkerSettings"],
  },
  {
    id: "db",
    name: "PostgreSQL",
    compose: "db",
    shape: "store",
    tech: "PostgreSQL",
    summary:
      "Every record. Medical content is stored as ciphertext; operational metadata is stored in plain text so the server can list, sort and schedule.",
    code: ["migrations/", "app/models/"],
    docs: "/explanation/architecture/data-storage",
    evidence: ["docker-compose.yml::postgres:16"],
  },
  {
    id: "redis",
    name: "Redis",
    compose: "redis",
    shape: "store",
    tech: "Redis",
    summary: "The job queue, the live-update fan-out and the rate-limit counters.",
    docs: "/explanation/architecture/data-storage#redis",
    evidence: ["app/services/ratelimit.py", "app/realtime.py"],
  },
  {
    id: "kms",
    name: "Key service",
    compose: "kms",
    shape: "key",
    tech: "Python, FastAPI",
    summary:
      "Holds the master key away from the API. It wraps and unwraps legacy families' keys and the server's own secrets, counts those requests and raises alerts on unusual patterns. For zero-standing-key families it issues the short-lived keys that grants and job tickets are sealed to.",
    code: ["kms/"],
    docs: "/explanation/architecture/sidecars#kms-the-key-service",
    evidence: ["kms/main.py", "app/security/kms.py"],
  },
  {
    id: "recovery",
    name: "Recovery service",
    compose: "recovery-hsm",
    shape: "key",
    tech: "Python",
    summary:
      "Times the 72-hour wait for account recovery and emergency access on its own clock and store, and sends its own warning emails.",
    code: ["recovery_hsm/"],
    docs: "/adr/0059-tno-zero-standing-key",
    evidence: ["recovery_hsm/main.py::smtplib", "app/services/recovery_hsm_client.py"],
  },
  {
    id: "ai",
    name: "AI sidecar",
    compose: "ai",
    shape: "service",
    tech: "Python, FastAPI",
    summary:
      "Runs the embedding and extraction models and passes prompts to the local language model. It holds no keys and has no internet access.",
    code: ["ai/"],
    docs: "/explanation/architecture/sidecars#ai-the-model-host",
    evidence: ["ai/main.py"],
  },
  {
    id: "ollama",
    name: "Local language model",
    compose: "ollama",
    shape: "service",
    tech: "Ollama",
    summary: "Serves the language model on the AI network, with no route to the internet.",
    docs: "/explanation/architecture/sidecars#ollama-the-local-language-model",
  },
  {
    id: "ollama-pull",
    name: "Model download",
    compose: "ollama-pull",
    shape: "service",
    tech: "Ollama, run once",
    summary:
      "A set-up job. It downloads the language model into the volume the local language model reads, then exits.",
    docs: "/explanation/architecture/sidecars#ollama-the-local-language-model",
  },
  {
    id: "clamav",
    name: "Malware scanner",
    compose: "clamav",
    shape: "service",
    tech: "ClamAV",
    summary:
      "Scans uploaded files after they are stored. A file is not served until its scan allows it.",
    docs: "/explanation/architecture/sidecars#clamav-the-virus-scanner",
    evidence: ["app/services/file_scan.py", "app/services/scan_gate.py"],
  },
  {
    id: "clamav-update",
    name: "Signature updater",
    compose: "clamav-update",
    shape: "service",
    tech: "ClamAV freshclam",
    summary:
      "Downloads new virus signatures into the volume the malware scanner reads. It never sees a file.",
    docs: "/explanation/architecture/sidecars#clamav-the-virus-scanner",
  },
  {
    id: "parser",
    name: "Parser runner",
    zone: "apart",
    shape: "service",
    tech: "Python, one throwaway job per file",
    optional: true,
    summary:
      "Parses untrusted files with no network, no keys and no database: in a fresh container on its own host, or as a locked-down sidecar that the production compose file starts. Without it, operations that need a parser are refused.",
    code: ["parser_runner/"],
    docs: "/explanation/architecture/sidecars#the-parser-runner",
    evidence: ["app/services/parser_client.py", "app/config.py::parser_runner_url"],
  },
  {
    id: "restore",
    name: "Restore runner",
    compose: "restore-runner",
    shape: "service",
    tech: "Python standard library only",
    optional: true,
    summary:
      "Checks a backup file before a restore writes any of it, with no credentials, database or network. The compose file starts a fresh one for each restore; elsewhere the restore command starts it as a container of its own.",
    code: ["restore_runner/"],
    docs: "/explanation/architecture/sidecars#the-restore-runner",
    evidence: ["app/backup/runner.py::DM_RESTORE_RUNNER_IMAGE", "app/backup/runner.py::DM_RESTORE_RUNNER_SOCKET"],
  },
  {
    id: "restore-job",
    name: "Restore job",
    compose: "restore",
    shape: "service",
    tech: "Python, run once",
    optional: true,
    summary:
      "An operator job. Restores one family from its encrypted backup and recovery phrase, after the restore runner has checked the file, then exits.",
    docs: "/how-to/self-hosting/back-up-and-restore#restore-a-family-from-an-encrypted-backup",
    evidence: ["app/cli.py::_restore"],
  },
];

/**
 * Components of the API and worker, which share one code base. `layer` orders the rows of the
 * component view, top to bottom. `code` paths are relative to the repository root; the check
 * requires every entry of app/ to be covered by one of them.
 */
export const components = [
  {
    id: "c-app",
    layer: 0,
    name: "Application and middleware",
    summary:
      "Start-up, the middleware stack, request metrics, and the loader for extension packages named in configuration with the runner for their schema migrations. Every request passes through here first.",
    code: [
      "app/main.py",
      "app/route_freeze.py",
      "app/process_guard.py",
      "app/extensions.py",
      "app/extension_migrations.py",
      "app/observability/",
    ],
    docs: "/explanation/architecture/backend#the-middleware-stack",
  },
  {
    id: "c-routers",
    layer: 1,
    name: "Routers",
    summary:
      "The HTTP routes, one module per domain. Almost every patient route sits under a family, because the family is the unit of access and encryption.",
    code: ["app/api/"],
    docs: "/explanation/architecture/backend#packages-and-layers",
  },
  {
    id: "c-v1",
    layer: 1,
    name: "Public developer API",
    summary: "The stable /api/v1 surface for scripts and integrations, reached with a personal access token.",
    code: ["app/api/v1/"],
    docs: "/explanation/architecture/public-api-and-mcp#the-public-developer-api",
  },
  {
    id: "c-mcp",
    layer: 1,
    name: "MCP servers",
    summary: "The patient connector for AI assistants, on a small shared protocol core. It sits behind feature flags.",
    code: ["app/mcp/", "app/mcp_patient/"],
    docs: "/explanation/architecture/public-api-and-mcp#the-mcp-servers",
  },
  {
    id: "c-cli",
    layer: 1,
    name: "Operator command line",
    summary: "Key generation and rotation, backup and restore, export, operator accounts and server setup checks, run on the server.",
    code: ["app/cli.py", "app/operator_cli.py", "app/secops_cli.py", "app/selfhost_cli.py"],
    docs: "/reference/cli",
  },
  {
    id: "c-deps",
    layer: 2,
    name: "Request guards",
    summary:
      "The dependencies that decide who is asking and what they may reach: session, family membership checked against the path, and role.",
    code: ["app/deps.py"],
    docs: "/explanation/architecture/backend#authentication-and-authorisation",
  },
  {
    id: "c-schemas",
    layer: 2,
    name: "Schemas",
    summary: "The request and response models. They generate openapi.json, the contract the clients' types come from.",
    code: ["app/schemas/"],
    docs: "/explanation/design/api-contract",
  },
  {
    id: "c-services",
    layer: 2,
    name: "Domain services",
    summary:
      "The rules of each domain, and anything more than one surface uses: sharing, imports, erasure, connectors, reports.",
    code: ["app/services/"],
    docs: "/explanation/architecture/backend#packages-and-layers",
  },
  {
    id: "c-jobs",
    layer: 2,
    name: "Background jobs",
    summary: "The job definitions the worker runs and the dispatch that queues follow-up work after a request commits.",
    code: ["app/worker/", "app/tasks.py", "app/job_serialization.py"],
    docs: "/explanation/architecture/background-jobs",
  },
  {
    id: "c-realtime",
    layer: 2,
    name: "Live updates",
    summary: "The event stream that tells open apps something changed.",
    code: ["app/realtime.py"],
    docs: "/explanation/architecture/backend#live-updates",
  },
  {
    id: "c-security",
    layer: 3,
    name: "Keys and the plaintext boundary",
    summary:
      "The key hierarchy, the envelope format, the data tiers and the per-family locks. One function is the only sanctioned path to plaintext.",
    code: ["app/security/"],
    docs: "/explanation/security/encryption-model",
    evidence: ["app/security/boundary.py::open_family_cipher"],
  },
  {
    id: "c-audit",
    layer: 3,
    name: "Audit log",
    summary: "The append-only record of privileged actions and key use.",
    code: ["app/audit/"],
    docs: "/explanation/architecture/backend#packages-and-layers",
  },
  {
    id: "c-models",
    layer: 3,
    name: "Tables",
    summary: "The table definitions and the asynchronous database session.",
    code: ["app/models/", "app/db.py"],
    docs: "/explanation/architecture/data-storage",
  },
  {
    id: "c-portability",
    layer: 3,
    name: "Backup and export",
    summary: "The encrypted backup and its restore, the portable archive, and the readable exports.",
    code: ["app/backup/", "app/export/"],
    docs: "/explanation/security/backup-and-erasure-safeguards",
  },
  {
    id: "c-rag",
    layer: 3,
    name: "Search index",
    summary: "Indexes records for the assistant and for search. Vectors are encrypted like the text they index.",
    code: ["app/rag/"],
    docs: "/explanation/architecture/data-storage#the-search-index",
  },
  {
    id: "c-config",
    layer: 3,
    name: "Settings and bundled content",
    summary:
      "The one settings object, read from DM_ variables, and the reference content shipped with the code: catalogues, country formats and wording.",
    code: [
      "app/config.py",
      "app/content/",
      "app/data/",
      "app/country_formats.py",
      "app/localization.py",
    ],
    docs: "/reference/configuration",
  },
];

/**
 * Who talks to whom. `from` and `to` are ids from the lists above. `label` says what moves or
 * how, in a few words. `via: "volume"` marks two compose services that share a volume instead
 * of a network. A relation between a person or outside system and a container also draws the
 * matching line on the context view, labelled with that person's or system's `context`.
 */
export const relations = [
  // People and outside clients.
  { from: "patient", to: "web", label: "uses, in a browser" },
  { from: "patient", to: "android", label: "uses" },
  { from: "patient", to: "ios", label: "uses" },
  { from: "patient", to: "viewer", label: "opens an archive" },
  { from: "recipient", to: "web", label: "opens a share link" },
  { from: "operator", to: "admin", label: "manages the install" },
  { from: "operator", to: "api", label: "command line" },
  { from: "scripts", to: "api", label: "/api/v1, access token" },
  { from: "assistants", to: "api", label: "/api/v1/mcp" },

  // Clients to the server.
  { from: "web", to: "api", label: "JSON over HTTPS" },
  { from: "edge", to: "api", label: "passes /api" },
  { from: "edge", to: "recovery", label: "passes on cancel links" },
  { from: "web", to: "recovery", label: "passes on cancel links" },
  { from: "admin", to: "api", label: "JSON over HTTPS, /admin" },
  { from: "android", to: "api", label: "JSON over HTTPS" },
  { from: "ios", to: "api", label: "JSON over HTTPS" },
  { from: "android", to: "health-stores", label: "reads on the device" },
  { from: "ios", to: "health-stores", label: "reads on the device" },
  { from: "api", to: "viewer", label: "copies into each archive" },

  // Inside the server.
  { from: "api", to: "db", label: "reads and writes" },
  { from: "api", to: "redis", label: "queues jobs, publishes events" },
  { from: "api", to: "kms", label: "wrap, unwrap, sign-in exchange" },
  { from: "api", to: "ai", label: "embeddings, extraction, prompts" },
  { from: "api", to: "recovery", label: "starts and ends holds" },
  { from: "api", to: "clamav", label: "sends file bytes to scan" },
  { from: "api", to: "parser", label: "sends files to parse" },
  { from: "worker", to: "db", label: "reads and writes" },
  { from: "worker", to: "redis", label: "takes jobs" },
  { from: "worker", to: "kms", label: "wrap, unwrap, job tickets" },
  { from: "worker", to: "ai", label: "embeddings, extraction" },
  { from: "worker", to: "recovery", label: "ends holds still owed" },
  { from: "worker", to: "clamav", label: "sends file bytes to scan" },
  { from: "worker", to: "parser", label: "sends files to parse" },
  { from: "ai", to: "ollama", label: "prompts" },
  { from: "ollama-pull", to: "ollama", label: "fills the model volume", via: "volume" },
  { from: "clamav-update", to: "clamav", label: "fills the signature volume", via: "volume" },
  { from: "restore-job", to: "restore", label: "streams the backup to check", via: "volume" },
  { from: "restore-job", to: "db", label: "writes the restored family" },
  { from: "restore-job", to: "kms", label: "wraps an older family's key" },

  // Out of the server.
  { from: "worker", to: "wearables", label: "pulls readings" },
  { from: "api", to: "wearables", label: "OAuth sign-in" },
  { from: "api", to: "mail", label: "sends mail" },
  { from: "worker", to: "mail", label: "sends mail, reads the mailbox" },
  { from: "recovery", to: "mail", label: "sends its own warnings" },
  { from: "worker", to: "reference-data", label: "downloads catalogues" },
  { from: "api", to: "breach-check", label: "hash prefix" },
  { from: "api", to: "external-ai", label: "prompts, if switched on" },
  { from: "api", to: "object-storage", label: "encrypted files" },
  { from: "worker", to: "object-storage", label: "backups, audit copy" },

  // Components of the API and worker.
  { from: "c-app", to: "c-routers", label: "routes requests" },
  { from: "c-app", to: "c-config", label: "reads settings" },
  { from: "c-routers", to: "c-deps", label: "who is asking" },
  { from: "c-routers", to: "c-schemas", label: "validates" },
  { from: "c-routers", to: "c-services", label: "calls" },
  { from: "c-v1", to: "c-services", label: "calls" },
  { from: "c-v1", to: "c-deps", label: "token and scope" },
  { from: "c-mcp", to: "c-services", label: "calls" },
  { from: "c-cli", to: "c-security", label: "key commands" },
  { from: "c-cli", to: "c-portability", label: "backup, restore, export" },
  { from: "c-deps", to: "c-models", label: "session and membership" },
  { from: "c-services", to: "c-security", label: "opens the family cipher" },
  { from: "c-services", to: "c-audit", label: "records actions" },
  { from: "c-services", to: "c-models", label: "queries" },
  { from: "c-services", to: "c-jobs", label: "queues follow-up work" },
  { from: "c-services", to: "c-realtime", label: "announces changes" },
  { from: "c-jobs", to: "c-services", label: "runs" },
  { from: "c-jobs", to: "c-rag", label: "indexes" },
  { from: "c-jobs", to: "c-portability", label: "builds archives" },
  { from: "c-security", to: "c-audit", label: "records key use" },
  { from: "c-portability", to: "c-security", label: "opens the family cipher" },
  { from: "c-rag", to: "c-security", label: "opens the family cipher" },
  // Components to the containers they reach.
  { from: "c-models", to: "db", label: "SQL" },
  { from: "c-security", to: "kms", label: "wrap and unwrap" },
  { from: "c-jobs", to: "redis", label: "job queue" },
  { from: "c-realtime", to: "redis", label: "publish and subscribe" },
  { from: "c-rag", to: "ai", label: "embeddings" },
  { from: "c-services", to: "ai", label: "extraction, prompts" },
  { from: "c-services", to: "parser", label: "files to parse" },
  { from: "c-services", to: "clamav", label: "file bytes to scan" },
  { from: "c-services", to: "recovery", label: "holds" },
  { from: "c-portability", to: "restore", label: "backup to check" },
  { from: "c-portability", to: "viewer", label: "copies into each archive" },
];

/**
 * What the model leaves out on purpose. A new entry in one of these places fails the check
 * until it is either given to an element above (a `code` path) or added here with a reason.
 */
export const unmapped = {
  // Top-level directories of the repository.
  root: {
    brand: "the design kit; not something that runs",
    devdocs: "this documentation site",
    examples: "sample files",
    scripts: "developer and CI scripts",
    tests: "the backend test suite",
  },
  // Entries of app/.
  app: {
    "__init__.py": "package marker",
    "CLAUDE.md": "contributor guidance",
    guide: "contributor guidance, one file per subject; left out of the image",
  },
  // Compose `depends_on` pairs with no relation above.
  dependsOn: {
    "worker>api": "start order only: the worker waits until the api has created the tables",
    "restore>api": "start order only, as the worker it extends",
    "restore>redis": "start order only, as the worker it extends",
  },
};

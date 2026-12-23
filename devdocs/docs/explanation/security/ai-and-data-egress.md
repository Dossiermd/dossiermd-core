---
title: "AI features and where data goes"
sidebar_label: "AI and data egress"
sidebar_position: 10
description: "Every AI feature in DossierMD, where it runs by default, what an operator can send outside the deployment, what is sent, and how private items are kept out."
verified: "2026-11-21"
---

# AI features and where data goes

DossierMD has several features that use models: search over records, an assistant that answers
questions from them, OCR, record explanations, meal-photo estimates, voice logging and a connector
for outside AI assistants. Each one handles decrypted health data. This page says where each runs,
what can be configured to leave the deployment, and what is sent when it does. It is for people who
need to know whether their data reaches a third party.

The short answer: on a default install, every model runs inside the deployment and nothing is sent
to an outside model provider. Every way out is off until an operator turns it on; the assistant
connector also needs a patient to connect an assistant ([ADR-0018](/adr/0018-ai-runs-inside-the-deployment)).

## Why the server sees plaintext at all

A server cannot search or summarise data it cannot read. DossierMD chose to keep decryption on the
server, narrow and audited, rather than make the server blind and give up these features
([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)). Every decryption for an AI feature goes
through the same audited boundary as any other read (see [the encryption model](encryption-model.md)).
In a zero-standing-key family, created under `DM_TNO_MODE=enforce`, the server has no key of its
own to do this with. The assistant and search decrypt with the key the asking member's request
carries, and indexing, document parsing and record explanations run in the worker with a ticket
that a member's request left, valid for at most 30 minutes; with no ticket the job does not read
the family ([ADR-0059](/adr/0059-tno-zero-standing-key)).
People who need an item kept away from every model mark it "Keep private" (see
[Private items](#private-items-never-reach-a-model) below).

## Where the models run

The Docker Compose stack runs models in two containers on a network with no route out:

- `ai`, a sidecar that embeds text, routes chat, transcribes speech and forwards OCR. It holds
  the embedding model (`all-MiniLM-L6-v2`) and a local Whisper model (`large-v3-turbo` in the
  Compose file) ([`ai/main.py`](gh:ai/main.py)).
- `ollama`, which serves the chat model (`llama3.2:3b` by default) to the sidecar over an
  OpenAI-compatible API.

Both sit only on `ai_internal`, a Docker network declared `internal: true`
([`docker-compose.yml`](gh:docker-compose.yml)). The API and the worker join that network to reach
the sidecar. The sidecar and Ollama cannot reach the internet, the database or the key service,
whatever the application's settings say. Ollama's models are fetched once by a separate setup
service, `ollama-pull`, and the sidecar's embedding and Whisper models are built into its image
([`ai/Dockerfile`](gh:ai/Dockerfile)); none is fetched on demand. That network rule is the control
the application cannot undo; the settings below are application controls on top of it.

The sidecar, not the API, sends every request to a chat, vision or OCR provider
([`ai/main.py`](gh:ai/main.py)). So under the shipped Compose file no setting alone lets the sidecar
reach an outside provider: the operator must also attach the `ai` service to a network with a route
out, for example in a `compose.override.yml`. Where a request may go is decided in three ways:

- A provider address saved in the console is used by assistant chat and meal photos. The API
  checks it before each call and sends nothing to an address outside the deployment unless
  `DM_AI_EXTERNAL_ENABLED` is on.
- `DM_AI_SERVICE_URL`, the address of the sidecar itself, is checked too. If an operator
  runs the AI service outside the deployment and turns external AI on, the API and worker send
  requests there directly, over the `default` network.
- Addresses in the sidecar's own environment (`DM_AI_CHAT_BASE_URL`, `DM_AI_OCR_BASE_URL`) are
  trusted as written. `DM_AI_EXTERNAL_ENABLED` is not consulted for them.

```mermaid
flowchart LR
    C["Client"] --> API["API"]
    API --> KMS["Key service"]
    API --> AI["ai sidecar"]
    AI --> OL["Ollama"]
    AI -.->|"only with a route out"| EXT["External provider"]
```

## Every feature, and where its data goes

| Feature | Runs by default | Can it leave the deployment? | What is sent if it does |
| --- | --- | --- | --- |
| Search over records | Embeddings in the `ai` sidecar | Only if an operator runs the AI service outside the deployment and allows external AI | The text being indexed, and each search question |
| Assistant chat | Ollama, inside the deployment | Yes, if an operator saves an outside provider and allows external AI, or sets an outside default in the sidecar's environment; under Compose either also needs a route out for `ai` | The question, the last six messages of the conversation, and the record excerpts found for it |
| Document OCR | RapidOCR and Tesseract in the parser runner | Vision OCR goes to whatever endpoint the operator sets in `DM_AI_OCR_BASE_URL` with a `DM_AI_OCR_MODEL` (both empty by default), and needs a route out under Compose | Page images re-encoded by the runner, never the uploaded file |
| A language-model second reading of a parsed document | The sidecar's own default chat model (Ollama in Compose), and only when the sidecar is inside the deployment or external AI is allowed | Only if the operator points the sidecar's default model at an outside host and, under Compose, gives `ai` a route out, or runs the AI service outside and allows external AI | Up to 24,000 characters of the document's text |
| Record explanations | Off: the `record_explanations` flag, an allow-listed private model and a measured model profile are all needed | No. Only allow-listed private addresses are accepted | Not applicable |
| Meal-photo estimate | Off: no vision model is configured | Yes, if an operator saves an outside vision provider, allows external AI and, under Compose, gives `ai` a route out, and both the uploader and the person asking consent | The sanitised photo only |
| Typed meal description | A deterministic parser, no model | No | Not applicable |
| Voice logging on Android and iOS | The phone's own speech recogniser, on the device | No | Not applicable |
| Voice logging on the web | Whisper in the `ai` sidecar; in the browser only if the operator hosts the model weights | Only if an operator runs the AI service outside the deployment and allows external AI; the sidecar's Whisper sends audio nowhere | The recording |
| Assistant connector (MCP) | Off | Yes, to the assistant the patient connects | What the assistant reads, by the patient's choice |

The sections below explain the rows that carry a risk.

### Assistant chat

When someone asks the assistant a question, the API finds relevant passages in the family's
records, decrypts them inside the boundary, and sends the question, the recent conversation and
those excerpts to the sidecar, which passes them to the chat model.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant AI as ai sidecar
    participant M as Chat model
    C->>A: Question
    A->>A: Rank encrypted vectors in memory, decrypt top excerpts
    A->>A: Classify provider host (internal or external)
    alt Internal, or external AI allowed
        A->>A: Audit the disclosure (external hosts only)
        A->>AI: Question, history, excerpts, pinned addresses
        AI->>M: Prompt
        M-->>AI: Answer
        AI-->>A: Answer
    else External and not allowed
        A->>A: Send no context
    end
    A-->>C: Answer, or the grounded excerpts alone
```

Three controls decide whether excerpts can leave
([`app/services/ai_egress.py`](gh:app/services/ai_egress.py)):

1. **`DM_AI_EXTERNAL_ENABLED`**, false by default. While it is false, the API sends no context
   when the sidecar's address or the provider address saved in the console is outside the
   deployment. The person still gets the matching excerpts, without a generated answer. With no
   address saved in the console, the sidecar uses its own environment default, which the API does
   not check.
2. **A fail-closed host check.** A provider counts as internal only if every address its name
   resolves to is private or otherwise non-routable. A name that does not resolve, or resolves to
   a mix of private and public addresses, counts as external. Verdicts expire after 60 seconds.
   For a provider address saved in the console and judged internal, the sidecar connects only to
   the addresses that were checked, with no second DNS lookup, so a host whose DNS changes
   afterwards cannot carry the data elsewhere.
3. **A disclosure record.** Every retrieval writes a `rag_query` audit row with the number of
   excerpts found. Before any call to an external host, the API also commits a `rag_query` row
   with the reason `external_ai_disclosure`. Neither keeps the question, the excerpts or the
   provider's address.

Only an operator with the `super_admin` role, after a fresh passkey step-up, can change the
provider in the console, and the console refuses an external URL while external AI is off
([`put_ai_settings`](gh:app/api/admin.py#put_ai_settings)). The provider's API key stays in the
sidecar's environment, and the sidecar sends it only to the host named in `DM_AI_CHAT_BASE_URL`
or listed in `DM_AI_CHAT_ALLOWED_HOSTS`. Anyone able to point the sidecar at their own host gets
no key from it.

### Record explanations

Record explanations put a lab result or a condition into plain words. They use a stricter rule than
chat: they need a measured model profile in the sidecar (`DM_AI_RECORD_EXPLANATION_PROFILE`),
and both the API-to-sidecar hop and the sidecar-to-model hop require the destination's origin to
be on an explicit operator allowlist (`DM_AI_RECORD_EXPLANATION_ALLOWED_ORIGINS`), and every
address it resolves to must be in a private range (10/8, 172.16/12, 192.168/16, loopback, or
IPv6 unique-local). A public provider is refused even with external AI on
([`app/services/record_explanations/transport.py`](gh:app/services/record_explanations/transport.py)).
Without that configuration, people see the record's basic details and no generated text.

### Meal photos

The meal-photo estimate is the one path that can send an image. It is off in the shipped stack:
no vision model is configured (`DM_AI_VISION_MODEL` is empty), and the API sends a photo only to a
provider URL saved explicitly in the console, so the clients hide the camera. An operator can turn
it on with a vision model inside the deployment, and then no photo leaves.

If the saved provider is outside the deployment, more conditions apply: external AI must be
allowed, the `ai` service needs a route out under Compose, and both the person asking for the
estimate and the person who uploaded the photo must have consented, each recorded on their own
account (`ai_photo_consent_at`, checked in
[`app/api/nutrition_estimate.py`](gh:app/api/nutrition_estimate.py)). Consent is per person, not per family: one member cannot authorise sending
photographs another member took. A photo with no recorded uploader, such as one restored from a
backup, is never sent to an external provider.

What leaves is the sanitised JPEG and nothing else: no name, age, sex, diary or goal. Every stored
photo is already stripped of EXIF and location data and downscaled before storage (see
[Uploaded files, parsing and malware scanning](files-and-scanning.md)). Food names the model
proposes are matched against the local food catalogue, which decides the nutrients when it finds a
match; for a food it cannot match, the model's own figures stand, marked low confidence. Each external
estimate writes its own audit row.

### Voice

The Android and iOS apps use the phone's own speech recogniser in its on-device mode, so the audio
stays on the phone, and they never call the server's transcription endpoint. In the web app, a
browser with WebGPU can transcribe on the device, but only when the operator hosts the model
weights on the web app's own origin and sets `VITE_WHISPER_MODEL_URL` at build time; it is empty
by default. Otherwise the recording goes to `/voice/transcribe` and the sidecar's local Whisper
model. Turning the spoken
words into an entry is done by a fixed grammar on the server, in the parser runner, with a model
only as a fallback. Hints that bias recognition towards a person's medication names include only
medications not marked private, filtered before decryption.

### The assistant connector (MCP)

A patient can connect an outside AI assistant, such as Claude or ChatGPT, to one family through
the Model Context Protocol ([ADR-0055](/adr/0055-mcp-servers-behind-flags)). DossierMD runs no model
for this. Whatever the assistant reads goes to that assistant's provider, under the provider's
terms, because the patient chose it. That is a disclosure the patient directs, so the consent page
leads with the destination host.

- The connector is off until an operator turns on the `mcp_connector` flag, for every family or
  for chosen ones; the `public_api` flag, on by default, must be on too. While either is off for a
  family, its endpoints answer `404`.
- Connecting needs a recent re-authentication, like any other share. Tokens are stored as SHA-256
  digests and work only on the connector endpoint.
- For a zero-standing-key family, the connector token carries its own wrapped copy of the
  family's standard key, which the token opens. It never carries the private key. While the
  connection exists, the server can open that family's standard records whenever the token is
  used. Turning on strict mode revokes the connection.
- The assistant reads one family. It never sees cycle tracking, the journal, genetics, insurance,
  intake forms, the forwarded-email inbox, support tickets or what is inside a document.
- Every string a person wrote reaches the model between fixed markers, with an instruction that
  marked text is data. This narrows prompt injection from a planted note; it cannot guarantee that
  a model obeys.
- Writes are limited to one reading, one dose or one calendar event at a time. Each is previewed
  first and written only by a second call that carries the preview's token; the assistant is told
  to make that call only after the patient confirms, which the server cannot check
  ([`app/mcp_patient/writes.py`](gh:app/mcp_patient/writes.py)). Readings it adds are labelled
  "Assistant".

The code is in [`app/mcp_patient/`](gh:app/mcp_patient/) and [`app/mcp/`](gh:app/mcp/).

## Private items never reach a model

An item marked "Keep private" (`exclude_from_processing`, Tier 2) is never decrypted for any model.
It is not indexed for search, so it cannot appear in an assistant's excerpts
([`app/rag/indexer.py`](gh:app/rag/indexer.py)). The connector drops private rows in the database
query, before any count, search hit or decryption. Private medications are left out of voice hints.
In a zero-standing-key family the rule is also a matter of keys: private content is under its own
key, and the tickets these jobs run with and the connector's token never hold it.
The full rule, and every other egress path it applies to, are in
[Data tiers and the processing opt-out](data-tiers.md) and the
[data tier reference](../../reference/data-tiers.md).

## Operator controls

| Control | Default | Effect |
| --- | --- | --- |
| `DM_AI_EXTERNAL_ENABLED` | `false` | Allows data to go to a console-saved provider or an AI service outside the deployment; it opens no network route |
| Console → Data sources → AI assistant | Nothing saved: the sidecar's own default (Ollama in Compose) | Chooses the provider and model for chat and meal photos; `super_admin` only |
| `DM_AI_CHAT_ALLOWED_HOSTS` | Empty | Extra hosts that may receive the provider API key |
| `DM_AI_VISION_MODEL` | Empty | A vision model for meal photos; empty keeps the feature off |
| `DM_AI_OCR_BASE_URL` | Empty | An endpoint for vision OCR of document pages |
| `DM_AI_RECORD_EXPLANATION_ALLOWED_ORIGINS` | Empty | Private origins allowed to generate record explanations. Under Compose, set `DM_AI_RECORD_SIDECAR_ORIGINS` (API and worker) and `DM_AI_RECORD_PROVIDER_ORIGINS` (sidecar), which the Compose file maps to it |
| `mcp_connector` flag | Off | Lets patients connect outside AI assistants |
| `DM_AI_RATE_PER_MINUTE`, `DM_AI_RATE_PER_DAY` | 20, 300 | Per-login limits on the AI endpoints |

Steps are in [Turn on the AI features](../../how-to/self-hosting/enable-ai-features.md), and every
setting is in the [configuration reference](../../reference/configuration.md).

## Limits

- "Inside the deployment" means inside the operator's control. The models see decrypted data.
  Whoever runs the server can read what they read.
- An external provider keeps what it receives. Once external AI is on, excerpts, audio or a
  photo leave under that provider's terms, and DossierMD cannot recall them.
- The internal/external check trusts deployment configuration. Values the operator sets in the
  sidecar's environment, such as its default provider URL and `DM_AI_OCR_BASE_URL`, are trusted
  as written, and `DM_AI_EXTERNAL_ENABLED` does not apply to them.
- Prompt injection is narrowed, not solved. A model can still be misled by text that looks like
  data.
- Model answers can be wrong. The assistant is grounded in the person's records, but it is not
  a clinician.

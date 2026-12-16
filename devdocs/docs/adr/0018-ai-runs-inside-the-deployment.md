---
title: "ADR-0018: OCR, speech and language models run inside the deployment by default"
sidebar_label: "0018: AI runs inside the deployment"
sidebar_position: 18
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why OCR, speech and language models run inside the deployment, with external providers only as an explicit opt-in."
---

# ADR-0018: OCR, speech and language models run inside the deployment by default

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

Several DossierMD features need machine learning: reading text from scanned documents,
pulling lab values out of that text, transcribing voice notes, answering questions about a
family's records (retrieval-augmented generation), and estimating a meal from a photo or a
description. Every one of them works on decrypted health data.

The easy route is a hosted model API. It would also send medical documents, record excerpts
and voice recordings to a third party, which is the opposite of what a self-hosted,
encryption-first record is for.

The first commit already had an `ai/` sidecar, a local Ollama model host in Docker Compose,
and `ai_external_enabled = False` with the comment "When False, no medical content ever
leaves this deployment." On 2026-08-24 document OCR moved to a stronger local engine
(RapidOCR, with Tesseract kept as the fallback), a language-model second reader joined lab
extraction, speech recognition moved to a larger local model, and the web app gained
on-device transcription.
That change kept the same rule: every model runs on hardware the operator controls.

## Options considered

### Hosted model APIs

Best quality for the least work. Decrypted data leaves the deployment on every call.

### No AI features

No egress risk. It gives up document extraction and voice logging, which save patients a lot
of typing.

### Models inside the deployment, with external providers as an explicit opt-in

Quality is bounded by what runs on the operator's hardware. Data stays inside, unless the
operator deliberately decides otherwise.

## Decision

We run OCR, speech recognition, embeddings and language models inside the deployment by
default, and make any external provider an explicit operator decision.

- **A separate AI sidecar.** `ai/` serves embeddings, grounded chat, speech-to-text and an
  OCR routing endpoint. It keeps heavy ML dependencies out of the API image. The API reaches
  it at `http://ai:8001`.
- **A local model host.** Ollama serves the language model to the sidecar over an
  OpenAI-compatible API. Models are pulled once by a setup service, not on demand.
- **No egress at the network level.** In Docker Compose, the `ai` and `ollama` services sit
  only on `ai_internal`, a network with `internal: true` and no published port. That is a
  control the application can't undo by mistake.
- **No egress at the application level.** `DM_AI_EXTERNAL_ENABLED` defaults to false. While
  it is false, the embedding client, the assistant, lab extraction, voice, meal estimation
  and the operator's AI provider settings all refuse a provider URL that points outside the
  deployment. An API key is sent only to the host of its configured base URL, plus any hosts
  the operator lists in `DM_AI_CHAT_ALLOWED_HOSTS`.
- **On the device where possible.** The web app transcribes speech in the browser with
  WebGPU when it can, so the audio never leaves the device; the model weights are served
  from the installation's own origin. The sidecar is the fallback, and typing is the last
  resort.
- **What may leave, and only by choice.** An operator who sets `DM_AI_EXTERNAL_ENABLED=true`
  can point these features at an outside provider. Items marked `exclude_from_processing`
  (Tier 2) are never sent to any model, inside or outside
  ([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)). Meal-photo estimation needs a
  vision model and stays off until one is configured.

## Consequences

- A default install sends no health data to any model provider. The claim that no health
  data goes to a third-party model is backed by a network control and an application flag, not by policy.
- Local models are smaller than hosted ones, and CPU inference is slow. Extraction never
  trusts the model alone: the language-model reader is merged with pattern-based extraction,
  it can't drop or demote a pattern match, and every value is re-validated against the
  catalogues before a person reviews it.
- The sidecar and model host add memory and disk to every deployment. The sidecar is
  optional; without it the API falls back to stub embeddings and extractive answers.
- Each AI tier needs its own timeout, because document extraction and chat have
  different running times.
- Turning on external egress is a privacy and legal decision for the operator. The flag
  makes it one deliberate step, not a side effect of filling in a URL.
- **Revisit if** a provider can process data under terms the project considers equivalent to
  keeping it in the deployment. That would still be an opt-in.

## Where it lives

- [ai/main.py](gh:ai/main.py): the AI sidecar
- [docker-compose.yml](gh:docker-compose.yml): the `ai` and `ollama` services and the
  `ai_internal` network
- [app/config.py](gh:app/config.py): `ai_external_enabled` and the AI settings
- [app/rag/embeddings.py](gh:app/rag/embeddings.py): the external-URL check
- [app/services/extract_llm.py](gh:app/services/extract_llm.py): the merged
  second reader for lab extraction
- [app/api/voice.py](gh:app/api/voice.py) and
  [web/src/workers/whisper.worker.ts](gh:web/src/workers/whisper.worker.ts): server and
  on-device transcription
- [AI features and where data goes](../explanation/security/ai-and-data-egress.md) and
  [Turn on the AI features](../how-to/self-hosting/enable-ai-features.md)

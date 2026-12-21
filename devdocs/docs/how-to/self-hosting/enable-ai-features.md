---
title: "Turn on the AI features"
sidebar_label: "AI features"
sidebar_position: 10
description: "Download a local chat model for the assistant, add a vision model for meal photos, and keep all inference inside your installation."
---

# Turn on the AI features

DossierMD's AI features run inside your installation by default: the assistant that answers
questions about your records, speech-to-text for voice logging, and meal estimates from photos.
This guide downloads the models they need. Before you start, read [AI features and where data
goes](../../explanation/security/ai-and-data-egress.md), which explains what text each feature
sends and to where. [ADR-0018](/adr/0018-ai-runs-inside-the-deployment) records the decision.

## Turn the AI features on

On a server installed with [`compose.selfhost.yml`](install-on-a-server.md), the AI containers
start only when you ask for them. Add these lines to `.env`:

```ini
COMPOSE_PROFILES=ai
DM_AI_SERVICE_URL=http://ai:8001
DM_EMBEDDING_BACKEND=remote
```

If `COMPOSE_PROFILES` is already set, add `ai` to its list, for example `COMPOSE_PROFILES=ai,scan`.
If you run the published images, also set `DM_IMAGE_AI` to the release's `ai` image, for example
`DM_IMAGE_AI=ghcr.io/dossiermd/dossiermd-ai:0.2.0`. Then start them:

```bash
docker compose up -d --wait
```

The development file, `docker-compose.yml`, starts them without any change. Either way, two AI
containers run:

| Container | What it does | Models |
| --- | --- | --- |
| `ai` | Embeddings for the assistant's search, chat routing, speech-to-text, meal-photo routing | The embedding model `all-MiniLM-L6-v2` and the Whisper models `large-v3-turbo` and `small`, built into the image |
| `ollama` | Runs local language models on the CPU | None, until you download one |

Both sit on the internal `ai_internal` network. Docker gives that network no route to the internet,
so these containers cannot send data out even if they wanted to. The `ai` image was built with its
models inside and runs with downloads switched off.

Without a chat model, the assistant still works, but it can only quote the passages it found in
your records. It cannot write an answer in its own words.

## Download the chat model

`ollama` has no internet access, so a separate one-off helper downloads models into the shared
`ollama_models` volume. The helper never sees any health data.

1. Download the default chat model, `llama3.2:3b`:

   ```bash
   docker compose --profile setup run --rm ollama-pull
   ```

   This downloads about 2 GB. When it ends, the model is stored in the volume.

2. In the web app, open the assistant and ask a question about a record you have entered.

   The answer is now written in the model's own words.

A small model on a CPU takes several seconds to answer. A server with more memory and cores
answers faster.

## Turn on meal estimates from photos

Typed meal descriptions work without any model. Estimating a meal from a photo needs a vision
model, which `llama3.2:3b` is not.

1. In `.env`, name a vision model that Ollama can run:

   ```ini
   DM_AI_VISION_MODEL=qwen2.5vl:3b
   ```

2. Download it. The helper downloads the vision model too when the setting is present:

   ```bash
   docker compose --profile setup run --rm ollama-pull
   ```

3. Restart the AI service so it reads the new setting:

   ```bash
   docker compose up -d ai
   ```

4. In the operator console, open **Data sources**, go to **AI assistant**, and save the provider
   address `http://ollama:11434/v1`.

   DossierMD sends a photo only to a provider an operator has saved here.

5. In the web app, open the food diary and add a meal.

   The camera option now appears. A photo estimate on a CPU takes up to about a minute.

:::note[Meal photos also need the parser runner]
DossierMD cleans every meal photo in the isolated parser runner before it stores it.
`compose.selfhost.yml` starts it; the development file `docker-compose.yml` does not, so there a
meal photo is refused as unreadable and the app falls back to a typed description.
:::

## Choose a different model

The chat model is set in two places:

- In the operator console, under **Data sources → AI assistant**. This setting applies to the
  assistant at once. Changing it needs a `super_admin` and a passkey confirmation.
- In the Compose file, as `DM_AI_CHAT_MODEL` on the `ai` and `ollama-pull` services. To
  change the default there, override both in a `compose.override.yml` beside it (add it to
  `COMPOSE_FILE`, as in [Configure your installation](configure.md)), then run the helper again
  to download the model.

If you change the embedding model, rebuild each legacy family's search index:

```bash
docker compose exec worker python -m app.cli reindex --family <family-id> --full
```

The command has no way to take a key, so it cannot open a zero-standing-key family.

## Serve your own copy of the browser speech model

In the web app, a browser with WebGPU can transcribe speech on the device, so the recording never
leaves it. That tier is off by default: the web build's `VITE_WHISPER_MODEL_URL` is empty, and the
app never fetches the model from anyone else's server. Without it, recordings go to the `ai`
container as before.

To turn it on, serve the model from the web app's own origin:

1. Download the ONNX files of `onnx-community/whisper-large-v3-turbo` (about 1.5 GB) and check them
   against the checksums published with that model.
2. Serve them as static files under a path on the web app's origin, keeping the model id as the
   folder, for example `/voice-models/onnx-community/whisper-large-v3-turbo/`.
3. Build the web app with `VITE_WHISPER_MODEL_URL=/voice-models/`. To use another Whisper model in
   the same layout, also set `VITE_WHISPER_MODEL_ID`.

An address on any other origin is ignored and the tier stays off. Each person is asked before
their browser downloads the model.

## Do not send data outside the installation

`DM_AI_EXTERNAL_ENABLED` is `false` by default. While it is `false`, DossierMD refuses to save an
AI provider address that points outside your network, and the assistant, voice and photo features
do not send anything to an external host.

:::danger[Setting `DM_AI_EXTERNAL_ENABLED=true` sends health data out]
With it on, an operator can point the assistant at an external provider. Each question then
sends the matching passages from a person's records to that provider. Turn it on only if you have
decided that this is acceptable for every family on the installation.

The setting does not open a network route. In the Compose file the `ai` service sits on a network
with no way out, and it is the `ai` service that calls the provider, so an external provider also
needs that service to be given a route out. The setting is also not applied to addresses set in
the `ai` service's own environment (`DM_AI_CHAT_BASE_URL`, `DM_AI_OCR_BASE_URL`): those are used
as written. [AI features and where data goes](../../explanation/security/ai-and-data-egress.md)
has the detail.
:::

Records marked private are never sent to any model, local or external. [Data tiers and the
processing opt-out](../../explanation/security/data-tiers.md) explains how.

## Turn the AI features off

On a server, remove `ai` from `COMPOSE_PROFILES` in `.env` and remove the `DM_AI_SERVICE_URL`
and `DM_EMBEDDING_BACKEND` lines, then run `docker compose up -d --wait --remove-orphans`. In the
development file, the containers start unless you give them a profile in
`docker-compose.override.yml`:

```yaml
services:
  ai:
    profiles: ["ai"]
  ollama:
    profiles: ["ai"]
```

The API then falls back to placeholder embeddings, so the assistant's search finds less, and it
quotes passages instead of writing answers. To hide the features from people, switch off the `assistant`, `voice` and
`food_estimate_photo` flags in the console under **Feature flags**.

:::note[Voice logging also needs the parser runner]
The voice assistant turns speech into text in the `ai` container, then reads the text in the
isolated parser runner. `compose.selfhost.yml` starts that runner; `docker-compose.yml` does not,
so in development voice logging answers "Document processing is unavailable. Please try again."
:::

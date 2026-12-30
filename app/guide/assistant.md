# Architecture: assistant conversations

`app/models/assistant.py`, `app/services/assistant_threads.py`, `app/api/assistant.py`. Conversations use the existing `created_by` author and family DEK;
family membership or ownership never grants another author's history. The shared
`lock_assistant_access`/`load_author_thread`/`list_author_threads` checks refresh current
authority and verify complete, currently processing-eligible subject/source dependencies
before titles, history, model work or tokens can leave. A viewer may read their own
eligible history; writes and unavailable history return generic 404 rather than ending
the session. One exception: the author may still delete a conversation that is no longer
readable because a cited source was deleted or made private (204). Null authors
and incomplete legacy provenance are never adopted.

`AssistantThreadSubject` and `AssistantThreadSource` contain operational ids only, with
no clinical labels or ciphertext. Dependency sets accumulate across turns; whole-family
context records every eligible person, not just a nullable selected member or citation.
Evidence deliberately has no source/member FK that could discard it before cleanup.
`erase_person_threads` runs before source/person deletion and removes affected parents
and all incomplete family history, including whole-family conversations. All child
evidence and messages cascade with explicit thread/family deletion. A keep-everything
departure retains the conversation; dependencies and completeness have no age-based TTL.

**Answers without a model** (`app/rag/excerpts.py`) are the normal way to run, not an error
state. The API picks the kind of record the question names, narrows it to the words the
question shares with it, and quotes the lines (`RetrievedChunk.facts`, built beside the
model's `text` in `app/rag/structured.py`) in the account's units and date format. It never
interprets: no kind on record is said plainly, out-of-range results are counted from their own
stored ranges, and a question that asks for a judgement is told so. The sidecar answers 409
when it has no model. `MODEL_DID_NOT_ANSWER` heads the answer only when a model is set up and
failed. A citation covers only what the answer shows. The questions the clients suggest must be
ones this path answers well (`ASSISTANT_QUESTIONS`, `shared/TWINS.md`).

Threads, messages and both dependency tables are explicitly excluded from encrypted
backups, JSON/FHIR exports, portable archives and the viewer; originals and authorized
journals keep their existing export paths.
No conversation archive dataset exists.

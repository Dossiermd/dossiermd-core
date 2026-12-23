# How to write these docs

This file is the style guide for `devdocs/`. It is not published. Every page follows it.

## Who reads this site

1. **Self-hosters.** They run DossierMD for themselves or their family. Many are capable but are
   not developers. They want steps that work the first time.
2. **People checking the security and privacy design.** Security engineers, privacy-minded
   users, journalists, auditors. They want exact claims, the reasoning, and the limits.
3. **Contributors, human and AI agent.** They want the rules, the reasons for the rules, and
   where the code is.
4. **Integrators.** They connect their own scripts, Home Assistant or an AI assistant through the
   public API. They want working examples, exact status codes and limits, and what a token can
   and cannot reach.

The marketing site explains DossierMD at a high level and links here. This site goes deeper and
links to the source code for the lowest level. Do not repeat the code. Explain its shape and
its reasons, then link to it.

## Diátaxis: put each page in one box

| Section | The reader is… | The page… | Do not… |
| --- | --- | --- | --- |
| Tutorials | learning, by doing | leads them through one complete, safe exercise that works | explain options or theory |
| How-to guides | working on a real task | gives the steps to reach one goal | teach basics or explain why at length |
| Reference | looking something up | describes, completely and neutrally, like a map | give instructions or opinions |
| Explanation | trying to understand | discusses why, trade-offs, history, alternatives | include step-by-step instructions |

If a page starts doing two jobs, split it and link the two pages.

## Voice

- Write like a careful engineer explaining the system to a respected colleague. Plain, direct,
  specific. Confident where the code is clear. Say "we" for the project.
- British English: behaviour, colour, organise, licence (noun), centre, programme (a plan).
- Short sentences. One idea per sentence. Prefer common words.
- Active voice. "The worker writes the backup", not "the backup is written".
- Concrete beats abstract. Name the function, the file, the setting, the number.
- Never oversell. No adjectives that only praise. If a claim needs a qualifier, give the
  qualifier, not a hedge word.

### Procedures use Simplified Technical English (ASD-STE100 spirit)

In tutorials and how-to guides, every step:

- is one instruction, in the imperative ("Run", "Open", "Set"), ideally under 20 words
- puts a condition first ("If the build fails, run…")
- uses the same word for the same thing every time (do not switch between "unit", "family" and
  "household" for one concept)
- puts warnings before the step they apply to, as an admonition
- ends with what the reader should see, so they know it worked

### Words and patterns we do not use

These make text read as machine-written or as marketing. Do not use them:

- *delve, robust, seamless(ly), leverage, utilise, crucial, vital, pivotal, comprehensive,
  cutting-edge, state-of-the-art, powerful, elegant, game-changer, unlock, empower, journey,
  landscape, realm (except "auth realm"), tapestry, testament, myriad, plethora, navigate (except
  UI navigation), streamline, holistic (except the product's own sleep metric name),
  essential, first-class (except the quoted design principle), battle-tested, world-class*
- *simply, just, easily, obviously, of course, clearly, basically, actually, really, very*
- "It's worth noting that", "It's important to note", "Note that" at the start of a sentence
  (use a `:::note` admonition, or just say it)
- "In summary", "In conclusion", "To sum up", "Overall,", "Ultimately,"
- "Not just X, but Y", "It's not X — it's Y", "X isn't just Y", and other set-up/reveal pairs
- Rhetorical questions as section openers ("So what does this mean?")
- Triplets of adjectives or of parallel clauses used for rhythm
- "Let's", "Here's the thing", "Here's how", "The good news is"
- Em dashes as general-purpose punctuation. Use at most one pair per paragraph. Prefer a
  full stop, a colon, a comma or brackets.
- Emoji. Exclamation marks.
- Bold lead-ins on every bullet. Bold is for a term at the place it is defined, or a warning.

## Accuracy

- **Every technical claim must be true of the code on `main`.** Read the code before you
  write the claim. If you cannot verify a claim, do not write it. Leave it out, or raise it in
  the pull request.
- Prefer stable facts (what a module does, which setting controls what) over volatile ones
  (exact counts, line-level detail) unless the page is reference.
- Security wording must be exact. DossierMD encrypts data **on the server with keys the
  operator controls**. It is **not** end-to-end encrypted and **not** zero-knowledge. Never
  imply otherwise. Say what an attacker with a given access level can and cannot read.

## Public-safety rules (binding)

The site will be public when the source is published. Do not publish:

- audit reports, audit findings, and the IDs of findings, review rulings or remediation work
  packages
- anything that describes an unfixed, exploitable weakness, or that tells an attacker how to
  avoid detection (which reads a sensor misses, exact alert thresholds, which credential an
  alarm ignores). Design limits and deliberate trade-offs (for example "the operator can
  decrypt data because the server holds the keys") **are** published, honestly.
- compliance or legal working notes, licensing reviews, legal advice
- anything about how the project's hosted service is run: cloud providers and products,
  regions as infrastructure, hostnames, infrastructure-as-code, private networks, CI runner
  machines, staging, costs, promote/rollback runbooks, on-call
- real personal data, people's names, email addresses, secrets, tokens, internal URLs
- internal process artefacts: handover notes, working-state files, ledgers, PR-by-PR history,
  git commit hashes
- links into files that hold any of the above, or into files that are not in the public
  repository

`npm run check:prose` catches the mechanical cases (it holds the actual patterns). When in
doubt, leave it out and say so in the pull request.

## Links

- **Source code:** write `gh:` links. `[open_family_cipher](gh:app/security/boundary.py#open_family_cipher)`
  becomes a GitHub link at build time. A directory ends in `/`: `[app/rag/](gh:app/rag/)`.
  After the `#`, name the function, class, constant or setting the sentence is about, with the
  class in front when the name alone is not unique (`#FamilyCipher.encrypt`). For one place in a
  long function, add a colon and a piece of its code without spaces (`#_collect:meal-photos/`),
  which must occur there once. The build looks up the line, so never write a line number. `npm run check:links` fails on a missing path, a
  missing definition or a line number.
- **Other pages:** relative Markdown links with the file extension:
  `[encryption model](../security/encryption-model.md)`. The build fails on a broken one.
- **ADRs:** link as `[ADR-0004](/adr/0004-per-family-envelope-encryption)` using the record's file
  name without `.md`.
- **In-repo docs** (`SECURITY.md`, a folder's `README.md`): link with `gh:`, or explain the
  point on the page itself.

## Page format

- Front matter: `title`, `sidebar_label` (short), `sidebar_position`, `description` (one plain
  sentence, used for search and link previews).
- Start with one or two sentences that say what the page covers and who it is for. No "This
  page will…".
- Headings are sentence case ("Rotate the master key", not "Rotate The Master Key").
- Use admonitions for information the reader must not miss: `:::note`, `:::tip`, `:::warning`
  (risk of data loss or a broken install), `:::danger` (risk of losing data permanently or of
  exposing it). A title goes in brackets: `:::warning[The archive is not encrypted]`. The old
  form, `:::warning Title`, renders as plain text on this site, and `npm run check:prose`
  rejects it.
- Code blocks have a language: `bash`, `python`, `ts`, `kotlin`, `swift`, `yaml`, `ini`,
  `json`, `text`. Show the output a reader should see where it helps.
- `<Tabs>`/`<TabItem>` are available globally (for example Docker vs. native). Section index
  pages are generated; each folder's `_category_.json` `description` is the line shown on its
  card. Don't build pages out of cards.

## Diagrams

There are two kinds. Use Mermaid (fenced ```` ```mermaid ```` blocks) for structure, sequences
and life cycles. Use the diagram components in `src/components/diagram/` when the diagram shows
data tiers, what is encrypted, keys or trust boundaries; their `README.md` is the reference. In
those diagrams the meanings are fixed across the site: colour and a number for the tier, a closed
padlock and hatching for ciphertext, ochre for a key, a dashed outline for a boundary. Do not
give any of these a second meaning, and do not mix the two kinds in one diagram.

A component diagram keeps its full content as text in the page, so it reads the same with
scripts off, in search and to a screen reader. The labelled fact lists in its detail panels are
the one place a bold lead-in is allowed.

Interactive pages take their data from one source: the page's own Markdown, the code, or the
files a test already checks. Never copy a list into a component by hand.

Screenshots get numbered callouts (`src/components/annotated/`) only where a step asks the reader
to find a control. Name only controls that are visible in the image.

Rules for Mermaid:

- One idea per diagram. Up to about 12 nodes. Split anything bigger.
- Every diagram has a sentence before it saying what it shows, and the text around it carries
  the meaning too, so a screen-reader user loses nothing.
- Labels are short nouns. Put explanation in the prose, not the boxes.
- Use `flowchart LR`/`TB` for structure, `sequenceDiagram` for a request or key flow,
  `stateDiagram-v2` for life cycles, `erDiagram` for data relationships.
- Do not set colours or styles in the diagram; the theme handles light and dark mode. Two
  classes are the exception: `node:::focus` colours the one node a diagram explains (at most
  one per diagram), and `node:::never` marks something that must never happen (dashed clay).
- Keep diagrams narrow. One drawn wider than about 900px scrolls sideways rather than shrink its
  labels below 10.5px, so a long chain of steps goes `TB`, and a fan-out of many siblings goes `LR`.
- Quote labels that contain punctuation: `A["KMS sidecar (optional)"]`.

The C4 diagram on `explanation/architecture/c4-model` is drawn from `c4/model.mjs`. Change the
system's parts or relations there, never in the component. `npm run check:c4` compares the model
with `docker-compose.yml` and the source tree, and the build stops when they disagree.

## ADRs

Follow `docs/adr/_template.md` and `docs/adr/index.md`. A new ADR takes the next free number.
To record a decision that is already in the code:

- **Status:** Accepted (if it is in the code). Superseded by ADR-NNNN if a later ADR replaced it.
- **Date:** the date the decision was made, or the date the ADR is written when that is not
  known.
- Write the context as it was at the time, from the code and commit messages. Do not invent
  meetings, people or debates. "Options considered" lists the realistic alternatives and why the
  code's choice fits.
- End with a **Where it lives** section of `gh:` links to the code that implements it.

## Playground

The pages under `docs/playground/` are labs: components the reader operates. They sit outside
the four Diátaxis boxes, and each links to the explanation, guide or reference it supports.

- A lab runs in the reader's browser. No request, no storage, no third-party resource.
- A lab shows only what the code does. Import the real code where possible (`@/lib/...` is
  `web/src/lib`). Where a lab re-implements a rule, one fixture pins it against the real code
  from a test on each side.
- Build with the kit in `src/components/playground/kit/`, so the labs look and behave alike.
- A status carries a word and a glyph, never colour alone. Every control has a label, and
  every diagram or chart has a text alternative.
- The page's prose states the result of each experiment, so a reader who cannot run the lab
  loses nothing.
- `npm test` in `devdocs/` runs the labs' tests; the Python halves are
  `tests/test_devdocs_playground_*.py`.

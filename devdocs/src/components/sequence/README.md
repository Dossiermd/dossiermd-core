# Sequence diagrams

A sequence diagram in the site's diagram language (`../diagram/README.md`): participants as
lanes across the top, numbered messages between them, read top to bottom. Each message and note
is a selectable part whose text holds the real HTTP line, the headers that matter, a short body
and what the server did. Use it for a request flow a reader has to get exactly right; a simple
flow can stay a Mermaid `sequenceDiagram` (STYLE.md).

Examples: `docs/how-to/integrating/retry-writes-safely.mdx`, `read-long-lists.mdx` and
`connect-an-ai-assistant.md`.

## Use

The page must be MDX (a `.mdx` file, or a `.md` file with `mdx:` / `format: mdx` in its front
matter). Put a `<Sequence>` inside a `<Diagram>`, which owns the selection and **Show all**:

```mdx
import { Diagram } from "@site/src/components/diagram";
import { Sequence, Lane, Message, Note, Phase } from "@site/src/components/sequence";

<Diagram title="A retried write" caption="One sentence on what the diagram shows.">

<Sequence>

<Lane id="script" label="Your script" sub="personal access token" shape="actor" />
<Lane id="api" label="DossierMD API" shape="service" focus />

<Phase label="First attempt" />

<Message part="first" from="script" to="api" label="POST /api/v1/measurements" title="The script sends the reading">

Markdown: a sentence, then the request as a `text` code block and the body as `json`.

</Message>

<Note part="save" on="api" label="Saves the reading" title="The server saves the reading">

What the server does by itself, with a `gh:` link to the code.

</Note>

<Message part="answer" from="api" to="script" label="201 Created" response lost title="The answer is lost">

...

</Message>

</Sequence>

</Diagram>
```

| Element | Props | Notes |
| --- | --- | --- |
| `Lane` | `id`, `label`, `sub?`, `shape?`, `focus?` | Lanes first, left to right. `shape` and `focus` as on `Node` |
| `Message` | `part`, `from`, `to`, `label`, `title`, `response?`, `lost?` | `label` is drawn on the arrow: keep it short, HTTP-like. `title` heads the text |
| `Note` | `part`, `on`, `label`, `title?` | Work one participant does without sending anything |
| `Phase` | `label` | A named stretch: "Discovery", "First attempt" |

Messages are numbered in order. A message must go between two different lanes; for a lane's own
work use a `Note`. The component throws on an unknown lane id.

## What the marks mean

| You see | It means |
| --- | --- |
| Heavier line, filled arrowhead, filled number | A request |
| Lighter line, open arrowhead, outlined number | A response |
| A line that stops half way at a cut (two strokes), and a "lost" tag | Sent, never arrived |
| A box with a thick left edge on one lifeline | Work inside one participant |
| Teal number and arrow, panel behind the row | The selected message |

None of these uses a dashed line, hatching, a padlock or a tier colour: those keep their meanings
from the diagram language. Every meaning is also written out for screen readers ("Response 2 of
6, from DossierMD API to Your script, lost on the way").

## Accessibility and layout

- **Text equivalent.** The diagram is an ordered list of its messages. Every message's text is in
  the HTML; with scripting off all of it is shown under its message and the parts are plain text.
- **Keyboard.** After hydration each message and note is a button with `aria-expanded` and
  `aria-controls`. Tab, Enter, Space, the arrow keys, Home and End work as on every diagram.
- **Narrow.** Below 34rem of diagram width the lanes become a row of names and each message a
  numbered line that names who sends it to whom. Code blocks scroll inside themselves; the page
  never scrolls sideways.
- **Selecting never jumps.** The selected text opens under its message; the page scrolls by the
  height of the text that closed above it, so the message stays where it was on screen.
- **Light and dark, reduced motion, print** follow the diagram language's tokens and rules.

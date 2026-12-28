# The diagram language

React primitives for hand-made diagrams on the docs site. They give every such diagram one
visual vocabulary with fixed meanings, so a reader who has learnt it on one page can read
every other page. Mermaid stays the tool for ordinary flowcharts and sequence diagrams
(`devdocs/STYLE.md`); use these primitives when a diagram must show **what is encrypted, at
which tier, under which key, across which boundary**, or when its parts need explanatory text a
reader can select.

The flagship example is `docs/explanation/security/life-of-a-reading.mdx`. Read its source next
to this file.

## Before you start

- **The page must be `.mdx`.** The site reads `.md` as CommonMark (`markdown.format: "detect"`),
  so a `.md` page cannot `import` a component. Do not rename an existing `.md` page on your own:
  links to it include the extension.
- Import from the folder, never from a file inside it:

  ```mdx
  import { Diagram, Flow, Node, Arrow, Boundary, Datum, Key, Legend } from "@site/src/components/diagram";
  ```

- Put a sentence before every diagram saying what it shows, and keep the meaning in the prose
  too (STYLE.md). **The diagram is never the only place a fact lives.**
- Every claim in a diagram is a claim about the code. Read the code first (STYLE.md, Accuracy).

## The vocabulary

Each visual has one meaning, everywhere. Never use one for decoration or for anything else.

| You see | It means | Primitive |
| --- | --- | --- |
| Steel, with the number **0** | Tier 0, operational: stored in plaintext | `<Datum tier={0}>` |
| Teal, with the number **1** | Tier 1, medical: encrypted under the family's standard key | `<Datum tier={1}>` |
| Plum, with the number **2** | Tier 2, private: encrypted, and excluded from automated processing and outward sharing | `<Datum tier={2}>` |
| Closed padlock on a hatched chip | ciphertext at this point | `state="cipher"` |
| Open padlock on a plain chip | plaintext at this point | `state="plain"` |
| Ochre key | a key, in memory and usable | `<Key>` |
| Ochre key with a padlock, hatched | a key that exists here only wrapped (encrypted) | `<Key wrapped>` |
| Dashed outline | a network or trust boundary: a phone, a server, a container network | `<Boundary>` |
| Grey arrow | data moves this way | `<Arrow>` |
| Clay arrow with a cross | a path that must never happen | `<Arrow never>` |
| Teal-tinted node | the one thing the diagram is about (at most one per diagram) | `<Node focus>` |
| Teal ring, or a filled teal marker | the part currently selected | set by selection |

Rules that follow from the table:

- **Tier is a property of data, not of places.** Colour a chip (`Datum`), never a node. A node is
  a place where data is; its chips say what the data is there.
- **Hatching always means ciphertext**, for data and for keys alike. Plaintext is never hatched.
- **Meaning is never colour alone.** Tiers carry their number, states their padlock, and every
  chip writes its meaning out for screen readers ("value (Tier 1, medical, encrypted)").
- Tier definitions are `app/security/tiers.py`. A domain with no "Keep private" flag (for
  example measurements) has no Tier 2 data: do not draw any.
- In Mermaid, `:::never` is a *dashed* clay node. In this language dashes mean a boundary, so a
  never-path is a clay arrow with a cross instead. Do not mix the two in one diagram.

## Primitives

All props are typed in the source files; `npm run typecheck` catches a wrong one.

### `<Diagram>`: the plate

Every diagram sits in one. It is a titled `<figure>`, and it owns the selection for any
selectable parts inside it.

| Prop | Type | Notes |
| --- | --- | --- |
| `title` | string, required | Two to six words, shown as the figure title and used as its accessible name |
| `caption` | string | One or two plain sentences under the title |
| `defaultPart` | string | The part selected on load; defaults to the first `part` in the diagram |

Children are any of the primitives below, in reading order, usually: one `Flow`, `Grid` or
`Steps`, then `Details` (if parts are selectable), then `Legend`. When the diagram has
selectable parts, a **Show all** toggle appears after the page hydrates.

### `<Flow>`: a line of things

| Prop | Type | Default | Notes |
| --- | --- | --- | --- |
| `direction` | `"row"` \| `"column"` | `"row"` | |
| `collapse` | `"sm"` \| `"md"` \| `"lg"` \| `"never"` | `"md"` | A row turns vertical when the diagram is narrower than 480, 640 or 800px. `never` keeps it a row (the canvas scrolls sideways inside the plate) |

Children: `Node`, `Arrow`, `Stack`, `Boundary`. Put an `Arrow` between two things you want
connected; nothing is connected automatically. Nodes never shrink below their text: if a row
still does not fit after its `collapse` width, the canvas turns it vertical by itself. Check
your diagram at about 390px wide anyway.

### `<Node>`: a place or a thing

| Prop | Type | Notes |
| --- | --- | --- |
| `label` | string, required | A short noun: "API", "PostgreSQL", "Backup file" |
| `sub` | string | A second line: "api container", "personal access token" |
| `shape` | `"service"` \| `"store"` \| `"actor"` \| `"device"` \| `"file"` \| `"key"` \| `"network"` | Default `"service"`. Glyph and outline both change |
| `part` | string | Makes it selectable; pair with a `<Detail part=…>` |
| `focus` | boolean | The one thing the diagram explains |
| children | `Datum`, `Key` | Chips inside the node: what data is here, in which state |

Shapes: `service` a process or container (worker, API, sidecar); `store` a database, file store
or bucket (it has a lid); `actor` a person or a client program; `device` a phone or computer;
`file` a file that leaves the system (backup, archive, export; it has a folded corner);
`key` a key service or key material as a place (master key, KMS); `network` a hop on the wire.

```mdx
<Node shape="store" label="PostgreSQL" sub="measurements">
<Datum tier={1} state="cipher">value</Datum>
<Datum tier={0} state="plain">measured_at</Datum>
<Key wrapped>family key</Key>
</Node>
```

### `<Arrow>`

| Prop | Type | Notes |
| --- | --- | --- |
| `label` | string | What moves or how, in one to three words: "HTTPS", "wraps", "copies" |
| `never` | boolean | A path that must never happen: clay, with a cross. Add `"never"` to the legend |
| `part` | string | Makes the label a selectable pill. Needs a `label` |

An arrow points along its flow: right in a row, down in a column.

### `<Stack>`: several things in one position

A fan-in or fan-out: two clients sending to one API, or one database copied to three places.

| Prop | Type | Notes |
| --- | --- | --- |
| `label` | string | Optional small caption above the stack, also its group name for screen readers |

### `<Boundary>`: a dashed boundary

| Prop | Type | Notes |
| --- | --- | --- |
| `label` | string, required | Where this is: "Your server", "Phone", "ai_internal network" |
| `direction`, `collapse` | as `Flow` | Its children are laid out as a `Flow` |

Inside a `Flow`, a `Boundary` is one item. Inside `Steps`, it wraps a run of `Step`s (see below).
Boundaries can nest inside a `Flow`, but not inside `Steps`.

### `<Grid>`: cells

| Prop | Type | Default | Notes |
| --- | --- | --- | --- |
| `columns` | number | 3 | Drops to two columns under 640px, one under 480px |

Children are `Node`s; give them `part`s to make a selectable matrix.

### `<Datum>`: one piece of data

| Prop | Type | Notes |
| --- | --- | --- |
| `tier` | `0` \| `1` \| `2` | Omit only for something that is not family data (a TLS stream) |
| `state` | `"cipher"` \| `"plain"` | Omit if the state does not matter here |
| children | text | A short noun: "value", "note", "type, unit, time" |

Works inline in prose too: `the <Datum tier={0} state="plain">measured_at</Datum> column`.

### `<Key>`

| Prop | Type | Notes |
| --- | --- | --- |
| `wrapped` | boolean | The key exists here only wrapped (encrypted under another key) |
| children | text | "family key", "master key", "recovery key" |

### `<Legend>`

```mdx
<Legend />
<Legend only={["tier0", "tier1", "cipher", "plain", "boundary", "arrow"]} />
```

Entries, always in this order: `tier0`, `tier1`, `tier2`, `cipher`, `plain`, `key`, `wrapped`,
`boundary`, `arrow`, `never`. With no props it shows all but `never`. `only` hides entries the
diagram does not use; it never reorders or restyles them. Put it last inside the `Diagram`.

## The interactive pattern: parts and their text

A **part** is anything with a `part` prop: a `Node`, an `Arrow`'s label, a `Grid` cell or a
`Step`. One part is selected at a time and its text is shown; **Show all** lists every part's
text. Part names are plain ids (`"api"`, `"seal"`), unique within one `Diagram`.

### `<Details>` and `<Detail>`: text for a Flow or Grid

```mdx
<Diagram title="Who holds which key" caption="Select a part to read about it.">

<Flow>
<Node shape="service" label="API" part="api" />
<Arrow label="unwrap" part="unwrap" />
<Node shape="key" label="Key service" sub="kms container" part="kms" />
</Flow>

<Details>
<Detail part="api" title="API">

The API opens the family's keys from the grant in the request ...

</Detail>
<Detail part="unwrap" title="Unwrap request">

...

</Detail>
<Detail part="kms" title="Key service">

...

</Detail>
</Details>

<Legend only={["key", "boundary", "arrow"]} />

</Diagram>
```

`Detail` props: `part` (required, matches a part), `title` (required, the panel heading).
Its children are ordinary Markdown: paragraphs, lists, `gh:` links, inline code. Give every
part a `Detail`, and no `Detail` without a part.

### `<Steps>`, `<Step>` and `<Carries>`: a journey

A numbered sequence on a vertical spine. On a plate at least 44rem wide the text of the selected
step shows in a panel beside the spine; on a narrower one it opens under its step.

| `Step` prop | Type | Notes |
| --- | --- | --- |
| `part` | string, required | Unique within the diagram |
| `title` | string, required | What happens: "Sealed at the encryption boundary" |
| `where` | string | Where it happens, a short noun: "API container", "Backup file" |
| `shape` | as `Node` | The glyph in the step's marker |

A `Step`'s first child may be a `<Carries>` holding `Datum`/`Key` chips: the state of the data at
that step, drawn on the spine. Everything after it is the step's text. Wrap consecutive steps
in a `<Boundary label="…">` to draw a dashed boundary around them.

```mdx
<Diagram title="The life of a reading">

<Steps>

<Step part="phone" title="Entered on the phone" where="Phone" shape="device">

<Carries>
<Datum tier={1} state="plain">value and note</Datum>
</Carries>

The app sends the reading at once ...

</Step>

<Boundary label="Your server">

<Step part="api" title="Received by the API" where="API container" shape="service">

...

</Step>

</Boundary>

</Steps>

<Legend only={["tier0", "tier1", "cipher", "plain", "key", "boundary"]} />

</Diagram>
```

### `<Facts>`: the labelled facts of a part

Inside a `Detail` or `Step`, a list whose items each start with a bold label renders as a
two-column list:

```mdx
<Facts>

- **Plaintext:** the value and note, in memory until the request ends.
- **Ciphertext:** `value_ciphertext`, `notes_ciphertext`.
- **Key:** the family's standard key, from the grant in the request.
- **Code:** [`create_measurement`](gh:app/services/measurement.py#create_measurement)

</Facts>
```

For an encryption diagram, use these four labels in this order, so every page answers the same
questions the same way. This is the one place where bold lead-ins on every item are intended.

## Writing the MDX

- **Leave a blank line** after an opening tag and before a closing tag whenever Markdown sits
  inside it (`Step`, `Detail`, `Facts`). Without it MDX treats the text as inline JSX and
  Markdown (lists, links) does not render. Tags with only components inside (`Flow`, `Carries`,
  `Details`) need no blank lines.
- **`gh:` links work only in Markdown children**, not in props. `npm run check:links` checks them.
- **What survives into `llms.txt`:** the plugin drops every tag and every prop and keeps text
  children. So a `Detail`'s or `Step`'s text survives; `label`, `title`, `where` and `caption`
  do not, and chip text survives as bare words. Write each part's text so it reads on its own,
  naming the thing it describes in its first sentence.
- MDX treats `<` and `{` in running text as code. Put them in backticks: `` `family:<id>` ``.
- Keep labels short and plain (STYLE.md): nouns, sentence case, no full stops.

## Accessibility contract

Every primitive keeps these; check them when you change one.

- **A text equivalent in the HTML.** All text, including every part's detail, is in the
  server-rendered page. Search indexes it and screen readers reach it.
- **Without scripting, every detail is shown** (under its step, or listed under the diagram),
  and parts render as plain text, not dead buttons. The hiding of unselected details and the
  two-column `Steps` layout live under `@media (scripting: enabled)`.
- **Keyboard.** After hydration each part is a `<button>` with `aria-expanded` and
  `aria-controls` pointing at its text. Tab reaches every part; Enter or Space selects; the arrow
  keys move to the previous or next part and select it; Home and End go to the first and last.
  Focus shows a 2px teal ring; the selected part has a separate visual state.
- **Colour is never the only signal.** Tier number, padlock, hatching, glyph and screen-reader text
  carry every meaning. Glyphs are `aria-hidden`; their meaning is written out.
- **Reduced motion.** Transitions and the fade-in of a newly selected detail are off under
  `prefers-reduced-motion: reduce`.
- **Phone width.** Flows turn vertical, grids drop columns and `Steps` puts text under each step,
  by the plate's own width. Nothing makes the page scroll sideways.
- **Light and dark.** Colours are the `--dg-*` tokens in `tokens.module.css`, redefined for dark
  mode. Do not put a colour in a diagram; if you need a new meaning, add a token and a legend entry
  here first.
- Switching parts never moves the page on a wide plate: the detail panel keeps the height of
  its longest text.

## Do and don't

Do:

- one idea per diagram, up to about a dozen nodes or eight steps;
- a chip for each kind of data whose state changes along the path, and the same chip text at
  every step, so a reader can follow one chip down the spine;
- `focus` on at most one node;
- check the page at about 390px wide, in light and dark mode, and with the keyboard alone.

Don't:

- colour a node by tier, or use a tier colour, a padlock, hatching or a dashed line to mean
  anything else;
- draw Tier 2 for data that cannot be private, or a padlock where the code does not encrypt;
- put explanation in labels; it belongs in the part's text and in the prose around the diagram;
- add styles or colours inline, or new CSS outside this folder;
- link to code from a prop (it is not checked and does not render as a link).

## Files

| File | What it holds |
| --- | --- |
| `index.ts` | The public exports; import only from here |
| `Diagram.tsx` | `Diagram`, `Details`, `Detail`, `Facts` |
| `Flow.tsx` | `Flow`, `Stack`, `Boundary`, `Grid`, `Node`, `Arrow`, and the self-fitting canvas |
| `Chips.tsx` | `Datum`, `Key` |
| `Legend.tsx` | `Legend` |
| `Steps.tsx` | `Steps`, `Step`, `Carries` |
| `selection.tsx` | The selection model and keyboard handling |
| `glyphs.tsx` | The SVG glyphs |
| `tokens.module.css` | Colour tokens, light and dark |
| `diagram.module.css`, `steps.module.css` | Layout and styles |

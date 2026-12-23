---
title: "Write documentation"
sidebar_label: "Write docs"
sidebar_position: 8
description: "Add or change a page on this documentation site, check its links, and report a problem with a page."
---

# Write documentation

This site is a Docusaurus app in [devdocs/](gh:devdocs/). Use this guide to add or change a page,
preview it, and check it before you open a pull request. If a code change alters something a page
describes (a setting, a CLI flag, a data path, a security property), update that page in the same
pull request.

## Preview the site

1. Install the site's packages:

   ```bash
   cd devdocs
   npm ci
   ```

2. Start the dev server:

   ```bash
   npm run dev
   ```

   The site is on `http://localhost:7406` and reloads when you save a page. From the repository
   root, `npm run dev:devdocs` does the same.

Every merge to `main` rebuilds the site and publishes it at
[docs.dossiermd.com](https://docs.dossiermd.com) through the
[Docs site deploy](gh:.github/workflows/docs-pages.yml) workflow. There is one version for now,
and it follows `main`.

## Where a page goes

The site follows [Diátaxis](https://diataxis.fr/). Each page does one of four jobs, and each job
has a folder under `devdocs/docs/`:

| Folder | The reader is… | The page… |
| --- | --- | --- |
| `tutorials/` | learning by doing | leads them through one complete, safe exercise that works |
| `how-to/` | doing a real task | gives the steps to reach one goal |
| `reference/` | looking something up | describes settings, commands or formats completely and neutrally |
| `explanation/` | trying to understand | explains why: design, trade-offs, alternatives |

If a page starts doing two jobs, split it and link the two. Architecture decisions go in
`adr/`; see [Architecture decision records](/adr) for when to write one and how.

The sidebar is generated from the folders. Each folder's `_category_.json` sets its label and
order, and each page orders itself with `sidebar_position`.

The [HTTP API reference](/reference/api/dossiermd-api) is the exception. Its pages in
`reference/api/` are generated from `openapi.json` each time the site starts or builds, and are
not committed, so do not edit them. To change what an operation's page says:

- For a field or a description, change the endpoint or its Pydantic model, then regenerate
  `openapi.json`.
- For the notes under an operation, edit `devdocs/api/pat-v1.reviewed.json`.
- For a new operation, add a row to that file, and a page title to `TITLES` in
  [`devdocs/scripts/build-api-spec.mjs`](gh:devdocs/scripts/build-api-spec.mjs). The build
  stops until both exist.

[ADR-0058](/adr/0058-generated-api-reference-in-the-docs-site) explains how the reference is
built.

## Write a page

1. Create a `.md` file in the right folder. Use a short, lowercase file name with hyphens. The
   file name is the URL.

2. Start it with front matter:

   ```yaml
   ---
   title: "Rotate the master key"
   sidebar_label: "Rotate the master key"
   sidebar_position: 6
   description: "One plain sentence for search results and link previews."
   ---
   ```

3. Write the page in CommonMark. The site reads `.md` files as CommonMark and `.mdx` files as MDX,
   so a stray `<` or `{` in a `.md` page cannot break the build. These also work in `.md`:
   admonitions (`:::note`, `:::tip`, `:::info`, `:::warning`, `:::danger`), tables, and
   `mermaid` code blocks for diagrams. A new page that needs a React component is a `.mdx` file.
   An existing `.md` page that needs one keeps its name, so links to it still work, and opts in
   with this front matter:

   ```yaml
   mdx:
     format: mdx
   ```

   After that, a stray `<` or `{` in the page does break the build, so read the whole page once.

4. Link to the code with `gh:` links. A `gh:` path is relative to the repository root, and the
   build turns it into a GitHub link:

   ```md
   [open_family_cipher](gh:app/security/boundary.py#open_family_cipher)
   [the migrations folder](gh:migrations/versions/)
   ```

   After the `#`, name the function, class, constant or setting you mean, with its class in front
   when the name alone is not unique (`#FamilyCipher.encrypt`). The build looks up its line, so
   the link stays right when the code above it moves. Do not write a line number.

5. Link to other pages with relative paths that end in `.md`, for example
   `[encryption model](../security/encryption-model.md)`. Link to an ADR by its slug:
   `[ADR-0004](/adr/0004-per-family-envelope-encryption)`.

6. Check every `gh:` link:

   ```bash
   npm run check:links
   ```

   The script checks that each path exists and that each name is defined in that file. It
   prints `All N source links point at real files and definitions.` when they all do.

7. Build the site:

   ```bash
   npm run build
   ```

   The build fails on a broken link between pages or a broken Markdown link. The docs gate in CI
   runs the same build on every pull request that changes the docs.

## Pages that tests pin

Four sets of pages cannot drift from the code without a test failing:

- [Configuration settings](../../reference/configuration.md) is checked against the `Settings`
  class and the sidecars by [`tests/test_devdocs_config.py`](gh:tests/test_devdocs_config.py).
- [Operator command line](../../reference/cli.md) is checked against the argument parser by
  [`tests/test_devdocs_cli.py`](gh:tests/test_devdocs_cli.py).
- The commands, paths and settings in the tutorials are checked against the repository by
  [`tests/test_devdocs_tutorials.py`](gh:tests/test_devdocs_tutorials.py). The check is static:
  it does not run the commands.
- The [quick-start builder](../self-hosting/generate-configuration.mdx) is checked against the
  settings, the Compose file, the release workflow and the self-hosting guides by
  [`tests/test_devdocs_generator.py`](gh:tests/test_devdocs_generator.py).

A new setting, command flag or tutorial step changes its page in the same pull request. The
settings that are deliberately left out of the configuration page are listed, with the reason,
in the configuration test.

## "Checked against the code" stamps

A page may carry `verified: "YYYY-MM-DD"` in its front matter. The site shows it under the title
as "Checked against the code on …".

- Set or move the stamp only after you have re-read every factual claim on the page against the
  code on the default branch, and fixed or removed what no longer holds. The date is the day you
  checked.
- Do not move a stamp because a page was edited or reformatted, or because the code has
  probably not changed.
- If you change a stamped page's claims without checking the whole page again, delete the stamp.

`npm run check` fails on a stamp that is not a calendar date or is in the future. It also
lists the linked source files that changed after the stamp. Treat that list as the page's queue
for the next check.

## Style

The binding style guide is [devdocs/STYLE.md](gh:devdocs/STYLE.md). In short:

- Write plainly, like an engineer explaining the system to a colleague. Short sentences, active
  voice, British English. Name the function, the file or the setting.
- In tutorials and how-to guides, write each step as one imperative instruction, put conditions
  first, put warnings before the step they apply to, and end with what the reader should see.
- Do not oversell. Leave out praise words and filler; the style guide lists the words we do not
  use.
- Every technical claim must be true of the code. Read the code before you write the claim, and
  link to it. If you cannot check something, leave it out.
- Security wording must be exact. DossierMD encrypts data on the server with keys the operator
  controls. It is not end-to-end encrypted. Never imply otherwise.
- Diagrams show one idea each, with a sentence before them that says what they show. Most are
  Mermaid; do not set colours, the theme handles light and dark mode. A diagram about tiers,
  encryption, keys or boundaries uses the site's diagram components, which the style guide and
  [their README](gh:devdocs/src/components/diagram/README.md) describe.
- The site is public. Do not publish secrets, real personal data, internal URLs, or details of
  how a hosted service is run, and do not describe an unfixed security weakness. Design limits
  and deliberate trade-offs are published, honestly.

## Report a problem with a page

- To fix a page yourself, use the **Edit this page** link at the bottom of any page. It opens the
  page's source on GitHub.
- To report a problem without fixing it, open an issue on
  [GitHub](https://github.com/Dossiermd/dossiermd-core/issues). Give the page URL, what it says,
  and what the code does instead, with a link to the code if you can.

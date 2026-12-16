---
title: "ADR-0057: Use Docusaurus for the documentation site"
sidebar_label: "0057: Docusaurus for the docs site"
sidebar_position: 57
sidebar_custom_props:
  area: "Platform and architecture"
description: Why the DossierMD documentation site is built with Docusaurus 3 in its own devdocs/ directory, and which alternatives were rejected.
---

# ADR-0057: Use Docusaurus for the documentation site

- **Status:** Accepted
- **Date:** 2026-11-19
- **Deciders:** Project maintainers

## Context

DossierMD is preparing to accept contributions from outside the core team. It needs a
documentation site for three groups of readers: people who run DossierMD themselves,
people who want to check how it protects health data, and people who want to change the
code. Each of them should be able to find out how the system works and why it is built
that way.

The existing material is not in a state to publish as it is:

- **`docs/`** holds several hundred Markdown working documents (design specs, plans,
  UX specs) and a running ledger of deferred work. They are written for the core team,
  and much of it is internal working material that was never meant for publication.
- **The `CLAUDE.md` files** are the binding rules for each surface. They are accurate
  but dense, and written for an agent working in the repository.
- **The public API docs** at `/developers/docs` on the marketing site are hand-built
  React pages. They serve a different audience: people building
  on `/api/v1`, not people running or changing DossierMD.

The site needs to:

1. keep pages in Markdown in this repository, so docs change in the same pull request
   as the code they describe
2. handle a large, growing set of pages, with a sidebar, full-text search, and links
   that are checked at build time
3. support documentation versions per release, because self-hosters run older
   releases
4. fit the existing toolchain (Node, React, TypeScript) and supply-chain rules (locked
   dependencies, nothing fetched at runtime)
5. be well maintained, with a long support horizon

## Options considered

### Docusaurus (Meta)

A React static-site generator built for documentation. Pages are Markdown or MDX 3.
It has docs versioning, i18n, generated sidebars, edit-this-page links, and build
failure on broken links. Algolia DocSearch offers hosted search to qualifying documentation sites, and
there are local-search plugins for self-hosted builds. Jest, React Native, Redux and
Prettier, among many others, publish their documentation with it, and it has been in
active development since 2017. It runs on React, which this repository already uses.

Drawbacks: it adds a dependency tree of over a thousand packages, and its builds are
slower and its pages heavier than Starlight's. It uses its own webpack/Rspack pipeline
rather than the Vite setup the other frontends use, and its supported React range
limits how fast this site can follow the rest of the repository's React upgrades.

### Starlight (Astro)

A documentation theme for Astro. Its output is mostly static HTML with little
JavaScript, it builds quickly, and it ships Pagefind search with no external service.
It has strong accessibility defaults.

Drawbacks: it has no built-in docs versioning, which requirement 3 needs. Versioned
sites need community plugins or one deployment per version. Interactive components
need Astro's island model, which nothing else in this repository uses.

### Material for MkDocs (and its successor, Zensical)

A Python-based Markdown site generator. It was the most widely used option, and
Python is already the backend's language.

Drawbacks: Material for MkDocs reached end of support on 5 November 2026. Its
maintainers moved to Zensical, which is new and was still building out its plugin
ecosystem when this decision was made. Choosing either today means a migration soon,
or betting on a young tool.

### VitePress

A fast, Vite-based generator, used for the Vue and Vite documentation.

Drawbacks: it is built on Vue. Any interactive component on a docs page would be
written in a framework the project does not use anywhere else. Versioning would also
be manual.

### Extend the marketing site's hand-built docs

Add the new pages to the marketing site's React registry.

Drawbacks: each page is a React component, not Markdown, which raises the bar for
contributors. There is no search, versioning or link checking without building them
ourselves. It also ties this documentation to the marketing site's release cycle and
audience.

## Decision

We will build the documentation site with **Docusaurus 3**, in a new top-level
`devdocs/` directory. It installs independently with its own `package-lock.json`, like
`web/`, `admin/` and the marketing site. The site runs in docs-only mode, so the docs are the whole
site, and the blog plugin is off.

Docusaurus is the only option that meets every requirement with built-in features,
versioning in particular. It also stays in the React and TypeScript ecosystem the
project already works in.

The public API docs stay on the marketing site for now. Whether to move them here is
a separate decision.

## Consequences

- **Easier:** writing a page means adding a Markdown file. Broken internal links fail
  the build. Docs versions can be cut at release tags (`docusaurus docs:version`)
  when self-hosters need them.
- **A new dependency tree to maintain.** `devdocs/package-lock.json` needs the same
  patching as the other frontends. Dependabot watches it, with the `@docusaurus/*`
  packages grouped so they move together.
- **Not yet done:** a CI job that builds the site, hosting and deployment, and search.
- **Two React versions to track.** If the repository moves to a React release
  Docusaurus doesn't support yet, this site stays on the older React until Docusaurus
  catches up. It has no runtime connection to the app, so the lag is harmless.
- **Revisit if** Docusaurus's maintenance slows, or if docs versioning turns out to be
  unnecessary. In either case Starlight is the natural alternative, and the Markdown
  content carries over with small changes to front matter.

## Where it lives

- [devdocs/docusaurus.config.ts](gh:devdocs/docusaurus.config.ts): site configuration
  (docs-only mode, blog off, broken links fail the build)
- [devdocs/package.json](gh:devdocs/package.json): the pinned Docusaurus packages and
  the site's scripts
- [devdocs/sidebars.ts](gh:devdocs/sidebars.ts): the sidebar, generated from the folders
  under `devdocs/docs/`

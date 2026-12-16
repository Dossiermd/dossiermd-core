# shared/ — the @dossiermd/shared package (CLAUDE.md)

**`@dossiermd/shared`** — the canonical, app-agnostic UI primitives (button/card/input/label/badge/
section/table/tabs/switch/dialog/dropdown-menu) + the **Help Center**, shared by `web/`, the marketing site and
`viewer/` (and `admin/`, which uses only `brand/BrandMark`). `web/src/components/ui/*` + `web/src/help/*` are **thin re-export
shims** onto it (so web's 139+ import sites are untouched — one concept, one component). The Help
Center is decoupled from AppShell/api/AuthProvider into a chrome-agnostic `HelpCenterView` + a
`HelpChrome` context (`{isAuthenticated, onVoteArticle, appBaseUrl}`), so **ONE implementation**
serves the app (signed-in AppShell / signed-out standalone) AND the marketing site — add a help
article once, it appears everywhere. **Delivery is deliberately NOT a hoisted workspace** (a fresh
workspace resolve floats web's Cornerstone DICOM stack to a broken version): web/admin keep their
**pristine `node_modules`+lockfiles**, and `shared` is a **built-dist** package — each app's Vite
bundles the shared SOURCE (alias `@dossiermd/shared`→`../shared/src` + `resolve.dedupe` = a single
React/Router), while tsc type-checks against the compiled `shared/dist/*.d.ts` (tsconfig
`paths`→`../shared/dist`); that split gives one `@types/react` across apps without hoisting.
**Build `shared` before an app** (`npm run build:web` / `build:viewer` at the repo
root do this; CI has a "Build the shared package" step; Docker mounts `./shared` into the frontend
containers). **`viewer/` is the one consumer whose build output is COMMITTED**, so any edit to
`shared/src` also requires `npm run build:viewer` + committing `app/export/viewer_assets/` in the
same unit of work — see `viewer/CLAUDE.md`. Full detail in `shared/README.md`.

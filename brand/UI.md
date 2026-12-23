# DossierMD UI reference

For contributors building a screen on the web app, Android or iOS. It explains how the brand
becomes the product's design language: which tokens to use, how themes change them, which type
and icons each client uses, and how the logo sits in app chrome.

**This page is a reference, not a source.** The apps own these values:

- web: `web/src/index.css` and `web/tailwind.config.js`
- Android: `android/app/src/main/java/com/dossiermd/ui/theme/` (`Theme.kt`, `Dimens.kt`, `Type.kt`)
- iOS: `ios/DossierMD/UI/Theme.swift`

Nothing is generated from this page. `npm run test:brand` checks every token row below against
`web/src/index.css`, so a stale value fails CI instead of misleading you. If this page and the
code ever disagree, the code is right: fix the page.

## 1. Brand palette and UI tokens

The kit's palette (`tokens.json`, `tokens.css`) is the identity: the logo, marketing, store and
press artwork. Product screens use the **semantic UI tokens** instead, because those change with
light, dark, high contrast and the accent theme. Never hard-code a brand hex in a screen. The one
exception is the mark itself, and `BrandMark` already draws it.

| Brand colour | Hex | Nearest UI token | Notes |
| --- | --- | --- | --- |
| Teal | `#117067` | `--primary` (light) | `174 74% 25%` renders `#116F65`: the same teal within HSL rounding. In dark mode `--primary` lifts to a lighter teal. |
| Cream | `#F3EFE7` | `--background` (light) | The page. |
| Paper | `#FDFBF7` | `--card`, `--popover` (light) | Cards, menus and dialogs. |
| Ink | `#221F1A` | `--foreground` (light) | Renders `#23201B`. |
| Muted | `#6E695D` | `--muted-foreground` (light) | web uses 38 % lightness (`#696459`) so secondary labels clear 4.5:1 on `--muted` as well as on cards. |
| Border | `#E6E0D4` | `--border` (light) | Renders `#E6E1D5`. |
| Mint | `#A6D9CB` | none | The mark's folded corner only. `--accent` (`#E2EEEB`) is a much paler tint surface, not mint. |
| Sage, clay, ochre, plum, steel | see `tokens.json` | `--sage`, `--clay`, `--ochre`, `--plum`, `--steel` | The web tokens are darker than the brand hexes so they pass as text on cards; each has a `-tint` surface token. Use the brand hexes for fills and illustration. |

## 2. Core tokens (web)

Colour tokens are HSL triplets, read as `hsl(var(--token))`. In Tailwind they are the usual
utilities: `bg-background`, `text-foreground`, `bg-primary`, `text-muted-foreground`,
`border-border` and so on. Light values live in the top `:root` block of `web/src/index.css`, dark
values in its `.dark` block. A dash means dark mode does not override the value.

| Token | Light (`:root`) | Dark (`.dark`) | Use |
| --- | --- | --- | --- |
| `--background` | `40 33% 93%` | `30 21% 7%` | The page |
| `--foreground` | `38 13% 12%` | `40 41% 93%` | Body text |
| `--card` | `40 60% 98%` | `33 15% 12%` | Cards and raised surfaces |
| `--primary` | `174 74% 25%` | `169 53% 53%` | Primary buttons, links, selected state |
| `--primary-foreground` | `0 0% 100%` | `171 66% 8%` | Text and icons on `--primary` |
| `--accent` | `165 25% 91%` | `170 41% 15%` | Selected and hover tint surfaces |
| `--accent-foreground` | `174 74% 25%` | `169 53% 53%` | Text on `--accent` |
| `--muted` | `40 32% 89%` | `27 14% 16%` | Recessed surfaces: chips, segmented controls, table headers |
| `--muted-foreground` | `42 8% 38%` | `35 13% 64%` | Secondary text and labels |
| `--border` | `40 26% 87%` | `30 12% 19%` | Hairlines and dividers |
| `--radius` | `1.125rem` | — | Card radius (18 px). Tailwind `rounded-lg`; `rounded-md` is `--radius` − 5 px, `rounded-sm` − 8 px |
| `--teal-bright` | `173 72% 31%` | `168 62% 61%` | A brighter teal for data highlights such as the exercise load gauge |

The rest of the set (`--secondary`, `--destructive`, `--success`, `--input`, `--ring`,
`--sidebar`, `--ink-3`, the editorial tones and their tints, `--shadow-card`) sits in the same two
blocks, and their comments record the contrast each value was chosen to clear.

The logo has two variables of its own, read only by `BrandMark`'s `auto` variant:

- `--dm-mark-body` is unset in `:root` (so the mark falls back to teal `#117067`), `#FDFBF7` in
  `.dark`, and `currentcolor` in `.high-contrast`.
- `--dm-mark-highlight` is unset in `:root` (mint `#A6D9CB`) and `currentcolor` in
  `.high-contrast`.

### The same tokens on the other clients

- **Android** copies the values into the `Brand` object in `ui/theme/Theme.kt` with
  `Color.hsl(...)`, then maps them onto a Material 3 colour scheme (`dossierColorScheme`, which
  the home-screen widgets share). Radii are in `ui/theme/Dimens.kt` `Radius`: card 18 dp, control
  12 dp, sheet and dialog 24 dp, pill 999 dp.
- **iOS** copies them into the `Brand` enum in `UI/Theme.swift`. Views use the adaptive
  `Color.brand*` tokens (`brandPrimary`, `brandBackground`, `brandCard`, `brandMutedFg`, …), which
  resolve light, dark, accent and high contrast themselves. Cards use an 18 pt corner radius.
- `tests/test_phone_palette_twins.py` fails when either phone's value differs from the web's.
- On iPhone, filled buttons use `.buttonStyle(.brandProminent)`: the system style always draws a white label.
- **The operator console** keeps its own cooler palette, Inter and a 0.75 rem radius
  (`admin/src/index.css`). It is operator-only, not a patient surface, but its logo follows the
  rules in section 6.

## 3. Accent themes and high contrast

**Accent themes.** People choose an accent in Settings → Appearance. On web,
`providers/ThemeProvider.tsx` sets `data-accent` on `<html>` to `green`, `blue`, `violet`, `rose`
or `orange`; teal is the default and sets no attribute. An accent changes only `--primary`,
`--accent`, `--accent-foreground` and `--ring` (plus `--primary-foreground` for dark violet and
rose). Android's `Accent` enum (`accentColors` in `Theme.kt`) and iOS's `Accent` enum in
`Theme.swift` carry the same six hues.

**The mark never takes the accent.** `BrandMark` draws fixed brand colours. Its `auto` variant reads
`--dm-mark-body` and `--dm-mark-highlight`, never `--primary`, so a violet accent still shows a
teal logo.

**High contrast.** Settings → Appearance turns it on, and it stacks with light or dark.

- web adds `.high-contrast` to `<html>`. It sets text to black or white, `--muted-foreground` to
  20 % or 85 %, borders and inputs to 35 % or 70 %, and the focus ring to black or white. Primary
  takes the accent foreground, card shadows go, and focus rings thicken to 3 px.
- Android applies the same values in `dossierColorScheme(highContrast = true)` and exposes
  `LocalHighContrast` for the outlines that only appear in this mode.
- iOS applies them when the in-app switch is on **or** the system's Increase Contrast is on
  (`accessibilityContrast == .high`).
- On web (and the console and viewer), the logo switches to its single-colour `ink` form, drawn in the text colour beside it. Android and iOS keep the light/dark colourways in high contrast (tracked as an issue).

**Reduced motion.** `web/src/index.css` cuts every animation and transition to 0.01 ms under
`prefers-reduced-motion: reduce`. Keep any new motion inside that rule.

## 4. Type

**Hanken Grotesk** is the interface face and the wordmark (weight 600). **Newsreader** is the
display face for headings and editorial moments; the mark is drawn from its D. Use sentence case,
and keep Newsreader for headings rather than body text or labels.

| Client | UI face | Display face | Where the fonts come from |
| --- | --- | --- | --- |
| web | Hanken Grotesk (`font-sans`) | Newsreader (`font-serif`) | Self-hosted variable woff2 files in `web/public/fonts/`, declared in `web/src/fonts.css` (imported by `main.tsx`; `index.html` preloads the two latin files). Never Google Fonts: the app makes no third-party font requests. |
| admin | Inter | none | `admin/public/fonts/`, declared in `admin/src/index.css`. |
| viewer | System stack | System stack | The archive opens from `file://`, so no font files load. The stack names Hanken Grotesk and Newsreader first, so they appear only where they are installed. |
| Android | Hanken Grotesk | Newsreader (optical size pinned at 18) | Variable TTFs in `res/font/`, built into `DossierTypography` in `ui/theme/Type.kt`. |
| iOS | System (SF) with Dynamic Type | System serif via `Font.brandDisplay` | No brand fonts are bundled. |

The kit's own copies (`fonts/hanken-grotesk.ttf`, `fonts/newsreader.ttf`, `fonts/fonts.css`)
are for design tools, templates and the offline guide. Keep the OFL notices beside them.

## 5. Iconography

| Client | Icon set | How it is used |
| --- | --- | --- |
| web, shared, viewer, admin | [Lucide](https://lucide.dev) (`lucide-react`) | `import { Pill } from "lucide-react"` |
| Android | Material Icons, Outlined (`material-icons-extended`) | `Icons.Outlined.*`, and `Icons.AutoMirrored.Outlined.*` for icons that flip in right-to-left layouts |
| iOS | SF Symbols | `Image(systemName: …)` |

Every icon-only control needs an accessible name: `aria-label` on web, `contentDescription` on
Android, an accessibility label on iOS. An icon beside a text label is decorative and is hidden
(`aria-hidden`, or `contentDescription = null`). An icon never carries a status on its own: pair it
with words.

## 6. The logo in app chrome

Each client has **one** logo component. Never draw the mark any other way, and never edit the path
files: `scripts/build_brand.py` generates them from `brand/source/mark.svg`, and
`scripts/brand-assets.test.mjs` checks them.

| Client | Component | Call | Generated paths |
| --- | --- | --- | --- |
| web, admin, viewer | `shared/src/brand/BrandMark.tsx`, imported as `@dossiermd/shared/brand/BrandMark` | `<BrandMark boxed variant="auto" size={34} title={…} className={…} />` | `shared/src/brand/markPaths.ts` |
| Android | `ui/BrandMark.kt` | `BrandMark(height = 44.dp, variant = BrandMarkVariant.Auto, boxed = true, contentDescription = null)` | `ui/BrandMarkPaths.kt` |
| iOS | `UI/BrandMark.swift` | `BrandMark(height: 64, variant: .auto, boxed: true, accessibilityName: nil)` | `UI/BrandMarkPaths.swift` |

**`boxed` is the logo in the product**: the D centred in a rounded box, 53% of the box's height,
with corners of 29% of its width (`MARK_BOX`, generated). A boxed mark is a square, so the size you
pass is the box's side. Without `boxed` you get the bare D, which crops to the mark, so the size is
the mark's **height**; the product uses it only as artwork (the About page's book spine).

| Variant | Boxed: box / D / fold | Bare: body / fold | Use it for |
| --- | --- | --- | --- |
| `auto` (default) | Follows the theme | Follows the theme | Headers and sign-in. On web it is primary, reversed in `.dark`, and in `.high-contrast` a box in the text colour with the D in the page colour. On Android and iOS it is primary on a light background and reversed on a dark one. |
| `primary` | Teal `#117067` / paper `#FDFBF7` / mint `#A6D9CB` | Teal / mint | A light surface that does not follow the theme |
| `reversed` | Cream `#F3EFE7` / teal / mint | Paper / mint | A dark or teal surface |
| `ink` | Text colour, with the D cut out of the box | Text colour / text colour | Single-colour use |

On web, `auto` reads CSS variables: `--dm-mark-box`, `--dm-mark-box-body` and
`--dm-mark-box-highlight` for a boxed mark, `--dm-mark-body` and `--dm-mark-highlight` for a bare
one. `web/src/index.css` and `admin/src/index.css` set them for `.dark` (and web for
`.high-contrast`). The app-icon
[tile](logos/tile.svg), with its larger D, is a kit file only: the source of the favicons.

### Where it appears

| Surface | File | Form | Size |
| --- | --- | --- | --- |
| Web sidebar, expanded | `web/src/components/AppShell.tsx` (`Brand`) | Boxed D + the "Dossier**MD**" wordmark | 36 px |
| Web sidebar, collapsed | the same | Boxed D alone | 36 px |
| Web sign-in and account pages | `web/src/components/AuthLayout.tsx` | Stacked: boxed D above the "DossierMD" heading | 60 px |
| Web help centre header | `web/src/pages/HelpCenter.tsx` | Boxed D + wordmark | 32 px |
| Web public pages: intake form, shared report, shared document | `IntakeFillPage.tsx`, `ReportPage.tsx`, `SharedDocumentPage.tsx` in `web/src/pages/` | Boxed D + wordmark | 30 px |
| Operator console sidebar | `admin/src/components/AdminShell.tsx` | Boxed D beside "DossierMD" / "Operator console" | 32 px |
| Operator console sign-in | `admin/src/pages/LoginPage.tsx` | Boxed D above "Operator console" | 40 px |
| Archive viewer header | `viewer/src/shell/Shell.tsx` | Boxed D beside the family's name | 36 px |
| Android sign-in | `ui/AuthScreens.kt` (`LoginScreen`) | Boxed D beside "DossierMD", on the deep green cover | 40 dp |
| iOS sign-in | `App/AppRoot.swift` (`LoginScreen`) | Boxed D, reversed, beside "DossierMD" on the deep green cover | 40 pt |

Icons are files, not components. `build_brand.py` writes all of them, so never hand-edit one:

- the web and operator-console favicons and Apple touch icons (`public/`)
- the archive viewer's favicon: a `data:` URI in `viewer/index.html`, because an archive opened
  from `file://` has no other files to point at
- the iOS AppIcon
- the Android adaptive, themed and legacy launcher icons
- the Android notification icon `drawable/ic_stat_notify.xml` (the small mark, white)
- the Wear OS icon `wear/…/drawable/ic_dossiermd.xml`

### Rules

- **Never recolour the mark.** It does not take the accent, `--primary` or any tone. The only
  colour it borrows is the text colour, in `ink`.
- **Dark surface → reversed.** `auto` does this for you. A teal mark on the dark card is only
  2.76:1.
- **High contrast → one colour.** On web, `auto` does this through the theme variables. On Android
  and iOS, `Auto` resolves light and dark only; pass `Ink` where the mark must be a single colour.
- **Decorative beside a name.** Next to the wordmark, or inside a link or heading that already says
  "DossierMD", the mark carries no name: omit `title`, pass `contentDescription = null`, or leave
  out `accessibilityName`, so screen readers don't hear the name twice. Name it "DossierMD" only
  when it stands alone.
- **The boxed D in every header**, beside the wordmark or alone where there's no room for it, at
  the size the old letter box had. Never draw a bare D in a header.
- **24 px and up.** Don't render a box or a bare mark smaller than 24 px. A D drawn shorter than
  24 px uses the purpose-made small mark, and `BrandMark` switches on its own: a box under about
  45 px (whose D is 53% of it) and a bare mark under 24 px. The 16 px favicon and the notification
  icon carry the small mark too.
- **The wordmark in app chrome is live text**, not artwork: "Dossier" plus an "MD" span styled
  `text-primary`. Don't swap it for the wordmark image.

## 7. Accessibility rules

These come from the root `CLAUDE.md` and bind every client:

- Icon-only controls have an accessible name (`aria-label` / `contentDescription`).
- Images and avatars have `alt` text; every Radix dialog has a `DialogTitle`.
- Data charts expose a text alternative: web SVG charts set `role="img"` and an `aria-label`,
  Android `Canvas` charts set `Modifier.semantics { contentDescription = … }`. Purely decorative
  graphics, such as sparklines beside their own numbers, are hidden.
- Every chart labels both axes.
- Forms label their inputs through the shared `Field` / `DateField`.
- High contrast mode and `prefers-reduced-motion` keep working.
- Body text clears WCAG AA, 4.5:1; large text and meaningful graphics clear 3:1. The comments in
  `web/src/index.css` record the measured ratio behind each text token.
- Colour never carries meaning alone. On Android a tone is a fill or a glyph, never text: status
  words go in `StatusTag`.

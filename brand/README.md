# DossierMD brand kit

**The dossier D** is DossierMD's mark: the Newsreader serif D, with its own upper-left corner
folded into a dossier cover and highlighted in mint. It keeps the letter's curves and lower serif.
Around it sit the warm teal, paper surfaces, the Hanken Grotesk wordmark and Newsreader editorial
type. Every DossierMD surface uses this identity: the web app, the iOS and Android apps, the
operator console and the offline archive viewer.

Open [brand-guide.html](brand-guide.html) in a browser for the visual guide. It works offline as
long as the folder structure stays intact, because it loads its fonts and images from this folder.
The repository also keeps `DossierMD-media-pack.zip`, a generated copy of everything here, ready to
send.

## Start here

1. **Building an app screen?** Read [UI.md](UI.md). It covers the UI tokens, light, dark, accent and
   high-contrast themes, type, icons, and the one logo component on each client.
2. **Making marketing or store material?** Take finished artwork from [logos/](logos/),
   [social/](social/) and [templates/](templates/), and follow the rules in the
   [brand guide](brand-guide.html): clear space, minimum size, which colourway goes on which
   background, small sizes and misuse.
3. **Writing about DossierMD?** Use [PRESS.md](PRESS.md) for boilerplate, naming and accuracy notes,
   and share `DossierMD-media-pack.zip`.

## Find the right file

| Path | What's in it | Use it for |
| --- | --- | --- |
| [brand-guide.html](brand-guide.html) | The offline visual guide | Rules and previews of every asset |
| [UI.md](UI.md) | Contributor reference: tokens, themes, type, icons, the logo in app chrome | Building a screen |
| [PRESS.md](PRESS.md) | Boilerplate in three lengths, naming, accuracy notes | Writing about DossierMD |
| [source/](source/) | [mark.svg](source/mark.svg), the one editable source; [mark-small.svg](source/mark-small.svg), the purpose-made mark for 24 px and below; a [README](source/README.md) on how they are drawn | Changing the mark, then rebuilding |
| [logos/](logos/) | Horizontal lockup (`logo-*`) and stacked lockup (`logo-stacked-*`), both with the boxed D; the boxed D alone (`mark-boxed-*`), the bare mark (`mark-*`) and the wordmark (`wordmark-*`); each in primary, reversed and ink. Plus the app-icon [tile](logos/tile.svg). SVG plus transparent PNG at 4× | Marketing, press and documents |
| [app-icons/](app-icons/) | Square app artwork ([app-icon.svg](app-icons/app-icon.svg), iOS 1024, Play 512), Apple touch icon, favicons from 16 to 512 px plus `.ico` and `.svg`, the Android adaptive foreground and themed (monochrome) layers, the Android notification icon, and the launcher XML drawables | Store listings and platform icons |
| [social/](social/) | Open Graph image, square, story, banner and Play feature graphic; SVG and PNG | Link previews, posts and the Play listing |
| [templates/](templates/) | App Store 6.9" (1320 × 2868) and Play phone (1080 × 1920) screenshot frames; SVG and PNG | Store screenshots |
| [guide/](guide/) | Clear-space, minimum-size and misuse illustrations | The guide; slides that explain the rules |
| [tokens.json](tokens.json), [tokens.css](tokens.css) | The palette and type tokens | Design tools and marketing code |
| [fonts/](fonts/) | Hanken Grotesk and Newsreader (TTF), `fonts.css`, and their OFL notices | Design tools and the templates |
| [illustrations/](illustrations/) | An editorial illustration and its [provenance](illustrations/README.md) | Stories that need an expressive image |
| `DossierMD-media-pack.zip` | A deterministic zip of everything above | Sending the kit to someone |

Use SVG for scaling and print, and PNG where vector files aren't supported. The lettering in every
logo and graphic is outlined, so nobody needs the fonts installed to open them. Logo PNGs are
transparent and exported at four times the SVG's nominal size.

## Identity rules

- Write the name **DossierMD**, with no space and with the capital D, M and D. Never split the
  wordmark.
- **The logo is the boxed D**: the D centred in a rounded box, 53% of the box's height, with
  corners of 29% of its width, beside or above the wordmark. The bare D
  is for artwork and large display, never a header.
- Leave clear space of at least **one quarter of the box's width** around the boxed D or the
  complete logo (for the bare mark, a quarter of its width). Measure from the visible box, not the
  canvas padding.
- Show the boxed D and the bare mark at **24 px or larger**, and keep the wordmark legible at its
  final size.
- **A D drawn shorter than 24 px uses the small mark, and only there.** `source/mark-small.svg`
  thickens the bowl so its strokes survive at 16 px. It is built into `favicon.svg`,
  `favicon-16.png`, the 16 px frame of `favicon.ico` and `android-notification.svg`, and each
  client's `BrandMark` switches to it on its own, so a box under about 45 px draws it.
- Use the **primary** teal logo on paper or cream, the **reversed** logo on teal or another dark
  background, and the **ink** logo for single-colour reproduction.
- The horizontal lockup, the boxed D beside the wordmark, is the signature for headers. The
  stacked lockup suits centred, narrow layouts such as a sign-in page. The boxed D alone fills a
  compact square, such as a collapsed sidebar. The **tile** (the paper D, larger, on a teal rounded
  square) is the app-icon square and the favicons' source, not a product logo.
- Preserve the proportions, curved D, lower serif, open counter and folded cover corner. Don't
  stretch, rotate, recolour (including with an app accent colour), redraw or add shadows, and don't
  place the logo on busy imagery.
- Keep iOS and store icon artwork **square, opaque and unrounded**: the platform applies its own
  mask. Android adaptive foregrounds are separate transparent layers, with the mark inside the
  central safe circle.
- **Templates:** replace the outlined sample headline with your own words, set in the bundled
  Newsreader. Drop in only privacy-reviewed screen captures made from demo data, never a real
  person's record.
- Use the identity to refer accurately to DossierMD. Don't add red-cross emblems, certification
  seals or claims of clinical endorsement.

## Palette and type

| Role | Colour |
| --- | --- |
| Primary teal | `#117067` |
| Paper | `#FDFBF7` |
| Cream | `#F3EFE7` |
| Ink | `#221F1A` |
| Muted | `#6E695D` |
| Border | `#E6E0D4` |
| Mint | `#A6D9CB` |
| Sage | `#5F8A4F` |
| Clay | `#BB6A4C` |
| Steel | `#547290` |
| Plum | `#7E5F7B` |
| Ochre | `#B98D3F` |

**Hanken Grotesk** is the wordmark and interface face. **Newsreader** sets editorial headings, and
the mark is drawn from its D. Use ink for body copy, teal for emphasis and paper or cream for quiet
surfaces. Mint is the fold's highlight, not a text colour. The five accent tones support fills and
graphics; check contrast before using any of them for text, and never communicate a status through
colour alone. App screens use the semantic tokens in [UI.md](UI.md) rather than these hexes.

## Trademark

The repository's licence, PolyForm Shield 1.0.0, covers the software and its documentation, not the
brand. It grants no rights in the DossierMD name, the dossier D or the other marks and artwork in this
kit, which remain DossierMD's trademarks. You may use the marks and artwork to refer to DossierMD,
for example in an article or a link. Don't use them to name or brand a fork, a product or a service,
and don't change the artwork.

The fonts in `fonts/` are not covered by these rules: they stay under the SIL Open Font License 1.1.

Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core). See
`LICENSE` and `NOTICE` at the root of the repository.

## Rebuild and verify

Run these from the repository root. The builder needs **fontTools** and **Pillow** (the Python dev
extras) and **Sharp** from the web app's locked npm dependencies:

```bash
python -m pip install -e ".[dev]"
npm --prefix web ci
```

Regenerate the kit, install the platform copies and rebuild the zip:

```bash
python3 scripts/build_brand.py
```

Verify sizes, opacity, safe areas, the generated client copies, this kit's documents and the zip:

```bash
npm run test:brand
```

`scripts/build_brand.py` is the only builder. From `source/mark.svg` and `source/mark-small.svg` it
writes everything in `logos/`, `app-icons/`, `social/`, `templates/` and `guide/`. It also installs
the client copies: the favicons of every client with a `public/` folder, the iOS AppIcon, the Android launcher,
notification and Wear icons, the viewer's favicon, and the generated mark paths behind each
client's `BrandMark` component. Change the source or the builder, never a generated copy.

**When the mark itself changes**, two things outside the kit follow, each with its own CI gate:

```bash
npm run build:viewer                         # the archive viewer bundles BrandMark; commit app/export/viewer_assets/
cd android && ./gradlew :app:recordRoborazziDebug  # the sign-in screenshots show the mark; read the diff
```

The iOS sign-in screen and app icon change too, but can only be checked in Xcode.

This README, [UI.md](UI.md), [PRESS.md](PRESS.md) and [brand-guide.html](brand-guide.html) are
written by hand. After editing any of them, run the builder again so the zip picks up the change:
`npm run test:brand` fails while the zip is stale. Keep the bundled font licence notices with any
font files you redistribute.

The editorial illustration is AI-generated concept art, and the social graphics and templates are
branded compositions. None of them is evidence of an app screen, a patient's record or a medical
result. The illustration's prompt and provenance are in
[illustrations/README.md](illustrations/README.md); its PNG is maintained separately from the
deterministic vector exports. This kit doesn't announce release availability or supply a press
contact.

## Export references

The icon exports follow [Apple's asset-catalog guidance](https://developer.apple.com/documentation/xcode/configuring-your-app-icon), [Android adaptive icon guidance](https://developer.android.com/develop/ui/compose/system/icon_design_adaptive), [Google Play icon specifications](https://developer.android.com/distribute/google-play/resources/icon-design-specifications), and [Play feature graphic requirements](https://support.google.com/googleplay/android-developer/answer/9866151?hl=en). Store requirements change; check them before submitting a listing.

The fonts are unchanged copies of the product's vendored typefaces. Their upstream notices are [Hanken Grotesk's OFL](fonts/Hanken-Grotesk-OFL.txt) and [Newsreader's OFL](fonts/Newsreader-OFL.txt), copied unchanged into [fonts/](fonts/).

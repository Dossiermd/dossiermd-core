# Dossier D source

`mark.svg` is the one editable source of the DossierMD mark. Every logo, icon, social graphic and
the per-client mark code are generated from it by `scripts/build_brand.py`; never edit a generated
copy.

The monogram adapts the Newsreader D (weight 700, optical size 24). The bowl and lower serif keep
the editorial character; the upper-left corner of the stem folds into a dossier cover, highlighted
in mint. The full unchanged font and its OFL licence are bundled in `fonts/`.

The edited outer silhouette and open counter are separate, non-overlapping contours of the `body`
path: fill it with **even-odd** winding. The `highlight` path is the mint fold. It is an integral
corner of the silhouette, so the same mark works in a single colour.

## Small sizes

`mark-small.svg` is the purpose-made mark for marks drawn **below 24 px**: the 16 px favicon and the
Android status-bar icon (a 24 dp icon whose glyph is 20 dp). At 16 px the full mark's bowl
horizontals fall under one pixel and fade.
The small mark keeps the outer silhouette, the lower serif and the fold exactly; only the counter
is scaled vertically about the bowl's centre (`y′ = 50 + (y − 50) × 0.872`), which thickens the
top and bottom strokes from about 5.6 to 9 units on the 100 grid. Use the full mark everywhere
else, and never draw a mark in an interface below 24 px. A D in its box is drawn at 53% of the
box, so a box under about 45 px uses this mark; each client's `BrandMark` picks it on its own.

When this file changes, run `python3 scripts/build_brand.py`, then follow the "When the mark itself
changes" steps in `brand/README.md` (viewer dist, Android goldens).

Both files use absolute `M`, `L`, `H`, `V`, `Q` and `Z` commands only; the builder rejects any
other path command, so keep that subset when editing.

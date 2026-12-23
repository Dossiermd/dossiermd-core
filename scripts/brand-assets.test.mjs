import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

const root = fileURLToPath(new URL("../", import.meta.url));
const require = createRequire(new URL("../web/package.json", import.meta.url));
const sharp = require("sharp");
const read = (path) => readFile(`${root}${path}`);

// The source uses absolute M/L/H/V/Q/Z only (build_brand.py's parse_path rejects anything else).
const commands = (d) => [...d.matchAll(/([MLHVQZ])([^MLHVQZ]*)/g)]
  .map(([, command, args]) => [command, args.trim() ? args.trim().split(/[\s,]+/).map(Number) : []]);
const points = (d) => {
  let x = 0, y = 0;
  const out = [];
  for (const [command, args] of commands(d)) {
    if (command === "M" || command === "L") for (let i = 0; i < args.length; i += 2) out.push([x = args[i], y = args[i + 1]]);
    else if (command === "H") for (const value of args) out.push([x = value, y]);
    else if (command === "V") for (const value of args) out.push([x, y = value]);
    else if (command === "Q") for (let i = 0; i < args.length; i += 4) out.push([args[i], args[i + 1]], [x = args[i + 2], y = args[i + 3]]);
    else if (command !== "Z") throw new Error(`unsupported path command ${command}`);
  }
  return out;
};
const boundsOf = (ds) => {
  const all = ds.flatMap(points);
  const xs = all.map(([x]) => x), ys = all.map(([, y]) => y);
  return { minX: Math.min(...xs), minY: Math.min(...ys), maxX: Math.max(...xs), maxY: Math.max(...ys) };
};
const svgPaths = (value) => [...value.toString().matchAll(/<path\b([^>]*)>/g)]
  .map((match) => Object.fromEntries([...match[1].matchAll(/([\w:-]+)="([^"]*)"/g)].map((a) => [a[1], a[2]])));
// Body subpaths: [outer silhouette, counter].
const subpaths = (d) => d.split(/(?=M)/);

test("the canonical source is the dossier D", async () => {
  const source = svgPaths(await read("brand/source/mark.svg"));
  assert.deepEqual(source.map((path) => path.id), ["body", "highlight"]);
  assert.equal(source[0]["fill-rule"], "evenodd");
  assert.ok(source[0].d.startsWith("M38.382 18H46.485Q58.9 18 67.167 21.329"), "body must be the dossier D");
  assert.equal(source[1].d, "M23.243 33.139L38.382 18V28.139Q38.382 33.139 33.382 33.139Z");
});

test("the small mark keeps the silhouette and thickens the bowl", async () => {
  const full = svgPaths(await read("brand/source/mark.svg"));
  const small = svgPaths(await read("brand/source/mark-small.svg"));
  assert.deepEqual(small.map((path) => path.id), ["body", "highlight"]);
  assert.equal(small[0]["fill-rule"], "evenodd");
  assert.equal(subpaths(small[0].d)[0], subpaths(full[0].d)[0], "outer silhouette is unchanged");
  assert.equal(small[1].d, full[1].d, "the fold is unchanged");
  const before = boundsOf([subpaths(full[0].d)[1]]);
  const after = boundsOf([subpaths(small[0].d)[1]]);
  assert.equal(before.minY, 23.615);
  assert.equal(before.maxY, 76.385);
  assert.ok(after.minY >= 26.5, `counter top ${after.minY}`);
  assert.ok(after.maxY <= 73.5, `counter bottom ${after.maxY}`);
});

test("dossier D raster exports keep the counter open, lower join solid and mint fold intact", async () => {
  for (const [file, counter, stem] of [
    ["brand/logos/mark-primary.png", [0, 0, 0, 0], [17, 112, 103, 255]],
    ["brand/app-icons/app-icon-ios-1024.png", [17, 112, 103, 255], [253, 251, 247, 255]],
  ]) {
    const { data, info } = await sharp(await read(file)).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
    const pixel = (x, y) => {
      const offset = (Math.floor(y / 100 * info.height) * info.width + Math.floor(x / 100 * info.width)) * info.channels;
      return [...data.subarray(offset, offset + info.channels)];
    };
    assert.deepEqual(pixel(52, 50), counter, `${file} counter`);
    assert.deepEqual(pixel(30, 50), stem, `${file} stem`);
    assert.deepEqual(pixel(34, 79), stem, `${file} lower join`);
    assert.deepEqual(pixel(28, 30), [166, 217, 203, 255], `${file} mint fold`);
    assert.deepEqual(pixel(27, 22), counter, `${file} clipped upper corner`);
  }
});

test("iOS and store icons use full square opaque artwork at the declared sizes", async () => {
  const catalogPath = "ios/DossierMD/Resources/Assets.xcassets/AppIcon.appiconset/";
  const catalog = JSON.parse(await read(`${catalogPath}Contents.json`));
  assert.ok(catalog.images[0].filename, "iOS icon slot must reference an image");
  const appSettings = (await read("ios/project.yml")).toString().split("\n  DossierMD:")[1].split("\n  DossierMDWidgets:")[0];
  assert.match(appSettings, /ASSETCATALOG_COMPILER_APPICON_NAME: AppIcon/);
  for (const [path, size] of [
    [`${catalogPath}${catalog.images[0].filename}`, 1024],
    ["brand/app-icons/app-icon-ios-1024.png", 1024],
    ["brand/app-icons/app-icon-play-512.png", 512],
  ]) {
    const metadata = await sharp(await read(path)).metadata();
    assert.equal(metadata.width, size, path);
    assert.equal(metadata.height, size, path);
    assert.equal(metadata.space, "srgb", path);
    if (path.includes("play-512")) {
      assert.equal(metadata.channels, 4, "Play requires a 32-bit PNG");
      const pixels = await sharp(await read(path)).raw().toBuffer();
      for (let i = 3; i < pixels.length; i += 4) assert.equal(pixels[i], 255, "Play artwork must be opaque");
    } else {
      assert.equal(metadata.hasAlpha, false, `${path} must not have an alpha channel`);
    }
  }
  assert.deepEqual(await read(`${catalogPath}${catalog.images[0].filename}`),
    await read("brand/app-icons/app-icon-ios-1024.png"));
});

test("Android legacy icons match each density and have round alternatives", async () => {
  for (const [density, size] of Object.entries({ mdpi: 48, hdpi: 72, xhdpi: 96, xxhdpi: 144, xxxhdpi: 192 })) {
    const directory = `android/app/src/main/res/mipmap-${density}/`;
    for (const name of ["ic_launcher", "ic_launcher_round"]) {
      const metadata = await sharp(await read(`${directory}${name}.webp`)).metadata();
      assert.equal(metadata.width, size);
      assert.equal(metadata.height, size);
    }
    const { data, info } = await sharp(await read(`${directory}ic_launcher_round.webp`)).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
    assert.equal(data[3], 0, "round icon must have transparent corners");
    assert.equal(data[((size / 2) * size + size / 2) * info.channels + 3], 255);
  }
});

test("adaptive foreground fits the Android safe circle and themed icons use the same silhouette", async () => {
  const xml = await read("android/app/src/main/res/drawable/ic_launcher_foreground.xml");
  const mono = await read("android/app/src/main/res/drawable/ic_launcher_monochrome.xml");
  const wear = await read("android/wear/src/main/res/drawable/ic_dossiermd.xml");
  const paths = (value) => [...value.toString().matchAll(/android:pathData="([^"]+)"/g)].map((match) => match[1]);
  const sourcePaths = [...(await read("brand/source/mark.svg")).toString().matchAll(/ d="([^"]+)"/g)].map((match) => match[1]);
  assert.deepEqual(paths(xml), sourcePaths, "platform marks must derive from the vector source");
  assert.deepEqual(paths(xml), paths(mono), "themed icon must preserve the silhouette");
  assert.deepEqual(paths(xml), paths(wear), "Wear mark must match the phone mark");
  // The Wear icon is a plain 24dp drawable, not an adaptive one: the mark must fill most of it,
  // not shrink into the adaptive safe zone. Its extent comes from the source, not a constant.
  const attr = (name) => Number(wear.toString().match(new RegExp(`android:${name}="([^"]+)"`))?.[1] ?? 0);
  const scale = attr("scaleX") || 1;
  const { minX, minY, maxX, maxY } = boundsOf(sourcePaths);
  const left = (attr("translateX") + minX * scale) / attr("viewportWidth");
  const right = (attr("translateX") + maxX * scale) / attr("viewportWidth");
  const top = (attr("translateY") + minY * scale) / attr("viewportHeight");
  const bottom = (attr("translateY") + maxY * scale) / attr("viewportHeight");
  assert.ok(left >= 0 && right <= 1 && top >= 0 && bottom <= 1, "Wear mark must sit inside its viewport");
  assert.ok((right - left) * 24 >= 18, `Wear mark spans only ${((right - left) * 24).toFixed(1)}dp of 24dp`);
  for (const resource of ["ic_launcher.xml", "ic_launcher_round.xml"]) {
    assert.match((await read(`android/app/src/main/res/mipmap-anydpi/${resource}`)).toString(), /monochrome android:drawable="@drawable\/ic_launcher_monochrome"/);
  }
  const { data, info } = await sharp(await read("brand/app-icons/android-adaptive-foreground.png")).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
  for (let y = 0; y < info.height; y++) {
    for (let x = 0; x < info.width; x++) {
      if (data[(y * info.width + x) * info.channels + 3] > 8) {
        const radius = Math.hypot((x + 0.5) / info.width * 108 - 54, (y + 0.5) / info.height * 108 - 54);
        assert.ok(radius <= 33, `foreground outside safe circle at ${x},${y}`);
      }
    }
  }
});

// The clients that serve the brand icons from their own public/ folder (web, admin, ...).
const publicCopies = async (file) => {
  const found = [];
  for (const entry of await readdir(root, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    try {
      await read(`${entry.name}/public/${file}`);
      found.push(entry.name);
    } catch {
      // This directory serves no copy of the file.
    }
  }
  return found.sort();
};

test("web icon declarations resolve to the shared brand exports", async () => {
  const surfaces = await publicCopies("favicon.svg");
  assert.ok(surfaces.includes("web") && surfaces.includes("admin"), surfaces.join(", "));
  for (const surface of surfaces) {
    const html = (await read(`${surface}/index.html`)).toString();
    for (const file of ["favicon.svg", "favicon.ico", "apple-touch-icon.png"]) {
      assert.ok(html.includes(`href="/${file}"`), `${surface} must declare ${file}`);
      assert.deepEqual(await read(`${surface}/public/${file}`), await read(`brand/app-icons/${file}`));
    }
    const metadata = await sharp(await read(`${surface}/public/apple-touch-icon.png`)).metadata();
    assert.equal(metadata.width, 180);
  }
});

test("press graphics have the right dimensions and editable SVGs have no font or network dependency", async () => {
  for (const [name, width, height] of [
    ["og-image", 1200, 630], ["social-square", 1080, 1080],
    ["social-story", 1080, 1920], ["social-banner", 1500, 500],
    ["play-feature-graphic", 1024, 500],
  ]) {
    const metadata = await sharp(await read(`brand/social/${name}.png`)).metadata();
    assert.equal(metadata.width, width, name);
    assert.equal(metadata.height, height, name);
  }
  for (const surface of await publicCopies("og-image.png")) {
    assert.deepEqual(await read(`${surface}/public/og-image.png`), await read("brand/social/og-image.png"));
  }
  assert.equal((await sharp(await read("brand/social/play-feature-graphic.png")).metadata()).hasAlpha, false);
  for (const directory of ["brand/logos", "brand/social"]) {
    for (const file of await readdir(`${root}${directory}`)) {
      if (!file.endsWith(".svg")) continue;
      const svg = (await read(`${directory}/${file}`)).toString();
      assert.doesNotMatch(svg, /<text\b|<image\b|<script\b|@font-face|href=/, file);
      assert.match(svg, /viewBox=/);
    }
  }
});

const sourceDs = async (file = "brand/source/mark.svg") => svgPaths(await read(file));
const near = (a, b, label) => assert.ok(Math.abs(a - b) <= 0.0005, `${label}: ${a} vs ${b}`);

test("generated client copies of the mark match the source", async () => {
  const [body, highlight] = (await sourceDs()).map((path) => path.d);
  const { minX, minY, maxX, maxY } = boundsOf([body, highlight]);
  const ts = (await read("shared/src/brand/markPaths.ts")).toString();
  const kt = (await read("android/app/src/main/java/com/dossiermd/ui/BrandMarkPaths.kt")).toString();
  const swift = (await read("ios/DossierMD/UI/BrandMarkPaths.swift")).toString();
  for (const [file, value] of [["ts", ts], ["kotlin", kt], ["swift", swift]]) {
    assert.match(value, /^\/\/ GENERATED by scripts\/build_brand\.py from brand\/source\/mark\.svg/, `${file} header`);
  }
  assert.equal(ts.match(/export const MARK_BODY = "([^"]+)"/)[1], body);
  assert.equal(ts.match(/export const MARK_HIGHLIGHT = "([^"]+)"/)[1], highlight);
  const tsBounds = ts.match(/MARK_BOUNDS = \{ x: ([\d.]+), y: ([\d.]+), width: ([\d.]+), height: ([\d.]+) \}/).slice(1).map(Number);
  assert.equal(kt.match(/const val BODY = "([^"]+)"/)[1], body);
  assert.equal(kt.match(/const val HIGHLIGHT = "([^"]+)"/)[1], highlight);
  const ktBounds = ["MIN_X", "MIN_Y", "WIDTH", "HEIGHT"].map((name) => Number(kt.match(new RegExp(`const val ${name} = ([\\d.]+)f`))[1]));
  const swiftBounds = swift.match(/bounds = CGRect\(x: ([\d.]+), y: ([\d.]+), width: ([\d.]+), height: ([\d.]+)\)/).slice(1).map(Number);
  for (const bounds of [tsBounds, ktBounds, swiftBounds]) {
    [minX, minY, maxX - minX, maxY - minY].forEach((value, index) => near(bounds[index], value, `bounds[${index}]`));
  }
  // Swift has no SVG parser: its Path calls must retrace the source point for point.
  const swiftBlock = (name) => swift.split(`static func ${name}() -> Path {`)[1].split("return path")[0];
  const swiftPoints = (name) => [...swiftBlock(name).matchAll(/(move|addLine|addQuadCurve)\(to: CGPoint\(x: ([\d.]+), y: ([\d.]+)\)(?:, control: CGPoint\(x: ([\d.]+), y: ([\d.]+)\))?\)/g)]
    .flatMap(([, , x, y, cx, cy]) => (cx === undefined ? [[+x, +y]] : [[+cx, +cy], [+x, +y]]));
  const [smallBody] = (await sourceDs("brand/source/mark-small.svg")).map((path) => path.d);
  assert.equal(ts.match(/export const MARK_BODY_SMALL = "([^"]+)"/)[1], smallBody);
  assert.equal(kt.match(/const val BODY_SMALL = "([^"]+)"/)[1], smallBody);
  // The box geometry and the small-mark threshold are one set of numbers on all three clients.
  assert.match(ts, /MARK_BOX = \{ radius: 29, markHeight: 53 \}/);
  assert.match(ts, /SMALL_MARK_BELOW = 24;/);
  assert.match(kt, /BOX_RADIUS = 29f\n {4}const val BOX_MARK_HEIGHT = 53f/);
  assert.match(kt, /SMALL_MARK_BELOW = 24f/);
  assert.match(swift, /boxRadius: CGFloat = 29\n {4}static let boxMarkHeight: CGFloat = 53/);
  assert.match(swift, /smallMarkBelow: CGFloat = 24/);
  for (const [name, d] of [["body", body], ["highlight", highlight], ["bodySmall", smallBody]]) {
    const expected = points(d);
    const actual = swiftPoints(name);
    assert.equal(actual.length, expected.length, `swift ${name} point count`);
    actual.forEach(([x, y], index) => { near(x, expected[index][0], `${name} x${index}`); near(y, expected[index][1], `${name} y${index}`); });
    assert.equal((swiftBlock(name).match(/closeSubpath\(\)/g) ?? []).length, (d.match(/Z/g) ?? []).length, `swift ${name} subpaths`);
  }
  for (const [color, hex] of [["TEAL", "117067"], ["MINT", "A6D9CB"], ["PAPER", "FDFBF7"], ["CREAM", "F3EFE7"], ["INK", "221F1A"]]) {
    assert.match(kt, new RegExp(`const val ${color} = 0xFF${hex}`));
    assert.match(ts, new RegExp(`${color.toLowerCase()}: "#${hex}"`));
    const [r, g, b] = [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16));
    assert.match(swift, new RegExp(`static let ${color.toLowerCase()} = Color\\(\\.sRGB, red: ${r} / 255, green: ${g} / 255, blue: ${b} / 255\\)`));
  }
});

// The boxed D: the D 53 of its box's 100 units tall, centred, so a point on the mark's own grid
// lands at 50 + (p - 50) * 53/64 on the box's.
test("the boxed D draws the D inside its box, and ink knocks it out", async () => {
  const inBox = (p) => 50 + (p - 50) * 53 / 64;
  const teal = [17, 112, 103, 255], paper = [253, 251, 247, 255], mint = [166, 217, 203, 255];
  const cream = [243, 239, 231, 255], ink = [34, 31, 26, 255], clear = [0, 0, 0, 0];
  for (const [file, box, body, fold] of [
    ["brand/logos/mark-boxed-primary.png", teal, paper, mint],
    // Reversed is a cream box, as the old letter box was on dark surfaces.
    ["brand/logos/mark-boxed-reversed.png", cream, teal, mint],
    ["brand/logos/mark-boxed-ink.png", ink, clear, clear],
  ]) {
    const { data, info } = await sharp(await read(file)).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
    const pixel = (x, y) => {
      const offset = (Math.floor(y / 100 * info.height) * info.width + Math.floor(x / 100 * info.width)) * info.channels;
      return [...data.subarray(offset, offset + info.channels)];
    };
    assert.deepEqual(pixel(2, 2), clear, `${file} rounded corner`);
    assert.deepEqual(pixel(8, 50), box, `${file} box`);
    assert.deepEqual(pixel(inBox(30), 50), body, `${file} stem`);
    assert.deepEqual(pixel(inBox(52), 50), box, `${file} counter`);
    assert.deepEqual(pixel(inBox(28), inBox(30)), fold, `${file} fold`);
  }
  const lockup = await sharp(await read("brand/logos/logo-primary.png")).metadata();
  assert.equal(lockup.height, 400, "the lockup is one 100-unit box tall");
  assert.ok(lockup.width > 1500 && lockup.width < 1650, `lockup width ${lockup.width}`);
});

test("the notification icon is a white small-mark silhouette inside 20 of its 24 dp", async () => {
  const xml = (await read("android/app/src/main/res/drawable/ic_stat_notify.xml")).toString();
  const small = (await sourceDs("brand/source/mark-small.svg")).map((path) => path.d);
  assert.deepEqual([...xml.matchAll(/android:pathData="([^"]+)"/g)].map((m) => m[1]), small);
  assert.deepEqual([...new Set([...xml.matchAll(/android:fillColor="([^"]+)"/g)].map((m) => m[1]))], ["#FFFFFF"]);
  assert.match(xml, /android:width="24dp" android:height="24dp"/);
  const attr = (name) => Number(xml.match(new RegExp(`android:${name}="([^"]+)"`))[1]);
  const { minX, minY, maxX, maxY } = boundsOf(small);
  const span = Math.max(maxX - minX, maxY - minY) / attr("viewportWidth") * 24;
  assert.ok(span <= 20.01 && span >= 19.9, `notification mark spans ${span.toFixed(2)}dp`);
  assert.ok(attr("translateX") + minX >= 0 && attr("translateY") + minY >= 0);
});

test("the operator console declares and ships the brand icons", async () => {
  const html = (await read("admin/index.html")).toString();
  for (const file of ["favicon.svg", "favicon.ico", "apple-touch-icon.png"]) {
    assert.ok(html.includes(`href="/${file}"`), `admin must declare ${file}`);
    assert.deepEqual(await read(`admin/public/${file}`), await read(`brand/app-icons/${file}`));
  }
});

test("the archive viewer's favicon is a self-contained data URI of favicon.svg", async () => {
  const html = (await read("viewer/index.html")).toString();
  const links = [...html.matchAll(/<link rel="icon"[^>]*>/g)].map((m) => m[0]);
  assert.equal(links.length, 1, "exactly one icon link");
  const href = links[0].match(/href="data:image\/svg\+xml,([^"]+)"/)?.[1];
  assert.ok(href, "the icon must be a data: URI — the archive opens over file:// with no favicon file");
  assert.equal(decodeURIComponent(href), (await read("brand/app-icons/favicon.svg")).toString().trim());
});

test("dark and high-contrast themes set the mark's colour variables", async () => {
  const css = (await read("web/src/index.css")).toString();
  const block = (selector) => css.split(`\n  ${selector} {`)[1].split("\n  }")[0];
  assert.match(block(".dark"), /--dm-mark-body: #FDFBF7;/);
  assert.match(block(".high-contrast"), /--dm-mark-body: currentcolor;/);
  assert.match(block(".high-contrast"), /--dm-mark-highlight: currentcolor;/);
  // The boxed D: cream box + teal D on dark; a text-colour box with a page-colour D in high contrast.
  assert.match(block(".dark"), /--dm-mark-box: #F3EFE7;\n {4}--dm-mark-box-body: #117067;/);
  for (const selector of [".high-contrast", ".high-contrast.dark"]) {
    assert.match(block(selector), /--dm-mark-box: currentcolor;/, selector);
    assert.match(block(selector), /--dm-mark-box-body: hsl\(var\(--background\)\);/, selector);
    assert.match(block(selector), /--dm-mark-box-highlight: hsl\(var\(--background\)\);/, selector);
  }
});

test("the kit's lockups, templates and guide art exist at their sizes with no font or network dependency", async () => {
  for (const [file, width, height, opaque] of [
    ["logos/logo-stacked-primary.png", null, null, false],
    ["logos/logo-stacked-reversed.png", null, null, false],
    ["logos/logo-stacked-ink.png", null, null, false],
    ["logos/mark-boxed-primary.png", 400, 400, false],
    ["logos/mark-boxed-reversed.png", 400, 400, false],
    ["logos/mark-boxed-ink.png", 400, 400, false],
    ["logos/tile.png", 400, 400, false],
    ["logos/wordmark-reversed.png", 1288, 288, false],
    ["logos/wordmark-ink.png", 1288, 288, false],
    ["templates/app-store-6.9.png", 1320, 2868, true],
    ["templates/play-phone.png", 1080, 1920, true],
  ]) {
    const metadata = await sharp(await read(`brand/${file}`)).metadata();
    if (width) assert.deepEqual([metadata.width, metadata.height], [width, height], file);
    assert.equal(metadata.hasAlpha, !opaque, file);
  }
  for (const name of ["clear-space", "min-size", "misuse-stretch", "misuse-rotate", "misuse-recolour", "misuse-shadow", "misuse-busy", "misuse-split"]) {
    await read(`brand/guide/${name}.svg`);
  }
  for (const directory of ["brand/templates", "brand/guide"]) {
    for (const file of await readdir(`${root}${directory}`)) {
      if (!file.endsWith(".svg")) continue;
      const svg = (await read(`${directory}/${file}`)).toString();
      assert.doesNotMatch(svg, /<text\b|<image\b|<script\b|@font-face|href=/, file);
      assert.match(svg, /viewBox=/);
    }
  }
});

// brand/UI.md documents the apps' tokens; it is a reference, not their source. Every row shaped
// "| `--name` | `light` | `dark` |" must still match web/src/index.css (dark "—" = not overridden).
test("UI.md token values match web/src/index.css", async () => {
  const doc = (await read("brand/UI.md")).toString();
  const css = (await read("web/src/index.css")).toString();
  const block = (selector) => {
    const start = css.indexOf(`\n  ${selector} {`);
    assert.ok(start >= 0, `index.css has no ${selector} block`);
    return css.slice(start, css.indexOf("\n  }", start));
  };
  const light = block(":root");
  // The dark status inks share a block with the always-dark panels.
  const dark = block(".dark") + block(".dark, .ink-band");
  const rows = [...doc.matchAll(/^\| `(--[\w-]+)` \| `([^`]+)` \| (?:`([^`]+)`|—) \|/gm)];
  const names = rows.map(([, name]) => name);
  for (const name of ["--background", "--foreground", "--primary", "--primary-foreground", "--accent",
    "--accent-foreground", "--muted", "--muted-foreground", "--border", "--radius", "--teal-bright"]) {
    assert.ok(names.includes(name), `UI.md must document ${name}`);
  }
  for (const [, name, lightValue, darkValue] of rows) {
    assert.ok(light.includes(`${name}: ${lightValue};`), `${name}: ${lightValue}; is not in index.css :root`);
    if (darkValue !== undefined) {
      assert.ok(dark.includes(`${name}: ${darkValue};`), `${name}: ${darkValue}; is not in index.css .dark`);
    }
  }
});

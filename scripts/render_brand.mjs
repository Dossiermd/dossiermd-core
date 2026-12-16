// Used by build_brand.py. Sharp is resolved from web's existing locked deps.
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(new URL("../web/package.json", import.meta.url));
const sharp = require("sharp");
const root = fileURLToPath(new URL("../", import.meta.url));
const jobs = JSON.parse(await new Promise((resolve) => {
  let value = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => { value += chunk; });
  process.stdin.on("end", () => resolve(value));
}));

for (const job of jobs) {
  let output = sharp(await readFile(job.source), { density: 300 }).resize(job.width, job.height);
  output = job.opaque ? output.removeAlpha() : output.ensureAlpha();
  await output.withIccProfile("srgb").png().toFile(job.target);
}

// Legacy launcher rasters (pre-API-26 fallback) from the same square artwork.
const icon = await readFile(`${root}brand/app-icons/app-icon.svg`);
for (const [density, size] of Object.entries({ mdpi: 48, hdpi: 72, xhdpi: 96, xxhdpi: 144, xxxhdpi: 192 })) {
  const path = `${root}android/app/src/main/res/mipmap-${density}/`;
  await sharp(icon, { density: 300 }).resize(size, size).webp({ lossless: true }).toFile(`${path}ic_launcher.webp`);
  const mask = Buffer.from(`<svg width="${size}" height="${size}"><circle cx="${size / 2}" cy="${size / 2}" r="${size / 2}" fill="white"/></svg>`);
  await sharp(icon, { density: 300 }).resize(size, size).composite([{ input: mask, blend: "dest-in" }]).webp({ lossless: true }).toFile(`${path}ic_launcher_round.webp`);
}

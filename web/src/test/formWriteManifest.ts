import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import core from "@/lib/formWriteSites.json";

/** The create inventory: the public rows, plus the client extension's own rows
 *  (<extension>/web/formWriteSites.json) when one is built in (vitest.config.ts passes its root). */
type Manifest = typeof core;
type Overlay = Pick<Manifest, "operations" | "sites">;
const root = process.env.DM_CLIENT_EXTENSION_ROOT;
const overlayPath = root ? join(root, "web", "formWriteSites.json") : null;
const overlay: Overlay =
  overlayPath && existsSync(overlayPath)
    ? (JSON.parse(readFileSync(overlayPath, "utf8")) as Overlay)
    : { operations: [], sites: [] };

export const formWriteManifest: Manifest = {
  ...core,
  operations: [...core.operations, ...overlay.operations],
  sites: [...core.sites, ...overlay.sites],
};

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import core from "@/lib/formWriteSites.json";
import type { CoverageManifest } from "@/test/formWriteCoverage";

/** formWriteSites.json: the reviewed decisions about creates. Everything else the audit reads from the source.
 *  - operations: every POST route of the server (and the journal PUT) by mode, with its receipt kind,
 *    or the reason it keeps no receipt.
 *  - clientOnly: client methods whose path is not one server route, with the reason. A call sent from
 *    outside the client's API file is named file:function.
 *  - senders: where a client's form sends a create. `editor` and `presentation` name the declaration
 *    that submits and the one that shows a failure, when they are not the sender itself; `case` names
 *    the rendered retry test, when it is not the sender's own ID.
 *  - headless: creates with no form, by reason; the value names the helper that sends. */
type Sender = { editor?: string; presentation?: string; case?: string };
type FormWriteSites = {
  operations: Record<string, Record<string, string>>;
  clientOnly: Record<string, string>;
  senders: Record<string, Sender>;
  headless: Record<string, Record<string, string | null>>;
};

/** A bare name is a declaration in the site's own file. */
function declaration(site: string, name: string | null | undefined): string | undefined {
  if (!name || name.includes(":")) return name ?? undefined;
  const [platform, file] = site.split(":");
  return `decl:${platform}:${file}:${name}`;
}

export function expandManifest(sites: Partial<FormWriteSites>): CoverageManifest {
  return {
    operations: Object.entries(sites.operations ?? {}).flatMap(([mode, rows]) => Object.entries(rows).map(([route, value]) => {
      const [method, path] = route.split(" ");
      return { method, path, mode, [["form", "queue", "batch"].includes(mode) ? "kind" : "reason"]: value };
    })),
    clientOnly: sites.clientOnly ?? {},
    sites: [
      ...Object.entries(sites.senders ?? {}).map(([id, row]) => ({
        id, mode: "form", editor: declaration(id, row.editor), presentation: declaration(id, row.presentation), testCaseId: row.case ?? id,
      })),
      ...Object.entries(sites.headless ?? {}).flatMap(([reason, rows]) => Object.entries(rows).map(([id, editor]) => ({
        id, mode: "headless", reason, editor: declaration(id, editor),
      }))),
    ],
  };
}

// The client extension's own rows (<extension>/web/formWriteSites.json), when one is built in
// (vitest.config.ts passes its root).
const root = process.env.DM_CLIENT_EXTENSION_ROOT;
const overlayPath = root ? join(root, "web", "formWriteSites.json") : null;
const base = expandManifest(core);
const overlay = expandManifest(overlayPath && existsSync(overlayPath) ? JSON.parse(readFileSync(overlayPath, "utf8")) : {});

export const formWriteManifest: CoverageManifest = {
  operations: [...base.operations, ...overlay.operations],
  clientOnly: { ...base.clientOnly, ...overlay.clientOnly },
  sites: [...base.sites, ...overlay.sites],
};

// Written by scripts/c4-model-plugin.mjs from c4/model.mjs, docker-compose.yml and the source
// tree. scripts/c4-model.mjs builds it and lists the rules it is checked against.
declare module "@generated/dossiermd-c4/default/c4-model.json" {
  import type { Shape } from "@site/src/components/diagram";

  export interface C4Element {
    id: string;
    kind: "person" | "external" | "system" | "container" | "component";
    name: string;
    summary: string;
    /** A short, version-free description: "Python, FastAPI". */
    tech: string | null;
    shape: Shape;
    /** Off by default, or started only with a compose profile. */
    optional: boolean;
    /** How a person or outside system meets DossierMD; the label of its line on the context view. */
    context: string | null;
    code: { path: string; url: string }[];
    /** A page of this site, as a site path. */
    docs: string | null;
    /** Label and value pairs read from the code: image, networks, ports, versions, module counts. */
    facts: [string, string][];
    /** The view this element opens into. */
    opens?: "containers" | "components";
  }

  export interface C4Group {
    id: string;
    label: string | null;
    /** A Docker network: drawn as a dashed boundary. */
    boundary: boolean;
    nodes: string[];
  }

  export interface C4Row {
    id: string;
    label: string | null;
    kind: "zone" | "server";
    groups: C4Group[];
  }

  export interface C4Edge {
    from: string;
    to: string;
    label: string;
    optional: boolean;
    /** Data moves both ways (context view only). */
    both?: boolean;
  }

  export interface C4View {
    id: "context" | "containers" | "components";
    level: 1 | 2 | 3;
    name: string;
    about: string;
    rows: C4Row[];
    edges: C4Edge[];
  }

  const model: { elements: Record<string, C4Element>; views: C4View[] };
  export default model;
}

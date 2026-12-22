// Builds the C4 model for docs/explanation/architecture/c4-model.mdx and checks it against the
// repository. The same code runs in three places, so they cannot disagree:
//
//   scripts/check-c4.mjs         `npm run check:c4`: prints the problems, exits 1 on any
//   scripts/c4-model-plugin.mjs  the site build: stops on any problem, writes the model
//   src/components/c4/*.test.ts  proves each rule below fires
//
// The model has two halves. c4/model.mjs is written by hand: names, purposes, relations. The
// other half is read here from the code each time: which services compose runs, their images,
// ports, networks, profiles and volumes, the base image of each Dockerfile, the major versions
// in each client's package.json, and how many modules each backend component holds. Nothing
// read from the code is stored, so it cannot go stale.
//
// The hand-written half can go stale, so these rules tie it to the code. Each one is a
// `problems.push` below:
//
//   1. Every service in docker-compose.yml is a container in the model, and every container
//      that names a service names one that exists.
//   2. A relation between two compose services needs a network they share (or, with
//      `via: "volume"`, a named volume they share).
//   3. Every `depends_on` in compose has a relation, or a reason under `unmapped.dependsOn`.
//   4. Every `code` path exists, every `evidence` path exists and holds its text, and every
//      `docs` link points at a page of this site.
//   5. Every top-level directory of the repository, and every entry of app/, belongs to an
//      element or is listed under `unmapped` with a reason. A stale `unmapped` entry fails too.
//   6. Ids are unique, relations join known elements, and nothing sits on the diagram without
//      a relation.

import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import yaml from "js-yaml";
import { sourceUrl } from "../src/remark/sourceLinks.mjs";

const here = dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = join(here, "..", "..");
export const COMPOSE_FILE = "docker-compose.yml";

/** Directory names that are never part of the model: tool output and caches. */
const SKIP = new Set(["node_modules", "__pycache__", "build", "dist", "venv"]);

/**
 * The parts of the repository the model is checked against. Tests pass their own.
 * Paths are relative to the repository root and use "/"; a directory may end in "/".
 */
export function readRepo(root = REPO_ROOT) {
  const full = (path) => join(root, path.replace(/\/$/, ""));
  const isDir = (path) => existsSync(full(path)) && statSync(full(path)).isDirectory();
  const list = (dir) =>
    readdirSync(full(dir), { withFileTypes: true })
      .filter((e) => !e.name.startsWith(".") && !SKIP.has(e.name))
      .map((e) => (e.isDirectory() ? `${e.name}/` : e.name))
      .sort();
  const count = (path, suffix) => {
    if (!existsSync(full(path))) return 0;
    if (!isDir(path)) return path.endsWith(suffix) ? 1 : 0;
    let n = 0;
    for (const name of list(path)) n += count(`${path.replace(/\/$/, "")}/${name}`, suffix);
    return n;
  };
  // An extension tree (a top-level directory holding extension.env, absent from the public
  // repository) may excuse its own top-level directories in its c4-unmapped.json.
  const extension = list("").find((name) => name.endsWith("/") && existsSync(full(`${name}extension.env`)));
  const extensionUnmapped =
    extension && existsSync(full(`${extension}c4-unmapped.json`))
      ? JSON.parse(readFileSync(full(`${extension}c4-unmapped.json`), "utf8"))
      : {};
  return {
    extensionUnmapped,
    exists: (path) => existsSync(full(path)) && (!path.endsWith("/") || isDir(path)),
    read: (path) => readFileSync(full(path), "utf8"),
    list,
    count,
  };
}

const withoutDigest = (image) => image.replace(/@sha256:[0-9a-f]+$/, "");

/** The base image of a Dockerfile's last stage, without its digest. */
export function baseImage(dockerfile) {
  const from = [...dockerfile.matchAll(/^FROM\s+(\S+)/gim)].map((m) => m[1]);
  return from.length ? withoutDigest(from[from.length - 1]) : null;
}

/** What compose says about each service, in the shape the model needs. */
export function readCompose(text) {
  // js-yaml 4 builds plain data only; it has no tag that runs code.
  const doc = yaml.load(text);
  const networks = Object.entries(doc.networks ?? {}).map(([name, spec]) => ({
    name,
    internal: Boolean(spec?.internal),
  }));
  if (!networks.some((n) => n.name === "default")) networks.unshift({ name: "default", internal: false });
  const keys = (value) => (Array.isArray(value) ? value : Object.keys(value ?? {}));
  // Named volumes only: a bind mount ("./x:/y", "/tmp:/z") is not something two services share.
  const named = (list) =>
    (list ?? []).map((v) => (typeof v === "string" ? v.split(":")[0] : v.source)).filter((v) => v && !/^[./~]/.test(v));
  const services = Object.entries(doc.services ?? {}).map(([name, own]) => {
    // `extends: {service}` in the same file: compose takes the base's settings, merging the
    // lists, and the service's own values win.
    const base = own.extends ? doc.services[own.extends.service ?? own.extends] ?? {} : {};
    const spec = { ...base, ...own };
    const build = typeof spec.build === "string" ? { context: spec.build } : spec.build;
    return {
      name,
      image: spec.image ? withoutDigest(spec.image) : null,
      dockerfile: build ? join(build.context ?? ".", build.dockerfile ?? "Dockerfile").replace(/\\/g, "/") : null,
      networks: spec.networks ? keys(spec.networks) : ["default"],
      dependsOn: [...new Set([...keys(base.depends_on), ...keys(own.depends_on)])],
      profiles: spec.profiles ?? [],
      ports: (spec.ports ?? []).map(String),
      volumes: [...new Set([...named(base.volumes), ...named(own.volumes)])],
    };
  });
  return { services, networks };
}

function majorVersions(repo, spec, problems, id) {
  if (!repo.exists(spec.packageJson)) {
    problems.push(`${id}: versions.packageJson ${spec.packageJson} does not exist`);
    return [];
  }
  const pkg = JSON.parse(repo.read(spec.packageJson));
  const all = { ...pkg.devDependencies, ...pkg.dependencies };
  const out = [];
  for (const dep of spec.deps) {
    const major = all[dep]?.match(/\d+/)?.[0];
    if (!major) problems.push(`${id}: ${spec.packageJson} has no dependency "${dep}"`);
    else out.push(`${dep} ${major}`);
  }
  return out;
}

/** "/explanation/x#y" -> true if a page of this site has that path. Anchors are left to the build. */
function docsPageExists(repo, link) {
  const path = link.split("#")[0].replace(/^\//, "").replace(/\/$/, "");
  return [".md", ".mdx", "/index.md", "/index.mdx"].some((end) => repo.exists(`devdocs/docs/${path}${end}`));
}

const covers = (codePath, entry) =>
  codePath === entry || codePath.startsWith(entry.endsWith("/") ? entry : `${entry}/`) || (codePath.endsWith("/") && entry.startsWith(codePath));

/**
 * Join the hand-written model with the repository.
 * Returns the model the page draws, and every way the two disagree.
 */
export function resolveC4(source, repo) {
  const problems = [];
  const compose = readCompose(repo.read(COMPOSE_FILE));
  const serviceByName = new Map(compose.services.map((s) => [s.name, s]));
  const networkByName = new Map(compose.networks.map((n) => [n.name, n]));

  const elements = {};
  const add = (kind, item, extra = {}) => {
    if (elements[item.id] || item.id === source.system.id) problems.push(`duplicate id "${item.id}"`);
    elements[item.id] = {
      id: item.id,
      kind,
      name: item.name,
      summary: item.summary,
      tech: item.tech ?? null,
      shape: item.shape ?? (kind === "person" ? "actor" : kind === "external" ? "network" : "service"),
      optional: Boolean(item.optional),
      context: item.context ?? null,
      code: (item.code ?? []).map((path) => ({ path, url: sourceUrl(`gh:${path}`) })),
      docs: item.docs ?? null,
      facts: [],
      ...extra,
    };
    return elements[item.id];
  };

  elements[source.system.id] = {
    id: source.system.id,
    kind: "system",
    name: source.system.name,
    summary: source.system.summary,
    tech: null,
    shape: "service",
    optional: false,
    context: null,
    code: [],
    docs: source.system.docs,
    facts: [],
    opens: "containers",
  };
  for (const p of source.people) add("person", p);
  for (const x of source.externals) add("external", x);

  // Rule 1: compose services and containers, one to one.
  const claimed = new Map();
  for (const c of source.containers) {
    const el = add("container", c, { zone: c.zone ?? "server", service: c.compose ?? null, network: null });
    if (c.components) el.opens = "components";
    if (c.versions) {
      const versions = majorVersions(repo, c.versions, problems, c.id);
      if (versions.length) el.facts.push(["Versions", versions.join(", ")]);
    }
    if (!c.compose) continue;
    const service = serviceByName.get(c.compose);
    if (!service) {
      problems.push(`${c.id}: compose service "${c.compose}" is not in ${COMPOSE_FILE}`);
      continue;
    }
    if (claimed.has(c.compose)) problems.push(`compose service "${c.compose}" is claimed by both ${claimed.get(c.compose)} and ${c.id}`);
    claimed.set(c.compose, c.id);

    el.facts.push(["Compose service", service.name]);
    if (service.image) el.facts.push(["Image", service.image]);
    if (service.dockerfile) {
      const base = repo.exists(service.dockerfile) ? baseImage(repo.read(service.dockerfile)) : null;
      el.facts.push(["Built from", base ? `${service.dockerfile}, on ${base}` : service.dockerfile]);
    }
    el.facts.push([
      "Networks",
      service.networks.map((n) => (networkByName.get(n)?.internal ? `${n} (no internet)` : n)).join(", "),
    ]);
    if (service.ports.length) el.facts.push(["Published by the compose file", service.ports.join(", ")]);
    if (service.profiles.length) {
      el.optional = true;
      el.facts.push(["Starts only with", `--profile ${service.profiles.join(", ")}`]);
    }
    // A service that can reach the default network is drawn there; any other, on its first network.
    el.network = service.networks.includes("default") ? "default" : service.networks[0];
  }
  for (const service of compose.services) {
    if (!claimed.has(service.name)) {
      problems.push(
        `compose service "${service.name}" is not in the C4 model: add a container with compose: "${service.name}" to devdocs/c4/model.mjs`,
      );
    }
  }

  const parents = source.containers.filter((c) => c.components).map((c) => c.id);
  for (const c of source.components) {
    const el = add("component", c, { layer: c.layer ?? 0 });
    const modules = (c.code ?? []).reduce((n, path) => n + repo.count(path, ".py"), 0);
    if (modules) el.facts.push(["Python modules", String(modules)]);
  }
  if (source.components.length && parents.length !== 1) {
    problems.push(`components need exactly one container with components: true (found ${parents.length})`);
  }

  // Rule 4: paths, evidence and docs links.
  const written = [...source.people, ...source.externals, ...source.containers, ...source.components];
  for (const item of written) {
    for (const path of item.code ?? []) {
      if (!repo.exists(path)) problems.push(`${item.id}: code path ${path} does not exist`);
    }
    for (const entry of item.evidence ?? []) {
      const [path, text] = entry.split("::");
      if (!repo.exists(path)) problems.push(`${item.id}: evidence path ${path} does not exist`);
      else if (text && !repo.read(path).includes(text)) {
        problems.push(`${item.id}: ${path} no longer contains "${text}", which the model cites as evidence`);
      }
    }
    // A compose service is its own evidence: rule 1 fails when it goes away.
    if (!(item.code?.length || item.evidence?.length || item.compose)) {
      problems.push(`${item.id}: needs a code path or an evidence entry, so the check can tell when it goes away`);
    }
    if (item.docs && !docsPageExists(repo, item.docs)) problems.push(`${item.id}: docs link ${item.docs} is not a page of this site`);
  }

  // Rules 2, 3 and 6: relations.
  const seen = new Set();
  const connected = new Set();
  const relations = [];
  for (const r of source.relations) {
    const [a, b] = [elements[r.from], elements[r.to]];
    if (!a || !b) {
      problems.push(`relation ${r.from} -> ${r.to}: unknown id "${a ? r.to : r.from}"`);
      continue;
    }
    const key = `${r.from}>${r.to}`;
    if (seen.has(key)) problems.push(`relation ${key} is listed twice`);
    seen.add(key);
    connected.add(r.from).add(r.to);
    const [sa, sb] = [serviceByName.get(a.service), serviceByName.get(b.service)];
    if (sa && sb) {
      const field = r.via === "volume" ? "volumes" : "networks";
      if (!sa[field].some((n) => sb[field].includes(n))) {
        problems.push(
          `relation ${key}: compose services "${sa.name}" and "${sb.name}" share no ${r.via === "volume" ? "named volume" : "network"}, so this cannot happen`,
        );
      }
    }
    relations.push({ from: r.from, to: r.to, label: r.label, optional: a.optional || b.optional });
  }
  for (const service of compose.services) {
    for (const dep of service.dependsOn) {
      const [from, to] = [claimed.get(service.name), claimed.get(dep)];
      if (!from || !to) continue;
      const pair = `${service.name}>${dep}`;
      if (!seen.has(`${from}>${to}`) && !source.unmapped.dependsOn?.[pair]) {
        problems.push(
          `compose says "${service.name}" depends on "${dep}", but the model has no relation ${from} -> ${to} (add one, or a reason under unmapped.dependsOn["${pair}"])`,
        );
      }
    }
  }
  for (const pair of Object.keys(source.unmapped.dependsOn ?? {})) {
    const [name, dep] = pair.split(">");
    if (!serviceByName.get(name)?.dependsOn.includes(dep)) problems.push(`unmapped.dependsOn["${pair}"] is stale: compose has no such dependency`);
  }
  for (const item of written) {
    if (!connected.has(item.id)) problems.push(`${item.id}: has no relation, so it would sit on the diagram unconnected`);
  }

  // Rule 5: every top-level directory and every entry of app/ is placed or excused.
  const allCode = written.flatMap((item) => item.code ?? []);
  const coverage = [
    ["root", "", repo.list("").filter((name) => name.endsWith("/"))],
    ["app", "app/", repo.list("app")],
  ];
  for (const [key, prefix, entries] of coverage) {
    const excused = { ...(source.unmapped[key] ?? {}), ...(repo.extensionUnmapped?.[key] ?? {}) };
    const names = new Set(entries.map((e) => e.replace(/\/$/, "")));
    for (const entry of entries) {
      const name = entry.replace(/\/$/, "");
      const path = `${prefix}${entry}`;
      // Inside app/, the container's own "app/" does not count: a component must name the entry.
      const placed = allCode.some((code) => (key === "app" ? code !== "app/" && covers(code, path) : covers(code, path)));
      if (placed && name in excused) problems.push(`unmapped.${key}["${name}"] is stale: ${path} now belongs to an element`);
      if (!placed && !(name in excused)) {
        problems.push(
          `${path} is not in the C4 model: add it to an element's code in devdocs/c4/model.mjs, or to unmapped.${key} with a reason`,
        );
      }
    }
    for (const name of Object.keys(excused)) {
      if (!names.has(name)) problems.push(`unmapped.${key}["${name}"] is stale: ${prefix}${name} no longer exists`);
    }
  }

  return { model: { elements, views: buildViews(source, elements, relations, compose) }, problems };
}

/** The three diagrams: which elements each one shows, in which rows, and which relations. */
function buildViews(source, elements, relations, compose) {
  const all = Object.values(elements);
  const ids = (list) => list.map((e) => e.id);
  const containers = all.filter((e) => e.kind === "container");
  const isOutside = (e) => e.kind === "person" || e.kind === "external";
  const between = (shown) => relations.filter((r) => shown.has(r.from) && shown.has(r.to));

  // An outside system that only calls in sits with the people; one the system calls sits below.
  const callsIn = (e) => relations.some((r) => r.from === e.id) && !relations.some((r) => r.to === e.id);
  const above = all.filter((e) => e.kind === "person" || (e.kind === "external" && callsIn(e)));
  const below = all.filter((e) => e.kind === "external" && !callsIn(e));
  const zone = (id, label, list) => ({ id, label, kind: "zone", groups: [{ id, label: null, boundary: false, nodes: ids(list) }] });

  // 1. Context: the system as one box. A line exists when any container has that relation.
  const contextEdges = new Map();
  for (const r of relations) {
    const [a, b] = [elements[r.from], elements[r.to]];
    if (isOutside(a) === isOutside(b)) continue;
    if (a.kind === "component" || b.kind === "component") continue;
    const outside = isOutside(a) ? a : b;
    const edge = contextEdges.get(outside.id) ?? { out: false, in: false };
    if (isOutside(a)) edge.in = true;
    else edge.out = true;
    contextEdges.set(outside.id, edge);
  }
  const system = source.system.id;
  const context = {
    id: "context",
    level: 1,
    name: "System context",
    about: "DossierMD as one box, with the people who use it and the outside systems it can reach.",
    rows: [
      zone("people", "People and outside clients", above),
      { id: "system", label: null, kind: "zone", groups: [{ id: "system", label: null, boundary: false, nodes: [system] }] },
      zone("outside", "Outside systems", below),
    ],
    edges: [...contextEdges].map(([id, dir]) => ({
      from: dir.in ? id : system,
      to: dir.in ? system : id,
      both: dir.in && dir.out,
      label: elements[id].context ?? "",
      optional: elements[id].optional,
    })),
  };

  // 2. Containers: the server's containers sit inside the Docker network compose puts them on.
  const onServer = containers.filter((e) => e.zone === "server");
  const networks = compose.networks.filter((n) => onServer.some((e) => e.network === n.name));
  const shownInContainers = new Set(ids([...above, ...below, ...containers]));
  const containerView = {
    id: "containers",
    level: 2,
    name: "Containers",
    about: "The apps and processes that make up a deployment, and the Docker networks that keep them apart.",
    rows: [
      zone("people", "People and outside clients", above),
      zone("clients", "Client apps", containers.filter((e) => e.zone === "clients")),
      {
        id: "server",
        label: "Your server",
        kind: "server",
        groups: networks.map((n) => ({
          id: `net-${n.name}`,
          label: n.internal ? `${n.name} · no internet` : `${n.name} network`,
          boundary: true,
          nodes: ids(onServer.filter((e) => e.network === n.name)),
        })),
      },
      zone("apart", "Separate hosts and on-demand containers", containers.filter((e) => e.zone === "apart")),
      zone("outside", "Outside systems", below),
    ].filter((row) => row.groups.some((g) => g.nodes.length)),
    edges: between(shownInContainers),
  };

  // 3. Components of the one container that has them, with the containers they reach.
  const parts = all.filter((e) => e.kind === "component");
  const partIds = new Set(ids(parts));
  const reached = containers.filter((e) => relations.some((r) => partIds.has(r.from) && r.to === e.id));
  const layers = [...new Set(parts.map((e) => e.layer))].sort((a, b) => a - b);
  const parent = containers.find((e) => e.opens === "components");
  const componentView = {
    id: "components",
    level: 3,
    name: "Components",
    about: parent
      ? `The parts of the ${parent.name} and the Worker, which run one code base, and the containers those parts reach.`
      : "",
    rows: [
      {
        id: "code",
        label: "API and worker code base",
        kind: "server",
        groups: layers.map((layer) => ({
          id: `layer-${layer}`,
          label: null,
          boundary: false,
          nodes: ids(parts.filter((e) => e.layer === layer)),
        })),
      },
      zone("reached", "Containers they reach", reached),
    ],
    edges: between(new Set([...partIds, ...ids(reached)])),
  };

  return [context, containerView, componentView];
}

/** The model and its problems, for this checkout. */
export async function buildC4(root = REPO_ROOT) {
  const source = await import("../c4/model.mjs");
  return resolveC4(source, readRepo(root));
}

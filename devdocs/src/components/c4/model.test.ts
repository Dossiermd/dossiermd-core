// The C4 model's guard. Two things are tested:
//
//   1. The model in c4/model.mjs matches this checkout (the same check as `npm run check:c4`).
//   2. Each rule fires. A guard that cannot fail protects nothing, so every rule at the top of
//      scripts/c4-model.mjs has a case here that breaks it on purpose.
import { describe, expect, it } from "vitest";
import type model from "@generated/dossiermd-c4/default/c4-model.json";
// Plain .mjs, shared with the Docusaurus plugin and the check script; typed here.
import * as c4 from "../../../scripts/c4-model.mjs";

type Resolved = { model: typeof model; problems: string[] };
type Service = { name: string; image: string | null; volumes: string[] };
const baseImage = c4.baseImage as (dockerfile: string) => string | null;
const buildC4 = c4.buildC4 as () => Promise<Resolved>;
const readCompose = c4.readCompose as (text: string) => {
  services: Service[];
  networks: { name: string; internal: boolean }[];
};
const resolveC4 = c4.resolveC4 as (source: unknown, repo: unknown) => Resolved;

const COMPOSE = `
services:
  db:
    image: postgres:16@sha256:${"a".repeat(64)}
    networks: [data]
  api:
    build: .
    ports: ["7400:8000"]
    networks: [default, data]
    depends_on: [db]
  scanner:
    image: scanner:1
    profiles: [scan]
    volumes: [models:/models]
  puller:
    image: scanner:1
    volumes: [models:/models, ./local:/x]
networks:
  data:
    internal: true
`;

const FILES: Record<string, string> = {
  "docker-compose.yml": COMPOSE,
  Dockerfile: "FROM python:3.14-slim@sha256:abc AS build\nFROM python:3.14-slim@sha256:abc\n",
  "app/main.py": "app = FastAPI()",
  "app/api/a.py": "",
  "app/api/b.py": "",
  "web/package.json": JSON.stringify({ dependencies: { react: "^19.3.1" } }),
  "devdocs/docs/guide.md": "",
};

/** A repository made of FILES, plus or minus a few. */
function repo(files: Record<string, string> = FILES) {
  const paths = Object.keys(files);
  const under = (dir: string) => (dir === "" ? paths : paths.filter((p) => p.startsWith(dir.replace(/\/?$/, "/"))));
  return {
    exists: (path: string) => (path.endsWith("/") ? under(path).length > 0 : path in files || under(path).length > 0),
    read: (path: string) => files[path],
    list: (dir: string) => {
      const prefix = dir === "" ? "" : dir.replace(/\/?$/, "/");
      const names = under(dir).map((p) => p.slice(prefix.length).split("/"));
      return [...new Set(names.map((parts) => (parts.length > 1 ? `${parts[0]}/` : parts[0])))].sort();
    },
    count: (path: string, suffix: string) =>
      paths.filter((p) => (p === path || p.startsWith(path.replace(/\/?$/, "/"))) && p.endsWith(suffix)).length,
  };
}

function source(change: (s: ReturnType<typeof base>) => void = () => undefined) {
  const s = base();
  change(s);
  return s;
}

function base() {
  return {
    system: { id: "sys", name: "System", summary: "", docs: "/guide" },
    people: [{ id: "user", name: "User", summary: "", context: "the web app", evidence: ["app/main.py"] }],
    externals: [] as Record<string, unknown>[],
    containers: [
      { id: "web", name: "Web", zone: "clients", summary: "", code: ["web/"], versions: { packageJson: "web/package.json", deps: ["react"] } },
      { id: "api", name: "API", compose: "api", summary: "", code: ["app/", "Dockerfile"], components: true, docs: "/guide" },
      { id: "db", name: "Database", compose: "db", summary: "" },
      { id: "scanner", name: "Scanner", compose: "scanner", summary: "" },
      { id: "puller", name: "Puller", compose: "puller", summary: "" },
    ] as Record<string, unknown>[],
    components: [
      { id: "c-main", layer: 0, name: "Start-up", summary: "", code: ["app/main.py"], evidence: ["app/main.py::FastAPI"] },
      { id: "c-api", layer: 1, name: "Routers", summary: "", code: ["app/api/"] },
    ] as Record<string, unknown>[],
    relations: [
      { from: "user", to: "web", label: "uses" },
      { from: "web", to: "api", label: "JSON" },
      { from: "api", to: "db", label: "SQL" },
      { from: "api", to: "scanner", label: "scans" },
      { from: "puller", to: "scanner", label: "fills the volume", via: "volume" },
      { from: "c-main", to: "c-api", label: "routes" },
      { from: "c-api", to: "db", label: "SQL" },
    ] as { from: string; to: string; label: string; via?: string }[],
    unmapped: { root: { devdocs: "the docs" }, app: {}, dependsOn: {} } as Record<string, Record<string, string>>,
  };
}

const problemsOf = (s = source(), r = repo()) => resolveC4(s, r).problems;

describe("the model in this checkout", () => {
  it("matches docker-compose.yml and the source tree", async () => {
    const { problems } = await buildC4();
    expect(problems).toEqual([]);
  });
});

describe("what is read from the code", () => {
  it("reads services, networks, profiles and named volumes from compose", () => {
    const { services, networks } = readCompose(COMPOSE);
    expect(networks).toEqual([
      { name: "default", internal: false },
      { name: "data", internal: true },
    ]);
    const byName = Object.fromEntries(services.map((s) => [s.name, s]));
    expect(byName.db.image).toBe("postgres:16");
    expect(byName.api).toMatchObject({ dockerfile: "Dockerfile", networks: ["default", "data"], dependsOn: ["db"] });
    expect(byName.scanner).toMatchObject({ networks: ["default"], profiles: ["scan"] });
    expect(byName.puller.volumes).toEqual(["models"]);
  });

  it("takes a Dockerfile's last stage as its base image", () => {
    expect(baseImage(FILES.Dockerfile)).toBe("python:3.14-slim");
  });

  it("puts versions, images, networks and module counts on the elements", () => {
    const { model, problems } = resolveC4(source(), repo());
    expect(problems).toEqual([]);
    const facts = (id: string) => Object.fromEntries(model.elements[id].facts);
    expect(facts("web").Versions).toBe("react 19");
    expect(facts("api")["Built from"]).toBe("Dockerfile, on python:3.14-slim");
    expect(facts("db").Networks).toBe("data (no internet)");
    expect(facts("c-api")["Python modules"]).toBe("2");
    expect(model.elements.scanner.optional).toBe(true);
  });

  it("draws a server container inside the network compose gives it", () => {
    const { model } = resolveC4(source(), repo());
    const server = model.views[1].rows.find((row) => row.id === "server");
    expect(server?.groups.map((g) => [g.label, g.nodes])).toEqual([
      ["default network", ["api", "scanner", "puller"]],
      ["data · no internet", ["db"]],
    ]);
  });

  it("lifts a relation with a person onto the context view", () => {
    const { model } = resolveC4(source(), repo());
    expect(model.views[0].edges).toEqual([{ from: "user", to: "sys", both: false, label: "the web app", optional: false }]);
  });
});

describe("each rule fires", () => {
  it("1: a compose service the model does not have", () => {
    const compose = `${COMPOSE.replace("networks:\n  data:", "  cache:\n    image: redis:7\nnetworks:\n  data:")}`;
    expect(problemsOf(source(), repo({ ...FILES, "docker-compose.yml": compose })).join("\n")).toContain(
      'compose service "cache" is not in the C4 model',
    );
  });

  it("1: a container naming a service compose no longer has", () => {
    const problems = problemsOf(source((s) => s.containers.push({ id: "old", name: "Old", compose: "gone", summary: "" })));
    expect(problems.join("\n")).toContain('compose service "gone" is not in docker-compose.yml');
  });

  it("2: a relation between services that share no network", () => {
    const problems = problemsOf(source((s) => s.relations.push({ from: "scanner", to: "db", label: "reads" })));
    expect(problems.join("\n")).toContain('"scanner" and "db" share no network');
  });

  it("2: a volume relation between services that share no named volume", () => {
    const problems = problemsOf(source((s) => s.relations.push({ from: "puller", to: "api", label: "fills", via: "volume" })));
    expect(problems.join("\n")).toContain('"puller" and "api" share no named volume');
  });

  it("3: a depends_on with no relation and no reason", () => {
    const without = source((s) => {
      s.relations = s.relations.filter((r) => !(r.from === "api" && r.to === "db"));
    });
    expect(problemsOf(without).join("\n")).toContain('"api" depends on "db"');
    without.unmapped.dependsOn = { "api>db": "started first, never called" };
    expect(problemsOf(without)).toEqual([]);
  });

  it("3: a stale depends_on reason", () => {
    const problems = problemsOf(source((s) => (s.unmapped.dependsOn = { "db>api": "old" })));
    expect(problems.join("\n")).toContain('unmapped.dependsOn["db>api"] is stale');
  });

  it("4: a code path that is gone", () => {
    const problems = problemsOf(source((s) => (s.components[1].code = ["app/routes/"])));
    expect(problems.join("\n")).toContain("c-api: code path app/routes/ does not exist");
  });

  it("4: evidence text that is gone", () => {
    const problems = problemsOf(source(), repo({ ...FILES, "app/main.py": "app = Starlette()" }));
    expect(problems.join("\n")).toContain('app/main.py no longer contains "FastAPI"');
  });

  it("4: an element with nothing to tie it to the code", () => {
    const problems = problemsOf(source((s) => s.externals.push({ id: "cloud", name: "Cloud", summary: "" })));
    expect(problems.join("\n")).toContain("cloud: needs a code path or an evidence entry");
  });

  it("4: a docs link to a page that is gone", () => {
    const problems = problemsOf(source((s) => (s.containers[1].docs = "/missing#part")));
    expect(problems.join("\n")).toContain("api: docs link /missing#part is not a page of this site");
  });

  it("5: a new top-level directory", () => {
    const problems = problemsOf(source(), repo({ ...FILES, "billing/main.py": "" }));
    expect(problems.join("\n")).toContain("billing/ is not in the C4 model");
  });

  it("5: a new package or module under app/", () => {
    const problems = problemsOf(source(), repo({ ...FILES, "app/payments/x.py": "", "app/tasks.py": "" }));
    expect(problems.join("\n")).toContain("app/payments/ is not in the C4 model");
    expect(problems.join("\n")).toContain("app/tasks.py is not in the C4 model");
  });

  it("5: a stale unmapped entry", () => {
    expect(problemsOf(source((s) => (s.unmapped.root.legacy = "old"))).join("\n")).toContain(
      'unmapped.root["legacy"] is stale: legacy no longer exists',
    );
    expect(problemsOf(source((s) => (s.unmapped.root.web = "old"))).join("\n")).toContain(
      'unmapped.root["web"] is stale: web/ now belongs to an element',
    );
  });

  it("6: a duplicate id, an unknown relation end, a repeated relation, an orphan", () => {
    expect(problemsOf(source((s) => s.people.push({ ...s.people[0] }))).join("\n")).toContain('duplicate id "user"');
    expect(problemsOf(source((s) => s.relations.push({ from: "api", to: "nowhere", label: "" }))).join("\n")).toContain(
      'unknown id "nowhere"',
    );
    expect(problemsOf(source((s) => s.relations.push({ from: "api", to: "db", label: "again" }))).join("\n")).toContain(
      "relation api>db is listed twice",
    );
    const orphan = source((s) => {
      s.relations = s.relations.filter((r) => r.from !== "user");
    });
    expect(problemsOf(orphan).join("\n")).toContain("user: has no relation");
  });
});

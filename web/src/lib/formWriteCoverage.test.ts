import { describe, expect, it } from "vitest";
import { auditCreateSites, type CoverageManifest, discoverCreateSites, loadCreateSources, type Operation, type SourceFiles } from "@/test/formWriteCoverage";
import { formWriteManifest as manifest } from "@/test/formWriteManifest";

it("covers every create that keeps a receipt, on web, Android and iOS", () => {
  expect(auditCreateSites(loadCreateSources(".."), manifest)).toEqual([]);
}, 300_000);

it("finds a new unlisted create and a new unlisted client method in the real sources", () => {
  const sources = loadCreateSources("..");
  sources["web/src/components/New.tsx"] = "export function New() { return api.createRecord('f', body); }";
  sources["web/src/lib/api.ts"] += "\nexport const saveWidget = () => request('/widgets', { method: 'POST' });";
  expect(auditCreateSites(sources, manifest)).toEqual([
    "unclassified create: web:web/src/components/New.tsx:New:createRecord:1",
    "unclassified operation: web/src/lib/api.ts:saveWidget POST /widgets",
  ]);
}, 300_000);

// The scanner's own tests: small sources without an API file, whose client methods are given instead.
type Fixture = { operations: (Operation & { mode: string; reason?: string })[]; sites: CoverageManifest["sites"] };
const audit = (sources: SourceFiles, fixture: Fixture) => auditCreateSites(sources, fixture, fixture.operations);

describe("create inventory scanner", () => {
  const file = "web/src/components/Example.tsx";
  const source = `export function Editor() {
    const write = useFormWrite({send: (snapshot) => api.logFood('f', snapshot.body, {idempotencyKey: snapshot.key})});
    return <FormWriteError write={write}/>;
  }`;
  const operation = {platform: "web", adapter: "logFood", method: "POST", path: "/families/{family_id}/food-entries", mode: "queue"};
  function fixture(files: Record<string, string>) {
    const discovered = discoverCreateSites(files, [operation]);
    return {operations: [operation], sites: discovered.sites.map(s => ({...s, mode: "form"}))};
  }
  it("reads JSX presenters despite apostrophes in patient copy", () => {
    const code = source.replace("return <FormWriteError write={write}/>;", "return <><p>Your family's details stay here.</p><FormWriteError write={write}/><p>Don't reload.</p></>;");
    const files = {[file]: code};
    expect(audit(files, fixture(files))).toEqual([]);
    expect(audit({[file]: code.replace("<FormWriteError write={write}/>", "")}, fixture(files)).join("\n")).toContain("canonical presenter missing");
  });
  it("accepts the shared record dialog, and nothing that only looks like it", () => {
    const code = source.replace("useFormWrite(", "useRecordDialog(").replace("FormWriteError", "RecordDialog");
    const files = {[file]: code};
    expect(audit(files, fixture(files))).toEqual([]);
    expect(audit({[file]: code.replace("useRecordDialog(", "useOtherDialog(")}, fixture(files)).join("\n")).toContain("canonical submit missing");
    expect(audit({[file]: code.replace("<RecordDialog", "<OtherDialog")}, fixture(files)).join("\n")).toContain("canonical presenter missing");
  });
  it("finds a second call beside an adopted form", () => {
    const files = {[file]: source};
    const classified = fixture(files);
    files[file] += `\nexport function bypass(api: any) { return api.logFood('f', {}); }`;
    expect(audit(files, classified).join("\n")).toContain("unclassified create");
  });
  it("does not let an import supply the canonical submission", () => {
    const files = {[file]: source};
    const classified = fixture(files);
    files[file] = `import {useFormWrite} from './hook';\n` + source.replace("useFormWrite(", "bypassWrite(");
    expect(audit(files, classified).join("\n")).toContain("canonical submit missing");
  });
  it("discovers arbitrary POST transport names", () => {
    const files = {"web/src/lib/api.ts": `export const saveWidget = () => fetch('/widgets', {method: 'POST'});`};
    expect(audit(files, {operations: [], sites: []}).join("\n")).toContain("unclassified operation");
  });
  it("ignores comments and quoted sample calls", () => {
    const files = {[file]: source + `\n// api.logFood('f', {})\nconst sample = "api.logFood('f', {})";`};
    expect(discoverCreateSites(files, [operation]).sites).toHaveLength(1);
  });
  it.each(["android", "ios"])("tracks %s multiline and aliased calls", platform => {
    const native = platform === "android";
    const path = native ? "android/app/src/main/java/com/dossiermd/ui/Example.kt" : "ios/DossierMD/Screens/Example.swift";
    const files = {[path]: native ? `fun save(api: ApiService) { val sender = api\n sender.logFood(\n"f", body, key) }` : `func save(api: ApiService) { let sender = api\n try await sender.logFood(\n"f", body, idempotencyKey: key) }`};
    const found = discoverCreateSites(files, [{...operation, platform}]);
    expect(found.sites).toHaveLength(1);
    expect(found.sites[0].scope).toContain("save");
  });
  it("rejects malformed manifests, duplicate IDs and deleted sites", () => {
    expect(auditCreateSites({}, {operations: [], sites: [{mode: "invented"}]}).join("\n")).toContain("invalid manifest");
    const files = {[file]: source};
    const classified = fixture(files);
    expect(audit({}, classified).join("\n")).toContain("stale site");
    classified.sites.push(classified.sites[0]);
    expect(audit(files, classified).join("\n")).toContain("duplicate site");
  });

  it("checks the key on the actual create call", () => {
    const files = {[file]: source};
    const classified = fixture(files);
    files[file] = source.replace(", {idempotencyKey: snapshot.key}", "") + "\nconst idempotencyKey = 'unrelated';";
    expect(audit(files, classified).join("\n")).toContain("create key missing");
  });
  it.each(["undefined", "body"])("rejects an ineffective %s key", change => {
    const files = {[file]: source};
    const classified = fixture(files);
    files[file] = change === "undefined" ? source.replace("idempotencyKey: snapshot.key", "idempotencyKey: undefined") : source.replace("snapshot.body, {idempotencyKey: snapshot.key}", "{key: snapshot.key}");
    expect(audit(files, classified).join("\n")).toContain("create key missing");
  });
  it("requires the create call to be owned by the canonical sender", () => {
    const files = {[file]: source};
    const classified = fixture(files);
    files[file] = `export function Editor() {
      const write = useFormWrite({send: async () => {}});
      api.logFood('f', snapshot.body, {idempotencyKey: snapshot.key});
      return <FormWriteError write={write}/>;
    }`;
    expect(audit(files, classified).join("\n")).toContain("canonical sender edge missing");
  });
  it("discovers a new imported and aliased web helper caller", () => {
    const helper = "web/src/lib/persist.tsx";
    const files: Record<string, string> = {[helper]: source.replace("Editor", "persist")};
    const classified = fixture(files);
    files[file] = `import {persist as save} from '../lib/persist';
      export function NewEditor() { return <button onClick={() => save()}>Save</button>; }`;
    expect(audit(files, classified).join("\n")).toContain(`unclassified create: web:${file}`);
  });
  it("discovers an aliased adapter and a create in the closure a dialog is given", () => {
    const files = {[file]: `export function Editor() { const send = api.logFood; return send('f', body); }
      export function Host() { return <NewDialog onSave={body => api.logFood('f', body)}/>; }`};
    expect(discoverCreateSites(files, [operation]).sites.map(s => s.scope)).toEqual(["Editor", "Host"]);
  });
  it.each(["logFood: send", "logFood"])("discovers destructured adapter bindings (%s)", binding => {
    const files = {[file]: source};
    const classified = fixture(files);
    const name = binding.includes(":") ? "send" : "logFood";
    files[file] += `\nexport function Bypass() { const {${binding}} = api; return ${name}('f', body); }`;
    expect(audit(files, classified)).toContain(`unclassified create: web:${file}:Bypass:logFood:1`);
  });
  it.each(["web", "android", "ios"])("propagates every target through %s multi-resource helpers", platform => {
    const ext = platform === "web" ? "tsx" : platform === "android" ? "kt" : "swift";
    const helper = platform === "web" ? "web/src/lib/persist.tsx" : `${platform}/Repository.${ext}`;
    const caller = platform === "web" ? file : `${platform}/Editor.${ext}`;
    const keyword = platform === "web" ? "export function" : platform === "android" ? "fun" : "func";
    const ops = [{...operation, platform}, {...operation, platform, adapter: "createEvent", path: "/families/{family_id}/events"}];
    const files: Record<string, string> = {[helper]: `${keyword} forward() { api.logFood("f", body, key); persist() }
      ${keyword} persist() { api.logFood("f", body, key); api.createEvent("f", body, key) }`};
    const classified = {operations: ops, sites: discoverCreateSites(files, ops).sites.map(s => ({...s, mode: "form"}))};
    const before = audit(files, classified);
    files[caller] = `${platform === "web" ? "import {forward as save} from '../lib/persist';" : ""}
      ${keyword} NewEditor() { ${platform === "web" ? "save" : "repo.forward"}() }`;
    const found = discoverCreateSites(files, ops).sites.filter(s => s.file === caller);
    expect(found.map(s => s.operation).sort()).toEqual(["POST /families/{}/events", "POST /families/{}/food-entries"]);
    expect(audit(files, classified).filter(error => !before.includes(error))).toEqual(
      found.map(s => `unclassified create: ${s.id}`).sort(),
    );
  });
  it.each(["android", "ios"])("does not borrow a %s nested helper from another declaration", platform => {
    const ext = platform === "android" ? "kt" : "swift";
    const keyword = platform === "android" ? "fun" : "func";
    const files = {
      [`${platform}/Other.${ext}`]: `${keyword} Other() { ${keyword} quickLog() { api.logFood("f", body, key) }; quickLog() }`,
      [`${platform}/Repository.${ext}`]: `${keyword} persist() { quickLog() }`,
    };
    expect(discoverCreateSites(files, [{...operation, platform}]).sites.filter(s => s.file.endsWith(`Repository.${ext}`))).toEqual([]);
  });
  it.each(["android", "ios"])("discovers a new %s operation without a create name", platform => {
    const path = platform === "android" ? "android/app/src/main/java/com/dossiermd/data/ApiService.kt" : "ios/DossierMD/Data/ApiService.swift";
    const code = platform === "android" ? '@POST("widgets") suspend fun saveWidget(@Body body: Body): Widget' : 'func saveWidget() async throws { try await request("POST", "widgets", body: body) }';
    expect(audit({[path]: code}, {operations: [], sites: []}).join("\n")).toContain("unclassified operation");
  });

  it.each(["android", "ios"])("rejects %s key and presenter removal in the submitting declaration", platform => {
    const path = `${platform}/Editor.${platform === "android" ? "kt" : "swift"}`;
    const code = platform === "android"
      ? 'fun Editor() { write.runKeyed(snapshot, write = { api.logFood("f", body, idempotencyKey) }, onSuccess = {}); FormActionMessage(write) }'
      : 'func Editor() { runFormWrite(snapshot) { api.logFood("f", body, idempotencyKey: key) }; FormActionMessage(write) }';
    const files = {[path]: code};
    const op = {...operation, platform};
    const classified = {operations: [op], sites: discoverCreateSites(files, [op]).sites.map(s => ({...s, mode: "form"}))};
    expect(audit(files, classified)).toEqual([]);
    expect(audit({[path]: code.replace(/, idempotencyKey(?:: key)?/, "")}, classified).join("\n")).toContain("create key missing");
    expect(audit({[path]: code.replace(/, idempotencyKey(?:: key)?/, platform === "android" ? ", idempotencyKey = null" : ", idempotencyKey: nil")}, classified).join("\n")).toContain("create key missing");
    expect(audit({[path]: code.replace("FormActionMessage", "Toast")}, classified).join("\n")).toContain("canonical presenter missing");
  });

  it.each(["android", "ios"])("rejects a detached %s sender despite a key, primitive and presenter", platform => {
    const path = `${platform}/Editor.${platform === "android" ? "kt" : "swift"}`;
    const send = platform === "android" ? 'api.logFood("f", body, snapshot.key)' : 'try await api.logFood("f", body, idempotencyKey: snapshot.key)';
    const wrap = (body: string) => platform === "android"
      ? `write.runKeyed(snapshot, write = { ${body} }, onSuccess = {})`
      : `runFormWrite(snapshot: snapshot) { ${body} }`;
    const editor = (body: string) => `${platform === "android" ? "fun" : "func"} Editor() { ${body}; FormActionMessage(write) }`;
    const files = {[path]: editor(wrap(send))};
    const op = {...operation, platform};
    const classified = {operations: [op], sites: discoverCreateSites(files, [op]).sites.map(s => ({...s, mode: "form"}))};
    expect(audit(files, classified)).toEqual([]);
    expect(audit({[path]: editor(`${wrap("")}; ${send}`)}, classified)).toEqual([
      `canonical sender edge missing: ${platform}:${path}:Editor:logFood:1`,
    ]);
    if (platform === "android") {
      expect(audit({[path]: editor(`write.runKeyed(snapshot, write = {}) { ${send} }`)}, classified)).toEqual([
        `canonical sender edge missing: ${platform}:${path}:Editor:logFood:1`,
      ]);
      expect(audit({[path]: editor(`write.runKeyed(snapshot, { ${send} }, {})`)}, classified)).toEqual([]);
    } else {
      expect(audit({[path]: editor(`runFormWrite(snapshot: snapshot, deadline: 20, { ${send} })`)}, classified)).toEqual([]);
    }
  });

  it.each(["android", "ios"])("discovers %s saving closures forwarded through another file", platform => {
    const ext = platform === "android" ? "kt" : "swift";
    const keyword = platform === "android" ? "fun" : "func";
    const files = {
      [`${platform}/Repository.${ext}`]: `${keyword} persist() ${platform === "android" ? "= " : "{ "}quickLog(body) { api.logFood("f", body, key) }${platform === "android" ? "" : " }"}`,
      [`${platform}/Editor.${ext}`]: `${keyword} Editor() { repo.persist() }`,
    };
    const found = discoverCreateSites(files, [{...operation, platform}]);
    expect(found.sites.some(s => s.file.endsWith(`Editor.${ext}`) && s.adapter === "persist")).toBe(true);
    expect(found.sites.find(s => s.adapter === "logFood")?.scope).toBe("persist");
    expect(audit(files, {operations: [{...operation, platform}], sites: []}).join("\n")).toContain(`Editor.${ext}`);
  });

  // A sync/import entry point or widget drain is a headless forwarding
  // edge. It is keyed only when every create its named helper reaches carries a key.
  it.each(["android", "ios"])("accepts a %s headless forwarding edge only when its helper's creates are keyed", platform => {
    const ext = platform === "android" ? "kt" : "swift";
    const keyword = platform === "android" ? "fun" : "func";
    const keyArg = platform === "android" ? "idempotencyKey = idempotencyKey" : "idempotencyKey: idempotencyKey";
    const repository = `${platform}/Repository.${ext}`, caller = `${platform}/Sync.${ext}`;
    const files = (key: boolean) => ({
      [repository]: `${keyword} importDays() { for (d in days) { api.logFood("f", body${key ? `, ${keyArg}` : ""}) } }`,
      [caller]: `${keyword} startImport() { repo.importDays() }`,
    });
    const op = {...operation, platform};
    const classify = (code: Record<string, string>) => ({operations: [op], sites: discoverCreateSites(code, [op]).sites.map(s => ({
      ...s, mode: "headless", reason: "Headless fixture",
      ...(s.file === caller ? {editor: `decl:${platform}:${repository}:importDays`} : {}),
    }))});
    expect(audit(files(true), classify(files(true)))).toEqual([]);
    const unkeyed = audit(files(false), classify(files(false)));
    expect(unkeyed).toContain(`create key missing: ${platform}:${caller}:startImport:importDays:1`);
    expect(unkeyed).toContain(`create key missing: ${platform}:${repository}:importDays:logFood:1`);
    // An adopted (queue) row never borrows the headless rule: it still needs its own runner.
    const queued = classify(files(true));
    queued.sites = queued.sites.map(s => s.file === caller ? {...s, mode: "form"} : s);
    expect(audit(files(true), queued).join("\n")).toContain(`canonical presenter missing: ${platform}:${caller}:startImport:importDays:1`);
  });

  it("rejects invalid operation modes, duplicate operations and stale client-only calls", () => {
    const op = {...operation, path: "/food"};
    expect(audit({}, {operations: [{...op, mode: "invented"}], sites: []}).join("\n")).toContain("invalid manifest");
    expect(audit({}, {operations: [op, op], sites: []}).join("\n")).toContain("duplicate operation");
    expect(audit({}, {operations: [{...op, mode: "protocol"}], sites: []}).join("\n")).toContain("operation reason missing");
    expect(auditCreateSites({}, {operations: [], clientOnly: {gone: "No longer called"}, sites: []})).toEqual(["stale client-only call: gone"]);
  });
  it("lets a client-only name cover only the API file, or the one file it names", () => {
    const post = "web/src/bootstrap/post.ts", other = "web/src/pages/Other.tsx";
    const code = "export function openPost(f: string) { return fetch(`/families/${f}/records`, {method: 'POST'}); }";
    const manifest = (name: string) => ({operations: [], sites: [], clientOnly: {[name]: "Opens a link"}});
    expect(auditCreateSites({[post]: code}, manifest(`${post}:openPost`))).toEqual([]);
    expect(auditCreateSites({[post]: code, [other]: code}, manifest(`${post}:openPost`)).join("\n")).toContain(`raw HTTP outside transport: ${other}:openPost`);
    expect(auditCreateSites({[post]: code}, manifest("openPost")).join("\n")).toContain(`raw HTTP outside transport: ${post}:openPost`);
  });
  it("rejects a listed site whose route keeps no receipt", () => {
    const files = {[file]: source};
    const classified = fixture(files);
    classified.operations = classified.operations.map(o => ({...o, mode: "protocol", reason: "Explicit protocol"}));
    expect(audit(files, classified).join("\n")).toContain("site of an operation without a receipt");
  });

  it("requires a named editor to exist", () => {
    const files = {[file]: source};
    const classified = fixture(files);
    classified.sites = classified.sites.map(s => ({...s, editor: "missing-editor"}));
    expect(audit(files, classified).join("\n")).toContain("saving editor missing");
  });
});

it("recognizes an owned typed web submit without accepting an unused hook import", () => {
  const file = "web/src/components/Typed.tsx";
  const sources = { [file]: `function Typed() {
    const write = useFormWrite<{id:string}, {id:string}>({send: (s) => api.createEvent('f', s.body, {idempotencyKey:s.key})});
    return <FormWriteError write={write}/>;
  }` };
  const operation = { platform: "web", adapter: "createEvent", method: "POST", path: "/families/{id}/events", mode: "form" };
  const discovered = discoverCreateSites(sources, [operation]);
  const typed = { operations: [operation], sites: discovered.sites.map(s => ({...s, mode: "form"})) };
  expect(audit(sources, typed)).toEqual([]);
  const bypass = { [file]: sources[file].replace("useFormWrite<", "bypass<") };
  expect(audit(bypass, typed).join("\n")).toContain("canonical submit missing");
});

describe("resolved canonical native editors", () => {
  const file = "ios/DossierMD/Screens/Example.swift";
  const op = { platform: "ios", adapter: "createMember", method: "POST", path: "/families/{id}/members", mode: "form" };
  const source = `struct Host {
    var body: View { PersonEditor(onSave: { body, memberKey in api.createMember("f", idempotencyKey: memberKey, body: body) }) }
  }
  struct PersonEditor {
    func dispatch() { runFormWrite(snapshot: frozen) { s in onSave(s.body, s.key) } }
    var body: View { FormActionMessage(error: submit.error) }
  }`;
  function manifestFor(code: string) {
    const sites = discoverCreateSites({[file]: code}, [op]).sites;
    return { operations: [op], sites: sites.map(s => ({...s, mode: "form", editor: `decl:ios:${file}:PersonEditor`})) };
  }
  it("proves the callback's real editor and rejects a disconnected lookalike", () => {
    const manifest = manifestFor(source);
    expect(audit({[file]: source}, manifest)).toEqual([]);
    expect(audit({[file]: source.replace("PersonEditor(onSave:", "OtherEditor(onSave:")}, manifest).join("\n")).toContain("saving editor edge missing");
    expect(audit({[file]: source.replace("runFormWrite(snapshot:", "bypass(snapshot:")}, manifest).join("\n")).toContain("canonical submit missing");
    expect(audit({[file]: source.replace("onSave(s.body, s.key)", "onSave(s.body, freshKey())")}, manifest).join("\n")).toContain("canonical sender edge missing");
    expect(audit({[file]: source.replace("FormActionMessage", "Toast")}, manifest).join("\n")).toContain("canonical presenter missing");
    expect(audit({[file]: source.replace("idempotencyKey: memberKey", "idempotencyKey: nil")}, manifest).join("\n")).toContain("create key missing");
  });
  it("resolves a helper's presenter only in its explicit enclosing view", () => {
    const code = `struct Host {
      func save() { runFormWrite(snapshot: frozen) { s in api.createMember("f", idempotencyKey: s.key, body: s.body) } }
      var body: View { FormActionMessage(error: submit.error) }
    }
    struct Unrelated { var body: View { FormActionMessage(error: other.error) } }`;
    const sites = discoverCreateSites({[file]: code}, [op]).sites;
    const manifest = { operations: [op], sites: sites.map(s => ({...s, mode: "form", presentation: `decl:ios:${file}:Host`})) };
    expect(audit({[file]: code}, manifest)).toEqual([]);
    expect(audit({[file]: code.replace("FormActionMessage(error: submit.error)", "Toast(error: submit.error)")}, manifest).join("\n")).toContain("canonical presenter missing");
    expect(audit({[file]: code}, {...manifest, sites: manifest.sites.map(s => ({...s, presentation: `decl:ios:${file}:Unrelated`}))}).join("\n")).toContain("presenter edge missing");
  });
});

it.each(["android", "ios"])("resolves a %s snapshot callback without trusting an unused primitive", platform => {
  const file = `${platform}/Editor.${platform === "android" ? "kt" : "swift"}`;
  const source = platform === "android"
    ? `fun Host() { Editor(onCreate = { s -> api.createEvent("f", s.body, s.key) }) }
       fun Editor(onCreate: suspend (WriteSnapshot) -> Event) { write.runKeyed(snapshot, write = onCreate, onSuccess = {}); FormActionMessage(write.error) }`
    : `struct Host { var body: View { Editor(onCreate: { s in api.createEvent("f", idempotencyKey: s.key, body: s.body) }) } }
       struct Editor { func send() { runFormWrite(snapshot: frozen) { s in onCreate(s) } }; var body: View { FormActionMessage(error: submit.error) } }`;
  const operation = {platform, adapter: "createEvent", method: "POST", path: "/events", mode: "form"};
  const sites = discoverCreateSites({[file]: source}, [operation]).sites;
  const manifest = {operations: [operation], sites: sites.map(s => ({...s, mode: "form", editor: `decl:${platform}:${file}:Editor`}))};
  expect(audit({[file]: source}, manifest)).toEqual([]);
  const detached = source.replace("write = onCreate", "write = bypass").replace("onCreate(s)", "bypass(s)");
  expect(audit({[file]: detached}, manifest).join("\n")).toContain("canonical sender edge missing");
});

it("follows imported keyed helpers only through their actual owned sender", () => {
  const helper = "web/src/components/action.ts";
  const host = "web/src/components/Host.tsx";
  const op = {platform: "web", adapter: "resolveEvent", method: "POST", path: "/events/{id}/resolve", mode: "form"};
  const sources: Record<string, string> = {
    [helper]: 'export function resolve(family, event, createKey) { return api.resolveEvent(family, event, {idempotencyKey: createKey}); }',
    [host]: `import {resolve} from './action'; export function Host() {
      const write = useFormWrite({send: (s) => resolve(s.owner.familyId, s.body, s.key)});
      return <FormWriteError write={write}/>;
    }`,
  };
  const discovered = discoverCreateSites(sources, [op]).sites;
  const manifest = {operations: [op], sites: discovered.map(s => ({...s, mode: "form", editor: `decl:web:${host}:Host`}))};
  expect(audit(sources, manifest)).toEqual([]);
  for (const [path, before, after] of [
    [host, 'useFormWrite(', 'bypass('], [host, 's.key', 'freshKey()'],
    [helper, 'idempotencyKey: createKey', 'idempotencyKey: undefined'],
    [host, "'./action'", "'./unrelated'"], [host, 'FormWriteError', 'Toast'],
  ]) expect(audit({...sources, [path]: sources[path].replace(before, after)}, manifest).length).toBeGreaterThan(0);
});

it("follows transitive native helpers to the same tested presenter and owned send", () => {
  const file = "ios/DossierMD/Screens/Event.swift";
  const op = {platform: "ios", adapter: "createEvent", method: "POST", path: "/events", mode: "form"};
  const source = `struct Host {
    var body: View { Button(action: { capture() }); FormActionMessage(error: submit.error) }
    func capture() { dispatch() }
    func dispatch() { runFormWrite(snapshot: frozen) { s in api.createEvent("f", idempotencyKey: s.key, body: s.body) } }
  }`;
  const sites = discoverCreateSites({[file]: source}, [op]).sites;
  const manifest = {operations: [op], sites: sites.map(s => ({...s, mode: "form",
    ...(s.adapter === "createEvent" ? {} : {editor: `decl:ios:${file}:${s.adapter}`}), presentation: `decl:ios:${file}:Host`}))};
  expect(audit({[file]: source}, manifest)).toEqual([]);
  expect(audit({[file]: source.replace("runFormWrite(", "bypass(")}, manifest)).toContain(`canonical submit missing: ios:${file}:Host:capture:1`);
  for (const [before, after] of [['runFormWrite(', 'bypass('], ['s.key', 'nil'], ['FormActionMessage', 'Toast']]) {
    expect(audit({[file]: source.replace(before, after)}, manifest).length).toBeGreaterThan(0);
  }
});

it("links a child sender to its real parent presenter without accepting a disconnected view", () => {
  const file = "web/src/components/Parent.tsx";
  const op = {platform: "web", adapter: "createEvent", method: "POST", path: "/events", mode: "form"};
  const source = `function Child({report}) { const write = useFormWrite({send: s => api.createEvent('f', s.body, {idempotencyKey:s.key})}); report(write); return null; }
    function Parent() { return <><Child report={report}/><FormWriteError write={writes}/></>; }
    function Other() { return <FormWriteError write={other}/>; }`;
  const sites = discoverCreateSites({[file]: source}, [op]).sites;
  const manifest = {operations: [op], sites: sites.map(s => ({...s, mode: "form", presentation: `decl:web:${file}:Parent`}))};
  expect(audit({[file]: source}, manifest)).toEqual([]);
  expect(audit({[file]: source.replace('<Child report={report}/>', '<Other/>')}, manifest).join('\n')).toContain('presenter edge missing');
  expect(audit({[file]: source.replace('report(write)', 'discard(write)')}, manifest).join('\n')).toContain('presenter edge missing');
  expect(audit({[file]: source.replace('report(write)', 'report(other)')}, manifest).join('\n')).toContain('presenter edge missing');
});

it.each(["android", "ios"])("proves the actual %s trailing editor callback", platform => {
  const file = `${platform}/Event.${platform === "android" ? "kt" : "swift"}`;
  const op = {platform, adapter: "createEvent", method: "POST", path: "/events", mode: "form"};
  const source = platform === "android"
    ? `fun Host() { Editor(onDismiss = {}) { s -> api.createEvent("f", s.body, s.key) } }
       fun Editor(onDismiss: () -> Unit, onConfirm: suspend (WriteSnapshot) -> Event) { write.runKeyed(snapshot, write = onConfirm, onSuccess = {}); FormActionMessage(write.error) }`
    : `struct Host { var body: View { Editor(onDismiss: {}) { s in api.createEvent("f", idempotencyKey: s.key, body: s.body) } } }
       struct Editor { let onDismiss: () -> Void; let onConfirm: (WriteSnapshot) async throws -> Void
         func send() { runFormWrite(snapshot: frozen) { s in onConfirm(s) } }; var body: View { FormActionMessage(error: submit.error) } }`;
  const manifest = {operations: [op], sites: discoverCreateSites({[file]: source}, [op]).sites.map(s => ({...s, mode: "form", editor: `decl:${platform}:${file}:Editor`}))};
  expect(audit({[file]: source}, manifest)).toEqual([]);
  expect(audit({[file]: source.replace('write = onConfirm', 'write = bypass').replace('onConfirm(s)', 'bypass(s)')}, manifest).join('\n')).toContain('canonical sender edge missing');
});

it("accepts the shared iOS DialogSheet only while it shows the failure it is given", () => {
  const host = "ios/DossierMD/Screens/Editor.swift", chrome = "ios/DossierMD/UI/DialogSheet.swift";
  const op = {platform: "ios", adapter: "createEvent", method: "POST", path: "/events", mode: "form"};
  const source = `struct Editor { var body: View { DialogSheet(title: "Event", error: submit.error) { Text("x") } }
    func save() { runFormWrite(snapshot: frozen) { s in api.createEvent("f", idempotencyKey: s.key, body: s.body) } } }`;
  const sources = {[host]: source, [chrome]: `struct DialogSheet { let error: String?; var body: View { FormActionMessage(error: error) } }`};
  const manifest = {operations: [op], sites: discoverCreateSites(sources, [op]).sites.map(s => ({...s, mode: "form", editor: `decl:ios:${host}:Editor`}))};
  const missing = "canonical presenter missing";
  expect(audit(sources, manifest)).toEqual([]);
  expect(audit({...sources, [host]: source.replace("error: submit.error", "edit: submit")}, manifest)).toEqual([]);
  // A dialog that sends inline names no editor and is judged on its own scope.
  const inline = {...sources, [host]: `struct Editor { var body: View { DialogSheet(title: "Event", error: submit.error) {
    Button("Save") { runFormWrite(snapshot: frozen) { s in api.createEvent("f", idempotencyKey: s.key, body: s.body) } } } } }`};
  const inlineManifest = {operations: [op], sites: discoverCreateSites(inline, [op]).sites.map(s => ({...s, mode: "form"}))};
  expect(audit(inline, inlineManifest)).toEqual([]);
  expect(audit({...inline, [host]: inline[host].replace("error: submit.error", "busy: false")}, inlineManifest).join("\n")).toContain(missing);
  // The chrome stops drawing failures, or an editor stops handing it one.
  expect(audit({...sources, [chrome]: sources[chrome].replace("FormActionMessage", "Toast")}, manifest).join("\n")).toContain(missing);
  for (const dropped of ["busy: false", "error: nil"]) {
    expect(audit({...sources, [host]: source.replace("error: submit.error", dropped)}, manifest).join("\n")).toContain(missing);
  }
});

it("resolves a helper's presenter through the enclosing launcher's state argument", () => {
  const host = "ios/DossierMD/Screens/Host.swift", editor = "ios/DossierMD/Screens/Editor.swift";
  const op = {platform: "ios", adapter: "createEvent", method: "POST", path: "/events", mode: "form"};
  const source = `struct Host { var body: View { Editor(write: submit, onRetry: { dispatch() }) }
    func dispatch() { runFormWrite(snapshot: frozen) { s in api.createEvent("f", idempotencyKey: s.key, body: s.body) } } }`;
  const sources = {[host]: source, [editor]: `struct Editor { var body: View { FormActionMessage(error: write.error) } }`};
  const manifest = {operations: [op], sites: discoverCreateSites(sources, [op]).sites.map(s => ({...s, mode: "form",
    ...(s.adapter === "createEvent" ? {} : {editor: `decl:ios:${host}:dispatch`}), presentation: `decl:ios:${editor}:Editor`}))};
  expect(audit(sources, manifest)).toEqual([]);
  expect(audit({...sources, [host]: source.replace('Editor(write:', 'Other(write:')}, manifest).join('\n')).toContain('presenter edge missing');
  expect(audit({...sources, [editor]: sources[editor].replace('FormActionMessage', 'Toast')}, manifest).join('\n')).toContain('canonical presenter missing');
});

it("accepts a form's own save function that sends through the repository, only while its send is owned and keyed", () => {
  const editor = "android/Editor.kt", repository = "android/Repository.kt";
  const op = {platform: "android", adapter: "createEvent", method: "POST", path: "/events", mode: "form"};
  const source = `fun Editor() {
    fun save() { write.runKeyed(snapshot, write = { s -> repo.saveEvent(s.body, idempotencyKey = s.key) }, onSuccess = {}) }
    Button(onClick = { save() })
    FormActionMessage(write.error)
  }`;
  const files = {[editor]: source, [repository]: `fun saveEvent(body: Event, idempotencyKey: String) { api.createEvent(captured.key, captured.body) }`};
  const manifest = {operations: [op], sites: discoverCreateSites(files, [op]).sites.map(s => s.file === editor
    ? {...s, mode: "form", editor: `decl:android:${editor}:Editor.save`, presentation: `decl:android:${editor}:Editor`}
    : {...s, mode: "headless", reason: "Repository"})};
  const edge = `android:${editor}:Editor:save:1`;
  const errors = (code: string) => audit({...files, [editor]: code}, manifest);
  expect(manifest.sites.map(s => s.id)).toContain(edge);
  expect(errors(source).filter(e => e.includes(editor))).toEqual([]);
  expect(errors(source.replace(", idempotencyKey = s.key", ""))).toContain(`create key missing: ${edge}`);
  expect(errors(source.replace("runKeyed", "bypass"))).toContain(`canonical sender edge missing: ${edge}`);
});

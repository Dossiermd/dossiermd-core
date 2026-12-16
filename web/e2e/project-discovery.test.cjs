const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const { closeSync, mkdtempSync, openSync, readFileSync, readdirSync, rmSync } = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");

/** Real Playwright discovery (`--list`): loads the suites, needs no browser or running stack. */
function list(extra = []) {
  const directory = mkdtempSync(path.join(os.tmpdir(), "dossiermd-project-discovery-"));
  const output = path.join(directory, "list.json");
  const fd = openSync(output, "w");
  let result;
  let text;
  try {
    result = spawnSync(process.execPath, [
      require.resolve("@playwright/test/cli"), "test", "--list", "--reporter=json", ...extra,
    ], { cwd: __dirname, stdio: ["ignore", fd, fd], timeout: 30_000, env: { ...process.env, CI: "1" } });
    text = readFileSync(output, "utf8");
  } finally {
    closeSync(fd);
    rmSync(directory, { recursive: true, force: true });
  }
  assert.equal(result.error, undefined);
  assert.equal(result.status, 0, text);
  const report = JSON.parse(text);
  assert.deepEqual(report.errors, []);
  return report;
}

/** spec file names per project; each spec must run in exactly one project of its file. */
function discovered(report, projects) {
  const found = Object.fromEntries(projects.map(name => [name, []]));
  function visit(suites) {
    for (const suite of suites) {
      for (const spec of suite.specs) {
        for (const run of spec.tests) {
          assert.ok(Object.hasOwn(found, run.projectName), `Unexpected project ${run.projectName}`);
          found[run.projectName].push(path.basename(spec.file));
        }
      }
      visit(suite.suites ?? []);
    }
  }
  visit(report.suites);
  return found;
}

test("ordinary Chromium and portability discover their suites once, without session suites", (t) => {
  // A project-level testIgnore replaces the root value.
  const report = list();
  const found = discovered(report, ["chromium", "sharing-portability-browser", "clinical-correctness"]);
  const isolated = [
    "session-boundaries.spec.ts", "operator-session.spec.ts", "session-loopback.spec.ts",
    "your-data-plan.spec.ts", "doctor-sharing.spec.ts", "capability-transport.spec.ts", "onboarding-locale.spec.ts",
  ];
  const ordinary = readdirSync(path.join(__dirname, "tests"))
    .filter(file => file.endsWith(".spec.ts") && !isolated.includes(file)).sort();
  assert.deepEqual([...new Set(found.chromium)].sort(), ordinary);
  assert.deepEqual([...new Set(found["sharing-portability-browser"])].sort(), ["doctor-sharing.spec.ts", "your-data-plan.spec.ts"]);
  // The root-level clinical journey runs only in its own project (isolated stack).
  assert.deepEqual([...new Set(found["clinical-correctness"])], ["clinical-correctness.spec.ts"]);
  assert.ok(found["clinical-correctness"].length >= 4, "one clinical journey per fixture variant");
  t.diagnostic(`Discovered ${found.chromium.length} ordinary and ${found["sharing-portability-browser"].length} portability tests`);
});

function artifactsOff(report, names) {
  assert.deepEqual(report.config.projects.map(p => p.name).sort(), [...names].sort());
  for (const project of report.config.projects) {
    assert.deepEqual(project.metadata?.artifacts, { trace: "off", video: "off", screenshot: "off" }, project.name);
  }
}

test("the capability config discovers exactly its spec in one artifact-free project", () => {
  const report = list(["-c", "capability.playwright.config.ts"]);
  artifactsOff(report, ["capability"]);
  const found = discovered(report, ["capability"]);
  assert.ok(found.capability.length > 0);
  assert.deepEqual([...new Set(found.capability)], ["capability-transport.spec.ts"]);
});

test("the decimal config discovers only the onboarding/decimal suite, artifacts off", () => {
  const report = list(["-c", "decimal.playwright.config.ts"]);
  const engines = ["chromium", "firefox", "webkit"];
  artifactsOff(report, engines);
  const found = discovered(report, engines);
  for (const engine of engines) {
    assert.ok(found[engine].length > 0, engine);
    assert.deepEqual([...new Set(found[engine])], ["onboarding-locale.spec.ts"], engine);
  }
});

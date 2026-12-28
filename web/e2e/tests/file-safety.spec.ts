import { expect, test } from "@playwright/test";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";
import { readFile } from "node:fs/promises";
import { API_URL, asUser, confirmIfAsked, grantHeaders, passwordProof, registerFreshUser, signIn } from "./helpers";
import { corpus, expectPreviewSettled, openActualFilePreview, upload, watchExecution } from "./file-safety-helpers";

test.use({trace: "off", screenshot: "off", video: "off"}); // Authentication proofs never enter traces.
test("hostileOriginalSaveControlsKeepSafeNames and PDF preview containment", async ({ page, context, request }) => {
  test.setTimeout(600_000);
  const user = await registerFreshUser(request, "Synthetic file safety");
  const quiet = await watchExecution(page, context);
  await signIn(page, user);
  const api = asUser(request, user);
  const patResponse = await api.post(`/me/api-tokens`, {data: {name: "Synthetic file safety", family_id: user.familyId, scopes: ["documents:read"], ...await passwordProof(request, user, "current_password")}});
  expect(patResponse.status(), await patResponse.text()).toBe(201);
  const pat = (await patResponse.json()).token;
  const originals: {id: string; suffix: string; bytes: Buffer}[] = [];
  for (const c of (await corpus()).filter(c => c.filename.startsWith("control.") || ["FS13_html_as_pdf", "FS14_pdf_named_html", "FS15_svg_named_png", "FS21_pdf_openaction_js"].includes(c.id))) {
    const doc = await upload(request, user, c);
    originals.push({id: doc.id, suffix: c.expected_suffix, bytes: Buffer.from(c.head_hex, "hex")});
    await openActualFilePreview(page, doc.id);
    await expectPreviewSettled(page, c.expected_kind);
    const location = page.url();
    const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: /^Download$/ }).first().click()]);
    expect(download.suggestedFilename()).toBe(`${doc.id}.${c.expected_suffix}`);
    expect(await readFile((await download.path())!)).toEqual(Buffer.from(c.head_hex, "hex"));
    expect(page.url()).toBe(location);
    const fallback = page.getByRole("link", {name: c.expected_kind === "pdf" ? "Download original" : "Download", exact: true});
    if (c.expected_kind === "pdf" || c.expected_kind === "unsupported") {
      const [saved] = await Promise.all([page.waitForEvent("download"), fallback.click()]);
      expect(saved.suggestedFilename()).toBe(`${doc.id}.${c.expected_suffix}`);
      expect(await readFile((await saved.path())!)).toEqual(Buffer.from(c.head_hex, "hex"));
    }
    if (c.expected_kind === "pdf" || c.expected_kind === "unsupported") {
      await page.goto(`/documents/extract?doc=${doc.id}&member=${user.selfMemberId}`);
      await page.getByRole("button", {name: "View document", exact: true}).click();
      const reader = page.getByRole("dialog");
      const [saved] = await Promise.all([page.waitForEvent("download"), reader.getByRole("link", {name: c.expected_kind === "pdf" ? "Download original" : "Download", exact: true}).click()]);
      expect(saved.suggestedFilename()).toBe(`${doc.id}.${c.expected_suffix}`);
      expect(await readFile((await saved.path())!)).toEqual(Buffer.from(c.head_hex, "hex"));
      await page.keyboard.press("Escape");
    }
    await page.goto("/documents");
    const rowSave = page.getByRole("button", {name: `Download ${doc.filename}`, exact: true});
    await rowSave.focus();
    const [rowDownload] = await Promise.all([page.waitForEvent("download"), page.keyboard.press("Enter")]);
    expect(rowDownload.suggestedFilename()).toBe(`${doc.id}.${c.expected_suffix}`);
    expect(await readFile((await rowDownload.path())!)).toEqual(Buffer.from(c.head_hex, "hex"));

    for (const [url, authorization] of [
      [`${API_URL}/families/${user.familyId}/documents/${doc.id}/content`, null],
      [`${API_URL}/api/v1/documents/${doc.id}/content`, `Bearer ${pat}`],
    ] as const) {
      const response = authorization === null ? await api.get(url) : await request.get(url, {headers: {authorization}});
      expect(response.status()).toBe(200);
      expect(await response.body()).toEqual(Buffer.from(c.head_hex, "hex"));
      expect(response.headers()["x-content-type-options"]).toBe("nosniff");
      expect(response.headers()["content-disposition"]).toContain(`${doc.id}.${c.expected_suffix}`);
    }
    if (c.expected_kind === "unsupported") {
      // Browser navigation to a raw active original must download, never become an app page.
      const rawUrl = `${API_URL}/families/${user.familyId}/documents/${doc.id}/content`;
      const rawContext = await context.browser()!.newContext({extraHTTPHeaders: await grantHeaders(user, "GET", rawUrl)});
      const rawPage = await rawContext.newPage();
      const signals: string[] = [];
      rawPage.on("dialog", async d => {signals.push(d.message()); await d.dismiss();});
      rawPage.on("popup", () => signals.push("popup"));
      rawPage.on("request", r => {if (r.url().includes("/__fs_execution_probe")) signals.push(r.url());});
      const rawDownload = rawPage.waitForEvent("download");
      await rawPage.goto(rawUrl).catch(error => {
        expect(String(error)).toContain("ERR_ABORTED");
      });
      const rawSaved = await rawDownload;
      expect(rawSaved.suggestedFilename()).toBe(`${doc.id}.bin`);
      expect(await readFile((await rawSaved.path())!)).toEqual(Buffer.from(c.head_hex, "hex"));
      expect(rawPage.url()).toBe("about:blank");
      expect(signals).toEqual([]);
      await rawContext.close();
      // The link is sealed on this device, so it is made through the page itself.
      await page.goto(`/documents/${doc.id}`);
      await page.getByRole("button", {name: `Share ${doc.filename}`, exact: true}).click();
      const share = page.getByRole("dialog", {name: `Share ${doc.filename}`});
      await share.getByRole("switch").click();
      await share.getByRole("button", {name: "Create link", exact: true}).click();
      await confirmIfAsked(page, user, share.getByText("Link created.", {exact: true}));
      const link = await share.getByText(/\/share#token=/).innerText();
      const firstDownload = page.waitForEvent("download");
      await page.goto(link.trim());
      const first = await firstDownload;
      expect(first.suggestedFilename()).toMatch(/^[0-9a-f-]{36}\.bin$/);
      expect(await readFile((await first.path())!)).toEqual(Buffer.from(c.head_hex, "hex"));
      const [again] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", {name: "Download again"}).click()]);
      expect(again.suggestedFilename()).toBe(first.suggestedFilename());
      expect(await readFile((await again.path())!)).toEqual(Buffer.from(c.head_hex, "hex"));
    }
    await quiet();
  }
  await page.goto(`/documents/${originals[0].id}`);
  await expectPreviewSettled(page, "image");
  await page.addScriptTag({path: fileURLToPath(new URL("../../node_modules/axe-core/axe.min.js", import.meta.url))});
  const violations = await page.evaluate(async () => {
    const result = await (window as unknown as {axe: {run: () => Promise<{violations: {id: string; impact: string}[]}>}}).axe.run();
    return result.violations.filter(v => ["serious", "critical"].includes(v.impact)).map(v => v.id);
  });
  expect(violations).toEqual([]);
  // Exercise both server photo sinks and the rendered member/meal consumers before exporting.
  const png = await readFile(`${process.env.FILE_SAFETY_CORPUS}/control.png`);
  const imagePart = {name: "control.png", mimeType: "image/png", buffer: png};
  const memberPhoto = `${API_URL}/families/${user.familyId}/members/${user.selfMemberId}/photo`;
  const uploadedPhoto = await api.put(memberPhoto, {multipart: {file: imagePart}});
  expect(uploadedPhoto.status(), await uploadedPhoto.text()).toBe(200);
  await expect.poll(async () => (await api.get(memberPhoto)).status(), {timeout: 120_000}).toBe(200);
  const mealResponse = await api.post(`${API_URL}/families/${user.familyId}/meal-photos`, {multipart: {member_id: user.selfMemberId, logged_on: "2026-10-16", meal: "lunch", file: imagePart}});
  expect(mealResponse.status(), await mealResponse.text()).toBe(201);
  const mealPhoto = await mealResponse.json();
  const food = await api.post(`${API_URL}/families/${user.familyId}/food-entries`, {data: {member_id: user.selfMemberId, logged_on: "2026-10-16", meal: "lunch", name: "Synthetic plate", nutrients: {calories: 10}, meal_photo_id: mealPhoto.id}});
  expect(food.status(), await food.text()).toBe(201);
  await page.goto(`/nutrition/${user.selfMemberId}`);
  await page.getByLabel("Jump to date").fill("2026-10-16");
  for (const name of [user.displayName, "Photo of Synthetic plate"]) {
    const img = page.getByRole("img", {name, exact: true}).first();
    await expect(img).toBeVisible();
    await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0)).toBe(true);
  }
  const activeImage = {name: "active.png", mimeType: "image/png", buffer: await readFile(`${process.env.FILE_SAFETY_CORPUS}/active.svg`)};
  expect((await api.put(memberPhoto, {multipart: {file: activeImage}})).status()).toBe(422);
  expect((await api.post(`${API_URL}/families/${user.familyId}/meal-photos`, {multipart: {member_id: user.selfMemberId, logged_on: "2026-10-16", meal: "lunch", file: activeImage}})).status()).toBe(422);
  await quiet();
  const active = (await corpus()).find(c => c.id === "FS15_svg_named_png")!;
  const collectionResponse = await api.post(`${API_URL}/families/${user.familyId}/collections`, {multipart: {
    member_id: user.selfMemberId, name: "Synthetic study", document_type: "imaging",
    files: {name: "slice.dcm", mimeType: "application/dicom", buffer: Buffer.from(active.head_hex, "hex")},
  }});
  expect(collectionResponse.status(), await collectionResponse.text()).toBe(201);
  const collection = await collectionResponse.json();
  await expect.poll(async () => {
    const response = await api.get(`${API_URL}/families/${user.familyId}/collections/${collection.id}`);
    return (await response.json()).documents.every((d: {scan_status: string}) => d.scan_status === "clean");
  }, {timeout: 120_000}).toBe(true);
  await page.goto(`/collections/${collection.id}`);
  await page.getByRole("button", {name: "View series", exact: true}).click();
  const [sliceSave] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", {name: "Download slice", exact: true}).click()]);
  const collectionDetail = await (await api.get(`${API_URL}/families/${user.familyId}/collections/${collection.id}`)).json();
  expect(sliceSave.suggestedFilename()).toBe(`${collectionDetail.documents[0].id}.bin`);
  expect(await readFile((await sliceSave.path())!)).toEqual(Buffer.from(active.head_hex, "hex"));
  await page.keyboard.press("Escape");
  const [collectionZip] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", {name: /Download/}).first().click()]);
  expect(collectionZip.suggestedFilename()).toBe(`${collection.id}.zip`);
  execFileSync(process.env.E2E_PYTHON ?? "python3", ["-c", "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.namelist(); assert all(n.endswith('.bin') for n in z.namelist()); assert all(z.read(n)==bytes.fromhex(sys.argv[2]) for n in z.namelist())", (await collectionZip.path())!, active.head_hex]);
  const proof = await api.post(`/auth/step-up`, {data: {purpose: "bulk_egress", family_id: user.familyId, ...await passwordProof(request, user, "current_password", {omit: true})}});
  expect(proof.status(), await proof.text()).toBe(200);
  const bulkHeaders = {"X-Step-Up-Token": (await proof.json()).step_up_token};
  const prepare = await api.post(`${API_URL}/families/${user.familyId}/exports`, {headers: bulkHeaders, data: {kind: "archive"}});
  expect(prepare.status(), await prepare.text()).toBe(202);
  const job = await prepare.json();
  await expect.poll(async () => {
    const result = await api.get(`${API_URL}/families/${user.familyId}/exports`);
    return (await result.json()).find((row: {id: string}) => row.id === job.id)?.status;
  }, {timeout: 120_000}).toBe("ready");
  const artifact = await api.get(`${API_URL}/families/${user.familyId}/exports/${job.id}/download`, {headers: bulkHeaders});
  expect(artifact.status()).toBe(200);
  expect((await artifact.body()).subarray(0, 2).toString()).toBe("PK");
  // Use the actual exported archive, including its actual viewer build, over file://.
  await page.goto("/your-data");
  await page.getByRole("checkbox", {name: /This archive is not encrypted/}).check();
  await page.getByRole("button", {name: "Download my archive", exact: true}).click();
  await page.getByLabel("Current password", {exact: true}).fill(user.password);
  const [archive] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", {name: "Confirm", exact: true}).click()]);
  expect(archive.suggestedFilename()).toMatch(/^[0-9a-f-]{36}\.zip$/);
  const directory = execFileSync(process.env.E2E_PYTHON ?? "python3", ["-c", "import sys,zipfile,tempfile,pathlib; z=zipfile.ZipFile(sys.argv[1]); p=pathlib.Path(tempfile.mkdtemp(prefix='file-safety-export-')); assert all(not n.startswith('/') and '..' not in pathlib.PurePosixPath(n).parts for n in z.namelist()); z.extractall(p); assert (p/'index.html').is_file(); print(p)", (await archive.path())!], {encoding: "utf8"}).trim();
  // Verify original hashes inside the actual archive before its viewer opens.
  execFileSync(process.env.E2E_PYTHON ?? "python3", ["-c", "import sys,json,hashlib,pathlib; p=pathlib.Path(sys.argv[1]); rows=json.loads((p/'data/documents.json').read_text()); expected=json.loads(sys.argv[2]); found={r['id']:r for r in rows}; assert all(hashlib.sha256((p/found[i]['file_path']).read_bytes()).hexdigest()==h for i,h in expected.items())", directory, JSON.stringify(Object.fromEntries(originals.map(o => [o.id, createHash("sha256").update(o.bytes).digest("hex")])))]);
  const offline = await context.newPage();
  const offlineQuiet = await watchExecution(offline, context);
  const requests: string[] = [];
  offline.on("request", r => {if (/^https?:/.test(r.url())) requests.push(r.url());});
  await offline.goto(`${pathToFileURL(`${directory}/index.html`).href}#/documents`);
  await expect(offline.getByRole("status")).toContainText("Read-only copy of");
  await expect(offline.locator("embed,object,iframe:not([sandbox=''])")).toHaveCount(0);
  for (const original of originals.filter(o => o.suffix === "bin")) {
    await offline.goto(`${pathToFileURL(`${directory}/index.html`).href}#/documents/${original.id}`);
    const before = offline.url();
    const [saved] = await Promise.all([offline.waitForEvent("download"), offline.getByRole("link", {name: /Save/}).click()]);
    expect(saved.suggestedFilename()).toBe(`${original.id}.bin`);
    expect(await readFile((await saved.path())!)).toEqual(original.bytes);
    expect(offline.url()).toBe(before);
    await expect(offline.locator("main iframe,main embed,main object,main img")).toHaveCount(0);
  }
  expect(requests).toEqual([]);
  await offlineQuiet();
  await offline.close();
  await page.goto("/documents");
  const downloads: string[] = [];
  page.on("download", d => downloads.push(d.suggestedFilename()));
  let release!: () => void, entered!: () => void;
  const blocked = new Promise<void>(resolve => {release = resolve;});
  const started = new Promise<void>(resolve => {entered = resolve;});
  const delayed = `${API_URL}/families/${user.familyId}/documents/${originals[0].id}/content`;
  let delivered!: () => void;
  const finished = new Promise<void>(resolve => {delivered = resolve;});
  await page.route(delayed, async route => {
    const response = await route.fetch();
    entered(); await blocked;
    try { await route.fulfill({response}); } catch { /* A cancelled request is expected after logout. */ }
    delivered();
  });
  await page.getByRole("button", {name: "Download control.png", exact: true}).click();
  await started;
  await page.getByRole("button", {name: "Switch person and account menu"}).click();
  await page.getByRole("menuitem", {name: "Sign out", exact: true}).click();
  await expect(page).toHaveURL(/\/login$/);
  release(); await finished;
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  expect(downloads).toEqual([]);
  await expect(page.locator("img[src^='blob:'], iframe[src^='blob:']")).toHaveCount(0);
});

test("HTML and SVG positive controls execute only on an isolated fixture origin", async ({browser}) => {
  const root = process.env.FILE_SAFETY_CORPUS;
  if (!root) throw new Error("FILE_SAFETY_CORPUS is required");
  for (const file of ["active.html", "active.svg"]) {
    const isolated = await browser.newContext();
    const fixture = await isolated.newPage();
    const seen: string[] = [];
    fixture.on("dialog", async d => {seen.push(d.message()); await d.dismiss();});
    await isolated.route("**/*", async route => route.request().url() === "https://file-fixture.invalid/control"
      ? route.fulfill({body: await readFile(`${root}/${file}`), contentType: file.endsWith("svg") ? "image/svg+xml" : "text/html"})
      : route.fulfill({status: 204}));
    await fixture.goto("https://file-fixture.invalid/control", {waitUntil: "commit"});
    await expect.poll(() => seen).toContain("FS_EXEC");
    await isolated.close();
  }
});

// Owner fixture mutates only the fixed receipt in the guarded disposable project.
const compose = ["compose", "-p", "file-safety-e2e", "-f", "docker-compose.yml", "-f", "web/e2e/docker-compose.e2e.yml", "-f", "web/e2e/docker-compose.file-safety.yml"];
function receiveFixture(...args: string[]) {
  execFileSync("docker", [...compose, "exec", "-T", "-e", "E2E_FILE_SAFETY_DISPOSABLE=1", "api", "python", "/tmp/receive_file_safety.py", ...args], {cwd: fileURLToPath(new URL("../../../", import.meta.url)), stdio: "pipe"});
}
test("accepted Inbox PDF saves safely and legacy accepted active parts remain refused", async ({page, context, request}) => {
  test.setTimeout(240_000);
  const user = await registerFreshUser(request, "Synthetic Inbox file safety");
  const api = asUser(request, user);
  const settings = await api.get(`${API_URL}/me/inbound-address`);
  expect(settings.status(), await settings.text()).toBe(200);
  const policy = (await settings.json()).processor_policy;
  expect(policy).toBeTruthy(); // No unavailable/disabled prerequisite skip.
  const enable = await api.post(`${API_URL}/me/inbound-address`, {data: {action: "enable", processor_consent: {accepted: true, version: policy.version, fingerprint: policy.fingerprint}}});
  expect(enable.status(), await enable.text()).toBe(200);
  receiveFixture((await enable.json()).address, "/tmp/file-safety-corpus/inbox.eml");
  const id = "00000000-0000-0000-0000-000000000031";
  const item = `${API_URL}/families/${user.familyId}/inbox/${id}`;
  await expect.poll(async () => (await (await api.get(item)).json()).status, {timeout: 120_000}).toBe("held");
  const quiet = await watchExecution(page, context);
  await signIn(page, user);
  await page.goto(`/inbox/${id}`);
  await page.getByRole("button", {name: "Accept", exact: true}).click();
  await expect.poll(async () => (await (await api.get(item)).json()).status, {timeout: 120_000}).toBe("ready");
  await page.reload();
  await page.getByRole("button", {name: "control.pdf", exact: true}).click();
  const dialog = page.getByRole("dialog");
  await expectPreviewSettled(page, "pdf");
  const [saved] = await Promise.all([page.waitForEvent("download"), dialog.getByRole("link", {name: "Download original", exact: true}).click()]);
  expect(saved.suggestedFilename()).toMatch(/^[0-9a-f-]{36}\.pdf$/);
  expect(await readFile((await saved.path())!)).toEqual(await readFile(`${process.env.FILE_SAFETY_CORPUS}/control.pdf`));
  await page.keyboard.press("Escape");
  receiveFixture("--legacy");
  const legacy = await (await api.get(item)).json();
  const legacyParts = legacy.parts.filter((p: {filename: string}) => ["active.html", "active.svg"].includes(p.filename));
  expect(legacyParts).toHaveLength(2);
  for (const part of legacyParts) {
    expect(part.kind).toBe("attachment");
    const refused = await api.get(`${item}/parts/${encodeURIComponent(part.part_id)}`);
    expect(refused.status()).toBe(404);
    expect((await refused.json()).detail).toBe("attachment not found");
    await page.reload();
    await page.getByRole("button", {name: part.filename, exact: true}).click();
    await expect(page.getByRole("dialog").locator("iframe,embed,object,img")).toHaveCount(0);
    await expect(page.getByRole("dialog").getByRole("link", {name: /Download/})).toHaveCount(0);
    await quiet();
    await page.keyboard.press("Escape");
  }
});

// With the isolated stack: every live download header is one ASCII
// Content-Disposition with exactly one quoted fallback and one RFC 5987 parameter, both naming
// The UUID + approved suffix, on the session and PAT routes; the bytes are unchanged.
test.describe("Header encoding", () => {
  test("session and PAT downloads carry one ASCII + RFC 5987 Content-Disposition", async ({ request }) => {
    test.setTimeout(240_000);
    const user = await registerFreshUser(request, "Synthetic encoding headers");
    const patResponse = await asUser(request, user).post(`/me/api-tokens`, {data: {name: "Synthetic encoding", family_id: user.familyId, scopes: ["documents:read"], ...await passwordProof(request, user, "current_password")}});
    expect(patResponse.status(), await patResponse.text()).toBe(201);
    const pat = (await patResponse.json()).token;
    for (const c of (await corpus()).filter(c => ["FS06_pdf", "FS13_html_as_pdf", "FS15_svg_named_png"].includes(c.id))) {
      const doc = await upload(request, user, c);
      const name = `${doc.id}.${c.expected_suffix}`;
      for (const [url, authorization] of [
        [`${API_URL}/families/${user.familyId}/documents/${doc.id}/content`, null],
        [`${API_URL}/api/v1/documents/${doc.id}/content`, `Bearer ${pat}`],
      ] as const) {
        const response = authorization === null ? await asUser(request, user).get(url) : await request.get(url, {headers: {authorization}});
        expect(response.status()).toBe(200);
        expect(await response.body()).toEqual(Buffer.from(c.head_hex, "hex"));
        const value = response.headers()["content-disposition"];
        expect([...value].every(ch => ch.charCodeAt(0) >= 32 && ch.charCodeAt(0) <= 126)).toBe(true);
        expect(value).toBe(`attachment; filename="${name}"; filename*=UTF-8''${name}`);
        expect(response.headers()["x-test"]).toBeUndefined();
      }
    }
  });
});

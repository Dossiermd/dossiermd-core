// The browser-session coordinator's own calls (refresh, sign-out, context probes) go through
// `signalFetch` (ADR-0062): they carry the client signal, and a 426 there keeps the session.
import { afterEach, expect, it } from "vitest";
import { json, sessionHarness } from "./browserSession.testSupport";
import { clientSignalHeaders } from "./clientSignal";
import { clearUpgradeRequired, upgradeRequired } from "./clientUpgrade";

afterEach(() => clearUpgradeRequired());

it("the token refresh and the context probes carry the client signal", async () => {
  const h = sessionHarness();
  await h.establishSession();
  expect(await h.session.refresh(h.session.snapshot())).toBe("ok");
  expect(h.count("refresh")).toBeGreaterThan(0);
  expect(h.sent.length).toBeGreaterThan(1);
  for (const call of h.sent) expect(call.init.headers, call.path).toMatchObject(clientSignalHeaders());
  h.session.dispose();
});

it("a 426 on the token refresh raises Update required and keeps the session, tokens and storage", async () => {
  const h = sessionHarness();
  await h.establishSession();
  const owner = h.session.snapshot()!;
  const stored = JSON.stringify(Array.from({ length: h.storage.length }, (_, i) => [h.storage.key(i), h.storage.getItem(h.storage.key(i)!)]).sort());
  const boundaries = h.boundaryCount;
  h.queue(json({ detail: { code: "client_upgrade_required", message: "Update", minimum_version: "9" } }, 426));
  expect(await h.session.refresh(owner)).toBe("unreachable");
  expect(upgradeRequired()).toBe(true);
  expect(h.session.snapshot()?.access_token).toBe(owner.access_token);
  expect(h.session.state()).toBe("active");
  expect(h.boundaryCount).toBe(boundaries);
  // A refresh marker may be written and cleared; nothing of the session is removed.
  const after = JSON.stringify(Array.from({ length: h.storage.length }, (_, i) => [h.storage.key(i), h.storage.getItem(h.storage.key(i)!)]).sort());
  expect(JSON.parse(after)).toEqual(expect.arrayContaining(JSON.parse(stored)));
  h.session.dispose();
});

it("a 426 at cold start does not sign the browser out", async () => {
  const h = sessionHarness();
  h.queue(json({ context_id: "11111111-1111-4111-8111-111111111111", epoch: 2 }));
  h.queue(json({ detail: { code: "client_upgrade_required", message: "Update", minimum_version: "9" } }, 426));
  await h.session.bootstrap().catch(() => {});
  expect(upgradeRequired()).toBe(true);
  expect(h.session.state()).not.toBe("signed_out");
  expect(h.boundaryCount).toBe(0);
  h.session.dispose();
});

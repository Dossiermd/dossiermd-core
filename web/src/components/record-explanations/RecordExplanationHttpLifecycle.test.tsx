import { establishSession as saveTokens, storedSession } from "@/lib/browserSession.apiTestSupport";
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { sessionEpoch } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { UnderstandRecordButton } from "./UnderstandRecordButton";


const sourceRef = { kind: "record" as const, id: "10000000-0000-4000-8000-000000000001" };
const snapshot: Schemas["SourceSnapshot"] = {
  source: sourceRef,
  family_id: "family-1",
  member_id: "20000000-0000-4000-8000-000000000001",
  record_type: "note",
  title: "Private note",
  occurred_on: "2026-09-01",
  canonical: {},
  revision: "revision-1",
  coverage: { scope: "structured_record", completeness: "complete", method: null, pages_total: null, pages_read: null, text_truncated: false, warnings: [] },
  blocks: [{ id: "record:title", source: sourceRef, label: "Title", text: "title: Safe preview", field_path: "/title" }],
};
const createdResult: Schemas["ExplanationResult"] = {
  schema_version: 1,
  mode: "basic",
  generated_at: "2026-09-21T12:00:00Z",
  historical: false,
  provenance: null,
  sources: [{ ...snapshot, blocks: [{ ...snapshot.blocks[0], text: "title: POST-only secret" }] }],
  statements: [],
  terms: [],
  references: [],
};

// DossierMD answers everything as JSON; only such a 401/403 is the server saying no. Pass another
// content type to stand in for a captive portal or a proxy's page.
function response(status: number, body: unknown, contentType = "application/json"): Response {
  return { ok: status >= 200 && status < 300, status, statusText: "Status", headers: new Headers({ "content-type": contentType }), json: async () => body } as Response;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function renderButton(familyId = "family-1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // The real providers, with the policy already resolved for whichever family is rendered.
  const flags = { record_explanations: true, documents: true, labs: true };
  const tree = (family: string) => {
    client.setQueryData(["feature-flags", "user-a", sessionEpoch(), family], flags);
    return (
      <QueryClientProvider client={client}>
        <ResolvedFlagFixture familyId={family} flags={flags}>
          <UnderstandRecordButton familyId={family} source={sourceRef} excluded={false} />
        </ResolvedFlagFixture>
      </QueryClientProvider>
    );
  };
  const view = render(tree(familyId));
  return { ...view, client, rerenderFamily: (family: string) => view.rerender(tree(family)) };
}

function commonGet(url: string): Response | undefined {
  if (url.endsWith("/record-explanations/capability")) return response(200, { available: false, reason: "provider_unavailable", basic_available: true, source_kinds: ["record"], max_related_sources: 5, max_characters: 24_000, max_block_ids: 256 });
  if (url.includes("/record-explanations/sources/")) return response(200, { source: snapshot, reason: null, latest_result_id: null, latest_historical_result_id: null });
  if (/\/(records|documents|lab-panels|supplements)(\?|$)/.test(url)) return response(200, []);
  return undefined;
}

beforeEach(async () => {
  localStorage.clear();
  await saveTokens({ access_token: "access", refresh_token: "refresh", token_type: "bearer" });
});

afterEach(() => vi.unstubAllGlobals());

describe("record explanation HTTP lifecycle", () => {
  it("does not render a terminal POST body until the GET reauthorizes it", async () => {
    const reread = deferred<Response>();
    vi.stubGlobal("fetch", vi.fn((input: string | URL | Request, init?: RequestInit) => {
      const url = String(input);
      const known = commonGet(url);
      if (known) return Promise.resolve(known);
      if (url.endsWith("/record-explanations") && init?.method === "POST") {
        return Promise.resolve(response(200, { id: "explanation-1", state: "basic", reason: null, result: createdResult }));
      }
      if (url.endsWith("/record-explanations/explanation-1")) return reread.promise;
      throw new Error(`Unhandled ${init?.method ?? "GET"} ${url}`);
    }));
    const user = userEvent.setup();
    renderButton();

    await user.click(screen.getByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));
    await waitFor(() => expect(screen.getByText(/checking access/i)).toBeDefined());
    expect(screen.queryByText("POST-only secret")).toBeNull();

    reread.resolve(response(403, { detail: "forbidden" }));
    expect(await screen.findByText(/no longer available/i)).toBeDefined();
    expect(screen.queryByText("POST-only secret")).toBeNull();
  });

  it("aborts and ignores a paused POST when the family changes", async () => {
    const post = deferred<Response>();
    let postSignal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn((input: string | URL | Request, init?: RequestInit) => {
      const url = String(input);
      const known = commonGet(url);
      if (known) return Promise.resolve(known);
      if (url.endsWith("/record-explanations") && init?.method === "POST") {
        postSignal = init.signal as AbortSignal;
        return post.promise;
      }
      throw new Error(`Unhandled ${init?.method ?? "GET"} ${url}`);
    }));
    const user = userEvent.setup();
    const { rerenderFamily } = renderButton();
    await user.click(screen.getByRole("button", { name: "Understand this record" }));
    await user.click(await screen.findByRole("button", { name: "View basic details" }));

    rerenderFamily("family-2");
    expect(postSignal?.aborted).toBe(true);
    post.resolve(response(200, { id: "old-explanation", state: "basic", reason: null, result: createdResult }));
    await Promise.resolve();
    expect(screen.queryByText("POST-only secret")).toBeNull();
  });
});


const questionResult: Schemas["ExplanationResult"] = {
  ...createdResult, mode: "explanation", sources: [snapshot],
  statements: [{section: "summary", text: "A recorded detail", evidence_ids: [snapshot.blocks[0].id]}, {section: "questions", text: "What should I ask about this?", evidence_ids: [snapshot.blocks[0].id]}], saved_question_indices: [],
};

it.each(["family", "session", "revoked"])("fences a saved-question write at a %s boundary", async boundary => {
  const put = deferred<Response>(); let putSignal: AbortSignal | undefined; let denied = false;
  const transport = vi.fn((input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/record-explanations/sources/")) return Promise.resolve(response(200, {source: denied ? null : snapshot, latest_result_id: denied ? null : "question-result"}));
    if (url.endsWith("/question-result/saved-questions")) {putSignal = init?.signal as AbortSignal; return put.promise;}
    if (url.endsWith("/question-result")) return Promise.resolve(denied ? response(403, {}) : response(200, {id: "question-result", state: "ready", result: questionResult}));
    return Promise.resolve(commonGet(url) ?? response(200, []));
  });
  vi.stubGlobal("fetch", transport);
  const user = userEvent.setup(); const view = renderButton();
  await user.click(screen.getByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Save question: What should I ask about this?"}));
  const putCall = transport.mock.calls.find(([, init]) => init?.method === "PUT")!;
  expect(JSON.parse(putCall[1]!.body as string)).toEqual({indices: [1]});
  expect(screen.queryByText("Saved with this explanation")).toBeNull();
  if (boundary === "family") view.rerenderFamily("family-2");
  if (boundary === "session") {denied = true; await saveTokens({access_token: "new", refresh_token: "new", token_type: "bearer"});}
  if (boundary === "revoked") {denied = true; await view.client.invalidateQueries({queryKey: ["record-explanation-source", "family-1"]});}
  await waitFor(() => expect(putSignal?.aborted).toBe(true));
  put.resolve(response(200, {id: "question-result", state: "ready", result: {...questionResult, saved_question_indices: [1]}}));
  await Promise.resolve();
  expect(screen.queryByText("Saved with this explanation")).toBeNull();
  if (boundary !== "family") expect(screen.queryByText("What should I ask about this?")).toBeNull();
});

it("confirms a saved-question update only after the authorized reread", async () => {
  const reread = deferred<Response>(); let saved = false;
  vi.stubGlobal("fetch", vi.fn((input: string | URL | Request) => {
    const url = String(input);
    if (url.includes("/record-explanations/sources/")) return Promise.resolve(response(200, {source: snapshot, latest_result_id: "question-result"}));
    if (url.endsWith("/question-result/saved-questions")) {saved = true; return Promise.resolve(response(200, {id: "question-result", result: {...questionResult, saved_question_indices: [1]}}));}
    if (url.endsWith("/question-result")) return saved ? reread.promise : Promise.resolve(response(200, {id: "question-result", state: "ready", result: questionResult}));
    return Promise.resolve(commonGet(url) ?? response(200, []));
  }));
  const user = userEvent.setup(); renderButton();
  await user.click(screen.getByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Save question: What should I ask about this?"}));
  expect(screen.queryByText("Saved with this explanation")).toBeNull();
  reread.resolve(response(200, {id: "question-result", state: "ready", result: {...questionResult, saved_question_indices: [1]}}));
  expect(await screen.findByText("Saved with this explanation")).toBeDefined();
  expect(screen.getByRole("button", {name: "Remove saved question: What should I ask about this?"})).toBeDefined();
});

it("aborts a paused comparison POST when the reader changes family", async () => {
  const post = deferred<Response>(); let signal: AbortSignal | undefined;
  const earlierRef = {kind: "record" as const, id: "earlier"};
  const earlier = {...snapshot, source: earlierRef, title: "Earlier note", occurred_on: "2026-01-01", blocks: [{...snapshot.blocks[0], id: "earlier:title", source: earlierRef}]};
  vi.stubGlobal("fetch", vi.fn((input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/sources/record/earlier")) return Promise.resolve(response(200, {source: earlier}));
    if (url.includes("/records?")) return Promise.resolve(response(200, [{id: "earlier", title: "Earlier note", record_type: "note", member_id: snapshot.member_id}]));
    if (url.endsWith("/record-explanations") && init?.method === "POST") {signal = init.signal as AbortSignal; expect(JSON.parse(init.body as string).comparison).toBe(true); return post.promise;}
    return Promise.resolve(commonGet(url) ?? response(200, []));
  }));
  const user = userEvent.setup(); const view = renderButton();
  await user.click(screen.getByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Compare with an earlier record"}));
  await user.click(await screen.findByRole("radio", {name: /Earlier note/}));
  await user.click(await screen.findByRole("button", {name: "Compare selected records"}));
  view.rerenderFamily("family-2");
  expect(signal?.aborted).toBe(true);
  post.resolve(response(200, {id: "late-comparison", result: createdResult}));
  await Promise.resolve(); expect(screen.queryByText("POST-only secret")).toBeNull();
});

it.each(["session", "person"])("fences a paused saved-question page when the %s changes", async boundary => {
  const page = deferred<Response>(); let pageSignal: AbortSignal | undefined; let moved = false;
  vi.stubGlobal("fetch", vi.fn((input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/record-explanations/sources/")) return Promise.resolve(response(200, {source: {...snapshot, member_id: moved ? "new-person" : snapshot.member_id}}));
    if (url.includes("/saved-questions?")) {
      if (url.includes("cursor=")) {pageSignal = init?.signal as AbortSignal; return page.promise;}
      return Promise.resolve(response(200, {items: [], next_cursor: "next-page"}));
    }
    return Promise.resolve(commonGet(url) ?? response(200, []));
  }));
  const user = userEvent.setup(); const view = renderButton();
  await user.click(screen.getByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Saved appointment questions"}));
  await user.click(await screen.findByRole("button", {name: "Show more saved questions"}));
  if (boundary === "session") await saveTokens({access_token: "other", refresh_token: "other", token_type: "bearer"});
  else {moved = true; await view.client.invalidateQueries({queryKey: ["record-explanation-source", "family-1"]});}
  await waitFor(() => expect(pageSignal?.aborted).toBe(true));
  page.resolve(response(200, {items: [{id: "old-questions", state: "ready", result: {...questionResult, saved_question_indices: [1]}}], next_cursor: null}));
  await Promise.resolve();
  expect(screen.queryByText("What should I ask about this?")).toBeNull();
});

it("removes retained question plaintext when the confirmed reread has no readable result", async () => {
  let saved = false;
  vi.stubGlobal("fetch", vi.fn((input: string | URL | Request) => {
    const url = String(input);
    if (url.includes("/record-explanations/sources/")) return Promise.resolve(response(200, {source: snapshot, latest_result_id: "question-result"}));
    if (url.endsWith("/question-result/saved-questions")) {saved = true; return Promise.resolve(response(200, {id: "question-result", state: "ready", result: questionResult}));}
    if (url.endsWith("/question-result")) return Promise.resolve(response(200, {id: "question-result", state: saved ? "failed" : "ready", reason: saved ? "provider_unavailable" : null, result: saved ? null : questionResult}));
    return Promise.resolve(commonGet(url) ?? response(200, []));
  }));
  const user = userEvent.setup(); renderButton();
  await user.click(screen.getByRole("button", {name: "Understand this record"}));
  await user.click(await screen.findByRole("button", {name: "Save question: What should I ask about this?"}));
  await waitFor(() => expect(screen.queryByText("What should I ask about this?")).toBeNull());
  expect(await screen.findByText(/temporarily unavailable/)).toBeDefined();
});

it('qualifies a saved question date from a legacy partial snapshot', async () => {
  const source = {...snapshot, coverage: {...snapshot.coverage, scope: 'selected_passages' as const}, canonical: {}};
  vi.stubGlobal('fetch', vi.fn((input: string | URL | Request) => {
    const url = String(input);
    if (url.includes('/saved-questions?')) return Promise.resolve(response(200, {items: [{id: 'saved-date', state: 'ready', result: {...questionResult, sources: [source], saved_question_indices: [1]}}], next_cursor: null}));
    return Promise.resolve(commonGet(url) ?? response(200, []));
  }));
  const user = userEvent.setup(); renderButton();
  await user.click(screen.getByRole('button', {name: 'Understand this record'}));
  await user.click(await screen.findByRole('button', {name: 'Saved appointment questions'}));
  expect(await screen.findByText(/date certainty unavailable/)).toBeDefined();
});

it("treats a captive portal's HTML 403 on a saved explanation read as a read that didn't come back", async () => {
  vi.stubGlobal("fetch", vi.fn((input: string | URL | Request) => {
    const url = String(input);
    if (url.includes("/record-explanations/sources/")) return Promise.resolve(response(200, {source: snapshot, latest_result_id: "saved-result"}));
    if (url.endsWith("/record-explanations/saved-result")) return Promise.resolve(response(403, "<html>Sign in to the Wi-Fi</html>", "text/html"));
    return Promise.resolve(commonGet(url) ?? response(200, []));
  }));
  const user = userEvent.setup(); renderButton();
  await user.click(screen.getByRole("button", {name: "Understand this record"}));
  expect(await screen.findByText("We can't tell you about this saved explanation yet — this didn't load. Nothing has been lost.")).toBeDefined();
  expect(screen.queryByText(/no longer available/i)).toBeNull();
  expect(screen.getByRole("button", {name: "Try again"})).toBeDefined();
  // Not DossierMD's answer, so nothing may end the session.
  expect(storedSession()).not.toBeNull();
});

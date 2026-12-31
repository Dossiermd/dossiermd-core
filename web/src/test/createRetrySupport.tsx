import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, vi } from "vitest";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import type { Member } from "@/lib/types";
import { fetchUrl } from "@/test/fetchUrl";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { demoFeatureFlags } from "../../.storybook/withApp";

export interface CreateRetryCase {
  id: string;
  group: "people" | "clinical" | "tracking" | "exercise_uploads";
  mount(): Promise<void>;
  fill(): Promise<void>;
  submit(): Promise<void>;
  retry(): Promise<void>;
  changeLiveContext(): Promise<void>;
  submittedDraft(): unknown;
  wire(): Array<{ key: string; path: string; body: string }>;
  savedCount(): number;
  lossAfterCommit(): void;
  failNext?(status: number): void;
  failReadAndRefresh?(): Promise<void>;
  showSavedAndRefresh?(): Promise<void>;
}

/** Compare the transmitted parts, not an editor's reconstruction or its random boundary. */
export async function normalizeWriteBody(body: BodyInit | null | undefined): Promise<string> {
  if (!(body instanceof FormData)) {
    if (typeof body !== "string") throw new Error("Expected a JSON or multipart request body");
    return body;
  }
  const parts: unknown[] = [];
  for (const [name, value] of body.entries()) {
    if (typeof value === "string") parts.push({ name, value });
    else {
      const bytes = await new Promise<number[]>((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(new Error("Could not read fictional upload"));
        reader.onload = () => resolve(Array.from(new Uint8Array(reader.result as ArrayBuffer)));
        reader.readAsArrayBuffer(value);
      });
      parts.push({ name, filename: value.name, contentType: value.type, bytes });
    }
  }
  return JSON.stringify(parts);
}

/** Network boundary only: the real API adapter serializes, owns auth and classifies the loss. */
export function committedCreateServer(path: string, reads: Record<string, unknown> = {}, fullReplay = false,
  options: { readBody?: (body: string) => Promise<string>; method?: string; responses?: Record<string, unknown>; result?: (body: unknown) => unknown; replayResult?: (saved: unknown) => unknown; status?: number; replayStatus?: number } = {}) {
  const wire: ReturnType<CreateRetryCase["wire"]> = [];
  const rows = new Map<string, unknown>();
  const auxiliaryWrites: Record<string, number> = {};
  let lose = false;
  let refusal: number | null = null;
  let readFailure = false;
  const response = (data: unknown, status = 200) => new Response(JSON.stringify(data), {
    status, headers: { "Content-Type": "application/json" },
  });
  return {
    wire: () => [...wire],
    savedCount: () => rows.size,
    savedResourceCount: () => [...rows.values()].reduce<number>((count, saved) => count + (Array.isArray(saved) ? saved.length : 1), 0),
    auxiliaryCount: (route: string) => auxiliaryWrites[route] ?? 0,
    lossAfterCommit() { lose = true; },
    failNext(status: number) { refusal = status; },
    failReads() { readFailure = true; },
    showSaved() { reads[path] = [...rows.values()]; },
    install() {
      vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = fetchUrl(input);
        if (init?.method === (options.method ?? "POST") && url.pathname === path) {
          const key = new Headers(init.headers).get("Idempotency-Key") ?? "";
          const sent = await normalizeWriteBody(init.body);
          const body = await options.readBody?.(sent) ?? sent;
          wire.push({ key, path: url.pathname, body });
          if (refusal !== null) {
            const status = refusal; refusal = null;
            return response({ detail: status === 422 ? [{ loc: ["body", "notes"], msg: "Check this field", type: "value_error" }] : "Fictional refusal" }, status);
          }
          // Unkeyed calls create separate resources, so a bypass cannot pass dedup assertions.
          const identity = key || `unkeyed-${wire.length}`;
          const replay = rows.has(identity);
          if (!replay) rows.set(identity, options.result?.(JSON.parse(body)) ?? { id: `saved-${rows.size + 1}`, ...JSON.parse(body) });
          if (lose) { lose = false; throw new TypeError("Fictional response lost after commit"); }
          const saved = rows.get(identity) as { id: string };
          return response(replay && options.replayResult ? options.replayResult(saved) : replay && !fullReplay ? { id: saved.id, idempotent_replay: true } : saved,
            replay ? options.replayStatus ?? options.status ?? 201 : options.status ?? 201);
        }
        const route = `${init?.method ?? "GET"} ${url.pathname}`;
        if (Object.prototype.hasOwnProperty.call(options.responses ?? {}, route)) {
          if (init?.method && init.method !== "GET") auxiliaryWrites[route] = (auxiliaryWrites[route] ?? 0) + 1;
          return response(options.responses![route]);
        }
        if (!init?.method || init.method === "GET") {
          if (readFailure && url.pathname === path) return response({ detail: "Read temporarily unavailable" }, 503);
          if (Object.prototype.hasOwnProperty.call(reads, url.pathname)) return response(reads[url.pathname]);
          if (url.pathname === "/api/measurement-reference") return response({ version: 1, metrics: [] });
          // The measurement page and cards also read the complete-data summary: none yet.
          if (/\/measurements\/(summary|latest)$/.test(url.pathname)) return response([]);
          if (url.pathname.endsWith("/measurements/index")) return response({ complete: true, readings: [] });
          if (url.pathname === path) return response([]);
        }
        throw new Error(`Unmatched fixture: ${init?.method ?? "GET"} ${url.pathname}`);
      }));
    },
  };
}


export const fictionalMember = {
  id: "m1", display_name: "Fictional person", user_id: "u1", is_self: true,
  has_photo: false, photo_scan_status: null, sex: "female", birth_date: "1990-05-06", birth_year: 1990,
} as Member;
export const fictionalOther = { ...fictionalMember, id: "m2", display_name: "Fictional relative", user_id: null, is_self: false } as Member;
export const familyPath = "/api/families/f1";
export const commonReads: Record<string, unknown> = {
  "/api/feature-flags": { hub_builder: true, condition_hubs: true, measurements: true, exercise: true, voice: true, nutrition: true },
  [`${familyPath}/members`]: [fictionalMember, fictionalOther],
  [`${familyPath}/usage`]: { default_private: false, preferred_taxonomy: "icd10", nutrition_units: "metric", member_limit: 10, user_limit: 10 },
  [`${familyPath}/relationships`]: [],
  [`${familyPath}/condition-catalog`]: { concepts: [] },
  [`${familyPath}/questionnaire-catalog`]: { questionnaires: [], crisis_resources: [] },
  [`${familyPath}/events`]: [],
  [`${familyPath}/records`]: [],
  [`${familyPath}/measurements`]: [],
  [`${familyPath}/supplements`]: [],
};

export function input(label: string | RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}
export async function click(name: string | RegExp) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => { if ((button as HTMLButtonElement).disabled) throw new Error(`Waiting for ${name}`); });
  fireEvent.click(button);
}
export function formValues() {
  const scope = document.querySelector('[role="dialog"]') ?? document;
  return Array.from(scope.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>(
    'input:not([type="hidden"]), textarea, select',
  )).map((field) => ({ id: field.id, value: field.value, checked: field instanceof HTMLInputElement ? field.checked : undefined }));
}

/** Fixture plumbing only; view/fill/submit always exercise the production editor. */
export function createRenderedCase(spec: {
  id: string; group: CreateRetryCase["group"]; path: string;
  view: (changed: boolean) => ReactElement;
  fill: () => Promise<void>;
  submit: () => Promise<void>;
  reads?: Record<string, unknown>; method?: string;
  fullReplay?: boolean;
  responses?: Record<string, unknown>; result?: (body: unknown) => unknown;
  replayResult?: (saved: unknown) => unknown;
  status?: number; replayStatus?: number;
  expectedAuxiliaryWrites?: Record<string, number>;
  expectedSavedResources?: number;
  route?: string; routePath?: string;
  draft?: () => unknown;
  beforeMount?: () => void;
  /** What to compare for a body that is sealed afresh on every send. */
  readBody?: (body: string) => Promise<string>;
  /** Extra resolved operator flags a case's real host gates on (e.g. food_estimate_photo). */
  flags?: Record<string, boolean>;
}): CreateRetryCase {
  let client: QueryClient;
  let mounted: ReturnType<typeof render>;
  let server: ReturnType<typeof committedCreateServer>;
  const view = (changed: boolean) => <QueryClientProvider client={client}>
    <ResolvedFlagFixture familyId="f1" userId={fictionalMember.user_id!} isPersonal={false} flags={{
      ...demoFeatureFlags, genetics: true, treatments: true, insurance: true, travel: true,
      screening: true, hub_builder: true, ...spec.flags,
    }}>
      <MemoryRouter initialEntries={[spec.route ?? "/?member=m1"]}>
        <ActiveMemberProvider>
          {spec.routePath ? <Routes><Route path={spec.routePath} element={spec.view(changed)} /></Routes> : spec.view(changed)}
        </ActiveMemberProvider>
      </MemoryRouter>
    </ResolvedFlagFixture>
  </QueryClientProvider>;
  return {
    id: spec.id, group: spec.group,
    async mount() {
      spec.beforeMount?.();
      client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
      server = committedCreateServer(spec.path, { ...commonReads, ...spec.reads }, spec.fullReplay ?? true, spec);
      server.install();
      mounted = render(view(false));
    },
    fill: spec.fill,
    async submit() {
      const sent = server.wire().length;
      await spec.submit();
      await waitFor(() => { if (server.wire().length !== sent + 1) throw new Error(`${spec.id}: real create has not reached the server`); });
    },
    async retry() {
      // The canonical form action is associated with its error; a read-retry or toast
      // elsewhere on a composed page must not stand in for replaying the frozen write.
      const retry = (await screen.findAllByRole("button", { name: "Retry" }))
        .find(button => button.hasAttribute("aria-describedby"));
      expect(retry).toBeDefined();
      fireEvent.click(retry!);
      await waitFor(() => { if (server.wire().length !== 2) throw new Error(`${spec.id}: real Retry has not reached the server`); });
      await waitFor(() => expect(screen.queryByText("We couldn't confirm whether this was saved. Your details are still here.")).toBeNull());
      await waitFor(() => {
        for (const [route, count] of Object.entries(spec.expectedAuxiliaryWrites ?? {})) expect(server.auxiliaryCount(route), `${spec.id}: ${route}`).toBe(count);
        if (spec.expectedSavedResources !== undefined) expect(server.savedResourceCount(), spec.id).toBe(spec.expectedSavedResources);
      });
    },
    async changeLiveContext() {
      await act(async () => {
        client.setQueryData(["members", "f1"], [fictionalMember, { ...fictionalOther, display_name: "Changed external suggestion" }]);
        mounted.rerender(view(true));
      });
    },
    async showSavedAndRefresh() { server.showSaved(); await act(async () => { await client.refetchQueries({ type: "active" }); }); },
    async failReadAndRefresh() { server.failReads(); await act(async () => { await client.refetchQueries({ type: "active" }); }); },
    submittedDraft: spec.draft ?? formValues,
    wire: () => server.wire(), savedCount: () => server.savedCount(), lossAfterCommit: () => server.lossAfterCommit(), failNext: (status) => server.failNext(status),
  };
}

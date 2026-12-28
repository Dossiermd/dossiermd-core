import { access as browserAccess } from "./browserSession.fixtures";
import { establishSession as saveTokens, browserReply } from "@/lib/browserSession.apiTestSupport";
// Holes in the app's one TanStack client, pinned here.
//
// Offline: "forms hang forever while offline".
// TanStack Query's default networkMode 'online' checks the BROWSER's online flag before it ever
// calls our function. Once `offline` had fired, every mutation parked as `isPending` + `isPaused`
// indefinitely — request() never ran, so its deadline never started and the offline banner never
// rose — and the parked write replayed on its own when the network returned, long after the dialog
// that fired it had closed. Those cases drive the real request() (fetch stubbed) through the real
// client configuration.
//
// Session and reconnect (verified in the family-production audit review):
// 1. Signing out never emptied it. The client lives as long as the page, logout cleared only the
//    tokens and the local drafts, and both Sign out buttons navigate in-app — so the next account
//    signing in on the same tab inherited the whole cache. That includes
//    ["break-glass-outgoing", famId, connId], whose `url` is a LIVE one-time emergency report link that
//    BreakGlassPanel renders for any role.
// 2. TanStack's own back-online refetch ignored NEVER_AUTO_REFRESH: reconnecting re-ran
//    ["break-glass-outgoing", …] (a GET that releases and mints that link) and ["extract", …] (re-runs
//    a document extraction and reseeds the user's review rows over their edits).
import { vi } from "vitest";

// The shared setup Proxy-mocks every mutation-named api method; spy on the real module instead.
// The token funnel (saveTokens / clearTokens) must be the real one — it is what marks a boundary,
// and the offline cases must exercise the real request().
vi.unmock("@/lib/api");
// A fixed country so the graduate submit is enabled whatever the test machine's locale.
import { passwordEraServer } from "@/test/accountMode";

vi.mock("@/lib/countryGuess", () => ({ guessCountryCode: () => "GB" }));

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  MutationObserver,
  onlineManager,
  QueryClientProvider,
  QueryObserver, skipToken,
  useQuery,
  type Query,
  type QueryClient,
} from "@tanstack/react-query";
import { cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { dropCapability, landReady } from "@/test/capability";
import { api, ApiError, clearTokens, NetworkError } from "@/lib/api";
import { resetOfflineState, useOffline } from "@/lib/offlineState";
import {
  clearQueriesOnSessionBoundary,
  createQueryClient,
  refetchOnReconnect,
  rereadWhenPrivateKeyArrives,
} from "@/lib/queryClient";
import { clearPrivateOmitted, hasPrivateOmitted, notePrivateOmitted, privateKeyArrivals, privateKeyArrived } from "@/lib/privateOmitted";
import type { InvitationLookup, Me } from "@/lib/types";
import { useRecordExplanationCacheLifecycle } from "@/lib/useRecordExplanationCacheLifecycle";
import { AcceptInvitePage } from "@/pages/AcceptInvitePage";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";
import { AuthProvider, useAuth } from "@/providers/AuthProvider";

function jsonResp(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

/** The browser dropped off the network: fetch rejects before any byte is exchanged. */
const unreachableFetch = (): Promise<Response> => Promise.reject(new TypeError("Failed to fetch"));

const tokens = (who: string) => ({
  access_token: `tok-${who}`,
  refresh_token: `ref-${who}`,
  token_type: "bearer",
});

/** What an owner/admin's Connections page holds after a release (BreakGlassPanel). */
const RELEASED_KEY = ["break-glass-outgoing", "f1", "conn-1"];
const RELEASED = [
  { id: "req-1", status: "released", url: "https://app.example/report/one-time-capability" },
];
const MEMBERS_KEY = ["members", "fam-A"];

let client: QueryClient;
let unwire = () => {};

/** The app's client, wired as App.tsx wires it, on a tab that is signed in (as "A") or not. */
async function appClient(signedIn: boolean) {
  clearTokens(); localStorage.clear();
  if (signedIn) await saveTokens(tokens("A"));
  client = createQueryClient();
  unwire = clearQueriesOnSessionBoundary(client);
}

/** Let late promise callbacks run. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

afterEach(() => {
  cleanup();
  unwire();
  unwire = () => {};
  client?.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  onlineManager.setOnline(true);
  localStorage.clear();
});

function SignOut() {
  const { user, logout } = useAuth();
  return h("button", { type: "button", onClick: logout }, user ? `signed in: ${user.id}` : "signed out");
}

describe("the app's query client", () => {
  beforeEach(async () => {
    resetOfflineState();
    client = createQueryClient();
    // mount() is what App's QueryClientProvider does: it subscribes to the browser's
    // online/offline events and resumes paused mutations when the network comes back.
    client.mount();
  });

  afterEach(() => {
    client.unmount();
    resetOfflineState();
  });

  it("aMutationFiredWhileTheBrowserIsOfflineFailsInsteadOfPausing", async () => {
    const fetchMock = vi.fn(unreachableFetch);
    vi.stubGlobal("fetch", fetchMock);
    const banner = renderHook(() => useOffline());
    window.dispatchEvent(new Event("offline"));
    expect(onlineManager.isOnline()).toBe(false);

    const save = new MutationObserver(client, {
      mutationFn: (body: Record<string, unknown>) => api.createMeasurement("fam-1", body),
    });
    save.mutate({ metric: "weight", value: 70 }).catch(() => {});

    // The save must reach request() and settle as a failure the form can show — not sit
    // "Saving…" with the request never sent.
    await vi.waitFor(() => expect(save.getCurrentResult().status).toBe("error"));
    expect(save.getCurrentResult().isPaused).toBe(false);
    expect(save.getCurrentResult().error).toBeInstanceOf(NetworkError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(banner.result.current).toBe(true);

    // And nothing replays behind the user's back once the network returns: the dialog has
    // already told them it didn't save.
    window.dispatchEvent(new Event("online"));
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("aQueryMountedOfflineSettlesToError", async () => {
    const fetchMock = vi.fn(unreachableFetch);
    vi.stubGlobal("fetch", fetchMock);
    const banner = renderHook(() => useOffline());
    window.dispatchEvent(new Event("offline"));

    const members = new QueryObserver(client, {
      queryKey: ["members", "fam-1"],
      queryFn: () => api.listMembers("fam-1"),
    });
    const stop = members.subscribe(() => {});
    try {
      // A page opened offline shows its error state (and the banner), not a skeleton forever.
      await vi.waitFor(() => expect(members.getCurrentResult().status).toBe("error"));
      expect(members.getCurrentResult().fetchStatus).toBe("idle");
      expect(members.getCurrentResult().error).toBeInstanceOf(NetworkError);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(banner.result.current).toBe(true);
    } finally {
      stop();
    }
  });

  it("refetchOnReconnectIsOnForOrdinaryReads", async () => {
    // networkMode 'always' flips TanStack's refetchOnReconnect default to false; without an
    // explicit setting, a page that failed while offline would stay failed after the network
    // came back until the user thought to reload it. It is the NEVER_AUTO_REFRESH predicate, which
    // answers true for every ordinary read (the "coming back online" cases pin the exceptions).
    expect(client.defaultQueryOptions({ queryKey: ["k"] }).refetchOnReconnect).toBe(refetchOnReconnect);

    const fetchMock = vi.fn(unreachableFetch);
    vi.stubGlobal("fetch", fetchMock);
    const members = new QueryObserver(client, {
      queryKey: ["members", "fam-1"],
      queryFn: () => api.listMembers("fam-1"),
    });
    const stop = members.subscribe(() => {});
    try {
      window.dispatchEvent(new Event("offline"));
      await vi.waitFor(() => expect(members.getCurrentResult().status).toBe("error"));

      fetchMock.mockImplementation(async () => jsonResp(200, [{ id: "m-1" }]));
      window.dispatchEvent(new Event("online"));
      await vi.waitFor(() => expect(members.getCurrentResult().status).toBe("success"));
      expect(members.getCurrentResult().data).toEqual([{ id: "m-1" }]);
      expect(fetchMock).toHaveBeenCalledTimes(2);
    } finally {
      stop();
    }
  });

  // Running every fetch while offline must not cost the user data they already have. A page that
  // checks `isError` before `data` (PersonPage did until the failed-read repair, rendering "Person not
  // found") would let a cached-but-stale query that re-fetched offline and failed swap Mum's page
  // for a claim she doesn't exist. Before networkMode 'always' those refetches paused.

  it("aStaleCachedQueryRemountedOfflineKeepsItsData", async () => {
    const fetchMock = vi.fn(unreachableFetch);
    vi.stubGlobal("fetch", fetchMock);
    const key = ["members", "fam-1"];
    client.setQueryData(key, [{ id: "m-1" }], { updatedAt: Date.now() - 60_000 });
    window.dispatchEvent(new Event("offline"));

    // Navigating back to the page re-mounts its query.
    const members = new QueryObserver(client, {
      queryKey: key,
      queryFn: () => api.listMembers("fam-1"),
    });
    const stop = members.subscribe(() => {});
    try {
      expect(members.getCurrentResult().fetchStatus).toBe("idle");
      await new Promise((r) => setTimeout(r, 50));
      expect(members.getCurrentResult().status).toBe("success");
      expect(members.getCurrentResult().data).toEqual([{ id: "m-1" }]);
      expect(fetchMock).not.toHaveBeenCalled();

      // The held-back refresh happens once the network is back.
      fetchMock.mockImplementation(async () => jsonResp(200, [{ id: "m-1", name: "Mum" }]));
      window.dispatchEvent(new Event("online"));
      await vi.waitFor(() =>
        expect(members.getCurrentResult().data).toEqual([{ id: "m-1", name: "Mum" }]),
      );
    } finally {
      stop();
    }
  });

  it("switchingToAnotherStaleCachedKeyOfflineKeepsItsData", async () => {
    const fetchMock = vi.fn(unreachableFetch);
    vi.stubGlobal("fetch", fetchMock);
    client.setQueryData(["members", "fam-1"], [{ id: "a" }]);
    client.setQueryData(["members", "fam-2"], [{ id: "b" }], { updatedAt: Date.now() - 60_000 });
    window.dispatchEvent(new Event("offline"));

    // A mounted page whose key changes (person → person link, active-member switch) does not
    // re-mount, so this path never consults refetchOnMount — only staleness.
    const members = new QueryObserver(client, {
      queryKey: ["members", "fam-1"],
      queryFn: () => api.listMembers("fam-1"),
    });
    const stop = members.subscribe(() => {});
    try {
      members.setOptions({
        queryKey: ["members", "fam-2"],
        queryFn: () => api.listMembers("fam-2"),
      });
      expect(members.getCurrentResult().fetchStatus).toBe("idle");
      await new Promise((r) => setTimeout(r, 50));
      expect(members.getCurrentResult().status).toBe("success");
      expect(members.getCurrentResult().data).toEqual([{ id: "b" }]);
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      stop();
    }
  });

  it("aQueryWithItsOwnStaleTimeRemountedOfflineKeepsItsData", async () => {
    const fetchMock = vi.fn(unreachableFetch);
    vi.stubGlobal("fetch", fetchMock);
    const key = ["lab-analytes"];
    client.setQueryData(key, [{ code: "hba1c" }], { updatedAt: Date.now() - 10 * 60_000 });
    window.dispatchEvent(new Event("offline"));

    const analytes = new QueryObserver(client, {
      queryKey: key,
      queryFn: () => api.listMembers("fam-1"),
      staleTime: 5 * 60_000,
    });
    const stop = analytes.subscribe(() => {});
    try {
      expect(analytes.getCurrentResult().fetchStatus).toBe("idle");
      await new Promise((r) => setTimeout(r, 50));
      expect(analytes.getCurrentResult().status).toBe("success");
      expect(analytes.getCurrentResult().data).toEqual([{ code: "hba1c" }]);
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      stop();
    }
  });

  it("theAppMountsThisClient", async () => {
    // Every case above drives createQueryClient() directly; this pins that App actually uses it.
    // Re-inlining `new QueryClient({...})` with the old defaults would bring the hang back with
    // every other test here still green.
    const app = readFileSync(
      resolve(dirname(fileURLToPath(import.meta.url)), "../App.tsx"),
      "utf8",
    );
    expect(app).toMatch(/const queryClient = createQueryClient\(\);/);
    expect(app).toMatch(/<QueryClientProvider client=\{queryClient\}>/);
    expect(app).not.toContain("new QueryClient(");
  });
});

describe("a session boundary empties the query cache", () => {
  it("signing out drops everything — the released one-time emergency link included", async () => {
    await appClient(true);
    vi.spyOn(api, "me").mockResolvedValue({ id: "admin-A" } as Me);
    vi.spyOn(api, "logout").mockImplementation(async () => { clearTokens(); });
    render(h(QueryClientProvider, { client }, h(AuthProvider, null, h(SignOut))));
    await screen.findByText("signed in: admin-A");
    await client.fetchQuery({ queryKey: RELEASED_KEY, queryFn: async () => RELEASED });
    client.setQueryData(MEMBERS_KEY, [{ id: "m1", display_name: "Alex" }]);

    await userEvent.click(screen.getByRole("button"));

    await screen.findByText("signed out");
    expect(client.getQueryData(RELEASED_KEY)).toBeUndefined();
    expect(client.getQueryCache().getAll()).toEqual([]);
  });

  it("a session the server ended mid-request (the request-level 401 path) empties it too", async () => {
    await appClient(true);
    await client.fetchQuery({ queryKey: RELEASED_KEY, queryFn: async () => RELEASED });

    clearTokens(); // what request() does when the refresh is rejected

    expect(client.getQueryCache().getAll()).toEqual([]);
  });

  it("another tab ending the session empties this tab's cache", async () => {
    await appClient(true);
    await client.fetchQuery({ queryKey: RELEASED_KEY, queryFn: async () => RELEASED });

    localStorage.setItem("dm-session-boundary", crypto.randomUUID());
    window.dispatchEvent(new StorageEvent("storage", { key: "dm-session-boundary" }));

    expect(client.getQueryCache().getAll()).toEqual([]);
  });

  it("a read still in flight when the session ends cannot land afterwards", async () => {
    await appClient(true);
    let answer: (value: typeof RELEASED) => void = () => {};
    void client
      .fetchQuery({
        queryKey: RELEASED_KEY,
        queryFn: () => new Promise<typeof RELEASED>((resolve) => (answer = resolve)),
      })
      .catch(() => undefined);

    clearTokens();
    answer(RELEASED);
    await settle();

    expect(client.getQueryData(RELEASED_KEY)).toBeUndefined();
  });

  it("signing in over another account's session drops what that account left", async () => {
    await appClient(true);
    client.setQueryData(RELEASED_KEY, RELEASED);

    await saveTokens(tokens("B"));

    expect(client.getQueryCache().getAll()).toEqual([]);
  });

  // Every later read of a dead session also 401s, and each one re-announces the boundary. The
  // cache holds nothing from a session by then, so there is nothing to drop — and dropping would
  // silently cancel the very read that should be showing its error.
  it("the dead session's later 401s still surface as errors", async () => {
    await appClient(true);
    client.setQueryData(MEMBERS_KEY, [{ id: "m1" }]);
    clearTokens();
    expect(client.getQueryCache().getAll()).toEqual([]);

    const read = client.fetchQuery({
      queryKey: MEMBERS_KEY,
      queryFn: async () => {
        clearTokens(); // request() on a tokenless 401
        throw new ApiError(401, "Not authenticated");
      },
    });

    await expect(read).rejects.toThrow("Not authenticated");
    expect(client.getQueryState(MEMBERS_KEY)?.status).toBe("error");
  });

  // The read that FINDS the session ended is the one that announces it: request() ends the local
  // session inside that read's own fetch. Removing the queries used to cancel it silently, so a
  // page waiting on it showed its loading state forever instead of the error.
  it("the read that finds the session ended shows its error, not a loader that never ends", async () => {
    await appClient(true);
    const unauthorized = { detail: "Not authenticated" };
    // Every call 401s: the server has ended this session, and the refresh is refused too.
    // DossierMD's own JSON 401: only that ends a session (a portal's or proxy's 401 is unreachable).
    vi.stubGlobal("fetch", vi.fn(async () => jsonResp(401, unauthorized)));
    function Profile() {
      const me = useQuery({ queryKey: ["me"], queryFn: api.me });
      if (me.isLoading) return h("p", null, "loading");
      return h("p", null, me.error ? me.error.message : "loaded");
    }
    render(h(QueryClientProvider, { client }, h(Profile)));

    expect(await screen.findByText(/Not authenticated|Your session changed/)).toBeTruthy();
  });

  // The explanation hook used to cancel and remove its reads on every boundary, with none of the
  // guard above, so a read that announces the boundary restarted itself without end.
  it("an explanation read that finds the session ended does not loop", async () => {
    await appClient(true);
    let reads = 0;
    function Explanation() {
      useRecordExplanationCacheLifecycle("user-a", "fam-A");
      const capability = useQuery({
        queryKey: ["record-explanation-capability", "fam-A"],
        queryFn: async () => {
          reads += 1;
          await settle();
          if (reads < 20) clearTokens(); // the 401 path; bounded, so a loop fails instead of hanging
          throw new ApiError(401, "Not authenticated");
        },
      });
      return h("p", null, capability.isLoading ? "loading" : "failed");
    }
    render(h(QueryClientProvider, { client }, h(Explanation)));

    expect(await screen.findByText("failed")).toBeTruthy();
    expect(reads).toBeLessThanOrEqual(2); // the read that found it, and one more
  });

  // A write that settles after the boundary still carries the account that started it. It lands
  // while signed out, so "was anyone signed in?" is the wrong test for it.
  it("a save that lands after sign-out cannot leave its row for the next account", async () => {
    await appClient(true);
    const key = ["member", "fam-A", "m1"];
    let saved: (row: { id: string }) => void = () => {};
    const save = new MutationObserver(client, {
      mutationFn: () => new Promise<{ id: string }>((resolve) => (saved = resolve)),
      // EditDetailsDialog's shape: the saved row goes straight into the cache.
      onSuccess: (row) => client.setQueryData(key, row),
    });
    const done = save.mutate();
    await settle(); // the save is on the wire

    clearTokens(); // signed out before it answered
    saved({ id: "m1" });
    await done;
    expect(client.getQueryData(key)).toBeUndefined();
    await saveTokens(tokens("B"));

    expect(client.getQueryData(key)).toBeUndefined();
  });

  it("an optimistic rollback after the session-ending 401 cannot outlive the next sign-in", async () => {
    await appClient(true);
    const key = ["connections", "fam-A"];
    client.setQueryData(key, [{ id: "c1", other_family_name: "Smith family" }]);
    // ConnectionCard's shape: an optimistic edit, rolled back when the save fails.
    const save = new MutationObserver(client, {
      onMutate: () => ({ prev: client.getQueryData(key) }),
      mutationFn: async () => {
        clearTokens(); // request() on a refused refresh, before it throws
        throw new ApiError(401, "Not authenticated");
      },
      onError: (_error, _vars, ctx) => {
        if (ctx?.prev) client.setQueryData(key, ctx.prev);
      },
    });
    await save.mutate().catch(() => undefined);
    expect(client.getQueryData(key)).toBeUndefined();

    await saveTokens(tokens("B"));

    expect(client.getQueryData(key)).toBeUndefined();
  });
});

// Clearing at sign-IN (saveTokens is a boundary too) must not break a flow that is still on screen.
describe("sign-in flows survive the boundary", () => {
  const join: InvitationLookup = {
    valid: true,
    email: "sam@example.com",
    family_name: "Doe family",
    invited_name: "Sam Doe",
    kind: "join",
  };
  const graduation: InvitationLookup = {
    valid: true,
    email: "robin@example.com",
    family_name: "Doe family",
    invited_name: "Robin Doe",
    kind: "graduation",
  };

  // The mailed link is captured and cleared before the page mounts, then opened once.
  afterEach(() => dropCapability());
  async function mountInvite() {
    const { cleanPath } = await landReady("/accept-invite#token=t");
    render(
      h(
        QueryClientProvider,
        { client },
        h(
          AuthProvider,
          null,
          h(
            MemoryRouter,
            { initialEntries: [cleanPath] },
            h(
              Routes,
              null,
              h(Route, { path: "/accept-invite", element: h(AcceptInvitePage) }),
              h(Route, { path: "/", element: h("p", null, "home") }),
            ),
          ),
        ),
      ),
    );
  }

  /** Sign in and confirm Sam's inbox, stopped with the accept still in flight. The server's lookup answers
   *  "used" once the invite is spent, so a re-read shows "Invite unavailable". Returns the lookup
   *  spy and the call that lets the accept finish. */
  async function logInAndJoin(alreadySignedIn = false) {
    const lookup = vi
      .spyOn(api, "lookupInvitation")
      .mockResolvedValueOnce(join)
      .mockResolvedValue({ ...join, valid: false });
    // Sign-in is always the password-never-sent exchange (api.opaqueLogin); the legacy api.login is never called.
    vi.spyOn(api, "opaqueLogin").mockImplementation(async () => { await saveTokens(tokens("sam")); return browserAccess(1, "tok-sam") as never; });
    vi.spyOn(api, "startInvitationAccept").mockResolvedValue({ status: "verification_sent", challenge_id: "inbox-challenge" });
    let accepted: () => void = () => {};
    vi.spyOn(api, "acceptInvitation").mockReturnValue(
      new Promise((resolve) => (accepted = () => resolve({} as never))),
    );
    await mountInvite();
    const user = userEvent.setup();

    if (alreadySignedIn) {
      await screen.findByText("Confirm your email to accept this invitation.");
    } else {
      await user.click(await screen.findByRole("button", { name: "Sign in" }));
      await user.type(screen.getByLabelText(/^password$/i), "correct-horse-battery");
    }
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.type(await screen.findByLabelText("6-digit code"), "123456");
    await user.click(screen.getByRole("button", { name: "Confirm and continue" }));
    await waitFor(() => expect(api.acceptInvitation).toHaveBeenCalled());
    await settle(); // let the signed-in re-render (and any re-read) happen
    return { lookup, accepted };
  }

  it("logging an existing account in to accept keeps the invite on screen, unread", async () => {
    await appClient(false);
    vi.spyOn(api, "me").mockResolvedValue({ id: "sam", email: "sam@example.com", units: [] } as unknown as Me);
    const { lookup, accepted } = await logInAndJoin();

    // Signed in, the accept still in flight: the invite was neither dropped nor read again.
    expect(screen.getByRole("button", { name: /Confirm and continue/ })).toBeTruthy();
    expect(lookup).toHaveBeenCalledTimes(1);

    accepted();
    await screen.findByText("home");
  });

  // /accept-invite is not a signed-out-only page, and this tab holds an account's data, so the
  // sign-in here DOES empty the cache. The invite the page is showing must survive it.
  it.each([["Sam's own", "sam"]])("on a tab already signed in to %s account, the invite stays on screen", async (_, signedIn) => {
    await appClient(true);
    client.setQueryData(MEMBERS_KEY, [{ id: "m1", display_name: "Alex" }]);
    // A fresh object per call, as the network gives: an equal one lets React skip the re-render.
    vi.spyOn(api, "me")
      .mockResolvedValueOnce({ id: signedIn, email: signedIn === "sam" ? "sam@example.com" : "admin@example.com", units: [] } as unknown as Me)
      .mockImplementation(async () => ({ id: "sam", email: "sam@example.com", units: [] }) as unknown as Me);
    const { lookup, accepted } = await logInAndJoin(signedIn === "sam");

    expect(screen.getByRole("button", { name: /Confirm and continue/ })).toBeTruthy();
    expect(screen.queryByText("Invite unavailable")).toBeNull();
    expect(lookup).toHaveBeenCalledTimes(1);
    if (signedIn === "sam") expect(client.getQueryData(MEMBERS_KEY)).toBeDefined();
    else expect(client.getQueryData(MEMBERS_KEY)).toBeUndefined(); // the previous account's cache was cleared

    accepted();
    await screen.findByText("home");
    expect(lookup).toHaveBeenCalledTimes(1);
  });

  // Signing in over ANOTHER account's live session ends that session (the boundary event says it
  // had one), and ending a session drops the opened link (api.ts clearLocalPHIForSessionBoundary):
  // the page asks for the original email link instead of keeping the invite. Nothing is read again
  // and the previous account's cache is cleared. This is a deliberate decision.
  it("signing in over another person's session drops the opened invite and asks to reopen the link", async () => {
    await appClient(true);
    client.setQueryData(MEMBERS_KEY, [{ id: "m1", display_name: "Alex" }]);
    vi.spyOn(api, "me")
      .mockResolvedValueOnce({ id: "admin-A", email: "admin@example.com", units: [] } as unknown as Me)
      .mockImplementation(async () => ({ id: "sam", email: "sam@example.com", units: [] }) as unknown as Me);
    const lookup = vi.spyOn(api, "lookupInvitation").mockResolvedValueOnce(join).mockResolvedValue({ ...join, valid: false });
    // Sign-in is always the password-never-sent exchange (api.opaqueLogin); the legacy api.login is never called.
    vi.spyOn(api, "opaqueLogin").mockImplementation(async () => { await saveTokens(tokens("sam")); return browserAccess(1, "tok-sam") as never; });
    await mountInvite();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Sign in" }));
    await user.type(screen.getByLabelText(/^password$/i), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: "Continue" }));

    await screen.findByText("Open the invite link from your email.");
    expect(lookup).toHaveBeenCalledTimes(1);
    expect(client.getQueryData(MEMBERS_KEY)).toBeUndefined(); // the previous account's cache was cleared
  });

  it("a graduate signing in over someone else's session still gets the one-time recovery phrase", async () => {
    await appClient(true); // another account is signed in on this tab
    passwordEraServer(); // the password-era graduation (the new mode has its own suite)
    vi.spyOn(api, "me").mockResolvedValue({ id: "admin-A", email: "admin@example.com", units: [] } as unknown as Me);
    vi.spyOn(api, "lookupInvitation").mockResolvedValue(graduation);
    vi.spyOn(api, "accountPolicy").mockResolvedValue(accountPolicy);
    vi.spyOn(api, "registerAndGraduate").mockResolvedValue({ status: "verification_sent", challenge_id: "graduate-challenge" });
    vi.spyOn(api, "verifyInvitation").mockImplementation(async () => { await saveTokens(tokens("robin")); return { ...browserAccess(), kind: "graduated", recovery_code: "amber basin cedar delta ember fjord", recovery_message: "Save it" }; });
    client.setQueryData(RELEASED_KEY, RELEASED);
    await mountInvite();
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText(/^password$/i), "correct-horse-battery");
    for (const statement of [accountPolicy.age_statement, accountPolicy.terms_statement, accountPolicy.health_consent_statement]) {
      await user.click(await screen.findByRole("checkbox", { name: statement }));
    }
    await user.click(screen.getByRole("button", { name: /Continue/i }));

    expect(screen.queryByText("Save your recovery phrase")).toBeNull();
    await user.type(await screen.findByLabelText("6-digit code"), "123456");
    await user.click(screen.getByRole("button", { name: "Confirm and continue" }));
    expect(await screen.findByText("Save your recovery phrase")).toBeTruthy();
    expect(screen.getByText("fjord")).toBeTruthy();
    expect(client.getQueryData(RELEASED_KEY)).toBeUndefined();
  });
});

describe("coming back online", () => {
  const query = (queryKey: string[]) => ({ queryKey }) as unknown as Query;

  it("never re-runs a read whose GET has side effects", async () => {
    expect(refetchOnReconnect(query(["break-glass-outgoing", "f1", "conn-1"]))).toBe(false);
    expect(refetchOnReconnect(query(["extract", "doc-1"]))).toBe(false);
    expect(refetchOnReconnect(query(["members", "fam-A"]))).toBe(true);
  });

  it("offline → online refreshes ordinary views but not the side-effecting ones", async () => {
    client = createQueryClient();
    client.mount();
    const runs: Record<string, number> = { extract: 0, "break-glass-outgoing": 0, members: 0 };
    const stop = Object.keys(runs).map((prefix) =>
      // staleTime 0, as ParseDocumentPage's extract query has: stale the moment it lands.
      new QueryObserver(client, {
        queryKey: [prefix, "id-1"],
        queryFn: async () => ++runs[prefix],
        staleTime: 0,
      }).subscribe(() => {}),
    );
    await waitFor(() => expect(runs).toEqual({ extract: 1, "break-glass-outgoing": 1, members: 1 }));

    onlineManager.setOnline(false);
    onlineManager.setOnline(true);

    await waitFor(() => expect(runs.members).toBe(2));
    await settle();
    expect(runs.extract).toBe(1);
    expect(runs["break-glass-outgoing"]).toBe(1);
    stop.forEach((unsubscribe) => unsubscribe());
    client.unmount();
  });
});

it("does not dispatch a mutation whose async preparation crossed an identity boundary", async () => {
  await appClient(true);
  let prepared!: () => void;
  const gate = new Promise<void>((r) => { prepared = r; });
  const dispatch = vi.fn(async () => ({ id: "old-owner-data" }));
  const save = new MutationObserver(client, { mutationFn: dispatch, onMutate: () => gate });
  const result = save.mutate().catch((e: unknown) => e);
  await settle(); clearTokens(); await saveTokens(tokens("B")); prepared();
  expect(await result).toBeInstanceOf(NetworkError); expect(dispatch).not.toHaveBeenCalled();
});

it("keeps the captured mutation owner when observer options change before a late rollback", async () => {
  await appClient(true);
  let refuse!: (error: Error) => void;
  const gate = new Promise<never>((_resolve, reject) => { refuse = reject; });
  const key = ["connections", "old-family"];
  const options = { mutationFn: () => gate, onError: () => { client.setQueryData(key, ["old-PHI"]); } };
  const save = new MutationObserver(client, options);
  const result = save.mutate().catch(() => {}); await settle();
  save.setOptions({ ...options }); clearTokens(); await saveTokens(tokens("B"));
  refuse(new Error("refused")); await result;
  expect(client.getQueryData(key)).toBeUndefined();
});

it("reads the lists again when the private key arrives, and keeps the note while that fails", async () => {
  await appClient(false);
  const stop = rereadWhenPrivateKeyArrives(client);
  const path = "/families/f1/records?limit=200";
  let answer = async () => { notePrivateOmitted(path, true); return ["shared"]; };
  const shown = new QueryObserver(client, { queryKey: ["records", "f1"], queryFn: () => answer(), staleTime: Infinity });
  const link = vi.fn(async () => "link");
  const opened = new QueryObserver(client, { queryKey: RELEASED_KEY, queryFn: link });
  const stops = [shown.subscribe(() => {}), opened.subscribe(() => {})];
  await waitFor(() => expect(shown.getCurrentResult().data).toEqual(["shared"]));
  client.setQueryData(["records", "f1", "another page"], ["shared"]);
  client.setQueryData(["import-staging", "f1"], "the picked file");
  // Left out on a page that is closed by now: its note ends once the open lists are answered.
  notePrivateOmitted("/families/f1/lab-panels", true);

  answer = async () => { throw new Error("offline"); };
  privateKeyArrived("f1");
  await waitFor(() => expect(shown.getCurrentResult().isError).toBe(true));
  expect(shown.getCurrentResult().data).toEqual(["shared"]);
  expect(hasPrivateOmitted(["records"], null, "f1")).toBe(true);
  // A save written into the list says nothing about the rest of it.
  client.setQueryData(["records", "f1"], ["shared", "saved"]);
  expect(hasPrivateOmitted(["records"], null, "f1")).toBe(true);
  expect(client.getQueryData(["records", "f1", "another page"])).toBeUndefined();
  expect(client.getQueryData(["import-staging", "f1"])).toBe("the picked file");

  answer = async () => { notePrivateOmitted(path, false); return ["shared", "private"]; };
  await shown.refetch();
  expect(shown.getCurrentResult().data).toEqual(["shared", "private"]);
  expect(hasPrivateOmitted(["records"], null, "f1")).toBe(false);
  await waitFor(() => expect(hasPrivateOmitted(["lab-panels"], null, "f1")).toBe(false));
  expect(link).toHaveBeenCalledTimes(1);
  stops.forEach((end) => end());
  stop();
  clearPrivateOmitted();
});

it("forgets the note of a page that closes before its list is read again", async () => {
  await appClient(false);
  const stop = rereadWhenPrivateKeyArrives(client);
  let reads = 0;
  const page = new QueryObserver(client, { queryKey: ["records", "f1"], queryFn: async ({ signal }) => {
    reads += 1;
    if (reads > 1) return new Promise<string[]>((_, reject) => signal.addEventListener("abort", () => reject(new Error("aborted"))));
    notePrivateOmitted("/families/f1/records", true);
    return ["shared"];
  } });
  const end = page.subscribe(() => {});
  await waitFor(() => expect(page.getCurrentResult().data).toEqual(["shared"]));
  privateKeyArrived("f1");
  await waitFor(() => expect(reads).toBe(2));
  expect(hasPrivateOmitted(["records"], null, "f1")).toBe(true);
  end();
  await waitFor(() => expect(hasPrivateOmitted(["records"], null, "f1")).toBe(false));
  expect(client.getQueryData(["records", "f1"])).toBeUndefined();
  stop();
  clearPrivateOmitted();
});

it("reads a list again that a switched-off part of the page shares", async () => {
  await appClient(false);
  const stop = rereadWhenPrivateKeyArrives(client);
  let rows = ["shared"];
  const queryKey = ["records", "f1"];
  const page = new QueryObserver(client, { queryKey, queryFn: async () => {
    notePrivateOmitted("/families/f1/records", rows.length === 1);
    return rows;
  } });
  const ends = [page.subscribe(() => {})];
  await waitFor(() => expect(page.getCurrentResult().data).toEqual(["shared"]));
  ends.push(new QueryObserver(client, { queryKey, queryFn: skipToken, enabled: false }).subscribe(() => {}));
  rows = ["shared", "private"];
  privateKeyArrived("f1");
  expect(page.getCurrentResult().data).toEqual(["shared"]);
  await waitFor(() => expect(page.getCurrentResult().data).toEqual(["shared", "private"]));
  await waitFor(() => expect(hasPrivateOmitted(["records"], null, "f1")).toBe(false));
  ends.forEach((end) => end());
  stop();
  clearPrivateOmitted();
});

it("reads a closed dialog's list again, so it never opens on the short one", async () => {
  await appClient(false);
  const stop = rereadWhenPrivateKeyArrives(client);
  const path = "/families/f1/supplements?member_id=m1";
  let rows = ["shared"];
  const queryFn = async () => { notePrivateOmitted(path, rows.length === 1); return rows; };
  const dialog = new QueryObserver(client, { queryKey: ["supplements", "f1", "dose"], queryFn });
  const end = dialog.subscribe(() => {});
  await waitFor(() => expect(dialog.getCurrentResult().data).toEqual(["shared"]));
  dialog.setOptions({ queryKey: ["supplements", "f1", "dose"], queryFn, enabled: false });
  rows = ["shared", "private"];
  privateKeyArrived("f1");
  await waitFor(() => expect(dialog.getCurrentResult().data).toEqual(["shared", "private"]));
  await waitFor(() => expect(hasPrivateOmitted(["supplements"], "m1")).toBe(false));
  end();
  stop();
  clearPrivateOmitted();
});

it("reads each open list once more when several first answers arrive late", async () => {
  await appClient(false);
  const stop = rereadWhenPrivateKeyArrives(client);
  const land: (() => void)[] = [];
  let asked = 0;
  const ends = [0, 1, 2, 3].map((n) => {
    const path = `/families/f1/list-${n}`;
    return new QueryObserver(client, { queryKey: [`list-${n}`, "f1"], queryFn: async () => {
      asked += 1;
      if (land.length >= 4) { notePrivateOmitted(path, false); return ["whole"]; }
      const sentAt = privateKeyArrivals();
      await new Promise<void>((done) => land.push(done));
      notePrivateOmitted(path, true, undefined, sentAt);
      return ["short"];
    } }).subscribe(() => {});
  });
  privateKeyArrived("f1");
  for (const answer of land) { answer(); await new Promise((done) => setTimeout(done, 5)); }
  await waitFor(() => expect([0, 1, 2, 3].map((n) => client.getQueryData([`list-${n}`, "f1"]))).toEqual(Array(4).fill(["whole"])));
  expect(asked).toBe(8);
  expect(hasPrivateOmitted([0, 1, 2, 3].map((n) => `list-${n}`), null, "f1")).toBe(false);
  ends.forEach((end) => end());
  stop();
  clearPrivateOmitted();
});

it("asks again for a first read that was sent before the private key arrived", async () => {
  await appClient(false);
  const stop = rereadWhenPrivateKeyArrives(client);
  const path = "/families/f1/supplements";
  let land = () => {};
  const answers = [
    async () => {
      const sentAt = privateKeyArrivals();
      await new Promise<void>((done) => { land = done; });
      notePrivateOmitted(path, true, undefined, sentAt);
      return ["shared"];
    },
    async () => { notePrivateOmitted(path, false); return ["shared", "private"]; },
  ];
  const shown = new QueryObserver(client, { queryKey: ["supplements", "f1"], queryFn: () => answers.shift()!() });
  const end = shown.subscribe(() => {});
  privateKeyArrived("f1");
  land();
  await waitFor(() => expect(shown.getCurrentResult().data).toEqual(["shared", "private"]));
  await waitFor(() => expect(hasPrivateOmitted(["supplements"], null, "f1")).toBe(false));
  end();
  stop();
  clearPrivateOmitted();
});

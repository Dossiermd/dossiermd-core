// Regression cover for "the app stays broken after the server comes back".
//
// The banner said "Not connected" and offered nothing to do about it. Every query that failed
// while the server was unreachable stayed in `error` after the next successful request cleared
// the banner — the app was back, the page still showed "couldn't load" until a full reload.
// These cases drive the real offline store and the app's real QueryClient configuration.
import { QueryClientProvider, useQuery, type QueryClient } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { markOffline, markOnline, resetOfflineState } from "@/lib/offlineState";
import { createQueryClient } from "@/lib/queryClient";
import { OfflineBanner } from "./OfflineBanner";

let client: QueryClient;
/** The banner's server probe goes through the real api layer; this is the wire under it. */
let wire: ReturnType<typeof vi.fn>;

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** What a live DossierMD answers to the probe. */
const answered = () =>
  new Response(JSON.stringify({ demo_enabled: false }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
/** What fetch does when the host can't be reached at all. */
const unreachable = () => Promise.reject(new TypeError("Failed to fetch"));

/** A page's read, mounted beside the banner so it is an ACTIVE query. */
function Reader({ queryKey, fn }: { queryKey: string; fn: () => Promise<string> }) {
  const q = useQuery({ queryKey: [queryKey], queryFn: fn });
  return <p>{`${queryKey}:${q.status}`}</p>;
}

/** A generic stand-in for any page that checks `isError` BEFORE `data`
 *  (`if (member.isError || !member.data) "Person not found"`), so a failed refresh replaces what
 *  it had on screen. PersonPage had this shape until the failed-read repair; the hazard is the shape. */
function PersonLike({ fn }: { fn: () => Promise<string> }) {
  const member = useQuery({ queryKey: ["member"], queryFn: fn });
  if (member.isLoading) return <p>loading</p>;
  if (member.isError || !member.data) return <p>Person not found</p>;
  return <p>{`person:${member.data}`}</p>;
}

function renderShell(readers: { key: string; fn: () => Promise<string> }[]) {
  return render(
    <QueryClientProvider client={client}>
      <OfflineBanner />
      {readers.map((r) => (
        <Reader key={r.key} queryKey={r.key} fn={r.fn} />
      ))}
    </QueryClientProvider>,
  );
}

const tryAgain = () => screen.getByRole("button", { name: /Try again|Trying…/ });
const probed = () => wire.mock.calls.filter(([url]) => String(url).endsWith("/instance-info"));

beforeEach(() => {
  resetOfflineState();
  client = createQueryClient();
  wire = vi.fn(unreachable);
  vi.stubGlobal("fetch", wire);
});

afterEach(() => {
  // Unmount first: resetting the store under a mounted banner re-renders it outside act() and,
  // in a case that ends offline, fires the recovery effect during teardown.
  cleanup();
  client.clear();
  resetOfflineState();
  vi.unstubAllGlobals();
});

describe("OfflineBanner", () => {
  it("renders nothing while online", () => {
    renderShell([]);
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("names the server only while this device is on a network", () => {
    const onLine = vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    renderShell([]);
    act(() => markOffline());
    expect(screen.getByRole("status").textContent).toContain("Can't reach your DossierMD server — ");
    onLine.mockReturnValue(false);
    act(() => void window.dispatchEvent(new Event("offline")));
    expect(screen.getByRole("status").textContent).toContain("Not connected — ");
    onLine.mockRestore();
  });

  it("theTryAgainButtonRefetchesTheReadsThatHaveNoAnswer", async () => {
    const people = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue("ok");
    const flags = vi.fn().mockResolvedValue("ok");
    renderShell([
      { key: "people", fn: people },
      { key: "flags", fn: flags },
    ]);
    await screen.findByText("people:error");
    await screen.findByText("flags:success");
    act(() => markOffline());

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    // The read that failed is asked again (the probe went nowhere, so it is the button that
    // asked, not the recovery path)…
    await screen.findByText("people:success");
    expect(people).toHaveBeenCalledTimes(2);
    // …and the read that already has its answer is left alone: nobody knows yet whether the
    // server can be reached, and a failed refresh would swap its data for an error.
    expect(flags).toHaveBeenCalledTimes(1);
  });

  it("tryAgainWhileStillUnreachableKeepsCachedDataOnScreen", async () => {
    const member = vi.fn().mockResolvedValueOnce("Alice").mockRejectedValue(new Error("offline"));
    render(
      <QueryClientProvider client={client}>
        <OfflineBanner />
        <PersonLike fn={member} />
      </QueryClientProvider>,
    );
    await screen.findByText("person:Alice");
    // Some other request timed out: the banner is up, the person already loaded is still shown.
    act(() => markOffline());

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(tryAgain().textContent).toBe("Try again"));
    await new Promise((r) => setTimeout(r, 20));

    // Pressing the one control on the banner while the link is still down must not turn the
    // person on screen into "Person not found — They may have been removed".
    expect(screen.queryByText("Person not found")).toBeNull();
    expect(screen.getByText("person:Alice")).toBeTruthy();
    expect(member).toHaveBeenCalledTimes(1);
    // What it did instead: asked the server once, which did not answer, so the banner stays.
    expect(probed()).toHaveLength(1);
    expect(screen.getByRole("status")).toBeTruthy();
  });

  it("tryAgainAsksTheServerWhenEveryReadHasItsAnswer", async () => {
    const flags = vi.fn().mockResolvedValue("ok");
    renderShell([{ key: "flags", fn: flags }]);
    await screen.findByText("flags:success");
    // A save failed: the banner is up though every read on screen is fine.
    act(() => markOffline());
    wire.mockImplementation(async () => answered());

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    // One small request finds out whether the server answers; it does, so the banner clears.
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    expect(probed()).toHaveLength(1);
    expect(flags).toHaveBeenCalledTimes(1);
  });

  it("theTryAgainButtonStaysEnabledWhileTheRefetchRuns", async () => {
    const slow = deferred<string>();
    // Has data from before the outage AND a refresh that failed: an errored read with data is
    // exactly the case where TanStack's default (cancelRefetch: true) would abandon the read in
    // flight and send another.
    const people = vi
      .fn()
      .mockResolvedValueOnce("before")
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(slow.promise)
      .mockResolvedValue("ok");
    renderShell([{ key: "people", fn: people }]);
    await screen.findByText("people:success");
    await act(() => client.refetchQueries({ queryKey: ["people"] }));
    await screen.findByText("people:error");
    act(() => markOffline());
    const probe = deferred<Response>();
    wire.mockReturnValue(probe.promise);

    const button = tryAgain() as HTMLButtonElement;
    await userEvent.click(button);
    await waitFor(() => expect(people).toHaveBeenCalledTimes(3));

    // A slow link can take the whole request deadline to answer; the one way out of the banner
    // must not lock itself for that long (Android's "Retrying…" did) — but it does say
    // that it is trying, so a press is not met with nothing.
    expect(button.disabled).toBe(false);
    expect(button.textContent).toBe("Trying…");
    expect(button.getAttribute("aria-busy")).toBe("true");
    // Pressing again joins what is already in flight rather than piling duplicate requests onto
    // a link that is already struggling.
    await userEvent.click(button);
    expect(people).toHaveBeenCalledTimes(3);
    expect(probed()).toHaveLength(1);

    await act(async () => {
      slow.resolve("ok");
      probe.reject(new TypeError("Failed to fetch"));
    });
    await waitFor(() => expect(client.getQueryData(["people"])).toBe("ok"));
    await waitFor(() => expect(button.textContent).toBe("Try again"));
    expect(button.getAttribute("aria-busy")).toBe("false");
    expect(people).toHaveBeenCalledTimes(3);
  });

  it("tryingLastsUntilTheLatestPressSettles", async () => {
    // Each press waits on its own reads; the label belongs to the LAST one. An earlier press
    // settling while a later one still runs must not say the app has stopped trying.
    const first = deferred<string>();
    const second = deferred<string>();
    const people = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(first.promise);
    const notes = vi
      .fn()
      .mockResolvedValueOnce("ok")
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(second.promise);
    renderShell([
      { key: "people", fn: people },
      { key: "notes", fn: notes },
    ]);
    await screen.findByText("people:error");
    await screen.findByText("notes:success");
    act(() => markOffline());

    // The first press asks the one read with no answer.
    await userEvent.click(tryAgain());
    await waitFor(() => expect(people).toHaveBeenCalledTimes(2));
    // Another read fails meanwhile, and a second press asks it (joining the first read).
    await act(() => client.refetchQueries({ queryKey: ["notes"] }));
    await screen.findByText("notes:error");
    await userEvent.click(tryAgain());
    await waitFor(() => expect(notes).toHaveBeenCalledTimes(3));
    expect(people).toHaveBeenCalledTimes(2);

    // The first press settles; the second is still waiting on its read.
    await act(async () => first.resolve("ok"));
    await screen.findByText("people:success");
    await act(() => new Promise((r) => setTimeout(r, 20)));
    expect(tryAgain().textContent).toBe("Trying…");

    await act(async () => second.resolve("ok"));
    await waitFor(() => expect(tryAgain().textContent).toBe("Try again"));
  });

  it("theRecoveryJoinsTheReadWhoseAnswerClearedTheBanner", async () => {
    const answer = deferred<string>();
    const people = vi
      .fn()
      .mockResolvedValueOnce("before")
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(answer.promise)
      .mockResolvedValue("again");
    renderShell([{ key: "people", fn: people }]);
    await screen.findByText("people:success");
    // A refresh failed: the read keeps its data but is in `error`.
    await act(() => client.refetchQueries({ queryKey: ["people"] }));
    await screen.findByText("people:error");
    // It is asked again, and that request is still on the wire when the outage is noticed…
    act(() => {
      void client.refetchQueries({ queryKey: ["people"] });
    });
    await waitFor(() => expect(people).toHaveBeenCalledTimes(3));
    act(() => markOffline());
    // …and then gets through, which is what clears the banner. The recovery must join it, not
    // cancel it and send the same read again (TanStack's default, cancelRefetch: true).
    act(() => markOnline());
    await act(async () => answer.resolve("after"));

    await waitFor(() => expect(client.getQueryData(["people"])).toBe("after"));
    await screen.findByText("people:success");
    expect(people).toHaveBeenCalledTimes(3);
  });

  it("erroredQueriesRefetchWhenMarkOnlineFollowsMarkOffline", async () => {
    const people = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue("ok");
    const flags = vi.fn().mockResolvedValue("ok");
    renderShell([
      { key: "people", fn: people },
      { key: "flags", fn: flags },
    ]);
    await screen.findByText("people:error");
    await screen.findByText("flags:success");

    act(() => markOffline());
    // Some other request reached the server: the app is back, so the page must not keep
    // showing the reads that failed while it was away.
    act(() => markOnline());

    await screen.findByText("people:success");
    expect(people).toHaveBeenCalledTimes(2);
    // A read that already has its answer is left alone — the reconnect is not a reload.
    expect(flags).toHaveBeenCalledTimes(1);
  });

  it("aBannerMountedOverAnAlreadyFailedReadDoesNotResendIt", async () => {
    // Only a way BACK from offline is a recovery. Mounting (or re-rendering) the banner while the
    // app is online is not one, whatever failed before it.
    const people = vi.fn().mockRejectedValueOnce(new Error("422")).mockResolvedValue("ok");
    const shell = (banner: boolean) => (
      <QueryClientProvider client={client}>
        {banner && <OfflineBanner />}
        <Reader queryKey="people" fn={people} />
      </QueryClientProvider>
    );
    const { rerender } = render(shell(false));
    await screen.findByText("people:error");

    rerender(shell(true));
    // markOnline() runs on every successful request; with no outage it is not a transition.
    act(() => markOnline());
    rerender(shell(true));

    await new Promise((r) => setTimeout(r, 20));
    expect(people).toHaveBeenCalledTimes(1);
    expect(screen.getByText("people:error")).toBeTruthy();
  });

  it("aReadThatKeepsFailingIsResentOnceNotOnEveryFlap", async () => {
    // A read that can never finish (a payload larger than a slow link carries inside the request
    // deadline, an endpoint that 5xxs) raises the banner each time it fails; any unrelated success
    // clears it. Re-sending it on every recovery kept the banner flapping and the link busy.
    const heavy = vi.fn(async () => {
      markOffline();
      throw new Error("offline");
    });
    renderShell([{ key: "heavy", fn: heavy }]);
    await screen.findByText("heavy:error");

    for (let flap = 0; flap < 5; flap++) {
      act(() => markOnline()); // the notifications poll got through
      await act(() => new Promise((r) => setTimeout(r, 10)));
      act(() => markOffline()); // …and the link dropped again
    }
    // Asked again once after the first recovery, not once per flap.
    expect(heavy).toHaveBeenCalledTimes(2);

    // The person can still ask for it.
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(heavy).toHaveBeenCalledTimes(3));
  });

  it("aReadThatRecoveredIsResentAfterTheNextOutage", async () => {
    // The once-per-failure limit is lifted by an answer: a read that got through is a new read
    // the next time an outage takes it down.
    const people = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline")) // the first outage
      .mockRejectedValueOnce(new Error("offline")) // its recovery was a flap
      .mockResolvedValueOnce("ok") // the person pressed Try again
      .mockRejectedValueOnce(new Error("offline")) // a later outage
      .mockResolvedValue("ok"); // …and its recovery
    renderShell([{ key: "people", fn: people }]);
    await screen.findByText("people:error");
    act(() => markOffline());
    act(() => markOnline());
    await waitFor(() => expect(people).toHaveBeenCalledTimes(2));
    await screen.findByText("people:error");

    act(() => markOffline());
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("people:success");

    await act(() => client.refetchQueries({ queryKey: ["people"] }));
    await screen.findByText("people:error");
    act(() => markOnline());

    await screen.findByText("people:success");
    expect(people).toHaveBeenCalledTimes(5);
  });
});

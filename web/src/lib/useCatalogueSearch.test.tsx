/**
 * The catalogue typeahead's state machine (web twin of Android
 * `CatalogueSearch` in `ui/SupplementsScreen.kt`): what the picker may honestly claim about the
 * text now typed. `answeredNothing` is the ONE state in which "add it as custom" is offered, so a
 * failed read, a read still running and a keystroke still inside its pause must never look like it.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import {
  CATALOGUE_DEBOUNCE_MS,
  CATALOGUE_FULL_QUERY,
  CATALOGUE_MIN_QUERY,
  CATALOGUE_SUGGESTIONS_NOTE,
  CatalogueScopeNote,
  CatalogueSearchNotice,
  type CatalogueAnswer,
  useCatalogueSearch,
} from "./useCatalogueSearch";

type Search = (q: string, signal: AbortSignal) => Promise<string[]>;
type ScopedSearch = (q: string, signal: AbortSignal) => Promise<CatalogueAnswer<string>>;

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function setup(query: string, search: Search, enabled = true) {
  return setupScoped(query, (q, signal) => search(q, signal).then((items) => ({ items, scope: null })), enabled);
}

function setupScoped(query: string, search: ScopedSearch, enabled = true) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  return renderHook(
    (props: { query: string; enabled: boolean }) =>
      useCatalogueSearch({ queryKey: ["catalogue"], query: props.query, search, enabled: props.enabled }),
    { wrapper, initialProps: { query, enabled } },
  );
}

const pause = (ms = CATALOGUE_DEBOUNCE_MS + 150) => new Promise((r) => setTimeout(r, ms));

describe("useCatalogueSearch", () => {
  it("shares Android's pause and length floor", () => {
    // Android CATALOGUE_DEBOUNCE_MS / CATALOGUE_MIN_QUERY (ui/SupplementsScreen.kt).
    expect(CATALOGUE_DEBOUNCE_MS).toBe(250);
    expect(CATALOGUE_MIN_QUERY).toBe(2);
  });

  it("asks nothing for a single character, and says so as idle rather than as no matches", async () => {
    const search = vi.fn<Search>().mockResolvedValue([]);
    const { result } = setup("m", search);

    expect(result.current.status).toBe("idle");
    await pause();
    expect(search).not.toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
    expect(result.current.answeredNothing).toBe(false);
  });

  it("browses once for the empty query", async () => {
    const search = vi.fn<Search>().mockResolvedValue(["Vitamin D"]);
    const { result } = setup("", search);

    await waitFor(() => expect(result.current.status).toBe("ok"));
    expect(search).toHaveBeenCalledTimes(1);
    expect(search.mock.calls[0][0]).toBe("");
    expect(result.current.items).toEqual(["Vitamin D"]);
  });

  it("asks once per pause in typing, for the text the pause settled on", async () => {
    const search = vi.fn<Search>().mockResolvedValue([]);
    const { result, rerender } = setup("", search);
    await waitFor(() => expect(result.current.status).toBe("ok"));

    for (const typed of ["me", "met", "metf", "metfo "]) rerender({ query: typed, enabled: true });
    // Still inside the pause: the text now typed has not been asked, so it is not answered.
    expect(result.current.status).toBe("loading");
    expect(result.current.answeredNothing).toBe(false);

    await waitFor(() => expect(result.current.status).toBe("ok"));
    await pause();
    expect(search.mock.calls.map((c) => c[0])).toEqual(["", "metfo"]);
  });

  it("is loading while the read runs, and answered-nothing only once it has answered", async () => {
    const read = deferred<string[]>();
    const search = vi.fn<Search>().mockReturnValue(read.promise);
    const { result } = setup("metformin", search);

    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    expect(result.current.status).toBe("loading");
    expect(result.current.answeredNothing).toBe(false);

    await act(async () => read.resolve([]));
    await waitFor(() => expect(result.current.status).toBe("ok"));
    expect(result.current.answeredNothing).toBe(true);
  });

  it("reports a failed read as failed — never as an answer with nothing in it", async () => {
    const search = vi.fn<Search>().mockRejectedValue(new Error("unreachable"));
    const { result } = setup("metformin", search);

    await waitFor(() => expect(result.current.status).toBe("failed"));
    expect(result.current.items).toEqual([]);
    expect(result.current.answeredNothing).toBe(false);
  });

  it("retries the same query: loading while it runs, answered once it lands", async () => {
    const search = vi.fn<Search>().mockRejectedValueOnce(new Error("unreachable"));
    const { result } = setup("metformin", search);
    await waitFor(() => expect(result.current.status).toBe("failed"));

    const retry = deferred<string[]>();
    search.mockReturnValue(retry.promise);
    act(() => result.current.retry());
    await waitFor(() => expect(search).toHaveBeenCalledTimes(2));
    expect(search.mock.calls[1][0]).toBe("metformin");
    expect(result.current.status).toBe("loading");

    await act(async () => retry.resolve(["Metformin"]));
    await waitFor(() => expect(result.current.status).toBe("ok"));
    expect(result.current.items).toEqual(["Metformin"]);
    expect(result.current.answeredNothing).toBe(false);
  });

  it("cancels a superseded read through its signal, and keeps the last answer on screen meanwhile", async () => {
    const signals: AbortSignal[] = [];
    const search = vi.fn<Search>((q, signal) => {
      signals.push(signal);
      return q === "vit" ? Promise.resolve(["Vitamin C"]) : new Promise<string[]>(() => {});
    });
    const { result, rerender } = setup("vit", search);
    await waitFor(() => expect(result.current.status).toBe("ok"));

    rerender({ query: "vitamin", enabled: true });
    await waitFor(() => expect(search).toHaveBeenCalledTimes(2));
    // The previous answer stays visible, but it does not answer the text now typed.
    expect(result.current.items).toEqual(["Vitamin C"]);
    expect(result.current.status).toBe("loading");

    rerender({ query: "vitamin d", enabled: true });
    await waitFor(() => expect(search).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(signals[1].aborted).toBe(true));
  });

  it("is idle and asks nothing while disabled", async () => {
    const search = vi.fn<Search>().mockResolvedValue([]);
    const { result } = setup("metformin", search, false);

    await pause();
    expect(search).not.toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
  });
});

describe("CatalogueSearchNotice", () => {
  it("says Searching above a retained answer, which answers the PREVIOUS text", () => {
    // Android CatalogueSearchNotice says it whenever loading. Without it the list kept on screen
    // while the next read runs reads as the answer to what is typed now.
    render(
      <CatalogueSearchNotice
        search={{ status: "loading", items: ["Vitamin C"], answeredNothing: false, suggestionsOnly: false, retry: () => {} }}
      />,
    );
    expect(screen.getByText("Searching…")).toBeTruthy();
  });
});

describe("catalogue scope", () => {
  it("keeps the typing floor apart from the full-catalogue threshold", () => {
    expect(CATALOGUE_MIN_QUERY).toBe(2);
    expect(CATALOGUE_FULL_QUERY).toBe(3);
    expect(CATALOGUE_SUGGESTIONS_NOTE).toBe("Type 3 or more characters to search the full catalogue.");
  });

  it("marks a two-character suggestions answer, even an empty one, and clears it at three characters", async () => {
    const search = vi.fn<ScopedSearch>((q) =>
      Promise.resolve(q.length < 3 ? { items: [], scope: "suggestions" } : { items: ["Metformin"], scope: "full" }),
    );
    const { result, rerender } = setupScoped("me", search);
    await waitFor(() => expect(result.current.status).toBe("ok"));
    expect(result.current.suggestionsOnly).toBe(true);
    // An empty suggestions answer may still offer "add as custom", but only beside the scope note.
    expect(result.current.answeredNothing).toBe(true);

    rerender({ query: "met", enabled: true });
    await waitFor(() => expect(search).toHaveBeenLastCalledWith("met", expect.anything()));
    await waitFor(() => expect(result.current.status).toBe("ok"));
    expect(result.current.suggestionsOnly).toBe(false);
    expect(result.current.items).toEqual(["Metformin"]);
  });

  it("never marks the empty-query browse, nor an answer that names no scope", async () => {
    const browse = setupScoped("", () => Promise.resolve({ items: ["Vitamin D"], scope: "suggestions" }));
    await waitFor(() => expect(browse.result.current.status).toBe("ok"));
    expect(browse.result.current.suggestionsOnly).toBe(false);

    const old = setupScoped("me", () => Promise.resolve({ items: [], scope: null }));
    await waitFor(() => expect(old.result.current.status).toBe("ok"));
    expect(old.result.current.suggestionsOnly).toBe(false);
  });

  it("renders the note only for a suggestions answer", () => {
    const base = { status: "ok" as const, items: [], answeredNothing: true, retry: () => {} };
    const { rerender } = render(<CatalogueScopeNote search={{ ...base, suggestionsOnly: true }} />);
    expect(screen.getByText(CATALOGUE_SUGGESTIONS_NOTE)).toBeTruthy();
    rerender(<CatalogueScopeNote search={{ ...base, suggestionsOnly: false }} />);
    expect(screen.queryByText(CATALOGUE_SUGGESTIONS_NOTE)).toBeNull();
  });
});

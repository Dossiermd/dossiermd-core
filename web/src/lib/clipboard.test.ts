/**
 * useClipboard must only report success once the browser has actually written the text.
 * On a self-hoster's plain-http LAN origin `navigator.clipboard` is undefined, so a failed copy
 * is the NORMAL path there — claiming "copied" would leave the user pasting stale content.
 */
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useClipboard } from "./clipboard";

function stubClipboard(value: unknown) {
  Object.defineProperty(navigator, "clipboard", { value, configurable: true });
}

afterEach(() => {
  stubClipboard(undefined);
});

describe("useClipboard", () => {
  it("resolves true and marks the text copied only after writeText succeeds", async () => {
    let finish: () => void = () => {};
    const writeText = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
    stubClipboard({ writeText });
    const { result } = renderHook(() => useClipboard());

    let pending!: Promise<boolean>;
    act(() => {
      pending = result.current.copy("https://example.test/s/abc");
    });
    // Still waiting on the browser: nothing may claim success yet.
    expect(result.current.copied).toBeNull();

    let ok: boolean | undefined;
    await act(async () => {
      finish();
      ok = await pending;
    });
    expect(ok).toBe(true);
    expect(writeText).toHaveBeenCalledWith("https://example.test/s/abc");
    expect(result.current.copied).toBe("https://example.test/s/abc");
    expect(result.current.failed).toBeNull();
  });

  it("resolves false, never marks copied and records the failure when writeText rejects", async () => {
    stubClipboard({ writeText: vi.fn().mockRejectedValue(new Error("NotAllowedError")) });
    const { result } = renderHook(() => useClipboard());

    let ok: boolean | undefined;
    await act(async () => {
      ok = await result.current.copy("secret-link");
    });
    expect(ok).toBe(false);
    expect(result.current.copied).toBeNull();
    expect(result.current.failed).toBe("secret-link");
  });

  it("resolves false when the clipboard API is missing (plain-http origin)", async () => {
    stubClipboard(undefined);
    const { result } = renderHook(() => useClipboard());

    let ok: boolean | undefined;
    await act(async () => {
      ok = await result.current.copy("secret-link");
    });
    expect(ok).toBe(false);
    expect(result.current.copied).toBeNull();
    expect(result.current.failed).toBe("secret-link");
  });

  it("clears an earlier failure once a later copy succeeds", async () => {
    const writeText = vi.fn().mockRejectedValueOnce(new Error("denied")).mockResolvedValue(undefined);
    stubClipboard({ writeText });
    const { result } = renderHook(() => useClipboard());

    await act(async () => {
      await result.current.copy("a");
    });
    expect(result.current.failed).toBe("a");
    await act(async () => {
      await result.current.copy("a");
    });
    expect(result.current.failed).toBeNull();
    expect(result.current.copied).toBe("a");
  });
});

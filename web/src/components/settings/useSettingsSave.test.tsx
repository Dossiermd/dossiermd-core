import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useSettingsSave } from "./useSettingsSave";

describe("useSettingsSave", () => {
  it("serializes one control and rolls back to the earlier confirmed receipt", async () => {
    let first!: (value: string) => void;
    const write = vi.fn().mockImplementationOnce(() => new Promise<string>(r => { first = r; }))
      .mockRejectedValueOnce(new Error("503"));
    const { result } = renderHook(() => useSettingsSave({ ownerKey: "A", confirmed: "auto", write, scope: "account" }));
    act(() => { result.current.select("mdy"); result.current.select("ymd"); });
    await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    await act(async () => first("mdy"));
    expect(write).toHaveBeenCalledTimes(2);
    expect(result.current.value).toBe("mdy");
    expect(result.current.attempted).toBe("ymd");
    expect(result.current.phase).toBe("failed");
    write.mockResolvedValueOnce("ymd");
    await act(async () => result.current.retry());
    expect(result.current.value).toBe("ymd");
    expect(result.current.phase).toBe("saved");
  });
  it("retires queued work and visible receipts synchronously when the owner changes", async () => {
    let finish!: (v: string) => void;
    const write = vi.fn(() => new Promise<string>(r => { finish = r; }));
    const { result, rerender } = renderHook(({ ownerKey }) => useSettingsSave({
      ownerKey, confirmed: "auto", write, scope: "family",
    }), { initialProps: { ownerKey: "A:one" } });
    act(() => { result.current.select("mdy"); result.current.select("ymd"); });
    await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    rerender({ ownerKey: "A:two" });
    await act(async () => finish("mdy"));
    expect(result.current.phase).toBe("idle");
    expect(result.current.attempted).toBeNull();
    expect(result.current.value).toBe("auto");
    expect(write).toHaveBeenCalledTimes(1);
  });
  it("retains a retry across external authority changes", async () => {
    const write = vi.fn(async () => { throw new Error("offline"); });
    const { result, rerender } = renderHook(({ confirmed }) => useSettingsSave({
      ownerKey: "A", confirmed, write, scope: "account",
    }), { initialProps: { confirmed: "auto" } });
    await act(async () => result.current.select("mdy"));
    rerender({ confirmed: "dmy" });
    expect(result.current.value).toBe("dmy");
    expect(result.current.attempted).toBe("mdy");
    expect(result.current.phase).toBe("failed");
  });
});

// The Combobox tells its parent when its popover is open, so an enclosing
// dialog can keep a stray Escape from closing everything. It reported its internal `open` flag,
// which turned true on focus even with nothing showing, never turned false on blur, and was never
// reported false on unmount — so the parent's guard stuck on and Escape stopped closing the
// dialog at all. It now reports only a VISIBLE popover, closes on blur, and says false on unmount.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Combobox } from "./combobox";

const ITEMS = [{ label: "Ketones" }, { label: "Kefir" }];

function Harness({ onOpenChange, initial = "" }: { onOpenChange: (o: boolean) => void; initial?: string }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <label htmlFor="cb">Name</label>
      <Combobox id="cb" value={value} onChange={setValue} items={ITEMS} onOpenChange={onOpenChange} />
    </>
  );
}

const last = (fn: ReturnType<typeof vi.fn>) => fn.mock.calls[fn.mock.calls.length - 1]?.[0];

describe("Combobox open-state reporting", () => {
  afterEach(cleanup);

  it("focusing a field with nothing to suggest never reports open", () => {
    const onOpenChange = vi.fn();
    render(<Harness onOpenChange={onOpenChange} />);
    fireEvent.focus(screen.getByLabelText("Name"));
    expect(onOpenChange).not.toHaveBeenCalledWith(true);
    expect(screen.getByLabelText("Name").getAttribute("aria-expanded")).toBe("false");
  });

  it("reports open while suggestions show, and closed once focus leaves the field", () => {
    const onOpenChange = vi.fn();
    render(<Harness onOpenChange={onOpenChange} />);
    const input = screen.getByLabelText("Name");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "ke" } });
    expect(screen.getByRole("listbox")).toBeTruthy();
    expect(last(onOpenChange)).toBe(true);
    // Tabbing away is a blur with no pointer event.
    fireEvent.blur(input);
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(last(onOpenChange)).toBe(false);
  });

  it("reports closed when it unmounts while open", () => {
    const onOpenChange = vi.fn();
    const { unmount } = render(<Harness onOpenChange={onOpenChange} />);
    const input = screen.getByLabelText("Name");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "ke" } });
    expect(last(onOpenChange)).toBe(true);
    unmount();
    expect(last(onOpenChange)).toBe(false);
  });

  it("Escape with suggestions showing closes them and stops there", () => {
    const onOpenChange = vi.fn();
    const outer = vi.fn();
    document.addEventListener("keydown", outer);
    try {
      render(<Harness onOpenChange={onOpenChange} />);
      const input = screen.getByLabelText("Name");
      fireEvent.focus(input);
      fireEvent.change(input, { target: { value: "ke" } });
      fireEvent.keyDown(input, { key: "Escape" });
      expect(screen.queryByRole("listbox")).toBeNull();
      expect(last(onOpenChange)).toBe(false);
      expect(outer).not.toHaveBeenCalled();
    } finally {
      document.removeEventListener("keydown", outer);
    }
  });

  it("Escape with nothing showing is left for the enclosing dialog", () => {
    const outer = vi.fn();
    document.addEventListener("keydown", outer);
    try {
      render(<Harness onOpenChange={vi.fn()} />);
      const input = screen.getByLabelText("Name");
      fireEvent.focus(input);
      fireEvent.keyDown(input, { key: "Escape" });
      expect(outer).toHaveBeenCalledTimes(1);
    } finally {
      document.removeEventListener("keydown", outer);
    }
  });

  it("a pick still lands although the field now closes on blur", () => {
    render(<Harness onOpenChange={vi.fn()} />);
    const input = screen.getByLabelText("Name") as HTMLInputElement;
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "ket" } });
    fireEvent.mouseDown(screen.getByRole("option", { name: "Ketones" }));
    expect(input.value).toBe("Ketones");
  });
});

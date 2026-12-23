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

  // Chromium makes a scrollable list a Tab stop, and this one closes as the field loses focus:
  // Tab landed on the vanishing list and the keyboard position was lost.
  it("keeps its list out of the Tab order", () => {
    render(<Harness onOpenChange={vi.fn()} initial="ke" />);
    fireEvent.focus(screen.getByLabelText("Name"));
    expect(screen.getByRole("listbox").getAttribute("tabindex")).toBe("-1");
  });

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

describe("Combobox highlight", () => {
  afterEach(cleanup);
  const Field = ({ highlightFirst }: { highlightFirst?: boolean }) => {
    const [value, setValue] = useState("");
    return <Combobox value={value} onChange={setValue} items={ITEMS} highlightFirst={highlightFirst} />;
  };
  const input = () => screen.getByRole("combobox") as HTMLInputElement;
  const highlighted = () => {
    const id = input().getAttribute("aria-activedescendant");
    return id && document.getElementById(id)?.textContent;
  };

  it("tells assistive tech which suggestion is highlighted", () => {
    render(<Field />);
    fireEvent.change(input(), { target: { value: "ke" } });
    expect(input().getAttribute("aria-controls")).toBe(screen.getByRole("listbox").id);
    expect(highlighted()).toBe("Ketones");
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    expect(highlighted()).toBe("Kefir");
  });

  it("without a first highlight, Enter keeps the typed text until an arrow key picks", () => {
    render(<Field highlightFirst={false} />);
    fireEvent.change(input(), { target: { value: "ke" } });
    fireEvent.mouseEnter(screen.getAllByRole("option")[0]);
    expect(highlighted()).toBeNull();
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    fireEvent.keyDown(input(), { key: "ArrowUp" });
    expect(highlighted()).toBeNull();
    // The first Enter only closes the list (a form must not submit yet); the next one is the form's.
    expect(fireEvent.keyDown(input(), { key: "Enter" })).toBe(false);
    expect(input().value).toBe("ke");
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(fireEvent.keyDown(input(), { key: "Enter" })).toBe(true);

    fireEvent.change(input(), { target: { value: "k" } });
    fireEvent.change(input(), { target: { value: "ke" } });
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    expect(highlighted()).toBe("Ketones");
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(input().value).toBe("Ketones");
  });

  it("keeps the highlight on the same suggestion when the list changes underneath", () => {
    const List = ({ items }: { items: { label: string }[] }) => (
      <Combobox value="ke" onChange={() => {}} items={items} highlightFirst={false} />
    );
    const { rerender } = render(<List items={ITEMS} />);
    fireEvent.focus(input());
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    expect(highlighted()).toBe("Ketones");
    rerender(<List items={[{ label: "Keratin" }, ...ITEMS]} />);
    expect(highlighted()).toBe("Ketones");
    rerender(<List items={[{ label: "Keratin" }]} />);
    expect(highlighted()).toBeNull();
  });

  it("arrow keys pass suggestions that share a label", () => {
    const items = [{ label: "clinic@example.com", hint: "Dr A" }, { label: "clinic@example.com", hint: "Dr B" }, { label: "c@example.com" }];
    render(<Combobox value="c" onChange={() => {}} items={items} filter={false} highlightFirst={false} />);
    fireEvent.focus(input());
    const seen = [1, 2, 3].map(() => { fireEvent.keyDown(input(), { key: "ArrowDown" }); return highlighted(); });
    expect(seen).toEqual(["clinic@example.comDr A", "clinic@example.comDr B", "c@example.com"]);
  });
});

// Escape in a dialog closes visible suggestions first and the dialog second. Radix listens for
// Escape on the document's capture phase, before the field's own handlers, so the Combobox itself
// keeps the first Escape from it. With nothing showing, Escape belongs to the dialog.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { Combobox } from "./combobox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./dialog";

const ITEMS = [{ label: "Ketones" }, { label: "Kefir" }];

function InDialog({ initial = "" }: { initial?: string }) {
  const [value, setValue] = useState(initial);
  const [open, setOpen] = useState(true);
  const [named, setNamed] = useState(true);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent>
        <DialogTitle>Log</DialogTitle>
        <DialogDescription>Log a reading</DialogDescription>
        {named && (
          <>
            <label htmlFor="cb">Name</label>
            <Combobox id="cb" value={value} onChange={setValue} items={ITEMS} />
          </>
        )}
        <button type="button" onClick={() => setNamed(false)}>Other field</button>
      </DialogContent>
    </Dialog>
  );
}

const field = () => screen.getByLabelText("Name") as HTMLInputElement;
const type = (value: string) => {
  fireEvent.focus(field());
  fireEvent.change(field(), { target: { value } });
};

describe("Combobox in a dialog", () => {
  afterEach(cleanup);

  // Chromium makes a scrollable list a Tab stop, and this one closes as the field loses focus:
  // Tab landed on the vanishing list and the keyboard position was lost.
  it("keeps its list out of the Tab order", () => {
    render(<InDialog initial="ke" />);
    fireEvent.focus(field());
    expect(screen.getByRole("listbox").getAttribute("tabindex")).toBe("-1");
  });

  it("the first Escape closes the suggestions, the second the dialog", () => {
    render(<InDialog />);
    type("ke");
    expect(screen.getByRole("listbox")).toBeTruthy();
    fireEvent.keyDown(field(), { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(field().value).toBe("ke");
    fireEvent.keyDown(field(), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("Escape closes the dialog when a focused field has nothing to suggest", () => {
    render(<InDialog />);
    fireEvent.focus(field());
    expect(field().getAttribute("aria-expanded")).toBe("false");
    fireEvent.keyDown(field(), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("Escape closes the dialog once focus has left the field", () => {
    render(<InDialog />);
    type("ke");
    // Tabbing away is a blur with no pointer event.
    fireEvent.blur(field());
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.keyDown(screen.getByText("Other field"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("Escape closes the dialog after the field unmounts while open", () => {
    render(<InDialog />);
    type("ke");
    fireEvent.click(screen.getByText("Other field"));
    expect(screen.queryByLabelText("Name")).toBeNull();
    fireEvent.keyDown(screen.getByText("Other field"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("a pick still lands although the field closes on blur", () => {
    render(<InDialog />);
    type("ket");
    fireEvent.mouseDown(screen.getByRole("option", { name: "Ketones" }));
    expect(field().value).toBe("Ketones");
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

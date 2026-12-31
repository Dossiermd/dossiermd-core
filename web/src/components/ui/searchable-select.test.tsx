import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./dialog";
import { SearchableSelect } from "./searchable-select";

// A leading empty "clear" option mirrors the real country/timezone pickers, where a bare
// Enter used to silently commit it.
const OPTIONS = [
  { value: "", label: "— Not set —" },
  { value: "DE", label: "Germany", hint: "DE" },
  { value: "US", label: "United States", hint: "US" },
];

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

function setup(value = "DE") {
  const onChange = vi.fn();
  render(
    <SearchableSelect value={value} onChange={onChange} options={OPTIONS} aria-label="Country" />,
  );
  const input = screen.getByRole("combobox") as HTMLInputElement;
  return { onChange, input };
}

describe("SearchableSelect", () => {
  it("displays the selected option's label", () => {
    const { input } = setup("DE");
    expect(input.value).toBe("Germany");
  });

  // Chromium makes a scrollable box a Tab stop, and this one closes as the field loses focus:
  // Tab landed on the vanishing list and the keyboard position was lost.
  it("options that arrive during a search leave the typed words alone", () => {
    const ui = (options: typeof OPTIONS) => <SearchableSelect value="DE" onChange={vi.fn()} options={options} aria-label="Country" />;
    const view = render(ui(OPTIONS));
    const input = screen.getByRole("combobox") as HTMLInputElement;
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "unit" } });
    view.rerender(ui([{ value: "FR", label: "France", hint: "FR" }, ...OPTIONS]));
    expect(input.value).toBe("unit");
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([expect.stringContaining("United States")]);
  });

  it("keeps its scrolling list out of the Tab order", () => {
    const { input } = setup("DE");
    fireEvent.focus(input);
    expect(screen.getByRole("listbox").parentElement!.getAttribute("tabindex")).toBe("-1");
  });

  it("selects all on click-focus and typing replaces the committed label", async () => {
    const { input, onChange } = setup("DE");
    await userEvent.click(input);
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe("Germany".length);
    await userEvent.keyboard("United{Enter}");
    expect(onChange).toHaveBeenCalledWith("US");
  });

  it("browses every option and opens with the committed option active, checked and in view", () => {
    const scroll = vi.spyOn(HTMLElement.prototype, "scrollTop", "set");
    const windowScroll = vi.spyOn(window, "scrollTo");
    const options = Array.from({ length: 30 }, (_, i) => ({ value: String(i), label: `Option ${i}` }));
    const { unmount } = render(<SearchableSelect id="browse" value="25" options={options} onChange={vi.fn()} />);
    const input = screen.getByRole("combobox");
    fireEvent.focus(input);
    const list = screen.getByRole("listbox");
    expect(within(list).getAllByRole("option")).toHaveLength(30);
    const selected = screen.getByRole("option", { selected: true });
    expect(selected.textContent).toBe("Option 25");
    expect(selected.querySelector("svg.lucide-check")).toBeTruthy();
    expect(input.getAttribute("aria-controls")).toBe(list.id);
    expect(list.id).toBe("browse-listbox");
    expect(input.getAttribute("aria-activedescendant")).toBe(selected.id);
    expect(scroll).toHaveBeenCalledTimes(1);
    expect(scroll.mock.instances[0]).toBe(list.parentElement);
    expect(windowScroll).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(screen.getByRole("option", { selected: true }).textContent).toBe("Option 26");
    expect(scroll).toHaveBeenCalledTimes(2);
    unmount();
  });

  it("does not snap the list on a parent rerender with equal inline options", () => {
    const scroll = vi.spyOn(HTMLElement.prototype, "scrollTop", "set");
    const onChange = vi.fn();
    const { rerender } = render(<SearchableSelect value="DE" options={OPTIONS} onChange={onChange} />);
    fireEvent.focus(screen.getByRole("combobox"));
    expect(scroll).toHaveBeenCalledTimes(1);
    rerender(<SearchableSelect value="DE" options={OPTIONS.map((o) => ({ ...o }))} onChange={onChange} />);
    expect(scroll).toHaveBeenCalledTimes(1);
  });

  it("scrolls the popup to a restored committed value while open", () => {
    const onChange = vi.fn();
    const options = [
      { value: "Europe/London", label: "Europe/London" },
      { value: "Asia/Tokyo", label: "Asia/Tokyo" },
    ];
    const { rerender } = render(<SearchableSelect value="Europe/London" options={options} onChange={onChange} />);
    const input = screen.getByRole("combobox");
    fireEvent.focus(input);
    fireEvent.mouseDown(screen.getByRole("option", { name: "Asia/Tokyo" }));
    expect(onChange).toHaveBeenCalledWith("Asia/Tokyo");
    rerender(<SearchableSelect value="Asia/Tokyo" options={options} onChange={onChange} />);
    fireEvent.click(input);
    const list = screen.getByRole("listbox").parentElement!;
    const london = screen.getByRole("option", { name: "Europe/London" });
    const tokyo = screen.getByRole("option", { name: "Asia/Tokyo" });
    Object.defineProperty(list, "clientHeight", { value: 60 });
    Object.defineProperty(london, "offsetTop", { value: 20 });
    Object.defineProperty(london, "offsetHeight", { value: 40 });
    Object.defineProperty(tokyo, "offsetTop", { value: 400 });
    Object.defineProperty(tokyo, "offsetHeight", { value: 40 });
    list.scrollTop = 380;
    expect(screen.getByRole("option", { selected: true })).toBe(tokyo);
    rerender(<SearchableSelect value="Europe/London" options={options} onChange={onChange} />);
    expect(screen.getByRole("option", { selected: true })).toBe(london);
    expect(input.getAttribute("aria-activedescendant")).toBe(london.id);
    expect(list.scrollTop).toBe(20);
  });

  it("scrolls only its container by the nearest distance and leaves hover alone", () => {
    const { input } = setup();
    fireEvent.focus(input);
    const list = screen.getByRole("listbox").parentElement!;
    const rows = screen.getAllByRole("option");
    Object.defineProperty(list, "clientHeight", { value: 60 });
    Object.defineProperty(rows[2], "offsetTop", { value: 100 });
    Object.defineProperty(rows[2], "offsetHeight", { value: 20 });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(list.scrollTop).toBe(60);
    fireEvent.mouseEnter(rows[1]);
    expect(list.scrollTop).toBe(60);
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(list.scrollTop).toBe(0);
  });

  it.each([
    { key: "ArrowDown", value: "US", top: 100, scrollTop: 0, expectedScrollTop: 60 },
    { key: "ArrowUp", value: "", top: 0, scrollTop: 60, expectedScrollTop: 0 },
  ])("brings the active row back into view on every clamped $key", ({ key, value, top, scrollTop, expectedScrollTop }) => {
    const windowScroll = vi.spyOn(window, "scrollTo");
    const { input, onChange } = setup(value);
    fireEvent.focus(input);
    const list = screen.getByRole("listbox").parentElement!;
    const active = screen.getByRole("option", { selected: true });
    Object.defineProperty(list, "clientHeight", { value: 60 });
    Object.defineProperty(active, "offsetTop", { value: top });
    Object.defineProperty(active, "offsetHeight", { value: 20 });
    for (let press = 0; press < 2; press++) {
      list.scrollTop = scrollTop;
      fireEvent.keyDown(input, { key });
      expect(list.scrollTop).toBe(expectedScrollTop);
      expect(screen.getByRole("option", { selected: true })).toBe(active);
      expect(input.getAttribute("aria-activedescendant")).toBe(active.id);
    }
    expect(onChange).not.toHaveBeenCalled();
    expect(windowScroll).not.toHaveBeenCalled();
  });

  it("does not scroll on hover after an external reset to the typed Not set label", () => {
    const onChange = vi.fn();
    const { rerender } = render(<SearchableSelect value="DE" options={OPTIONS} onChange={onChange} />);
    const input = screen.getByRole("combobox") as HTMLInputElement;
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "— Not set —" } });
    expect(screen.getAllByRole("option")).toHaveLength(1);
    const scroll = vi.spyOn(HTMLElement.prototype, "scrollTop", "set");
    rerender(<SearchableSelect value="" options={OPTIONS} onChange={onChange} />);
    expect(input.value).toBe("— Not set —");
    expect(screen.getAllByRole("option")).toHaveLength(3);
    const resetScrollCount = scroll.mock.calls.length;
    const list = screen.getByRole("listbox").parentElement!;
    const hovered = screen.getByRole("option", { name: /United States/ });
    Object.defineProperty(list, "clientHeight", { value: 60 });
    Object.defineProperty(hovered, "offsetTop", { value: 100 });
    Object.defineProperty(hovered, "offsetHeight", { value: 20 });
    list.scrollTop = 40;
    scroll.mockClear();
    fireEvent.mouseEnter(hovered);
    expect(scroll).not.toHaveBeenCalled();
    expect(list.scrollTop).toBe(40);
    expect(resetScrollCount).toBe(1);
  });

  it("folds cached options only once while typing", () => {
    const normalize = vi.spyOn(String.prototype, "normalize");
    const { input } = setup();
    fireEvent.focus(input);
    const before = normalize.mock.contexts.filter((s) => String(s) === "United States").length;
    fireEvent.change(input, { target: { value: "U" } });
    fireEvent.change(input, { target: { value: "Un" } });
    expect(normalize.mock.contexts.filter((s) => String(s) === "United States")).toHaveLength(before);
  });

  it("reopens when clicking an already-focused closed field and reverts on Escape", async () => {
    const { input } = setup("DE");
    await userEvent.click(input);
    await userEvent.keyboard("nonsense{Escape}");
    expect(input.value).toBe("Germany");
    expect(input.getAttribute("aria-activedescendant")).toBeNull();
    expect(screen.queryByRole("listbox")).toBeNull();
    await userEvent.click(input);
    expect(screen.getByRole("listbox")).toBeTruthy();
    expect(screen.getByRole("option", { selected: true }).textContent).toContain("Germany");
  });

  it("arms the mouseup guard on mousedown in a focused closed field", async () => {
    const { input } = setup("DE");
    await userEvent.click(input);
    await userEvent.keyboard("{Escape}");
    expect(document.activeElement).toBe(input);
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.mouseDown(input);
    const mouseUp = new MouseEvent("mouseup", { bubbles: true, cancelable: true });
    fireEvent(input, mouseUp);
    expect(mouseUp.defaultPrevented).toBe(true);
    fireEvent.click(input);
    expect(screen.getByRole("listbox")).toBeTruthy();
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe("Germany".length);
  });

  it("replaces the committed label when typing after Escape and a reopen click", async () => {
    render(<SearchableSelect value="GB" options={[
      ...OPTIONS, { value: "GB", label: "United Kingdom" },
    ]} onChange={vi.fn()} />);
    const input = screen.getByRole("combobox") as HTMLInputElement;
    await userEvent.click(input);
    await userEvent.keyboard("{Escape}");
    expect(document.activeElement).toBe(input);
    expect(screen.queryByRole("listbox")).toBeNull();
    await userEvent.click(input);
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe("United Kingdom".length);
    expect(fireEvent.mouseUp(input)).toBe(false);
    await userEvent.keyboard("Ger");
    expect(input.value).toBe("Ger");
    expect(screen.getByRole("option", { name: /Germany/ })).toBeTruthy();
  });

  it("keeps an empty status mounted across Escape before announcing a pasted no-match query", async () => {
    const user = userEvent.setup();
    const { input } = setup();
    const initialStatus = screen.queryByRole("status");
    await user.click(input);
    const status = screen.getByRole("status");
    expect(status.textContent).toBe("");
    await user.keyboard("{Escape}");
    expect(document.activeElement).toBe(input);
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.queryByRole("status")).toBe(status);
    expect(status.textContent).toBe("");
    expect(status.classList.contains("sr-only")).toBe(true);
    await user.paste("Freedonia");
    expect(screen.getByRole("status")).toBe(status);
    expect(status).toBe(initialStatus);
    expect(status.textContent).toBe("No matches for “Freedonia”");
    expect(status.getAttribute("aria-live")).toBe("polite");
    expect(input.getAttribute("aria-expanded")).toBe("true");
  });

  it("announces an empty result while keeping the popup expanded", () => {
    const { input } = setup();
    fireEvent.focus(input);
    const mountedStatus = screen.getByRole("status");
    expect(mountedStatus.textContent).toBe("");
    fireEvent.change(input, { target: { value: "Freedonia" } });
    const status = screen.getByRole("status");
    expect(status).toBe(mountedStatus);
    expect(status.textContent).toBe("No matches for “Freedonia”");
    expect(status.getAttribute("aria-live")).toBe("polite");
    expect(input.getAttribute("aria-expanded")).toBe("true");
    expect(input.getAttribute("aria-activedescendant")).toBeNull();
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    fireEvent.change(input, { target: { value: "Germany" } });
    expect(screen.getByRole("status")).toBe(mountedStatus);
    expect(mountedStatus.textContent).toBe("");
  });

  it("assigns distinct listbox ids when callers omit an id", () => {
    render(<><SearchableSelect value="DE" options={OPTIONS} onChange={vi.fn()} />
      <SearchableSelect value="US" options={OPTIONS} onChange={vi.fn()} /></>);
    const inputs = screen.getAllByRole("combobox");
    fireEvent.focus(inputs[0]);
    const firstId = inputs[0].getAttribute("aria-controls");
    expect(firstId).toBeTruthy();
    fireEvent.blur(inputs[0]);
    fireEvent.focus(inputs[1]);
    expect(inputs[1].getAttribute("aria-controls")).not.toBe(firstId);
    expect(screen.getByRole("listbox").id).toBe(inputs[1].getAttribute("aria-controls"));
  });

  it("keeps browse and empty popups accessible", async () => {
    const { input } = setup();
    fireEvent.focus(input);
    const rules = { "color-contrast": { enabled: false }, region: { enabled: false } };
    expect((await axe.run(document.body, { rules })).violations).toEqual([]);
    fireEvent.change(input, { target: { value: "Freedonia" } });
    expect((await axe.run(document.body, { rules })).violations).toEqual([]);
  });

  it("does not commit anything on a bare Enter right after focusing (regression)", () => {
    // Used to pick the first (empty 'clear') option, silently wiping a set value.
    const { onChange, input } = setup("DE");
    fireEvent.focus(input);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).not.toHaveBeenCalled();
    expect(input.value).toBe("Germany");
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it.each(["", "---"])("does not commit after editing to a folded-empty query %j", (query) => {
    const onChange = vi.fn();
    render(<SearchableSelect value="DE" options={[
      { value: "AF", label: "Afghanistan" }, { value: "DE", label: "Germany" },
    ]} onChange={onChange} />);
    const input = screen.getByRole("combobox");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: query } });
    expect(screen.getByRole("option", { selected: true }).textContent).toBe("Germany");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("does not commit the leading Not set option after clear and Enter", () => {
    const { input, onChange } = setup("DE");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).not.toHaveBeenCalled();
    expect(input.value).toBe("Germany");
  });

  it("commits the highlighted match after typing + Enter", () => {
    const { onChange, input } = setup("DE");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "United" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).toHaveBeenCalledWith("US");
  });

  it("keeps a typed query equal to the committed label ranked instead of browsing", async () => {
    const { onChange, input } = setup("DE");
    await userEvent.click(input);
    await userEvent.keyboard("Germany");
    expect(screen.getAllByRole("option")).toHaveLength(1);
    expect(screen.getByRole("option", { selected: true }).textContent).toContain("Germany");
    await userEvent.keyboard("{Enter}");
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("commits a clicked option", () => {
    const { onChange, input } = setup("DE");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "United" } });
    fireEvent.mouseDown(screen.getByRole("option", { name: /United States/ }));
    expect(onChange).toHaveBeenCalledWith("US");
  });

  it("reverts a partial/unknown query on blur without committing free text", () => {
    const { onChange, input } = setup("DE");
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "not a real country" } });
    fireEvent.blur(input);
    expect(onChange).not.toHaveBeenCalled();
    expect(input.value).toBe("Germany");
  });
  it("re-anchors the highlight when the value changes from outside while open (regression)", () => {
    // Typing left row 0 highlighted; an external change reset the list to the full browse
    // order, where row 0 is "Not set" — a bare Enter then wiped the new value.
    const onChange = vi.fn();
    const { rerender } = render(
      <SearchableSelect value="DE" onChange={onChange} options={OPTIONS} aria-label="Country" />,
    );
    const input = screen.getByRole("combobox") as HTMLInputElement;
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "United" } });
    rerender(<SearchableSelect value="US" onChange={onChange} options={OPTIONS} aria-label="Country" />);
    expect(input.value).toBe("United States");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe("SearchableSelect in a dialog", () => {
  it("the first Escape closes the list and restores the selection, the second closes the dialog", () => {
    const onOpenChange = vi.fn();
    render(
      <Dialog open onOpenChange={onOpenChange}>
        <DialogContent>
          <DialogTitle>Profile</DialogTitle>
          <DialogDescription>Edit your profile</DialogDescription>
          <SearchableSelect value="DE" onChange={vi.fn()} options={OPTIONS} aria-label="Country" />
        </DialogContent>
      </Dialog>,
    );
    const input = screen.getByRole("combobox") as HTMLInputElement;
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "United" } });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(input.value).toBe("Germany");
    expect(onOpenChange).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Escape" });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});

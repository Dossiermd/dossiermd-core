import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { FileDropSurface } from "./FileDropSurface";

afterEach(cleanup);

const csv = () => new File(["metric,value,date\n"], "readings.csv", { type: "text/csv" });

/** Force the `(pointer: coarse)` answer. `.storybook/vitest.setup.ts:59-70` installs a
 *  matches:false stub only when jsdom has none, so overwrite it outright here. */
function mockPointer(coarse: boolean): void {
  window.matchMedia = ((query: string) => ({
    matches: coarse && query === "(pointer: coarse)",
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

describe("FileDropSurface", () => {
  it("exposes a named, keyboard-reachable file input carrying the accept list", () => {
    mockPointer(false);
    render(<FileDropSurface accept=".csv,.zip" hint="CSV or ZIP" onFile={() => {}} />);

    const input = screen.getByLabelText("Choose a health export file") as HTMLInputElement;
    expect(input.tagName).toBe("INPUT");
    expect(input.type).toBe("file");
    expect(input.getAttribute("accept")).toBe(".csv,.zip");
    // sr-only, NOT hidden/display:none — a hidden input is not focusable, and a real
    // <input type="file"> is the whole keyboard path (Tab to it, Enter/Space opens the picker).
    expect(input.className).toContain("sr-only");
    expect(input.disabled).toBe(false);
  });

  it("hands the picked file to onFile and clears the input so the same file can be re-picked", () => {
    mockPointer(false);
    const onFile = vi.fn();
    render(<FileDropSurface accept=".csv" hint="CSV" onFile={onFile} />);

    const input = screen.getByLabelText("Choose a health export file") as HTMLInputElement;
    // jsdom's `value` getter always reports "" for a file input, so spy on the SETTER to
    // prove the reset actually happens (without it, re-picking the same export is a no-op).
    const setValue = vi.fn();
    Object.defineProperty(input, "value", { get: () => "", set: setValue, configurable: true });

    const file = csv();
    fireEvent.change(input, { target: { files: [file] } });

    expect(onFile).toHaveBeenCalledTimes(1);
    expect(onFile).toHaveBeenCalledWith(file);
    expect(setValue).toHaveBeenCalledWith("");
  });

  it("accepts a dropped file", () => {
    mockPointer(false);
    const onFile = vi.fn();
    const { container } = render(<FileDropSurface accept=".csv" hint="CSV" onFile={onFile} />);

    const zone = container.firstElementChild as HTMLElement;
    const file = csv();
    fireEvent.dragOver(zone, { dataTransfer: { files: [file] } });
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });

    expect(onFile).toHaveBeenCalledWith(file);
  });

  it("signals drag-over with more than colour: the headline text changes", () => {
    mockPointer(false);
    const { container } = render(
      <FileDropSurface accept=".csv" hint="CSV" onFile={() => {}} />,
    );
    const zone = container.firstElementChild as HTMLElement;

    expect(screen.getByText("Drop a health export here")).toBeTruthy();

    fireEvent.dragOver(zone, { dataTransfer: { files: [csv()] } });
    // Colour is not the only signal a drag is armed to drop: the headline itself
    // swaps too, so the state reads without colour perception (WCAG 1.4.1).
    expect(screen.getByText("Release to add this file")).toBeTruthy();
    expect(screen.queryByText("Drop a health export here")).toBeNull();

    fireEvent.dragLeave(zone);
    expect(screen.getByText("Drop a health export here")).toBeTruthy();
    expect(screen.queryByText("Release to add this file")).toBeNull();
  });

  it("ignores a drop and disables the input while busy", () => {
    mockPointer(false);
    const onFile = vi.fn();
    const { container } = render(
      <FileDropSurface accept=".csv" hint="CSV" busy onFile={onFile} />,
    );

    const zone = container.firstElementChild as HTMLElement;
    fireEvent.drop(zone, { dataTransfer: { files: [csv()] } });

    expect(onFile).not.toHaveBeenCalled();
    expect((screen.getByLabelText("Choose a health export file") as HTMLInputElement).disabled).toBe(
      true,
    );
  });

  it("swaps the headline to the touch wording under (pointer: coarse)", () => {
    mockPointer(false);
    const { unmount } = render(<FileDropSurface accept=".csv" hint="CSV" onFile={() => {}} />);
    expect(screen.getByText("Drop a health export here")).toBeTruthy();
    expect(screen.queryByText("Choose a health export")).toBeNull();
    unmount();

    mockPointer(true);
    render(<FileDropSurface accept=".csv" hint="CSV" onFile={() => {}} />);
    expect(screen.getByText("Choose a health export")).toBeTruthy();
    expect(screen.queryByText("Drop a health export here")).toBeNull();
  });
});

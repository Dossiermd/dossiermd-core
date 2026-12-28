import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { today } from "@/lib/utils";
import { BirthDateField } from "./BirthDateField";

// The person forms had no way to say "we don't know when
// they were born", so users invented a year for an aunt — and every age feature then trusted it.
// "Unknown" is offered for relatives only (the caller decides via allowUnknown).

type Value = { birthDate: string; birthYear: string; unknown?: boolean };

/** A controlled host, as the add/edit dialogs are, recording every emitted value. */
function Host({
  initial,
  onChange,
  allowUnknown,
  deceased,
}: {
  initial: Value;
  onChange: (v: Value) => void;
  allowUnknown?: boolean;
  deceased?: boolean;
}) {
  const [v, setV] = useState(initial);
  return (
    <BirthDateField
      birthDate={v.birthDate}
      birthYear={v.birthYear}
      deceased={deceased}
      allowUnknown={allowUnknown}
      unknown={v.unknown}
      onChange={(next) => {
        setV(next);
        onChange(next);
      }}
    />
  );
}

const NOTE = /Fine for a relative whose birth date isn['’]t known/;

afterEach(cleanup);

describe("BirthDateField", () => {
  it("offers Unknown when allowed: it clears both values and explains what stays off", () => {
    const onChange = vi.fn();
    render(<Host initial={{ birthDate: "1950-05-01", birthYear: "1950" }} onChange={onChange} allowUnknown />);

    fireEvent.click(screen.getByRole("tab", { name: "Unknown" }));

    expect(onChange).toHaveBeenLastCalledWith({ birthDate: "", birthYear: "", unknown: true });
    expect(screen.getByText(NOTE)).toBeTruthy();
    expect(
      screen.getByText(/Age-based features \(growth charts, vaccine timing, screening\) stay off until you add it\./),
    ).toBeTruthy();
    // No input to type into while the birth is unknown.
    expect(document.getElementById("bdf-input")).toBeNull();

    // Choosing a precision again is an explicit "known" answer — and it brings back what was
    // entered before Unknown (Year only keeps the year, as it always has).
    fireEvent.click(screen.getByRole("tab", { name: "Year only" }));
    expect(onChange).toHaveBeenLastCalledWith({ birthDate: "", birthYear: "1950", unknown: false });
    expect(screen.queryByText(NOTE)).toBeNull();
  });

  it("arrowing past Unknown doesn't lose the birth already entered", () => {
    // The tabs' selection follows focus, and ArrowLeft from the first tab wraps to the last —
    // so one stray key press on "Exact date" lands on Unknown, which clears both values.
    const onChange = vi.fn();
    render(<Host initial={{ birthDate: "1950-05-01", birthYear: "1950" }} onChange={onChange} allowUnknown />);

    fireEvent.keyDown(screen.getByRole("tab", { name: "Exact date" }), { key: "ArrowLeft" });
    expect(onChange).toHaveBeenLastCalledWith({ birthDate: "", birthYear: "", unknown: true });
    // Re-choosing Unknown (a click on the selected tab) must not forget the earlier value.
    fireEvent.click(screen.getByRole("tab", { name: "Unknown" }));

    fireEvent.keyDown(screen.getByRole("tab", { name: "Unknown" }), { key: "ArrowRight" });
    expect(onChange).toHaveBeenLastCalledWith({
      birthDate: "1950-05-01",
      birthYear: "1950",
      unknown: false,
    });
    expect((document.getElementById("bdf-input") as HTMLInputElement).value).toBe("1950-05-01");
  });

  it("starts on Unknown when the caller says the birth is unknown", () => {
    render(<Host initial={{ birthDate: "", birthYear: "", unknown: true }} onChange={vi.fn()} allowUnknown />);
    expect(screen.getByRole("tab", { name: "Unknown" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByText(NOTE)).toBeTruthy();
  });

  it("guard: there is no Unknown option unless the caller allows it", () => {
    render(<Host initial={{ birthDate: "", birthYear: "" }} onChange={vi.fn()} />);
    expect(screen.getByRole("tab", { name: "Exact date" })).toBeTruthy();
    expect(screen.queryByRole("tab", { name: "Unknown" })).toBeNull();
  });

  it("says so when a typed birth year is in the future", () => {
    render(<Host initial={{ birthDate: "", birthYear: "" }} onChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("tab", { name: "Year only" }));
    const input = document.getElementById("bdf-input") as HTMLInputElement;

    const nextYear = String(Number(today().slice(0, 4)) + 1);
    fireEvent.change(input, { target: { value: nextYear } });
    expect(screen.getByRole("alert").textContent).toMatch(/Birth year can['’]t be in the future\./);

    // This year is fine.
    fireEvent.change(input, { target: { value: today().slice(0, 4) } });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(input.getAttribute("aria-describedby")).toBeNull();
    expect(input.getAttribute("aria-invalid")).toBeNull();
  });

  it("ties the future-year alert to the box it is about", () => {
    const nextYear = String(Number(today().slice(0, 4)) + 1);
    render(<Host initial={{ birthDate: "", birthYear: nextYear }} onChange={vi.fn()} />);
    for (const precision of ["Year only", "Exact date"]) {
      fireEvent.click(screen.getByRole("tab", { name: precision }));
      const alert = screen.getByRole("alert");
      expect(alert.id).toBeTruthy();
      expect(document.getElementById("bdf-input")!.getAttribute("aria-describedby")).toBe(alert.id);
    }
    fireEvent.click(screen.getByRole("tab", { name: "Year only" }));
    expect(document.getElementById("bdf-input")!.getAttribute("aria-invalid")).toBe("true");
  });

  it("names the precision tabs", () => {
    render(<Host initial={{ birthDate: "", birthYear: "" }} onChange={vi.fn()} />);
    expect(screen.getByRole("tablist", { name: /date of birth/i })).toBeTruthy();
  });

  const KNOWN = { birthDate: "1950-05-01", birthYear: "1950" };
  const tab = (name: string) => screen.getByRole("tab", { name });

  it("brings the exact date back after a detour through Year only", () => {
    const onChange = vi.fn();
    render(<Host initial={KNOWN} onChange={onChange} />);
    fireEvent.click(tab("Year only"));
    expect(onChange).toHaveBeenLastCalledWith({ birthDate: "", birthYear: "1950", unknown: false });
    fireEvent.click(tab("Exact date"));
    expect(onChange).toHaveBeenLastCalledWith({ ...KNOWN, unknown: false });
  });

  it("arrowing through Unknown and Year only back to Exact date keeps the date", () => {
    const onChange = vi.fn();
    render(<Host initial={KNOWN} onChange={onChange} allowUnknown />);
    for (const from of ["Exact date", "Unknown", "Year only"]) fireEvent.keyDown(tab(from), { key: "ArrowLeft" });
    expect(tab("Exact date").getAttribute("aria-selected")).toBe("true");
    expect(onChange).toHaveBeenLastCalledWith({ ...KNOWN, unknown: false });
  });

  it("never brings back a date from a different year, or one the person cleared", () => {
    const onChange = vi.fn();
    render(<Host initial={KNOWN} onChange={onChange} />);
    const input = () => document.getElementById("bdf-input") as HTMLInputElement;
    fireEvent.click(tab("Year only"));
    fireEvent.change(input(), { target: { value: "1951" } });
    fireEvent.click(tab("Exact date"));
    expect(onChange).toHaveBeenLastCalledWith({ birthDate: "", birthYear: "1951", unknown: false });

    fireEvent.change(input(), { target: { value: "1950-05-01" } });
    fireEvent.change(input(), { target: { value: "" } });
    fireEvent.click(tab("Year only"));
    fireEvent.change(input(), { target: { value: "1950" } });
    fireEvent.click(tab("Exact date"));
    expect(onChange).toHaveBeenLastCalledWith({ birthDate: "", birthYear: "1950", unknown: false });
  });

  it("questions a birth year from too long ago only for a living person", () => {
    const old = { birthDate: "", birthYear: "1850" };
    const { unmount } = render(<Host initial={old} onChange={vi.fn()} />);
    expect(screen.getByRole("alert").textContent).toMatch(/over 120 years old/);
    unmount();
    render(<Host initial={old} onChange={vi.fn()} deceased />);
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

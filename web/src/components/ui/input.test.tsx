import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Input } from "./input";
import { Field } from "./label";

afterEach(cleanup);

/**
 * Regression for the "date picker doesn't open" bug (first hit on the Add person modal,
 * but shared by every `<Input type="date">`). The controlled date field overlays a
 * formatted, read-only display on top of an opacity-0 native input; that hides the
 * browser's calendar-picker indicator, so a click on the field did nothing. The Input
 * now calls `showPicker()` on click. jsdom doesn't implement showPicker, so we install a
 * spy on the prototype and assert it fires.
 */
describe("Input type=date", () => {
  it("opens the native picker when the field is clicked", () => {
    const showPicker = vi.fn();
    (HTMLInputElement.prototype as unknown as { showPicker: () => void }).showPicker =
      showPicker;

    const { container } = render(<Input type="date" value="" onChange={() => {}} />);
    const input = container.querySelector('input[type="date"]') as HTMLInputElement;
    expect(input).not.toBeNull();

    fireEvent.click(input);
    expect(showPicker).toHaveBeenCalledTimes(1);
  });

  it("still calls a caller-supplied onClick alongside opening the picker", () => {
    (HTMLInputElement.prototype as unknown as { showPicker: () => void }).showPicker = vi.fn();
    const onClick = vi.fn();

    const { container } = render(
      <Input type="date" value="" onChange={() => {}} onClick={onClick} />,
    );
    fireEvent.click(container.querySelector('input[type="date"]') as HTMLInputElement);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("does not crash when showPicker is unsupported (older browsers)", () => {
    delete (HTMLInputElement.prototype as unknown as { showPicker?: () => void }).showPicker;
    const { container } = render(<Input type="date" value="2020-01-02" onChange={() => {}} />);
    expect(() =>
      fireEvent.click(container.querySelector('input[type="date"]') as HTMLInputElement),
    ).not.toThrow();
  });

  it("forwards the controlled value and onChange", () => {
    const onChange = vi.fn();
    const { container } = render(<Input type="date" value="2020-01-02" onChange={onChange} />);
    const input = container.querySelector('input[type="date"]') as HTMLInputElement;
    expect(input.value).toBe("2020-01-02");
    fireEvent.change(input, { target: { value: "2021-05-06" } });
    expect(onChange).toHaveBeenCalled();
  });
});

import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { createRef } from "react";
afterEach(clearUserFormatPreferences);
it("updates mounted date and clock faces and descriptions without changing ISO values or focus", () => {
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  const onChange = vi.fn(), ref = createRef<HTMLInputElement>();
  render(<><Field htmlFor="civil" label="Civil date"><Input id="civil" ref={ref} type="date" value="2024-02-29" min="2020-01-01" max="2026-12-31" required onChange={onChange} /></Field>
    <Input aria-label="Wall clock" type="time" value="08:05" onChange={onChange} /></>);
  const date = screen.getByLabelText("Civil date") as HTMLInputElement;
  date.focus(); expect(ref.current).toBe(date);
  expect(date.getAttribute("aria-description")).toBe("29/02/2024");
  act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Tokyo" }));
  expect(screen.getByText("02/29/2024")).toBeTruthy(); expect(screen.getByText("8:05 AM")).toBeTruthy();
  expect(date.getAttribute("aria-description")).toBe("02/29/2024");
  expect(date.value).toBe("2024-02-29"); expect(date.min).toBe("2020-01-01"); expect(date.required).toBe(true);
  expect((screen.getByLabelText("Wall clock") as HTMLInputElement).value).toBe("08:05");
  expect(onChange).not.toHaveBeenCalled(); expect(document.activeElement).toBe(date);
});
it("formats uncontrolled defaults and changes, invalid values, blank and disabled fields", () => {
  setUserFormatPreferences({ country: "GB" });
  const onChange = vi.fn();
  render(<><Input type="date" defaultValue="2024-02-29" aria-label="Default date" onChange={onChange} />
    <Input type="time" aria-label="Blank time" disabled /><Input type="date" value="2026-02-29" onChange={() => {}} aria-label="Invalid date" /></>);
  expect(screen.getByText("29/02/2024")).toBeTruthy();
  expect(screen.getByText("Date unavailable")).toBeTruthy(); expect(screen.getByText("Pick a time")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Default date"), { target: { value: "2025-03-01" } });
  expect(screen.getByText("01/03/2025")).toBeTruthy(); expect(onChange).toHaveBeenCalledTimes(1);
});

it("preserves the caller event when showPicker throws", () => {
  HTMLInputElement.prototype.showPicker = () => { throw new DOMException("No activation"); };
  const clicked = vi.fn();
  const { container } = render(<Input type="time" value="08:05" onChange={() => {}} onClick={clicked} />);
  const field = container.querySelector("input")!;
  expect(() => fireEvent.click(field)).not.toThrow();
  expect(clicked.mock.calls[0][0].target).toBe(field);
});

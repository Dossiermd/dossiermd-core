import { createRef, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { DECIMAL_HINT } from "@/lib/utils";
import { DecimalInput } from "./DecimalInput";

afterEach(cleanup);

function Harness({ onChange }: { onChange: (raw: string, parsed: number | null) => void }) {
  const [raw, setRaw] = useState("");
  const [parsed, setParsed] = useState<number | null>(null);
  return (
    <>
      <DecimalInput label="Value" value={raw} onChange={(text, value) => {
        setRaw(text);
        setParsed(value);
        onChange(text, value);
      }} />
      <output aria-label="Parsed value">{parsed === null ? "invalid" : String(parsed)}</output>
    </>
  );
}

// The real text control must never turn a comma decimal into a different number.
describe.each(["type", "paste"] as const)("DecimalInput %s", (method) => {
  it.each<[string, number | null]>([
    ["6,2", 6.2], ["6.2", 6.2], [" -0,5 ", -0.5],
    ["5.", 5], ["5,", 5], ["1,234", 1.234],
    ["6,,2", null], ["1.234,5", null], ["1e3", null], ["+", null], [",", null], ["", null],
  ])("retains %j while exposing %s", async (raw, expected) => {
    const user = userEvent.setup();
    const changed = vi.fn();
    render(<Harness onChange={changed} />);
    const input = screen.getByRole("textbox", { name: "Value" }) as HTMLInputElement;
    expect(input.type).toBe("text");
    expect(input.inputMode).toBe("decimal");
    expect(document.getElementById(input.getAttribute("aria-describedby")!)?.textContent).toBe(DECIMAL_HINT);
    expect(screen.getByText(DECIMAL_HINT)).toBeTruthy();
    await user.click(input);
    if (raw) {
      if (method === "paste") await user.paste(raw);
      else await user.type(input, raw);
      expect(changed).toHaveBeenLastCalledWith(raw, expected);
    }
    expect(input.value).toBe(raw);
    expect(screen.getByLabelText("Parsed value").textContent).toBe(expected === null ? "invalid" : String(expected));
    await user.tab();
    expect(input.value).toBe(raw);
  });
});

describe("DecimalInput field behavior", () => {
  it("forwards a caller placeholder without using it as a value", async () => {
    const changed = vi.fn();
    render(<DecimalInput label="Value" value="" placeholder="Tap to enter" onChange={changed} />);
    const input = screen.getByPlaceholderText("Tap to enter") as HTMLInputElement;
    expect(input.value).toBe("");
    await userEvent.type(input, "6");
    expect(changed).toHaveBeenLastCalledWith("6", 6);
  });

  it("keeps incomplete text while editing and clears to null", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    render(<Harness onChange={changed} />);
    const input = screen.getByRole("textbox", { name: "Value" });
    await user.type(input, "-0,5");
    expect(changed.mock.calls).toEqual([
      ["-", null], ["-0", -0], ["-0,", -0], ["-0,5", -0.5],
    ]);
    await user.clear(input);
    expect(changed).toHaveBeenLastCalledWith("", null);
    expect(screen.getByLabelText("Parsed value").textContent).toBe("invalid");
  });

  it("reuses Field errors and forwards the input ref and id", () => {
    const ref = createRef<HTMLInputElement>();
    render(<DecimalInput ref={ref} id="reading" label="Value" value="bad" onChange={vi.fn()} error="Enter a decimal value." />);
    const input = screen.getByRole("textbox", { name: "Value" });
    expect(ref.current).toBe(input);
    expect(input.id).toBe("reading");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByRole("alert").textContent).toBe("Enter a decimal value.");
  });

  it("forwards disabled state without changing the controlled value", async () => {
    const changed = vi.fn();
    render(<DecimalInput label="Value" value="6,2" onChange={changed} disabled />);
    const input = screen.getByRole("textbox", { name: "Value" }) as HTMLInputElement;
    await userEvent.type(input, "9");
    expect(input.disabled).toBe(true);
    expect(input.value).toBe("6,2");
    expect(changed).not.toHaveBeenCalled();
  });
});

it("draws the format hint only under an entry that can't be read, and always describes the field with it", () => {
  const { rerender } = render(<DecimalInput id="amount" label="Amount" value="" onChange={vi.fn()} />);
  const input = screen.getByRole("textbox", { description: DECIMAL_HINT });
  for (const [value, drawn] of [["", false], ["6,", false], ["1,200.5", true], ["1200.5", false]] as const) {
    rerender(<DecimalInput id="amount" label="Amount" value={value} onChange={vi.fn()} />);
    expect(screen.getByText(DECIMAL_HINT).hidden).toBe(!drawn);
  }
  // A form's own message says what is wrong; the hint still says how to write the number.
  rerender(<DecimalInput id="amount" label="Amount" value="1,200.5" error="Enter a number." onChange={vi.fn()} />);
  expect(screen.getByRole("textbox", { description: `Enter a number. ${DECIMAL_HINT}` })).toBe(input);
  expect(screen.getByText(DECIMAL_HINT).hidden).toBe(false);
});

it("keeps its buttons on the field's own line, apart from the message", () => {
  render(<DecimalInput label="Amount" value="x" error="Enter a number." onChange={vi.fn()} action={<button type="button">Add</button>} />);
  const line = screen.getByRole("textbox").parentElement!;
  expect(line.contains(screen.getByRole("button", { name: "Add" }))).toBe(true);
  expect(line.contains(screen.getByRole("alert"))).toBe(false);
  expect(line.contains(screen.getByText(DECIMAL_HINT))).toBe(false);
});

it("associates the visible hint and error with the editable field", () => {
  const { rerender } = render(<DecimalInput id="decimal" label="Amount" value="6,2" onChange={vi.fn()} />);
  const input = screen.getByRole("textbox", { name: "Amount" });
  const described = () => (input.getAttribute("aria-describedby") ?? "").split(/\s+/)
    .filter(Boolean).map(id => document.getElementById(id)?.textContent);
  expect(described()).toEqual([DECIMAL_HINT]);
  expect(input.hasAttribute("aria-description")).toBe(false);
  rerender(<DecimalInput id="decimal" label="Amount" value="1e3" onChange={vi.fn()} error={DECIMAL_HINT} />);
  expect(input.getAttribute("aria-invalid")).toBe("true");
  expect(described()).toEqual([DECIMAL_HINT]);
  expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(1);
});

it("preserves caller descriptions and associates a shared group hint", () => {
  render(<><p id="units">Millilitres</p><p id="group-hint">{DECIMAL_HINT}</p>
    <DecimalInput label="Amount" value="6," onChange={vi.fn()} showHint={false} hintId="group-hint" aria-describedby="units" />
  </>);
  const ids = screen.getByRole("textbox").getAttribute("aria-describedby")!.split(/\s+/);
  expect(ids.map(id => document.getElementById(id)?.textContent)).toEqual(["Millilitres", DECIMAL_HINT]);
  expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(1);
});

it.each([false, true])("describes a grouped field once through error and recovery (compact=%s)", (compact) => {
  const field = (value: string, error?: string) => <>
    <p id="units">Millilitres</p><p id="group-hint">{DECIMAL_HINT}</p>
    <DecimalInput id="amount" label="Amount" value={value} onChange={vi.fn()} compact={compact}
      showHint={false} hintId="group-hint" aria-describedby="units" error={error} />
  </>;
  const { rerender } = render(field("6,2"));
  const input = screen.getByRole("textbox", { name: "Amount" });
  expect(screen.getByRole("textbox", { description: `Millilitres ${DECIMAL_HINT}` })).toBe(input);
  rerender(field("1e3", DECIMAL_HINT));
  expect(screen.getByRole("textbox", { description: `Millilitres ${DECIMAL_HINT}` })).toBe(input);
  expect(input.getAttribute("aria-describedby")).toBe(`units ${screen.getByRole("alert").id}`);
  expect(input.getAttribute("aria-invalid")).toBe("true");
  expect(screen.getByRole("alert").textContent).toBe(DECIMAL_HINT);
  rerender(field("-1", "Enter a positive number."));
  expect(screen.getByRole("textbox", { description: `Millilitres ${DECIMAL_HINT} Enter a positive number.` })).toBe(input);
  for (const value of ["6,2", ""]) {
    rerender(field(value));
    expect(screen.getByRole("textbox", { description: `Millilitres ${DECIMAL_HINT}` })).toBe(input);
    expect(input.getAttribute("aria-describedby")).toBe("units group-hint");
    expect(input.getAttribute("aria-invalid")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  }
});

it("retains composition updates and does not rewrite on blur", () => {
  render(<Harness onChange={vi.fn()} />);
  const input = screen.getByRole("textbox", { name: "Value" });
  fireEvent.compositionStart(input);
  for (const value of ["6,", "6,2"]) {
    fireEvent.compositionUpdate(input, { data: value });
    fireEvent.change(input, { target: { value } });
    expect(input).toHaveProperty("value", value);
  }
  fireEvent.compositionEnd(input, { data: "6,2" });
  fireEvent.blur(input);
  expect(input).toHaveProperty("value", "6,2");
  expect(screen.getByLabelText("Parsed value").textContent).toBe("6.2");
});


it("compact fields retain the accessible label and shared hint without duplicating it", () => {
  const onChange = vi.fn();
  render(<><p id="set-hint">{DECIMAL_HINT}</p><DecimalInput compact label="kg" value="6," onChange={onChange} showHint={false} hintId="set-hint" /></>);
  const field = screen.getByRole("textbox",{name:"kg"}) as HTMLInputElement;
  expect(field.value).toBe("6,"); expect(field.inputMode).toBe("decimal");
  expect(field.getAttribute("aria-describedby")).toBe("set-hint");
  expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(1);
  fireEvent.change(field,{target:{value:"6,2"}}); expect(onChange).toHaveBeenLastCalledWith("6,2",6.2);
});

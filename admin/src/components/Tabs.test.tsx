import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { Tabs, type TabItem } from "./Tabs";

afterEach(cleanup);

const ITEMS: TabItem[] = [
  { key: "overview", label: "Overview" },
  { key: "alerts", label: "Alerts", count: 3 },
  { key: "activity", label: "Activity", count: 0 },
];

function Harness({ onChange = vi.fn() }: { onChange?: (key: string) => void }) {
  const [active, setActive] = useState("overview");
  return (
    <Tabs
      items={ITEMS}
      active={active}
      label="Security sections"
      onChange={(key) => {
        onChange(key);
        setActive(key);
      }}
    />
  );
}

it("exposes tablist semantics", () => {
  render(<Harness />);
  expect(screen.getByRole("tablist", { name: "Security sections" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: /Alerts/ })).toHaveAttribute("aria-selected", "false");
});

it("changes tab on click", async () => {
  const onChange = vi.fn();
  render(<Harness onChange={onChange} />);
  await userEvent.click(screen.getByRole("tab", { name: /Alerts/ }));
  expect(onChange).toHaveBeenCalledWith("alerts");
  expect(screen.getByRole("tab", { name: /Alerts/ })).toHaveAttribute("aria-selected", "true");
});

it("arrow keys move", async () => {
  const onChange = vi.fn();
  render(<Harness onChange={onChange} />);
  await userEvent.tab();
  expect(screen.getByRole("tab", { name: "Overview" })).toHaveFocus();
  await userEvent.keyboard("{ArrowRight}");
  expect(onChange).toHaveBeenLastCalledWith("alerts");
  expect(screen.getByRole("tab", { name: /Alerts/ })).toHaveFocus();
  await userEvent.keyboard("{ArrowLeft}{ArrowLeft}");
  expect(onChange).toHaveBeenLastCalledWith("activity");
  expect(screen.getByRole("tab", { name: /Activity/ })).toHaveFocus();
});

it("keeps one tab in the page tab order", () => {
  render(<Harness />);
  expect(screen.getAllByRole("tab").map((t) => t.getAttribute("tabindex"))).toEqual(["0", "-1", "-1"]);
});

it("shows a count", () => {
  render(<Harness />);
  expect(screen.getByRole("tab", { name: "Alerts 3" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Activity 0" })).toBeInTheDocument();
});

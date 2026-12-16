import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { LineChart } from "./LineChart";

afterEach(cleanup);

it("titles both axes", () => {
  render(<LineChart values={[1, 2, 3]} xLabel="Time" yLabel="Requests" unit="req" />);
  expect(screen.getByText("Time")).toBeInTheDocument();
  expect(screen.getByText("Requests")).toBeInTheDocument();
});

it("has a text alternative", () => {
  const { rerender } = render(<LineChart values={[1, 2, 7]} xLabel="Time" yLabel="Requests" unit="req" />);
  expect(screen.getByRole("img")).toHaveAccessibleName(expect.stringContaining("latest 7 req"));
  rerender(<LineChart values={[1, 2, 7]} xLabel="Time" yLabel="Requests" summary="Requests rose to 7." />);
  expect(screen.getByRole("img")).toHaveAccessibleName("Requests rose to 7.");
});

it("leaves no dangling space in the text alternative without a unit", () => {
  render(<LineChart values={[1, 2]} xLabel="Time" yLabel="Count" />);
  expect(screen.getByRole("img").getAttribute("aria-label")).toMatch(/latest 2$/);
});

it("says not enough data under two points", () => {
  render(<LineChart values={[4]} xLabel="Time" yLabel="Requests" />);
  expect(screen.getByText("Not enough data yet.")).toBeInTheDocument();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
});

it("shows the first and last labels", () => {
  render(<LineChart values={[1, 2, 3]} labels={["09:00", "10:00", "11:00"]} xLabel="Time" yLabel="Requests" />);
  expect(screen.getByText("09:00")).toBeInTheDocument();
  expect(screen.getByText("11:00")).toBeInTheDocument();
});

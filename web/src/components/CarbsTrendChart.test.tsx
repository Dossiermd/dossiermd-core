import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { carbDaysFrom, CarbsTrendChart } from "./CarbsTrendChart";

afterEach(cleanup);

describe("carbDaysFrom", () => {
  it("sums each day's carbs, oldest first, treating a missing value as 0 g", () => {
    expect(
      carbDaysFrom([
        { logged_on: "2026-09-02", nutrients: { carbs_g: 40 } },
        { logged_on: "2026-09-01", nutrients: { carbs_g: 30.4 } },
        { logged_on: "2026-09-02", nutrients: {} },
        { logged_on: "2026-09-02", nutrients: { carbs_g: 12 } },
      ] as never),
    ).toEqual([
      { day: "2026-09-01", carbs_g: 30.4 },
      { day: "2026-09-02", carbs_g: 52 },
    ]);
  });
});

describe("CarbsTrendChart", () => {
  it("renders nothing below two days", () => {
    const { container } = render(
      <CarbsTrendChart days={[{ day: "2026-09-01", carbs_g: 30 }]} memberId="m" caption="Daily carbs" />,
    );
    expect(container.textContent).toBe("");
  });

  it("charts two or more days with a titled axis", () => {
    render(
      <CarbsTrendChart
        days={[
          { day: "2026-09-01", carbs_g: 30 },
          { day: "2026-09-02", carbs_g: 52 },
        ]}
        memberId="m"
        caption="Daily carbs (g)"
      />,
    );
    expect(screen.getByText("Daily carbs (g)")).toBeTruthy();
    expect(screen.getByText("Carbs (g)")).toBeTruthy();
  });
});

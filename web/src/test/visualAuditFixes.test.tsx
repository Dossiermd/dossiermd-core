import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ArchiveContents } from "@/components/ArchiveContents";
import { TrainingHero } from "@/components/exercise/TrainingHero";
import { NewPasswordField } from "@/components/NewPasswordField";
import { OwnerCodeFields } from "@/components/OwnerCodeFields";
import { FormattedDateInput } from "@/components/ui/input";
import { Segmented } from "@/components/ui/section";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { activityLabel } from "@/lib/workouts";
import type { useOwnerAdmission } from "@/lib/useOwnerAdmission";

afterEach(cleanup);

describe("Web visual audit regression fixes", () => {
  it("uses rounded-2xl (not rounded-full) on flex-wrap Segmented and TabsList tracks", () => {
    const { container } = render(
      <>
        <Segmented
          label="Period"
          value="7d"
          onChange={() => {}}
          options={[
            { value: "7d", label: "7D" },
            { value: "30d", label: "30D" },
          ]}
        />
        <Tabs defaultValue="a">
          <TabsList>
            <TabsTrigger value="a">Tab A</TabsTrigger>
            <TabsTrigger value="b">Tab B</TabsTrigger>
          </TabsList>
        </Tabs>
      </>,
    );
    const lists = container.querySelectorAll('[role="tablist"]');
    expect(lists).toHaveLength(2);
    for (const list of lists) {
      expect(list.className).toContain("rounded-2xl");
      expect(list.className).not.toContain("rounded-full");
    }
  });

  it("vertically centers FormattedDateInput faces inside their 44px touch target", () => {
    const { container } = render(
      <FormattedDateInput
        type="date"
        value="2026-12-26"
        onChange={() => {}}
        faceClassName="block px-1"
        aria-label="Date"
      />,
    );
    const wrapper = container.firstElementChild as HTMLElement;
    expect(wrapper.className).toContain("flex");
    expect(wrapper.className).toContain("items-center");
  });

  it("renders TrainingHero as an h1 landmark when as='h1' is passed, and defaults to h2", () => {
    const base = {
      eyebrow: "This week",
      headline: "Keep moving",
      ringValue: 45,
      ringMax: 150,
      ringUnit: "min",
      load: null,
      stats: [],
    };
    const { rerender } = render(<TrainingHero {...base} as="h1" />);
    expect(screen.getByRole("heading", { level: 1, name: "Keep moving" })).toBeTruthy();

    rerender(<TrainingHero {...base} />);
    expect(screen.getByRole("heading", { level: 2, name: "Keep moving" })).toBeTruthy();
  });

  it("capitalizes the shorthand 'strength' activity type without changing unknown slug fallbacks", () => {
    expect(activityLabel("strength")).toBe("Strength");
    expect(activityLabel("strength_training")).toBe("Strength / resistance");
    expect(activityLabel("kite_surfing")).toBe("kite surfing");
  });

  it("toggles password visibility in NewPasswordField while preserving hint association", () => {
    render(
      <NewPasswordField
        id="pw"
        label="Password"
        value="correct horse battery staple"
        onChange={() => {}}
      />,
    );
    const input = screen.getByLabelText("Password") as HTMLInputElement;
    expect(input.type).toBe("password");
    const toggle = screen.getByRole("button", { name: "Show password" });
    fireEvent.click(toggle);
    expect(input.type).toBe("text");
    expect(screen.getByRole("button", { name: "Hide password" })).toBeTruthy();
    expect(document.getElementById(input.getAttribute("aria-describedby") ?? "")).toBeTruthy();
  });

  it("centers OwnerCodeFields action links when centered is passed", () => {
    const fakeOwner = {
      scope: "primary",
      busy: false,
      ready: false,
      message: null,
      factorCode: "",
      setFactorCode: () => {},
      request: async () => {},
      exchange: async () => {},
      clear: () => {},
      retry: { canRetry: () => true, message: () => null, label: (_: string, d: string) => d },
    } as unknown as ReturnType<typeof useOwnerAdmission>;

    const { container } = render(<OwnerCodeFields owner={fakeOwner} centered />);
    const linkRow = container.querySelector(".justify-center");
    expect(linkRow).toBeTruthy();
  });

  it("spans the last item of ArchiveContents when the non-lead count is odd", () => {
    const { container } = render(<ArchiveContents />);
    const items = container.querySelectorAll("li");
    expect(items.length).toBeGreaterThan(1);
    const last = items[items.length - 1];
    expect(last.className).toContain("sm:col-span-2");
  });
});

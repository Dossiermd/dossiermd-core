import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { AssessmentFlagCallout, CrisisResources } from "./AssessmentRisk";
import type { CrisisResources as CrisisResourcesData } from "@/lib/types";

afterEach(cleanup);

const GB: CrisisResourcesData = {
  country: "GB",
  lines: [
    { name: "Samaritans", number: "116 123", hours: "24/7", sms: null, url: "https://samaritans.org" },
    { name: "Shout", number: "85258", hours: "24/7", sms: "Text SHOUT to 85258", url: null },
  ],
  fallback_url: "https://findahelpline.com",
  emergency_hint: "If you are in immediate danger, call your local emergency number.",
};

const UNKNOWN: CrisisResourcesData = {
  country: null,
  lines: [],
  fallback_url: "https://findahelpline.com",
  emergency_hint: "If you are in immediate danger, call your local emergency number.",
};

const SELF_HARM_FLAG = {
  question_id: "q9",
  severity: "high",
  label: "You mentioned thoughts of self-harm",
  advice: "Please talk to someone today.",
  crisis: true,
};

describe("CrisisResources", () => {
  it("renders a dialable link per seeded line", () => {
    render(<CrisisResources resources={GB} />);
    const samaritans = screen.getByRole("link", { name: /116 123/ });
    expect(samaritans.getAttribute("href")).toBe("tel:116123"); // spaces stripped for tel:
    expect(screen.getByText("Samaritans")).toBeTruthy();
    expect(screen.getByText(/Text SHOUT to 85258/)).toBeTruthy();
  });

  it("always offers a target when the country is unknown — never a bare instruction", () => {
    // The whole point: we never say "contact a crisis line" without providing one.
    render(<CrisisResources resources={UNKNOWN} />);
    const directory = screen.getByRole("link", { name: /find a helpline/i });
    expect(directory.getAttribute("href")).toBe("https://findahelpline.com");
    expect(screen.getByText(/immediate danger/i)).toBeTruthy();
  });

  it("never links a server-supplied fallback that is not https", () => {
    render(<CrisisResources resources={{ ...UNKNOWN, fallback_url: "javascript:alert(1)" }} />);
    expect(screen.queryByRole("link", { name: /find a helpline/i })).toBeNull();
    expect(screen.getByText(/immediate danger/i)).toBeTruthy();
  });

  it("renders nothing at all when handed no resources", () => {
    const { container } = render(<CrisisResources resources={undefined} />);
    expect(container.textContent).toBe("");
  });

  it("names itself for assistive tech", () => {
    render(<CrisisResources resources={GB} />);
    expect(screen.getByRole("region", { name: /where to get help/i })).toBeTruthy();
  });
});

describe("AssessmentFlagCallout", () => {
  it("renders a fired flag's label and advice", () => {
    render(<AssessmentFlagCallout category="mental_health" flags={[SELF_HARM_FLAG]} resources={GB} />);
    expect(screen.getByText("You mentioned thoughts of self-harm")).toBeTruthy();
    expect(screen.getByText("Please talk to someone today.")).toBeTruthy();
  });

  it("attaches crisis resources when a fired flag asks for them", () => {
    render(<AssessmentFlagCallout category="mental_health" flags={[SELF_HARM_FLAG]} resources={GB} />);
    expect(screen.getByRole("region", { name: /where to get help/i })).toBeTruthy();
  });

  it("attaches crisis resources for a severe band even with no flag", () => {
    render(<AssessmentFlagCallout category="mental_health" flags={[]} bandSeverity="severe" resources={GB} />);
    expect(screen.getByRole("region", { name: /where to get help/i })).toBeTruthy();
  });

  it("shows the band's advice and no crisis lines for a severe band they don't fit", () => {
    render(<AssessmentFlagCallout category="respiratory" flags={[]} bandSeverity="severe" advice="Talk to your doctor promptly." resources={GB} />);
    expect(screen.getByText("Talk to your doctor promptly.")).toBeTruthy();
    expect(screen.queryByRole("region", { name: /where to get help/i })).toBeNull();
  });

  it("shows no resources for a non-crisis flag on a calm band", () => {
    const mild = { ...SELF_HARM_FLAG, crisis: false, label: "Heads up", advice: "Worth a mention." };
    render(<AssessmentFlagCallout category="mental_health" flags={[mild]} bandSeverity="low" resources={GB} />);
    expect(screen.getByText("Heads up")).toBeTruthy();
    expect(screen.queryByRole("region", { name: /where to get help/i })).toBeNull();
  });

  it("renders nothing when nothing fired and the band is calm", () => {
    const { container } = render(
      <AssessmentFlagCallout category="mental_health" flags={[]} bandSeverity="none" resources={GB} />,
    );
    expect(container.textContent).toBe("");
  });

  it("is readable body text, not a muted footnote", () => {
    // The advice used to render in the smallest, faintest type on the screen.
    render(<AssessmentFlagCallout category="mental_health" flags={[SELF_HARM_FLAG]} resources={GB} />);
    const advice = screen.getByText("Please talk to someone today.");
    expect(advice.className).not.toMatch(/text-\[?1[01](\.\d)?px|text-xs|text-muted-foreground/);
  });

  it("lists every fired flag", () => {
    const second = { ...SELF_HARM_FLAG, question_id: "q10", label: "Second thing", crisis: false };
    render(<AssessmentFlagCallout category="mental_health" flags={[SELF_HARM_FLAG, second]} resources={GB} />);
    const list = screen.getByRole("list", { name: /what stood out/i });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  });
});

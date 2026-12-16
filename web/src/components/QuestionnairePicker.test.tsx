import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { QuestionnairePicker } from "./QuestionnairePicker";
import type { QuestionnaireDef } from "@/lib/types";

afterEach(cleanup);

function def(over: Partial<QuestionnaireDef>): QuestionnaireDef {
  return {
    key: "x",
    name: "X",
    short_name: "X",
    category: "mental_health",
    description: "",
    instructions: "",
    sex: null,
    min_age: null,
    max_age: null,
    higher_is_worse: true,
    disclaimer: "",
    citation: "",
    max_score: 10,
    questions: [],
    item_flags: [],
    bands: [],
    ...over,
  } as QuestionnaireDef;
}

const DEFS = [
  def({ key: "phq9", name: "Patient Health Questionnaire (PHQ-9)", short_name: "PHQ-9", min_age: 12 }),
  def({ key: "gad7", name: "Generalized Anxiety Disorder (GAD-7)", short_name: "GAD-7", min_age: 12 }),
  def({
    key: "auditc",
    name: "Alcohol Use Screen (AUDIT-C)",
    short_name: "AUDIT-C",
    category: "substance_use",
    description: "A three-question screen for risky drinking.",
    min_age: 18,
  }),
  def({
    key: "ipss",
    name: "International Prostate Symptom Score (IPSS)",
    short_name: "IPSS",
    category: "urology",
    sex: "male",
    min_age: 40,
  }),
  def({
    key: "readiness_checkin",
    name: "Training Readiness Check-in",
    short_name: "Readiness",
    category: "fitness",
  }),
  // Enough instruments that the filter earns its place, as in the real 16-item catalog.
  def({ key: "alcohol_example", name: "Example alcohol screen", short_name: "Alcohol screen", category: "substance_use" }),
  def({ key: "drug_example", name: "Example drug-use screen", short_name: "Drug screen", category: "substance_use", min_age: 18 }),
  def({ key: "steadi", name: "STEADI Stay Independent — fall risk", short_name: "STEADI", category: "falls", min_age: 65 }),
];

function setup(props: Partial<React.ComponentProps<typeof QuestionnairePicker>> = {}) {
  const onPick = vi.fn();
  render(<QuestionnairePicker defs={DEFS} onPick={onPick} {...props} />);
  return { onPick };
}

describe("QuestionnairePicker", () => {
  it("hides unavailable AD8 from the list, suggestions and search while keeping the drug-use screen", () => {
    const ad8 = def({ key: "ad8", name: "AD8 Dementia Screening Interview", short_name: "AD8",
      category: "cognition", min_age: 60, available_for_new: false });
    setup({ defs: [...DEFS, ad8], person: { name: "John", sex: "male", age: 70 } });
    expect(screen.queryByRole("button", { name: /AD8/ })).toBeNull();
    expect(screen.getAllByRole("button", { name: /Example drug-use screen/ }).length).toBeGreaterThan(0);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "AD8" } });
    expect(screen.queryByRole("button", { name: /AD8/ })).toBeNull();
    expect(screen.getByText(/no questionnaire matches/i)).toBeTruthy();
  });

  it("groups by category instead of one flat list", () => {
    // 16 instruments were rendered as identical stacked cards, no grouping, no search,
    // with `category` served by the API and read by nobody.
    setup();
    expect(screen.getByRole("heading", { name: "Mental health" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Alcohol & drugs" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Urinary & prostate" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Training & recovery" })).toBeTruthy();
  });

  it("filters as you type, across name, short name and description", () => {
    setup();
    const search = screen.getByRole("searchbox", { name: /find a questionnaire/i });
    fireEvent.change(search, { target: { value: "alc" } });
    expect(screen.getByRole("button", { name: /AUDIT-C/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /PHQ-9/ })).toBeNull();

    fireEvent.change(search, { target: { value: "risky drinking" } });
    expect(screen.getByRole("button", { name: /AUDIT-C/ })).toBeTruthy();
  });

  it("tells the user when a search matches nothing", () => {
    setup();
    fireEvent.change(screen.getByRole("searchbox", { name: /find a questionnaire/i }), {
      target: { value: "zzzz" },
    });
    expect(screen.getByText(/no questionnaire matches/i)).toBeTruthy();
  });

  it("calls back with the chosen key", () => {
    const { onPick } = setup();
    fireEvent.click(screen.getByRole("button", { name: /Generalized Anxiety Disorder/ }));
    expect(onPick).toHaveBeenCalledWith("gad7");
  });

  it("marks instruments already taken, with the date", () => {
    setup({ takenOn: { phq9: "2026-06-01" } });
    const phq9 = screen.getByRole("button", { name: /Patient Health Questionnaire/ });
    expect(within(phq9).getByText(/last taken/i)).toBeTruthy();
  });

  it("puts a 'Suggested for' section first when the person's demographics are known", () => {
    // A re-ordering, never a gate — everything stays reachable below.
    setup({ person: { name: "John", sex: "male", age: 52 } });
    const headings = screen.getAllByRole("heading").map((h) => h.textContent);
    expect(headings[0]).toMatch(/suggested for john/i);
    // IPSS (male 40+) is suggested…
    const suggested = screen.getByRole("group", { name: /suggested for john/i });
    expect(within(suggested).getByRole("button", { name: /Prostate/ })).toBeTruthy();
    // …and every instrument is still listed in its own category below.
    expect(screen.getByRole("heading", { name: "Mental health" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: /Prostate/ })).toHaveLength(2);
  });

  it("omits the suggested section when demographics are unknown", () => {
    setup({ person: { name: "Someone", sex: null, age: null } });
    expect(screen.queryByRole("heading", { name: /suggested for/i })).toBeNull();
  });

  it("hides the search box for a short catalog", () => {
    // Three instruments don't need a filter; sixteen do.
    cleanup();
    const onPick = vi.fn();
    render(<QuestionnairePicker defs={DEFS.slice(0, 2)} onPick={onPick} />);
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  it("renders a custom row so the reminder dialog can reuse it", () => {
    // The picker markup was copy-pasted between the take and reminder dialogs.
    cleanup();
    const onPick = vi.fn();
    render(
      <QuestionnairePicker
        defs={DEFS}
        onPick={onPick}
        renderRow={(d) => <div key={d.key}>custom:{d.key}</div>}
      />,
    );
    expect(screen.getByText("custom:phq9")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Mental health" })).toBeTruthy();
  });
});

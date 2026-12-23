import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { IntakeDialog } from "./IntakeDialog";
import { VoiceAssistantDialog } from "./VoiceAssistantDialog";
import { fetchUrl } from "@/test/fetchUrl";

vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
vi.mock("@/lib/speech", async (load) => ({ ...(await load<typeof import("@/lib/speech")>()),
  localSpeechAvailable: async () => false, localSpeechSupported: () => false, localSpeechReady: () => false,
}));
const copy = "New items follow this family's privacy setting.";
const catalog = { version: 1, groups: [{ key: "medications", label: "Medications", kind: "list", entry_fields: [
  { id: "name", group: "medications", label: "Name", kind: "text", optional: false },
] }] };
const intent = { kind: "supplement", confidence: 1, summary: "", member_id: "mem_self", member_name: "Jane Doe", supplement_name: "SYNTHETIC-CAPTURE", candidates: [], journal_tags: [], food_items: [], transcript: "SYNTHETIC-CAPTURE", tier: "grammar" };
function mount(child: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["intake-catalog", "fam_demo"], catalog);
  qc.setQueryData(["questionnaire-catalog", "fam_demo"], { questionnaires: [] });
  const logout = vi.fn();
  render(<QueryClientProvider client={qc}><MemoryRouter><AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout, refreshUser: async () => {} }}><UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}><ActiveMemberProvider>{child}</ActiveMemberProvider></UnitContext.Provider></AuthContext.Provider></MemoryRouter></QueryClientProvider>);
  return { logout, qc };
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); });
for (const status of [404, 409, 422]) {
  it(`voice keeps its review and session after a JSON ${status} refusal`, async () => {
    const bodies: unknown[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const path = fetchUrl(input).pathname;
      if (path.endsWith("/apply-batch")) { bodies.push(JSON.parse(String(init?.body))); return Response.json({ detail: "This source is no longer available." }, { status }); }
      if (path.endsWith("/voice-intent")) return Response.json({ ...intent, actions: [intent] });
      if (path.endsWith("/voice/status")) return Response.json(true);
      return Response.json([]);
    });
    const changed = vi.fn();
    const { logout } = mount(<VoiceAssistantDialog open onOpenChange={changed} />);
    fireEvent.click(await screen.findByRole("button", { name: /type instead/i }));
    fireEvent.change(screen.getByLabelText("Type your entry"), { target: { value: "SYNTHETIC-CAPTURE" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText(copy)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Confirm & save/ }));
    expect((await screen.findByRole("alert")).textContent).toBe(status === 422
      ? "This source is no longer available. Check the highlighted details and try again."
      : "This attempt can't be retried. Check your saved history before starting a new entry.");
    expect(screen.getByRole("button", { name: /Confirm & save/ })).toBeTruthy();
    expect(bodies).toHaveLength(1);
    expect(JSON.stringify(bodies[0])).toContain("SYNTHETIC-CAPTURE");
    expect(JSON.stringify(bodies[0])).not.toContain("exclude_from_processing");
    expect(changed).not.toHaveBeenCalled(); expect(logout).not.toHaveBeenCalled(); expect(toast.success).not.toHaveBeenCalled();
  });
  it(`intake keeps all answers after a JSON ${status} refusal`, async () => {
    const bodies: unknown[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const path = fetchUrl(input).pathname;
      if (path.endsWith("/intake-submissions")) { bodies.push(JSON.parse(String(init?.body))); return Response.json({ detail: "This submission needs review." }, { status }); }
      if (path.endsWith("/intake-catalog")) return Response.json(catalog);
      if (path.endsWith("/questionnaire-catalog")) return Response.json({ questionnaires: [] });
      return Response.json([]);
    });
    const { logout } = mount(<IntakeDialog familyId="fam_demo" member={demoMembers[0]} />);
    fireEvent.click(screen.getByRole("button", { name: /Start health-history intake/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Add medication" }));
    fireEvent.change(screen.getByLabelText("Name *"), { target: { value: "SYNTHETIC-CAPTURE" } });
    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(screen.getByText(copy)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Finish|Submit/ }));
    expect((await screen.findByRole("alert")).textContent).toBe(status === 422
      ? "Check the highlighted details and try again."
      : "This attempt can't be retried. Check your saved history before starting a new entry.");
    if (status === 422) {
      fireEvent.click(screen.getByRole("button", { name: "Back" }));
      expect(screen.getByLabelText("Name *")).toHaveProperty("value", "SYNTHETIC-CAPTURE");
    } else {
      expect(screen.getByRole("group", { name: "Health history answers" })).toHaveProperty("disabled", true);
      expect(screen.getByText("Medications").closest("li")?.textContent).toBe("Medications1 added");
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      fireEvent.click(screen.getByRole("button", { name: "Leave form" }));
      fireEvent.click(screen.getByRole("button", { name: /Start health-history intake/ }));
      expect(await screen.findByRole("alert")).toBeTruthy();
      expect(screen.getByText("Medications").closest("li")?.textContent).toBe("Medications1 added");
      expect(screen.getByRole("group", { name: "Health history answers" })).toHaveProperty("disabled", true);
    }
    expect(JSON.stringify(bodies[0])).toContain("SYNTHETIC-CAPTURE");
    expect(bodies).toHaveLength(1); expect(JSON.stringify(bodies[0])).not.toContain("exclude_from_processing");
    expect(logout).not.toHaveBeenCalled(); expect(toast.success).not.toHaveBeenCalled();
  });
}

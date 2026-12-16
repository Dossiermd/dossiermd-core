import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
import { Dialog, DialogClose, DialogContent, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { IntakeDialog } from "./IntakeDialog";

// IntakeDialog scopes its retained write to the signed-in user.
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

// Twin: Android PersonShellParityTest intakeFocusJourney. Android additionally owns the
// dirty-discard confirmation; these cases characterize the existing web presentation boundary.
it.each(["untouched", "answered", "catalogue failure"])("returns %s intake to its trigger without hijacking the next editor", async (state) => {
  const catalog = vi.spyOn(api, "intakeCatalog");
  if (state === "catalogue failure") catalog.mockRejectedValue(new Error("fictional catalogue failure"));
  else catalog.mockResolvedValue({ version: 1, groups: [{ key: "demographics", label: "About you", description: "Optional profile details.", kind: "fields",
    questions: [{ id: "sex", group: "demographics", kind: "text", label: "Sex", optional: true }],
  }] });
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue({ questionnaires: [],
    crisis_resources: { emergency_hint: "Emergency services", fallback_url: "", lines: [] },
  });
  const submit = vi.spyOn(api, "submitIntake");
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <IntakeDialog familyId="family" member={{ id: "person", display_name: "Robin" } as Member} />
    <Dialog>
      <DialogTrigger>Edit details</DialogTrigger>
      <DialogContent aria-describedby={undefined}>
        <DialogTitle>Edit details</DialogTitle>
        <DialogClose>Cancel</DialogClose>
      </DialogContent>
    </Dialog>
  </QueryClientProvider>);
  const user = userEvent.setup();
  const intake = screen.getByRole("button", { name: "Start health-history intake" });
  await user.click(intake);
  const dialog = await screen.findByRole("dialog", { name: "Health history for Robin" });
  if (state === "catalogue failure") await within(dialog).findByText(/Couldn't load the questionnaire/);
  else {
    const field = await within(dialog).findByRole("textbox", { name: "Sex" });
    if (state === "answered") await user.type(field, "female");
  }
  await user.click(within(dialog).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(document.activeElement).toBe(intake));
  const edit = screen.getByRole("button", { name: "Edit details" });
  await user.click(edit);
  await user.click(within(await screen.findByRole("dialog", { name: "Edit details" })).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(document.activeElement).toBe(edit));
  expect(submit).not.toHaveBeenCalled();
});

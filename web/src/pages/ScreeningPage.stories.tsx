import type { Meta, StoryObj } from "@storybook/react";
import { expect, fireEvent, userEvent, waitFor, within } from "storybook/test";
import { demoEvents, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { ScreeningPage } from "./ScreeningPage";

// ScreeningPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp), so the
// page renders inside a no-prop wrapper that supplies it. We seed the members list (so a person
// resolves — activeMember falls back to self "mem_self") plus that member's events (an upcoming
// appointment) + an empty hereditary list, so the planner renders its suggested-screenings state
// (mem_self is a 36yo woman → cervical/dental/eye screenings show as "due") instead of a spinner.
function ScreeningPageStory() {
  return (
    <ActiveMemberProvider>
      <ScreeningPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Screening",
  component: ScreeningPageStory,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["events", "fam_demo", "mem_self", "screening"], demoEvents);
      qc.setQueryData(["hereditary-risk", "fam_demo", "mem_self"], []);
    }),
  ],
} satisfies Meta<typeof ScreeningPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded 36yo-female self surfaces the applicable-screenings list (cervical/dental/eye).
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const cervical = await canvas.findAllByText(/cervical/i);
    await expect(cervical.length).toBeGreaterThan(0);
  },
};

// Multi-step: a "due" screening's Schedule button opens the booking dialog → fill the date →
// submit. createEvent is mocked, so onSuccess runs (closes the dialog) — assert the dialog is gone.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(document.body);

    // The first "due" row (cervical, for the 36yo self) offers a Schedule button — open its dialog.
    const scheduleButtons = await canvas.findAllByRole("button", { name: /schedule/i });
    await userEvent.click(scheduleButtons[0]);

    const dialog = await body.findByRole("dialog");
    await expect(within(dialog).getByText(/schedule cervical screening/i)).toBeInTheDocument();

    // Fill the required date (a native <input type="date"> — set it deterministically).
    const dateInput = within(dialog).getByLabelText("Date") as HTMLInputElement;
    fireEvent.change(dateInput, { target: { value: "2030-06-15" } });
    await expect(dateInput.value).toBe("2030-06-15");

    // Submit → mocked createEvent resolves → onSuccess closes the dialog.
    await userEvent.click(within(dialog).getByRole("button", { name: "Schedule" }));
    await waitFor(() => expect(body.queryByRole("dialog")).toBeNull());
  },
};

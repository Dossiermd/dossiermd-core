// Drive the canonical review step of a report-sharing dialog in tests that mock
// the api layer. A complete preview (no documents) of exactly the requested sections.
// The doctor flow is Person → Sections → Review → Share; these helpers walk it.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, vi } from "vitest";
import { api } from "@/lib/api";
import { DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";

export function stubReportPreview(overrides: Record<string, unknown> = {}) {
  let receipts = 0;
  return vi.spyOn(api, "previewReport").mockImplementation(async (_family, _member, body) => {
    receipts += 1;
    return {
      review_token: `receipt-${receipts}`,
      review_expires_at: "2026-11-01T12:10:00Z",
      report: {
        member_name: "Example person", generated_at: "2026-11-01T12:00:00Z", expires_at: null,
        sections: body.sections ?? [], window_days: body.window_days ?? null, profile: null, records: [],
        measurements: [], labs: [], immunizations: [], hereditary: [], supplements: [], treatments: [],
        lifestyle: null, nutrition: [], exercise: [], sleep: null, assessments: [], documents: [], cycle: null,
        triggers: [], nutrition_note: "", measurement_summaries: [], hub: null, ...overrides,
      },
    } as never;
  });
}

/** The Person step (a caller's person preselected): Continue to the Sections step. */
export async function passPersonStep(root: HTMLElement = document.body) {
  const scope = within(root);
  const proceed = await scope.findByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE });
  fireEvent.click(proceed);
  await scope.findByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION });
}

export const FINAL_ACTION = {
  link: new RegExp(DOCTOR_SHARING_COPY.CREATE_LINK),
  email: new RegExp(DOCTOR_SHARING_COPY.SEND_LINK),
} as const;

/** Person → Sections → Review → Continue to delivery: the delivery step (link options and its
 *  final action) is now shown. `delivery` picks the Share choice (default Protected link). */
export async function reachReportDelivery(
  root: HTMLElement = document.body,
  { delivery = "link" }: { delivery?: "link" | "email" } = {},
) {
  const scope = within(root);
  if (!scope.queryByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION })) await passPersonStep(root);
  const review = await scope.findByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION });
  await waitFor(() => expect((review as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(review);
  const proceed = await scope.findByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY });
  await waitFor(() => expect((proceed as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(proceed);
  if (delivery === "email") fireEvent.click(await scope.findByRole("radio", { name: DOCTOR_SHARING_COPY.DELIVERY_EMAIL }));
  await scope.findByRole("button", { name: FINAL_ACTION[delivery] });
  return screen;
}

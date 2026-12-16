import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u", is_demo: false, hidden_features: [] } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m" }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
const member = { id: "m", display_name: "Maya", is_self: true, sex: "female", birth_year: 1990 } as Member;
const valid = [["6,2", 6.2], ["6.2", 6.2], [" 6,2 ", 6.2], [",5", .5], [".5", .5], ["6,", 6], ["6.", 6], ["1,234", 1.234]] as const;
const invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"];
function mount(node: React.ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  qc.setQueryData(["members", "f"], [member]);
  for (const [key, value] of data) qc.setQueryData(key, value);
  // Keep the captured save separate from subsequent reads of this fictional fixture.
  vi.spyOn(qc, "invalidateQueries").mockResolvedValue();
  return render(<QueryClientProvider client={qc}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
}
function replace(label: string, raw: string) {
  const field = screen.getByLabelText(label, { exact: true });
  fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
  expect((field as HTMLInputElement).value).toBe(raw);
  return field;
}
function submit(label: string) { fireEvent.submit(screen.getByRole("button", { name: label }).closest("form")!); }
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z")); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

import { AddSleepDialog } from "./AddSleepDialog";

it.each([[479.6, "8", "0"], [479.4, "7", "59"], [0.4, "0", "0"]] as const)("existing %s-minute prefills carry rounding and preserve unchanged duration", async (duration, hours, minutes) => {
  const update = vi.spyOn(api, "updateSleep").mockResolvedValue({} as never);
  const entry = { id: "night", member_id: "m", night_of: "2026-10-01", duration_min: duration, latency_min: duration, source: "manual" } as never;
  mount(<AddSleepDialog familyId="f" memberId="m" memberName="Maya" open entry={entry} />);
  expect((screen.getByLabelText("Hours") as HTMLInputElement).value).toBe(hours);
  expect((screen.getByLabelText("Minutes") as HTMLInputElement).value).toBe(minutes);
  replace("Hours", ""); replace("Minutes", ""); submit("Save changes");
  expect(update).not.toHaveBeenCalled();
  replace("Hours", hours); replace("Minutes", minutes);
  submit("Save changes");
  await waitFor(() => expect(update).toHaveBeenCalledOnce());
  // A sleep edit PATCHes only edited fields: the retyped prefills are unchanged, so the stored exact
  // duration and latency are preserved by omission rather than resent.
  expect(update.mock.calls[0][2]).not.toHaveProperty("duration_min");
  expect(update.mock.calls[0][2]).not.toHaveProperty("latency_min");
});

// TWIN: DecimalLifestyleFormsTest.kt / DecimalLifestyleFormsTests.swift sleep bounds.
it.each([false, true])("sleep component bounds block real saves (edit=%s)", async edit => {
  const create = vi.spyOn(api, "createSleep").mockResolvedValue({} as never);
  const update = vi.spyOn(api, "updateSleep").mockResolvedValue({} as never);
  const entry = edit ? { id: "night", member_id: "m", night_of: "2026-10-01", duration_min: 480, source: "manual" } as never : undefined;
  mount(<AddSleepDialog familyId="f" memberId="m" memberName="Maya" open entry={entry} />);
  fireEvent.click(screen.getByText("Just how long"));
  const saveLabel = edit ? "Save changes" : "Save";
  for (const [hours, minutes, latency] of [
    ["-0.25", "30", ""], ["8", "-30", ""], ["8", "0", "-0.5"],
    ["24.1", "0", ""], ["8", "59.1", ""], ["24", "0", "1440.1"],
    ["8", "0", "481"], ["24", "1", ""], ["0", "0", ""],
  ]) {
    replace("Hours", hours); replace("Minutes", minutes); replace("Time to fall asleep", latency);
    expect((screen.getByRole("button", { name: saveLabel }) as HTMLButtonElement).disabled).toBe(true);
    submit(saveLabel); expect(create).not.toHaveBeenCalled(); expect(update).not.toHaveBeenCalled();
  }
  fireEvent.click(screen.getByText("Bed & wake time"));
  // The default 23:00–07:00 night is at most nine hours, even across a DST change.
  for (const latency of ["-0.5", "600"]) {
    replace("Time to fall asleep", latency);
    submit(saveLabel); expect(create).not.toHaveBeenCalled(); expect(update).not.toHaveBeenCalled();
  }
  fireEvent.click(screen.getByText("Just how long"));
  replace("Hours", "24"); replace("Minutes", "0"); replace("Time to fall asleep", "1440");
  submit(saveLabel);
  await waitFor(() => expect(edit ? update : create).toHaveBeenCalledOnce());
  const body = edit ? update.mock.calls[0][2] : create.mock.calls[0][1];
  expect(body).toEqual(expect.objectContaining({ duration_min: 1440, latency_min: 1440 }));
});
// DECIMAL_FORM_CASE D18.hours
// DECIMAL_FORM_CASE D18.minutes
// DECIMAL_FORM_CASE D18.latency
it.each(["Hours", "Minutes", "Time to fall asleep"])("%s commaAndDotReachTheRealSave / malformedNonblankBlocksTheRealSave", async label => {
  const save = vi.spyOn(api, "createSleep").mockResolvedValue({} as never);
  for (const [raw, n] of valid) {
    mount(<AddSleepDialog familyId="f" memberId="m" memberName="Maya" open onOpenChange={() => {}} />);
    fireEvent.click(screen.getByText("Just how long"));
    fireEvent.change(screen.getByLabelText("Hours"), { target: { value: label === "Time to fall asleep" ? "8" : "0" } });
    fireEvent.change(screen.getByLabelText("Minutes"), { target: { value: "0" } });
    for (const bad of raw === valid[0][0] ? invalid : []) { const field = replace(label, bad); submit("Save"); expect(field.getAttribute("aria-invalid")).toBe("true"); expect(save).not.toHaveBeenCalled(); }
    replace(label, raw); submit("Save"); await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][1]).toEqual(expect.objectContaining({ member_id: "m", duration_min: label === "Hours" ? n * 60 : label === "Minutes" ? n : 480, latency_min: label === "Time to fall asleep" ? n : null }));
    cleanup(); save.mockClear();
  }
});


import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
it.each(["Europe/London", "Asia/Kathmandu"])("%s decimal latency edit leaves DST-boundary instants unchanged", async timezone => {
  const save = vi.spyOn(api,"updateSleep").mockResolvedValue({} as never);
  try {
    setUserFormatPreferences({timezone});
    for (const day of ["2026-03-29","2026-10-25"]) {
      const entry = {id:"night",member_id:"m",night_of:day,sleep_start:day+"T03:00:00Z",sleep_end:day+"T10:00:00Z",duration_min:420,latency_min:6.2,source:"manual"} as never;
      mount(<AddSleepDialog familyId="f" memberId="m" memberName="Maya" open entry={entry} />);
      expect((screen.getByLabelText("Time to fall asleep") as HTMLInputElement).value).toBe("6.2");
      replace("Time to fall asleep","6,2"); submit("Save changes"); await waitFor(() => expect(save).toHaveBeenCalledOnce());
      const body = save.mock.calls[0][2] as {sleep_start:string;sleep_end:string;duration_min:number|null;latency_min:number};
      // A sleep edit PATCHes only edited fields: the untouched DST-boundary instants are not resent.
      expect(body).not.toHaveProperty("sleep_start");
      expect(body).not.toHaveProperty("sleep_end");
      expect(body).not.toHaveProperty("duration_min"); expect(body.latency_min).toBe(6.2);
      cleanup();save.mockClear();
    }
  } finally { clearUserFormatPreferences(); }
});

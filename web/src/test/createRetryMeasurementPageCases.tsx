import { fireEvent, screen } from "@testing-library/react";
import { Toaster } from "sonner";
import { HubPage } from "@/pages/HubPage";
import { MeasurementsPage } from "@/pages/MeasurementsPage";
import { ParseDocumentPage } from "@/pages/ParseDocumentPage";
import { click, createRenderedCase, familyPath, input } from "./createRetrySupport";
import type { CreateRetryCase } from "./createRetryCases";

const group = "tracking" as const;
const reading = { id: "reading-1", member_id: "m1", metric_type: "heart_rate", custom_metric: null,
  measured_at: "2026-10-16T10:00:00Z", value: 72, value2: null, unit: "bpm",
  source: "manual", source_app: null, notes: "Fictional café 🌱" };
const document = { id: "document-1", member_id: "m1", filename: "fictional-readings.txt",
  document_type: "letter", scan_status: "clean", exclude_from_processing: false };
const measurementReads = {
  [`${familyPath}/measurements`]: [reading],
  [`${familyPath}/measurements/index`]: { complete: true, readings: [reading] },
  [`${familyPath}/measurements/summary`]: [],
  [`${familyPath}/measurements/daily`]: { days: [], coverage: { complete: true, rebuilding: false } },
  [`${familyPath}/measurements/latest`]: [reading],
  [`${familyPath}/metric-ranges`]: [],
  [`${familyPath}/measurement-annotations`]: [],
  [`${familyPath}/workout-sessions`]: [],
  "/api/feature-flags": {},
};
const hubWindow = { start: "2026-07-19T00:00:00Z", end: "2026-10-17T00:00:00Z" };
const hub = {
  id: "hub-1", member_id: "m1", record_id: null, is_virtual: false, customized: true,
  hidden: false, title: "Fictional stand tests", tile_count: 1, position: 0, version: 1,
  template_key: null, template_restorable: false, default_window: { preset: "90d", start: null, end: null },
  tiles: [{ id: "stand-tile", kind: "stand_test", width: "full", height: "auto", title: "Fictional stand tests", window: null }],
};

export const createRetryMeasurementPageCases: CreateRetryCase[] = [
  createRenderedCase({
    id: "web:web/src/pages/MeasurementsPage.tsx:MeasurementsPage:createMeasurement:1", group,
    path: `${familyPath}/measurements`, fullReplay: false, reads: measurementReads,
    responses: { [`DELETE ${familyPath}/measurements/reading-1`]: null },
    view: () => <><MeasurementsPage /><Toaster /></>, route: "/measurements?member=m1&metric=heart_rate",
    async fill() {
      fireEvent.click(await screen.findByText("Recent readings (1)"));
      await click("Delete measurement");
      await screen.findByRole("button", { name: "Undo" });
    },
    submit: () => click("Undo"), result: (body) => ({ ...reading, ...body as object, id: "saved-reading" }),
    draft: () => screen.getByText(/Fictional café 🌱/).textContent,
  }),
  createRenderedCase({
    id: "web:web/src/pages/MeasurementsPage.tsx:MeasurementsPage:createAnnotation:1", group,
    path: `${familyPath}/measurement-annotations`, reads: measurementReads,
    view: () => <MeasurementsPage />, route: "/measurements?member=m1&metric=heart_rate",
    async fill() {
      await click("Add note");
      input("Note date", "2026-10-15"); input("Note time", "08:45"); input("Note text", "Fictional café 🌱");
    },
    submit: () => click("Add"),
    draft: () => ["Note date", "Note time", "Note text"].map((label) =>
      (screen.queryByLabelText(label) as HTMLInputElement | null)?.value),
  }),
  createRenderedCase({
    id: "web:web/src/pages/ParseDocumentPage.tsx:ParseDocumentPage:createMeasurement:1", group,
    path: `${familyPath}/measurements`, fullReplay: false,
    reads: {
      [`${familyPath}/documents`]: [document],
      [`${familyPath}/documents/document-1`]: document,
      [`${familyPath}/lab-panels`]: [], [`${familyPath}/lab-catalog`]: { analytes: [], panels: [] },
    },
    responses: {
      [`POST ${familyPath}/documents/document-1/extract`]: { member_id: "m1", document_id: "document-1",
        candidates: [{ metric_type: "heart_rate", value: 72, value2: null, unit: "bpm",
          label: "Heart rate 72", context: "Fictional heart rate 72 bpm", measured_at: "2026-10-16T10:00:00Z", source: "regex" }], text: "Fictional heart rate 72 bpm" },
      [`POST ${familyPath}/documents/document-1/lab-extract`]: { candidates: [], document_id: "document-1", member_id: "m1" },
    },
    view: () => <ParseDocumentPage />, route: "/documents/parse?doc=document-1&member=m1",
    async fill() { await screen.findByLabelText("Value"); input("Value", "74"); input("Time (from document)", "09:15"); },
    submit: () => click("Import 1 reading(s)"),
    result: (body) => ({ ...reading, ...body as object, id: "saved-imported-reading" }),
    draft: () => ({ value: (screen.getByLabelText("Value") as HTMLInputElement).value,
      time: (screen.getByLabelText("Time (from document)") as HTMLInputElement).value }),
  }),
  createRenderedCase({
    id: "web:web/src/pages/HubPage.tsx:HubPage:makeInApp:4", group,
    path: `${familyPath}/stand-tests`, fullReplay: false,
    reads: { [`${familyPath}/hubs/hub-1`]: hub,
      "/api/feature-flags": { trigger_finder: true, hub_builder: true },
      [`${familyPath}/members/m1/orthostatic-summary`]: { count: 0, threshold: 30, trend: [] } },
    responses: { [`POST ${familyPath}/members/m1/hub-data`]: { window: hubWindow, tz: "UTC",
      generated_at: "2026-10-16T12:00:00Z", tiles: [{ tile_id: "stand-tile", kind: "stand_test", status: "client", window: hubWindow }] } },
    view: () => <HubPage />, route: "/hubs/hub-1", routePath: "/hubs/:hubId",
    async fill() { await click("Log a test"); input("Resting (lying) heart rate", "70"); input("1 min", "102"); input("3 min", "105"); },
    submit: () => click("Save"),
  }),
];

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { UnitContext } from "@/providers/UnitProvider";
import type { ImportRun } from "@/lib/types";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { watchOneRefetch } from "@/test/ownEcho";
import { FORMATS, ImportDataPage, importRunsKey, importStagingKey, type ImportStaging } from "./ImportDataPage";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const limits = { max_import_rows: 10000, max_parse_rows: 20000, max_upload_mb: 25 };

const run = (over: Partial<ImportRun> = {}): ImportRun => ({
  id: "run_1",
  member_id: "mem_self",
  format: "apple_health",
  filename: "apple_health_export.zip",
  status: "completed",
  rows: 4208,
  created: 4120,
  duplicates: 88,
  skipped: 0,
  truncated: 0,
  rejected_count: 0,
  source_id: "src_1",
  created_at: "2026-08-23T09:00:00Z",
  completed_at: "2026-08-23T09:00:04Z",
  ...over,
});

/** The page needs Query + router + Auth/Unit + the global active person; the app supplies
 *  all four, so a bare render would crash. Mirrors .storybook/withApp.tsx's contexts. */
function renderPage(seed: (qc: QueryClient) => void, url = "/import-data") {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {integration_file_import: true});
  seed(qc);
  const auth = {
    user: demoMe,
    loading: false,
    sessionUnverified: false,
    login: async () => null,
    completeTwofa: async () => {},
    loginWithPasskey: async () => {},
    logout: () => {},
    refreshUser: async () => {},
  };
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <AuthContext.Provider value={auth}>
          <UnitContext.Provider
            value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
          >
            <FeatureFlagProvider><ActiveMemberProvider>
              <ImportDataPage />
            </ActiveMemberProvider></FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("ImportDataPage", () => {
  const stagedPreview: ImportStaging["preview"] = {
    run_id: "run_1", member_id: "mem_self", format: "csv", detection: "unknown",
    filename: "fixture.csv", rows: 1, staged: 1, duplicates: 0, skipped: 0, truncated: 0,
    rejected: [], normalised_units: {}, span_start: null, span_end: null, series: [],
    warnings: [], errors: [], issues: [], limits, expires_at: "2026-10-17T12:00:00Z",
  };

  it("retains the preview, file and draft after a rejected commit, with save-failed copy", async () => {
    const draft: ImportStaging = {
      file: new File(["metric,value\nweight,70"], "fixture.csv"),
      preview: stagedPreview, run: null,
    };
    let cache!: QueryClient;
    const error = vi.spyOn(toast, "error").mockImplementation(() => "test");
    const commit = vi.spyOn(api, "commitMeasurementImport").mockRejectedValue(new Error("failure"));
    const preview = vi.spyOn(api, "previewMeasurementImport");
    renderPage((qc) => {
      cache = qc;
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
      qc.setQueryData(importStagingKey("fam_demo"), draft);
    });
    fireEvent.click(screen.getByRole("button", { name: "Import 1 reading" }));
    await waitFor(() => expect(error).toHaveBeenCalledWith("The import could not be saved. Try again."));
    expect(commit).toHaveBeenCalledExactlyOnceWith("fam_demo", "run_1");
    expect(preview).not.toHaveBeenCalled();
    expect(cache.getQueryData<ImportStaging>(importStagingKey("fam_demo"))).toEqual(draft);
    expect(cache.getQueryData<ImportStaging>(importStagingKey("fam_demo"))?.file).toBe(draft.file);
    expect((screen.getByRole("button", { name: "Import 1 reading" }) as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByLabelText("Read as") as HTMLSelectElement).value).toBe("csv");
  });

  it("keeps the selection on import_dedup_window_too_large and shows the split-file copy", async () => {
    const draft: ImportStaging = {
      file: new File(["metric,value\nweight,70"], "fixture.csv"),
      preview: stagedPreview, run: null,
    };
    let cache!: QueryClient;
    const error = vi.spyOn(toast, "error").mockImplementation(() => "test");
    const success = vi.spyOn(toast, "success").mockImplementation(() => "test");
    const commit = vi.spyOn(api, "commitMeasurementImport").mockRejectedValue(new ApiError(422, "server words",
      { code: "import_dedup_window_too_large", message: "server words" }, true));
    renderPage((qc) => {
      cache = qc;
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
      qc.setQueryData(importStagingKey("fam_demo"), draft);
    });
    fireEvent.click(screen.getByRole("button", { name: "Import 1 reading" }));
    await waitFor(() => expect(error).toHaveBeenCalledWith(
      "This file spans too much existing history to check for duplicates. Split it into shorter date ranges and try again."));
    expect(commit).toHaveBeenCalledTimes(1);
    expect(success).not.toHaveBeenCalled();
    expect(cache.getQueryData<ImportStaging>(importStagingKey("fam_demo"))).toEqual(draft);
  });

  it("previews once then commits the existing run with one bodyless POST", async () => {
    let cache!: QueryClient;
    const fetch = vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const path = String(input);
      if (path.endsWith("/measurements/import/preview")) return Response.json(stagedPreview);
      if (path.endsWith("/measurements/import/run_1/commit")) {
        expect(options?.method).toBe("POST");
        expect(options?.body).toBeUndefined();
        return Response.json(run({ created: 1, rows: 1 }));
      }
      if (path.includes("/import-runs")) return Response.json({ runs: [], limits });
      if (path.includes("/health-sources")) return Response.json([]);
      throw new Error(`Unexpected test request: ${path}`);
    });
    vi.stubGlobal("fetch", fetch);
    renderPage((qc) => {
      cache = qc;
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
    });
    const readings = watchOneRefetch(cache, "fam_demo", "measurements");
    const runs = watchOneRefetch(cache, "fam_demo", "import-runs");
    const file = new File(["metric,value\nweight,70"], "fixture.csv", { type: "text/csv" });
    fireEvent.change(screen.getByLabelText("Choose a health export file"), { target: { files: [file] } });
    fireEvent.click(await screen.findByRole("button", { name: "Import 1 reading" }));
    await screen.findByRole("button", { name: "Import another file" });
    await Promise.all([readings(), runs()]);
    const calls = fetch.mock.calls.filter(([input]) => String(input).includes("/measurements/import"));
    expect(calls).toHaveLength(2);
    expect(String(calls[0][0])).toContain("/measurements/import/preview");
    expect(String(calls[1][0])).toContain("/measurements/import/run_1/commit");
    expect(cache.getQueryData<ImportStaging>(importStagingKey("fam_demo"))?.run?.id).toBe("run_1");
  });

  it("leads with the drop surface and states the server's own upload ceiling", () => {
    renderPage((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
    });

    expect(screen.getByLabelText("Choose a health export file")).toBeTruthy();
    // The ceiling is never hardcoded in a client string — it rides ImportLimits.
    expect(screen.getByText(/up to 25 MB/)).toBeTruthy();
    expect(screen.getByText(/Safe to re-import/)).toBeTruthy();
  });

  it("lists every supported format the backend parses, not a stale subset", () => {
    renderPage((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
    });

    for (const label of [
      "Apple Health",
      "Google Fit",
      "Fitbit",
      "Garmin Connect",
      "Dexcom (Clarity)",
      "FreeStyle Libre (LibreView)",
      "Generic CSV",
    ]) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
  });

  it("shows recent imports with the honest per-run counts", () => {
    renderPage((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(importRunsKey("fam_demo", 20), {
        runs: [
          run(),
          run({ id: "run_2", filename: "Garmin_Weight.csv", created: 0, duplicates: 30, rows: 30 }),
          run({
            // A realistic failed run: the parse succeeded (rows/skipped are real, non-zero
            // Tier-0 counts staged by the preview) and the COMMIT write raised — `rows: 0`
            // would make "the file couldn't be read" look plausible and is what hid this bug.
            id: "run_3",
            filename: "dexcom_clarity.csv",
            status: "failed",
            created: 0,
            duplicates: 0,
            skipped: 12,
          }),
        ],
        limits,
      });
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
    });

    expect(screen.getByText("apple_health_export.zip")).toBeTruthy();
    expect(screen.getByText(/4[,.\s]?120 new · 88 already there/)).toBeTruthy();
    expect(screen.getByText(/0 new · 30 already there/)).toBeTruthy();
    expect(screen.getByText(/Import failed · 0 of 4,220 saved/)).toBeTruthy();
  });

  it("renders the provenance inventory without the retired 'Never synced' badge", () => {
    renderPage((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], [
        {
          id: "src_1",
          member_id: "mem_self",
          kind: "file_import",
          label: "Apple Health · file import",
          external_id: "file_import:apple_health",
          reading_count: 4120,
          last_synced_at: "2026-08-23T09:00:04Z",
        },
      ]);
    });

    expect(screen.getByText("Apple Health · file import")).toBeTruthy();
    expect(screen.getByText(/4[,.\s]?120 readings/)).toBeTruthy();
    expect(screen.queryByText("Never synced")).toBeNull();
    expect(screen.getByRole("button", { name: "Remove Apple Health · file import" })).toBeTruthy();
  });

  // --- format drift guard -----------------------------------------------------------------
  // THE regression this feature exists to fix: a client shipping 4 of the backend's 7 parsers,
  // twice, with nothing failing. This cannot be pinned against the generated contract —
  // `format` is a plain `str` on every import DTO (R4 froze the field name, not an enum), so
  // `web/src/lib/api.gen.ts` carries no list of keys. So read the registry itself, the way
  // `src/lib/viewerCoverage.test.ts` reads the committed viewer manifest: from the repo, at
  // test time, with NO hand-typed copy of the seven keys living in this file.
  // Android's twin is TwinLogicTest.the_android_import_formats_match_the_backend_importer_registry.
  it("offers exactly the parsers app/services/health_import.py registers", () => {
    // Resolved from THIS file, not from process.cwd(), so it holds wherever vitest is invoked
    // from. NB `new URL(…, import.meta.url)` cannot be used here: Vite rewrites that pattern
    // into an asset URL (`http://localhost/@fs/…`), which is not a readable path.
    const source = readFileSync(
      resolve(dirname(fileURLToPath(import.meta.url)), "../../../app/services/health_import.py"),
      "utf8",
    );
    const block = /^IMPORTERS[^\n]*=\s*\{\n([\s\S]*?)^\}/m.exec(source);
    expect(block, "IMPORTERS not found in app/services/health_import.py").toBeTruthy();
    const backendKeys = [...block![1].matchAll(/^\s*"([a-z_]+)":/gm)].map((m) => m[1]);

    expect(backendKeys).toHaveLength(7);
    // SET equality, not order: the backend registry leads with `csv`; this page deliberately
    // leads with Apple Health for discoverability. Same split the Android twin test documents.
    expect([...FORMATS.map((f) => f.value)].sort()).toEqual([...backendKeys].sort());
    // And every format must actually be offerable — a blank label or empty accept is a dead chip.
    for (const f of FORMATS) {
      expect(f.label.trim(), f.value).toBeTruthy();
      expect(f.accept.trim(), f.value).toBeTruthy();
    }
  });
});

// A measurement page's import link carries the person and the series as context only.
describe("ImportDataPage measurement context", () => {
  const other = demoMembers.find((m) => !m.is_self)!;
  const seed = (qc: QueryClient) => {
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
    qc.setQueryData(["health-sources", "fam_demo", other.id], []);
    qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
  };
  const preview = {
    run_id: "run_9", member_id: other.id, format: "csv", detection: "unknown", filename: "fixture.csv",
    rows: 1, staged: 1, duplicates: 0, skipped: 0, truncated: 0, rejected: [], normalised_units: {},
    span_start: null, span_end: null, series: [], warnings: [], errors: [], issues: [], limits,
    expires_at: "2026-10-17T12:00:00Z",
  };

  it("previews for the linked person, never the active one, and adds no metric to the upload", async () => {
    const call = vi.spyOn(api, "previewMeasurementImport").mockResolvedValue(preview as never);
    const commit = vi.spyOn(api, "commitMeasurementImport");
    const sources = vi.spyOn(api, "listHealthSources").mockResolvedValue([] as never);
    renderPage(seed, `/import-data?${new URLSearchParams({ member: other.id, metric: "blood_pressure" })}`);
    expect(screen.getByRole("note").textContent).toContain(
      `Importing for ${other.display_name}. Check the preview: the file may contain other measurements.`);
    expect(screen.getByRole("note").textContent).toContain("Blood pressure");
    const file = new File(["metric,value\nweight,70"], "fixture.csv", { type: "text/csv" });
    fireEvent.change(screen.getByLabelText("Choose a health export file"), { target: { files: [file] } });
    await waitFor(() => expect(call).toHaveBeenCalledTimes(1));
    expect(call).toHaveBeenCalledWith("fam_demo", other.id, file, undefined);
    await screen.findByRole("button", { name: "Import 1 reading" });
    expect(commit).not.toHaveBeenCalled(); // never an automatic commit
    sources.mockRestore();
  });

  it("refuses an unknown person instead of falling back to self", () => {
    const call = vi.spyOn(api, "previewMeasurementImport");
    renderPage(seed, "/import-data?member=someone-else&metric=weight");
    expect(screen.getByRole("alert").textContent).toContain("We couldn’t find that person in this family.");
    expect(screen.queryByLabelText("Choose a health export file")).toBeNull();
    expect(call).not.toHaveBeenCalled();
  });
});

it("never adopts a linked-unit person as the import target", () => {
  const linked = { ...demoMembers.find((m) => !m.is_self)!, id: "linked-1", linked_unit_name: "Other family" };
  const call = vi.spyOn(api, "previewMeasurementImport");
  renderPage((qc) => {
    qc.setQueryData(["members", "fam_demo"], [...demoMembers, linked]);
    qc.setQueryData(importRunsKey("fam_demo", 20), { runs: [], limits });
  }, "/import-data?member=linked-1&metric=weight");
  expect(screen.getByRole("alert").textContent).toContain("We couldn’t find that person in this family.");
  expect(screen.queryByLabelText("Choose a health export file")).toBeNull();
  expect(call).not.toHaveBeenCalled();
});

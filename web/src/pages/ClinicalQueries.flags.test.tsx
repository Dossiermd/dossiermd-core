import { ComparisonPicker } from "@/components/record-explanations/ComparisonPicker";
import { ThemeProvider } from "@/providers/ThemeProvider";
import { RecordExplanationPanel } from "@/components/record-explanations/RecordExplanationPanel";
import { SavedAppointmentQuestions } from "@/components/record-explanations/SavedAppointmentQuestions";
import { InboxPartList } from "@/components/inbox/InboxPartList";
import { AppShell } from "@/components/AppShell";
import { CornerstoneViewer } from "@/components/CornerstoneViewer";
import { ConditionHubRedirect, HubPage } from "./HubPage";
import { OriginalRecordFields } from "@/components/record-explanations/OriginalRecordFields";
import { HomePage } from "./HomePage";
import { JournalPage } from "./JournalPage";
import { CareTeamPage } from "./CareTeamPage";
import { EmergencyCardPage } from "./EmergencyCardPage";
import { EmergencyCard } from "@/components/EmergencyCard";
import { ReportShareDialog } from "@/components/ReportShareDialog";
import { WelcomeSetupProvider } from "@/components/WelcomeSetup";
import { makeInApp } from "@/components/hubs/HubRichTile";
import { ExplanationOriginal } from "@/components/record-explanations/OriginalRecordFields";
import { InboxItemView } from "@/components/inbox/InboxItemView";
import { useSignals } from "@/lib/useSignals";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StrictMode, type ReactNode } from "react";
import { api, ApiError, NetworkError, sessionEpoch } from "@/lib/api";
import { cleanupFlagHarness, deferred, memberFixture, renderFlagHarness } from "@/test/featureFlagHarness";
import { DocumentsPage } from "./DocumentsPage";
import { DocumentPage } from "./DocumentPage";
import { CollectionPage } from "./CollectionPage";
import { LabsPage } from "./LabsPage";
import { GeneticsPage } from "./GeneticsPage";
import { FamilyHistoryPage } from "./FamilyHistoryPage";
import { MedicalHistoryPage } from "./MedicalHistoryPage";
import { AllergiesPage } from "./AllergiesPage";
import { PedigreePage } from "./PedigreePage";
import { ScreeningPage } from "./ScreeningPage";
import { InboxPage } from "./InboxPage";
import { BiologicalAgeCard } from "@/components/BiologicalAgeCard";
import { LabResultsCard, LabTrendBox } from "@/components/LabResultsCard";
import { DocumentLabPanelButton } from "@/components/DocumentLabPanelButton";
import { PersonTimeline } from "@/components/PersonTimeline";
import { AllergiesCard } from "@/components/AllergiesCard";
import { CaregiverCard } from "@/components/CaregiverCard";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { DicomSeriesViewer } from "@/components/DicomSeriesViewer";
import type { DocumentMeta } from "@/lib/types";
import { historyPageOf } from "@/lib/historyPage";

export const documentFixture: DocumentMeta = {
  id: "document-a", member_id: "member-a", filename: "synthetic.txt", content_type: "text/plain",
  size_bytes: 40, document_type: "lab_report", document_date: "2026-10-16", created_at: "2026-10-16T12:00:00Z", collection_id: null,
  exclude_from_processing: false, scan_status: "not_scanned", parse_status: "parsed",
  linked_record_ids: [], tags: [], extracted_count: 1,
} as DocumentMeta;

const blockedKeys = { documents: false, labs: false, family_history: false, genetics: false, email_in: false, lab_extraction: false };
const catalog = { analytes: [], panels: [] };
const reads = ["listRecords", "listDocuments", "getDocument", "listCollections", "getCollection", "getLabCatalog", "listLabPanels", "analyteTrend", "getBiologicalAge", "familyHistory", "hereditaryRisk", "listGeneticVariants", "conditionCatalog", "listInbox", "getInboxItem", "recordExplanationSource", "listSavedRecordExplanationQuestions", "downloadInboxPart", "inboxCounts"] as const;
type Read = typeof reads[number];
type Case = { name: string; node: () => ReactNode; key: string | null; methods: Read[]; path?: string; route?: string; open?: () => void };
function Signals() {
  const result = useSignals("family-a");
  return <><p>{result.isReady ? "Assessment ready" : "Assessment incomplete"}</p><button onClick={result.retry}>Retry signals</button></>;
}
const comparisonPrimary = { source: {kind: "record", id: "record-a"}, family_id: "family-a", member_id: "member-a", record_type: "condition", title: "Current record", occurred_on: "2026-10-16", canonical: {}, revision: "r1", coverage: {scope: "structured_record", completeness: "complete", method: null, pages_total: null, pages_read: null, text_truncated: false, warnings: []}, blocks: [{id: "primary-title", source: {kind: "record", id: "record-a"}, label: "Title", text: "Synthetic current text", field_path: "/title"}]} as const;
const cases: Case[] = [
  { name: "explanationPickersAndOriginalsRespectReadiness owning feature primary", node: () => <RecordExplanationPanel familyId="family-a" source={{kind: "record", id: "record-a"}} excluded={false} active />, key: "record_explanations", methods: ["recordExplanationSource"] },
  { name: "explanationPickersAndOriginalsRespectReadiness owning feature original", node: () => <OriginalRecordFields familyId="family-a" source={{kind: "record", id: "record-a"}} excluded={false} />, key: "record_explanations", methods: ["recordExplanationSource"] },
  { name: "explanationPickersAndOriginalsRespectReadiness owning feature comparison", node: () => <ComparisonPicker familyId="family-a" primary={comparisonPrimary as never} options={[{source: {kind: "document", id: "document-a"}, title: "Earlier document", memberId: "member-a", subtitle: "Document"} as never]} sessionKey={["user-a"]} maxCharacters={24000} maxBlocks={256} onCreated={() => {}} open suspended={false} />, key: "record_explanations", methods: ["recordExplanationSource"], open: () => fireEvent.click(screen.getByRole("radio", {name: /Earlier document/})) },
  { name: "explanationPickersAndOriginalsRespectReadiness comparison document", node: () => <ComparisonPicker familyId="family-a" primary={comparisonPrimary as never} options={[{source: {kind: "document", id: "document-a"}, title: "Earlier document", memberId: "member-a", subtitle: "Document"} as never]} sessionKey={["user-a"]} maxCharacters={24000} maxBlocks={256} onCreated={() => {}} open suspended={false} />, key: "documents", methods: ["recordExplanationSource"], open: () => fireEvent.click(screen.getByRole("radio", {name: /Earlier document/})) },

  { name: "explanationPickersAndOriginalsRespectReadiness documents picker", node: () => <RecordExplanationPanel familyId="family-a" source={{kind: "record", id: "record-a"}} excluded={false} active />, key: "documents", methods: ["listDocuments"] },
  { name: "explanationPickersAndOriginalsRespectReadiness labs picker", node: () => <RecordExplanationPanel familyId="family-a" source={{kind: "record", id: "record-a"}} excluded={false} active />, key: "labs", methods: ["listLabPanels"] },
  { name: "explanationPickersAndOriginalsRespectReadiness core picker", node: () => <RecordExplanationPanel familyId="family-a" source={{kind: "record", id: "record-a"}} excluded={false} active />, key: "record_explanations", methods: ["listRecords"] },
  { name: "explanationPickersAndOriginalsRespectReadiness saved questions", node: () => <SavedAppointmentQuestions familyId="family-a" memberId="member-a" sessionKey={["user-a"]} canEdit={false} saving={false} error={null} onSave={() => {}} onOpen={() => {}} onEvidence={() => {}} onBack={() => {}} onChecking={() => {}} active suspended={false} />, key: null, methods: ["listSavedRecordExplanationQuestions"] },
  { name: "inboxListDetailAndPartsRespectReadiness shell counts", node: () => <ThemeProvider><AppShell><p>Page</p></AppShell></ThemeProvider>, key: "email_in", methods: ["inboxCounts"] },
  { name: "inboxListDetailAndPartsRespectReadiness owned attachment", node: () => <InboxPartList familyId="family-a" itemId="item-a" parts={[{part_id: "part-a", filename: "Synthetic.txt", content_type: "text/plain", kind: "attachment", size: 16} as never]} previewable />, key: null, methods: ["downloadInboxPart"], open: () => fireEvent.click(screen.getByRole("button", {name: "Synthetic.txt"})) },

  { name: "imagingMetadataRespectsReadiness Cornerstone", node: () => <CornerstoneViewer familyId="family-a" collectionId="collection-a" name="Scan" trigger={<button>Open scan</button>} />, key: "imaging_viewer", methods: ["getCollection"], open: () => fireEvent.click(screen.getByRole("button", { name: "Open scan" })) },
  { name: "hubEmbeddedDocumentsAndLabsRespectReadiness real page documents", node: () => <HubPage />, key: "documents", methods: ["listDocuments"], path: "/hubs/hub-a", route: "/hubs/:hubId" },
  { name: "hubEmbeddedDocumentsAndLabsRespectReadiness real page labs", node: () => <HubPage />, key: "labs", methods: ["getLabCatalog"], path: "/hubs/hub-a", route: "/hubs/:hubId" },
  { name: "hubEmbeddedDocumentsAndLabsRespectReadiness core redirect", node: () => <ConditionHubRedirect />, key: null, methods: ["listRecords"], path: "/condition/record-a", route: "/condition/:recordId" },
  { name: "explanationPickersAndOriginalsRespectReadiness record", node: () => <OriginalRecordFields familyId="family-a" source={{kind: "record", id: "record-a"}} excluded={false} />, key: "record_explanations", methods: ["recordExplanationSource"] },

  { name: "homeSignalsCannotDeclareClearBeforeFlags hook", node: () => <Signals />, key: "labs", methods: ["listLabPanels"] },
  { name: "homeSignalsCannotDeclareClearBeforeFlags page", node: () => <HomePage />, key: "documents", methods: ["listDocuments"] },
  { name: "embeddedCoreRecordReadsWaitForResolution journal", node: () => <JournalPage />, key: null, methods: ["listRecords"] },
  { name: "embeddedCoreRecordReadsWaitForResolution care team", node: () => <CareTeamPage />, key: null, methods: ["listRecords"] },
  { name: "editorAndCopySelectorsKeepCoreAuthority ICE", node: () => <EmergencyCard familyId="family-a" member={memberFixture} />, key: null, methods: ["listRecords"] },
  { name: "editorAndCopySelectorsKeepCoreAuthority ICE page", node: () => <EmergencyCardPage />, key: null, methods: ["listRecords"], path: "/emergency/member-a", route: "/emergency/:memberId" },
  { name: "editorAndCopySelectorsKeepCoreAuthority report", node: () => <ReportShareDialog familyId="family-a" member={memberFixture} open />, key: null, methods: ["listRecords"] },
  { name: "editorAndCopySelectorsKeepCoreAuthority setup", node: () => <WelcomeSetupProvider>{null}</WelcomeSetupProvider>, key: null, methods: ["listRecords"] },
  { name: "hubEmbeddedDocumentsAndLabsRespectReadiness documents", node: () => makeInApp({ familyId: "family-a", member: memberFixture, recordId: "record-a", range: { preset: "all" } })({ id: "tile-a", kind: "documents", title: "Documents", selection: { mode: "all" } } as never), key: "documents", methods: ["listDocuments"] },
  { name: "hubEmbeddedDocumentsAndLabsRespectReadiness labs", node: () => makeInApp({ familyId: "family-a", member: memberFixture, recordId: "record-a", range: { preset: "all" } })({ id: "tile-a", kind: "lab_trend", title: "Labs", analytes: [{ key: "hba1c", label: "HbA1c" }] } as never), key: "labs", methods: ["getLabCatalog"] },
  { name: "explanationPickersAndOriginalsRespectReadiness original", node: () => <ExplanationOriginal familyId="family-a" source={{ kind: "document", id: "document-a" }} excluded={false} />, key: "documents", methods: ["getDocument"] },
  { name: "inboxListDetailAndPartsRespectReadiness detail", node: () => <InboxItemView familyId="family-a" itemId="item-a" onClose={() => {}} />, key: null, methods: ["getInboxItem"] },
  { name: "documentListsAndYearsRespectReadiness", node: () => <DocumentsPage />, key: "documents", methods: ["listDocuments", "listCollections"] },
  { name: "documentAndCollectionDetailsRespectReadiness document", node: () => <DocumentPage />, key: "documents", methods: ["getDocument"], path: "/documents/document-a", route: "/documents/:documentId" },
  { name: "documentAndCollectionDetailsRespectReadiness collection", node: () => <CollectionPage />, key: "documents", methods: ["getCollection"], path: "/collections/collection-a", route: "/collections/:collectionId" },
  { name: "labsAndAnalyteTrendRespectReadiness page", node: () => <LabsPage />, key: "labs", methods: ["getLabCatalog", "listLabPanels"] },
  { name: "labsAndAnalyteTrendRespectReadiness card", node: () => <LabResultsCard familyId="family-a" member={memberFixture} />, key: "labs", methods: ["getLabCatalog", "listLabPanels"] },
  { name: "labsAndAnalyteTrendRespectReadiness trend", node: () => <LabTrendBox familyId="family-a" memberId="member-a" present={["hba1c"]} analyteLabel={() => "HbA1c"} range={{ preset: "all" }} />, key: "labs", methods: ["analyteTrend"] },
  { name: "biologicalAgeRespectsReadiness", node: () => <BiologicalAgeCard familyId="family-a" memberId="member-a" />, key: "labs", methods: ["getBiologicalAge"] },
  { name: "manualPanelNeedsLabsButNotExtraction", node: () => <DocumentLabPanelButton familyId="family-a" doc={documentFixture} />, key: "labs", methods: ["getLabCatalog"], open: () => fireEvent.click(screen.getByRole("button", { name: "Add lab results by hand" })) },
  { name: "coreHistoryAndAllergiesWaitWithoutInventedFlag history", node: () => <MedicalHistoryPage />, key: null, methods: ["listRecords"] },
  { name: "coreHistoryAndAllergiesWaitWithoutInventedFlag allergies", node: () => <AllergiesPage />, key: null, methods: ["listRecords"] },
  { name: "coreHistoryAndAllergiesWaitWithoutInventedFlag card", node: () => <AllergiesCard familyId="family-a" member={memberFixture} />, key: null, methods: ["listRecords"] },
  { name: "coreHistoryAndAllergiesWaitWithoutInventedFlag timeline", node: () => <PersonTimeline familyId="family-a" memberId="member-a" memberName="Test Person" />, key: null, methods: ["listRecords"] },
  { name: "historyAndPedigreeRespectReadiness history", node: () => <FamilyHistoryPage />, key: "family_history", methods: ["familyHistory", "hereditaryRisk"] },
  { name: "historyAndPedigreeRespectReadiness pedigree", node: () => <PedigreePage />, key: "family_history", methods: ["listRecords"] },
  { name: "geneticsPageRespectsReadiness", node: () => <GeneticsPage />, key: "genetics", methods: ["listGeneticVariants"] },
  { name: "embeddedCoreRecordReadsWaitForResolution caregiver", node: () => <CaregiverCard familyId="family-a" member={memberFixture} />, key: null, methods: ["listRecords"] },
  { name: "embeddedCoreRecordReadsWaitForResolution screening", node: () => <ScreeningPage />, key: "family_history", methods: ["hereditaryRisk"] },
  { name: "editorAndCopySelectorsKeepCoreAuthority editor", node: () => <AddRecordDialog familyId="family-a" member={memberFixture} />, key: null, methods: ["conditionCatalog"], open: () => fireEvent.click(screen.getByRole("button", { name: /add record/i })) },
  { name: "imagingMetadataRespectsReadiness", node: () => <DicomSeriesViewer familyId="family-a" collectionId="collection-a" name="Test scan" trigger={<button>Open scan</button>} />, key: "imaging_viewer", methods: ["getCollection"], open: () => fireEvent.click(screen.getByRole("button", { name: "Open scan" })) },
  { name: "inboxListDetailAndPartsRespectReadiness list", node: () => <InboxPage />, key: null, methods: ["listInbox"] },
];

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-20T12:00:00Z"));
  vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("Unexpected transport"));
});
afterEach(cleanupFlagHarness);

it("viewer Documents selects the fixture owner instead of the signed-in person", async () => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true});
  const owner = {...memberFixture, id: "member-b", user_id: "user-b", is_self: false, display_name: "Document Owner"};
  vi.mocked(api.listMembers).mockResolvedValue([memberFixture, owner]);
  vi.mocked(api.listDocuments).mockImplementation(async (_family, filters) =>
    filters?.member_id === owner.id ? [{...documentFixture, member_id: owner.id}] : []);
  renderFlagHarness(<DocumentsPage />, {domains: true, role: "viewer", path: "/documents?member=member-b"});
  expect(await screen.findByText("synthetic.txt")).not.toBeNull();
  for (const [, filters] of vi.mocked(api.listDocuments).mock.calls) {
    expect(filters?.member_id).toBe("member-b");
  }
});

function stubReads() {
  for (const method of reads) vi.spyOn(api, method).mockResolvedValue([] as never);
  vi.mocked(api.getInboxItem).mockRejectedValue(new ApiError(404, "not found"));
  vi.mocked(api.recordExplanationSource).mockResolvedValue({source: {source: {kind: "record", id: "record-a"}, family_id: "family-a", member_id: "member-a", record_type: "condition", title: "Synthetic record", occurred_on: "2026-10-16", canonical: {}, revision: "r1", coverage: {scope: "structured_record", completeness: "complete", method: null, pages_total: null, pages_read: null, text_truncated: false, warnings: []}, blocks: []}, reason: null, latest_result_id: null, latest_historical_result_id: null});
  vi.mocked(api.listSavedRecordExplanationQuestions).mockResolvedValue({items: [], next_cursor: null});
  vi.mocked(api.downloadInboxPart).mockResolvedValue(new Blob(["Synthetic attachment"], {type: "text/plain"}));
  vi.spyOn(api, "recordExplanationCapability").mockResolvedValue({} as never);
  vi.spyOn(api, "listNotifications").mockResolvedValue([]);
  vi.mocked(api.familyHistory).mockResolvedValue({ entries: [] });
  vi.mocked(api.getDocument).mockResolvedValue(documentFixture);
  vi.mocked(api.getCollection).mockResolvedValue({ id: "collection-a", name: "Test scan", member_id: "member-a", documents: [] } as never);
  vi.mocked(api.getLabCatalog).mockResolvedValue(catalog);
  vi.mocked(api.getBiologicalAge).mockRejectedValue(new ApiError(404, "not computable"));
  vi.mocked(api.conditionCatalog).mockResolvedValue({ concepts: [], source_status: {} } as never);
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  vi.spyOn(api, "getMeasurementIndex").mockResolvedValue({ complete: true, readings: [] });
  vi.spyOn(api, "getMeasurementsDaily").mockResolvedValue({ days: [], coverage: { complete: false, rebuilding: false } } as never);
  vi.spyOn(api, "listRelationships").mockResolvedValue([]);
  vi.spyOn(api, "getMeasurementReference").mockResolvedValue({metrics: {}} as never);
  vi.spyOn(api, "listAssessments").mockResolvedValue([]);
  vi.spyOn(api, "getQuestionnaireCatalog").mockResolvedValue({questionnaires: []} as never); // the caregiver card's screen rows
  vi.spyOn(api, "getInboundAddress").mockResolvedValue({enabled: false, setup_available: false, address: null} as never);
  vi.spyOn(api, "listTrustedSenders").mockResolvedValue([]);
  vi.spyOn(api, "downloadDocument").mockResolvedValue(new Blob(["Synthetic document"], {type: "text/plain"}));
  vi.spyOn(api, "listMetricRanges").mockResolvedValue([]);
  vi.spyOn(api, "getMeasurementsSummary").mockResolvedValue([]); // Home's complete-data summaries
  vi.spyOn(api, "listJournalEntries").mockResolvedValue([]);
  vi.spyOn(api, "listSleep").mockResolvedValue([]);
  vi.spyOn(api, "listCareProviders").mockResolvedValue(historyPageOf([]));
  vi.spyOn(api, "listReportLinks").mockResolvedValue([]);
  vi.spyOn(api, "auditLog").mockResolvedValue(historyPageOf([]));
  vi.spyOn(api, "inboxCounts").mockResolvedValue({ ready: 0, held: 0, failed: 0 } as never);
  vi.spyOn(api, "listMembers").mockResolvedValue([memberFixture]);
  vi.spyOn(api, "getMember").mockResolvedValue(memberFixture);
  vi.spyOn(api, "getHub").mockResolvedValue({id: "hub-a", member_id: "member-a", record_id: "record-a", title: "Synthetic hub", default_window: {preset: "90d", start: null, end: null}, tiles: [
    {id: "documents-tile", kind: "documents", width: "full", height: "medium", title: "Documents", selection: {mode: "all"}},
    {id: "labs-tile", kind: "lab_trend", width: "full", height: "medium", title: "Labs", analytes: [{key: "hba1c", label: "HbA1c"}]},
  ]} as never);
  vi.spyOn(api, "getHubData").mockResolvedValue({tiles: [{tile_id: "documents-tile", kind: "documents", status: "ok"}, {tile_id: "labs-tile", kind: "lab_trend", status: "ok"}], window: {preset: "90d"}} as never);
  vi.spyOn(api, "unitUsage").mockResolvedValue({ member_seats: null, user_seats: null, members: 1, users: 1 } as never);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  vi.spyOn(api, "listEpisodes").mockResolvedValue(historyPageOf([]));
  vi.spyOn(api, "listSupplements").mockResolvedValue([]);
  vi.spyOn(api, "tree").mockResolvedValue({ nodes: [], edges: [] } as never);
}

describe.each(cases)("$name", (entry) => {
  it.each(["pending", "error", "off", "hidden", "enabled"])("%s", async (state) => {
    stubReads();
    const flags = deferred<Record<string, boolean>>();
    vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
    const hidden = state === "hidden" ? [entry.key ?? "documents"] : [];
    renderFlagHarness(entry.node(), { domains: true, path: entry.path, route: entry.route, hidden, seed: client => client.setQueryData(["members", "family-a"], [memberFixture]) });
    await act(async () => {
      if (state === "error") flags.reject(new Error("Unavailable"));
      else if (state !== "pending") flags.resolve({ record_explanations: true, ...(entry.key ? { documents: true, labs: true, family_history: true, genetics: true, email_in: true, lab_extraction: false } : blockedKeys), screening: true, imaging_viewer: true, [entry.key ?? "documents"]: state !== "off" });
    });
    entry.open?.();
    await act(async () => {});
    const allowed = state !== "pending" && (entry.key === null || state === "enabled");
    for (const method of entry.methods) {
      // The document page's review section pins its own live read of the document (pinReview).
      const twice = entry.name === "documentListsAndYearsRespectReadiness" && method === "listDocuments"
        || entry.name === "documentAndCollectionDetailsRespectReadiness document" && method === "getDocument";
      if (allowed) await waitFor(() => expect(api[method]).toHaveBeenCalledTimes(twice ? 2 : 1));
      else expect(api[method]).not.toHaveBeenCalled();
      for (const args of vi.mocked(api[method]).mock.calls) {
        expect(args[0]).toBe("family-a");
        // Pin the real reader's selection, not only the enclosing family.
        if (method === "getDocument") expect(args[1]).toBe("document-a");
        if (method === "getCollection") expect(args[1]).toBe("collection-a");
        if (method === "getInboxItem") expect(args[1]).toBe("item-a");
        if (method === "downloadInboxPart") expect(args.slice(1, 3)).toEqual(["item-a", "part-a"]);
        if (method === "getBiologicalAge" || method === "hereditaryRisk") expect(args[1]).toBe("member-a");
        if (method === "analyteTrend") expect(args.slice(1, 3)).toEqual(["member-a", "hba1c"]);
        if (method === "familyHistory") expect(args[1]).toEqual({root_member_id: "member-a"});
        if (method === "listGeneticVariants") expect(args[1]).toEqual({member_id: "member-a"});
        if (method === "conditionCatalog") expect(args[1]).toEqual({q: "", category: "Condition"});
        if (method === "listSavedRecordExplanationQuestions") expect(args.slice(1, 3)).toEqual(["member-a", undefined]);
        if (method === "recordExplanationSource") expect(args[1]).toEqual((entry.key === "documents" || entry.name.endsWith("comparison")) ? {kind: "document", id: "document-a"} : {kind: "record", id: "record-a"});
        if (method === "listLabPanels") expect(args[1]).toBe(entry.name.endsWith("hook") ? undefined : "member-a");
        if (method === "listCollections") expect(args[1]).toEqual({member_id: "member-a"});
        if (method === "listDocuments") {
          if (entry.name.includes("picker")) expect(args[1]).toEqual({member_id: "member-a", limit: 200, offset: 0});
          else if (entry.name.startsWith("hub")) expect(args[1]).toEqual({member_id: "member-a"});
          else if (entry.name === "documentListsAndYearsRespectReadiness") expect(args[1]).toMatchObject({member_id: "member-a", ungrouped: true});
        }
        if (method === "listRecords" && /ICE|core redirect/.test(entry.name)) {
          // These need the whole list, so they page it (lib/allRecords.ts).
          expect(args[1]).toEqual({...(entry.name.includes("ICE") && {member_id: "member-a"}), limit: 2_000, offset: 0});
        } else if (method === "listRecords") {
          let selection: unknown = undefined;
          if (entry.name.includes("picker")) selection = {member_id: "member-a", limit: 200, offset: 0};
          else if (entry.name.endsWith("pedigree")) selection = {is_hereditary: true, limit: 2000};
          else if (entry.name.endsWith("caregiver")) selection = {member_id: "member-a", record_type: "incident"};
          else if (entry.name.endsWith("setup")) selection = {limit: 1};
          else if (["journal", "report", "history", "card", "timeline"].some(suffix => entry.name.endsWith(suffix))) selection = {member_id: "member-a"};
          expect(args[1]).toEqual(selection);
        }
      }
    }
    expect(fetch).not.toHaveBeenCalled();
  });
});

it("imagingMetadataRespectsReadiness retires a held DICOM slice before publication", async () => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true, imaging_viewer: true});
  vi.mocked(api.getCollection).mockResolvedValue({id: "collection-a", name: "Scan", member_id: "member-a", documents: [{...documentFixture, id: "slice-a", filename: "slice.dcm"}]} as never);
  const held = deferred<Blob>();
  const download = vi.mocked(api.downloadDocument).mockReturnValue(held.promise);
  const h = renderFlagHarness(<DicomSeriesViewer familyId="family-a" collectionId="collection-a" name="Scan" trigger={<button>Open scan</button>} />);
  fireEvent.click(screen.getByRole("button", {name: "Open scan"}));
  await waitFor(() => expect(download).toHaveBeenCalledTimes(1));
  h.rerenderScope({hidden: ["imaging_viewer"]});
  expect(download.mock.calls[0][2]?.aborted).toBe(true);
  await act(async () => held.resolve({arrayBuffer: async () => new ArrayBuffer(0)} as Blob));
  expect(screen.queryByRole("img")).toBeNull();
});


it("biologicalAgeRespectsReadiness keeps a usable signal through StrictMode effect replay", async () => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({labs: true});
  const read = vi.mocked(api.getBiologicalAge).mockImplementation(async (_family, _member, signal) => {
    signal?.throwIfAborted();
    return {phenotypic_age: 42, chronological_age: 40, age_delta: 2, contributors: []} as never;
  });
  renderFlagHarness(<StrictMode><BiologicalAgeCard familyId="family-a" memberId="member-a" /></StrictMode>, {
    strict: true, seed: client => client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], {labs: true}),
  });
  await waitFor(() => expect(read).toHaveBeenCalled());
  await waitFor(() => expect(screen.queryByText("Biological age")).not.toBeNull());
});


it("explanationPickersAndOriginalsRespectReadiness retires the actual related-document retry", async () => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true, labs: true, record_explanations: true});
  const primary = await api.recordExplanationSource("family-a", {kind: "record", id: "record-a"});
  vi.mocked(api.listDocuments).mockResolvedValue([{...documentFixture, filename: "Retired context.txt"}]);
  vi.mocked(api.recordExplanationSource).mockImplementation(async (_family, ref) => {
    if (ref.kind === "document") throw new NetworkError();
    return primary;
  });
  const h = renderFlagHarness(<RecordExplanationPanel familyId="family-a" source={{kind: "record", id: "record-a"}} excluded={false} active />);
  fireEvent.click(await screen.findByRole("button", {name: "Add related records"}));
  fireEvent.click(await screen.findByRole("checkbox", {name: /Retired context/}));
  const button = await screen.findByRole("button", {name: "Try again"});
  const key = Object.keys(button).find(name => name.startsWith("__reactProps$"))!;
  const retained = (button as unknown as Record<string, {onClick: () => void}>)[key].onClick;
  await act(async () => {
    h.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], {documents: false, labs: true, record_explanations: true});
    h.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], {documents: true, labs: true, record_explanations: true});
  });
  const before = vi.mocked(api.recordExplanationSource).mock.calls.length;
  await act(async () => retained());
  expect(api.recordExplanationSource).toHaveBeenCalledTimes(before);
});


it("manualPanelNeedsLabsButNotExtraction retries a cached catalogue failure on the first open", async () => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true, labs: true, lab_extraction: false});
  const h = renderFlagHarness(<DocumentLabPanelButton familyId="family-a" doc={documentFixture} />, {seed: client => {
    client.getQueryCache().build(client, {queryKey: ["lab-catalog", "family-a"]}).setState({status: "error", error: new NetworkError()});
  }});
  await waitFor(() => expect(api.featureFlags).toHaveBeenCalledTimes(1));
  await act(async () => {});
  fireEvent.click(screen.getByRole("button", {name: "Add lab results by hand"}));
  await waitFor(() => expect(api.getLabCatalog).toHaveBeenCalledTimes(1));
  expect(h.client.getQueryState(["lab-catalog", "family-a"])?.status).toBe("success");
});


it.each([
  ["documentAndCollectionDetailsRespectReadiness document", "getDocument"],
  ["documentAndCollectionDetailsRespectReadiness collection", "getCollection"],
  ["labsAndAnalyteTrendRespectReadiness card", "listLabPanels"],
  ["labsAndAnalyteTrendRespectReadiness trend", "analyteTrend"],
  ["coreHistoryAndAllergiesWaitWithoutInventedFlag history", "listRecords"],
  ["coreHistoryAndAllergiesWaitWithoutInventedFlag allergies", "listRecords"],
  ["coreHistoryAndAllergiesWaitWithoutInventedFlag card", "listRecords"],
  ["historyAndPedigreeRespectReadiness history", "familyHistory"],
  ["embeddedCoreRecordReadsWaitForResolution screening", "hereditaryRisk"],
  ["inboxListDetailAndPartsRespectReadiness list", "listInbox"],
  ["inboxListDetailAndPartsRespectReadiness detail", "getInboxItem"],
] as const)("%s drives its real failed-read Retry", async (name, method) => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true, labs: true, family_history: true, genetics: true, email_in: true});
  const read = vi.mocked(api[method]).mockRejectedValue(new NetworkError());
  const entry = cases.find(candidate => candidate.name === name)!;
  renderFlagHarness(entry.node(), {domains: true, path: entry.path, route: entry.route,
    seed: client => client.setQueryData(["members", "family-a"], [memberFixture])});
  entry.open?.();
  const retry = (await screen.findAllByRole("button", {name: "Try again"}))[0];
  expect(read).toHaveBeenCalledTimes(1);
  fireEvent.click(retry);
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  expect(read.mock.calls[1].slice(0, -1)).toEqual(read.mock.calls[0].slice(0, -1));
  expect(read.mock.calls[1][0]).toBe("family-a");
  expect(fetch).not.toHaveBeenCalled();
});

it("the lab section Retry refetches during a same-scope flag error", async () => {
  stubReads();
  const flags = vi.spyOn(api, "featureFlags").mockResolvedValue({ labs: true });
  const read = vi.mocked(api.listLabPanels).mockRejectedValueOnce(new NetworkError()).mockResolvedValue(historyPageOf([]));
  const h = renderFlagHarness(<LabResultsCard familyId="family-a" member={memberFixture} />);
  const retry = await screen.findByRole("button", { name: "Try again" });
  flags.mockRejectedValue(new Error("unreachable"));
  await act(async () => { await h.client.invalidateQueries({ queryKey: ["feature-flags"] }); });
  await screen.findByText("Couldn't check whether this page is available. Try again.");
  fireEvent.click(retry);
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  await screen.findByText(/No test results yet\./);
  expect(screen.queryByText(/Read superseded|Availability check failed/)).toBeNull();
});

it.each([
  {name: "private", doc: {...documentFixture, exclude_from_processing: true}, flags: {documents: true, labs: true}, hidden: []},
  {name: "scan pending", doc: {...documentFixture, scan_status: "pending"}, flags: {documents: true, labs: true}, hidden: []},
  {name: "scan blocked", doc: {...documentFixture, scan_status: "blocked"}, flags: {documents: true, labs: true}, hidden: []},
  {name: "documents off", doc: documentFixture, flags: {documents: false, labs: true}, hidden: []},
  {name: "documents hidden", doc: documentFixture, flags: {documents: true, labs: true}, hidden: ["documents"]},
])("manualPanelNeedsLabsButNotExtraction refuses $name source at the leaf", async ({doc, flags, hidden}) => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({...flags, lab_extraction: false});
  renderFlagHarness(<DocumentLabPanelButton familyId="family-a" doc={doc as DocumentMeta} />, {hidden});
  await act(async () => {});
  const open = screen.queryByRole("button", {name: "Add lab results by hand"});
  if (open) fireEvent.click(open);
  await act(async () => {});
  expect(api.getLabCatalog).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("manualPanelNeedsLabsButNotExtraction retires captured Open across source privacy changes", async () => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true, labs: true, lab_extraction: false});
  const h = renderFlagHarness(<DocumentLabPanelButton familyId="family-a" doc={documentFixture} />);
  await act(async () => {});
  const button = screen.getByRole("button", {name: "Add lab results by hand"});
  const key = Object.keys(button).find(name => name.startsWith("__reactProps$"))!;
  const retained = (button as unknown as Record<string, {onClick: () => void}>)[key].onClick;
  h.rerenderChildren(<DocumentLabPanelButton familyId="family-a" doc={{...documentFixture, exclude_from_processing: true}} />);
  h.rerenderChildren(<DocumentLabPanelButton familyId="family-a" doc={documentFixture} />);
  await act(async () => retained());
  expect(api.getLabCatalog).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).toBeNull();
});


it.each(["record_explanations", "documents"])("explanationPickersAndOriginalsRespectReadiness retires actual Generate after %s off/on", async key => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true, labs: true, record_explanations: true});
  vi.mocked(api.recordExplanationCapability).mockResolvedValue({available: false, basic_available: true, max_related_sources: 5, max_characters: 24000, max_block_ids: 256} as never);
  const primary = {...comparisonPrimary, source: {kind: "document", id: "document-a"}};
  vi.mocked(api.recordExplanationSource).mockResolvedValue({source: primary, reason: null, latest_result_id: null, latest_historical_result_id: null} as never);
  const create = vi.spyOn(api, "createRecordExplanation").mockReturnValue(new Promise(() => {}));
  const h = renderFlagHarness(<RecordExplanationPanel familyId="family-a" source={{kind: "document", id: "document-a"}} excluded={false} active />);
  const button = await screen.findByRole("button", {name: "View basic details"});
  const prop = Object.keys(button).find(name => name.startsWith("__reactProps$"))!;
  const retained = (button as unknown as Record<string, {onClick: () => void}>)[prop].onClick;
  await act(async () => {
    h.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], {documents: true, labs: true, record_explanations: true, [key]: false});
    h.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-a"], {documents: true, labs: true, record_explanations: true});
  });
  await act(async () => retained());
  expect(create).not.toHaveBeenCalled();
});

it.each(["off", "hidden"])("timeline completes when optional sources are %s", async mode => {
  stubReads();
  vi.spyOn(api, "featureFlags").mockResolvedValue({labs: mode !== "off", documents: mode !== "off", episodes: false});
  renderFlagHarness(<PersonTimeline familyId="family-a" memberId="member-a" memberName="Test Person" />, {
    hidden: mode === "hidden" ? ["labs", "documents"] : [],
  });
  await screen.findByText(/Nothing dated yet/);
  expect(screen.queryByText(/Checking/)).toBeNull();
  expect(api.listLabPanels).not.toHaveBeenCalled();
  expect(api.listDocuments).not.toHaveBeenCalled();
  expect(api.listCollections).not.toHaveBeenCalled();
});

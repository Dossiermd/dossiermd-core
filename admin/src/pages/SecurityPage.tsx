import { useEffect, useId, useRef } from "react";
import { Navigate, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { PageHeader } from "@/components/AdminShell";
import { Tabs } from "@/components/Tabs";
import { Spinner } from "@/components/ui";
import type { EeSecurityTab } from "@/lib/eeRegistry";
import { secopsApi } from "@/lib/secopsApi";
import { useLoad } from "@/lib/useLoad";
import { ActivityTab } from "./security/ActivityTab";
import { AlertsTab } from "./security/AlertsTab";
import { DetectionTab } from "./security/DetectionTab";
import { OverviewTab } from "./security/OverviewTab";
import { ResponseTab } from "./security/ResponseTab";
import { eeAdmin } from "#extension/admin";

const BASE = "/security";
// The basic tier is public; the hosted agent tabs come from the registry and are
// absent in a build without an extension.
const TABS: EeSecurityTab[] = [
  { key: "overview", label: "Overview", Panel: OverviewTab },
  { key: "alerts", label: "Alerts", Panel: AlertsTab },
  { key: "activity", label: "Activity", Panel: ActivityTab },
  { key: "detection", label: "Detection", Panel: DetectionTab },
  { key: "response", label: "Response", Panel: ResponseTab },
  ...eeAdmin.securityTabs,
];
const NO_COUNT = () => ({ count: undefined, reload: () => {} });

function Landing() {
  const open = useLoad(() => secopsApi.alerts({ state: "open", limit: 1 }));
  if (open.loading) return <Spinner />;
  // A failed read says nothing about open alerts, and Overview would read as the all-clear.
  const allClear = !open.error && open.data?.items.length === 0;
  return <Navigate to={`${BASE}/${allClear ? "overview" : "alerts"}`} replace />;
}

function TabView() {
  const { tab } = useParams();
  const navigate = useNavigate();
  const panelId = useId();
  const bar = useRef<HTMLDivElement>(null);
  const current = TABS.find((item) => item.key === tab);
  // TABS is fixed at build time, so each tab's count hook runs in the same order on every render.
  const counts = TABS.map((item) => (item.useCount ?? NO_COUNT)());
  const items = TABS.map(({ key, label }, index) => ({ key, label, count: counts[index].count }));
  const reload = () => counts.forEach((item) => item.reload());

  // Tabs renders the tablist only, with no seam for this. One panel is mounted at a time, so
  // every tab controls it.
  useEffect(() => {
    bar.current?.querySelectorAll('[role="tab"]').forEach((item) => item.setAttribute("aria-controls", panelId));
  }, [panelId, current]);

  if (!current) return <Navigate to={BASE} replace />;
  return (
    <div className="space-y-5">
      <div ref={bar}>
        <Tabs
          label="Security sections"
          items={items}
          active={current.key}
          onChange={(key) => navigate(`${BASE}/${key}`)}
        />
      </div>
      <div id={panelId} role="tabpanel" aria-label={current.label} tabIndex={0}>
        <current.Panel onChanged={reload} />
      </div>
    </div>
  );
}

export function SecurityPage() {
  return (
    <>
      <PageHeader title="Security" subtitle="Detection, alerts and response for this instance." />
      <Routes>
        <Route index element={<Landing />} />
        <Route path=":tab" element={<TabView />} />
        <Route path="*" element={<Navigate to={BASE} replace />} />
      </Routes>
    </>
  );
}

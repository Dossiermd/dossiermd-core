import { Navigate, Route, Routes } from "react-router-dom";
import { AdminShell, ROLE_RANK } from "@/components/AdminShell";
import { OperatorStepUpProvider } from "@/components/OperatorStepUp";
import { Spinner } from "@/components/ui";
import { AccountPage } from "@/pages/AccountPage";
import { AdminsPage } from "@/pages/AdminsPage";
import { AuditPage } from "@/pages/AuditPage";
import { DashboardPage } from "@/pages/DashboardPage";
import { DataSourcesPage } from "@/pages/DataSourcesPage";
import { EmailInPage } from "@/pages/EmailInPage";
import { ErasuresPage } from "@/pages/ErasuresPage";
import { FeatureFlagsPage } from "@/pages/FeatureFlagsPage";
import { IntegrationsPage } from "@/pages/IntegrationsPage";
import { LoginPage } from "@/pages/LoginPage";
import { ObservabilityPage } from "@/pages/ObservabilityPage";
import { PatientUsersPage } from "@/pages/PatientUsersPage";
import { SecurityPage } from "@/pages/SecurityPage";
import { useAuth, useRoleAtLeast } from "@/providers/AuthProvider";
import { eeAdmin } from "#extension/admin";

export function App() {
  const { admin, loading, sessionUnverified, sessionMessage, identity, refreshMe, logout } = useAuth();
  const isSuper = useRoleAtLeast("super_admin");
  const isAdmin = useRoleAtLeast("admin");
  const rank = admin ? ROLE_RANK[admin.role] : 0;

  if (loading) return <Spinner />;
  if (sessionUnverified && !admin) return <div role="status">{sessionMessage ?? "Can't connect to DossierMD."} <button onClick={() => void refreshMe()}>Retry</button><button onClick={logout}>Sign out</button></div>;
  if (!admin) {
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<Navigate to="/login" replace />} />
      </Routes>
    );
  }

  return (
    <AdminShell key={identity}>
      <OperatorStepUpProvider>
      <Routes>
        <Route path="/" element={<DashboardPage />} />
        <Route
          path="/security/*"
          element={isAdmin ? <SecurityPage /> : <Navigate to="/" replace />}
        />
        <Route path="/observability" element={<ObservabilityPage />} />
        <Route path="/email-in" element={<EmailInPage />} />
        <Route path="/users" element={<PatientUsersPage />} />
        <Route
          path="/erasures"
          element={isAdmin ? <ErasuresPage /> : <Navigate to="/" replace />}
        />
        <Route path="/flags" element={<FeatureFlagsPage />} />
        <Route path="/integrations" element={<IntegrationsPage />} />
        <Route path="/audit" element={<AuditPage />} />
        <Route path="/data-sources" element={<DataSourcesPage />} />
        <Route
          path="/admins"
          element={isSuper ? <AdminsPage /> : <Navigate to="/" replace />}
        />
        <Route path="/account" element={<AccountPage />} />
        {/* The hosted pages: none in a build without an extension, so their paths reach "*". */}
        {eeAdmin.routes.map(({ path, Page, minRole }) => (
          <Route
            key={path}
            path={path}
            element={!minRole || rank >= ROLE_RANK[minRole] ? <Page /> : <Navigate to="/" replace />}
          />
        ))}
        <Route path="/login" element={<Navigate to="/" replace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      </OperatorStepUpProvider>
    </AdminShell>
  );
}

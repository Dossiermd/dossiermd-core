import { SigninLinkPage } from "@/pages/SigninLinkPage";
import { SettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { Navigate, createBrowserRouter, createRoutesFromElements, Outlet, RouterProvider, Route, type RouteObject, useLocation } from "react-router-dom";
import { Toaster } from "sonner";
import { SecretKeyPromptHost } from "@/components/SecretKeyPrompt";
import { AppShell } from "@/components/AppShell";
import { lazyPage, RouteErrorPage } from "@/components/ErrorBoundary";
import { ProtectedRoute } from "@/components/ProtectedRoute";
import { RealtimeBridge } from "@/components/RealtimeBridge";
import { LoadingScreen } from "@/components/ui/feedback";
import { FeatureFlagProvider, RequireFlag } from "@/lib/featureFlags";
import { clearQueriesOnSessionBoundary, createQueryClient, rereadWhenPrivateKeyArrives } from "@/lib/queryClient";
import { AcceptInvitePage } from "@/pages/AcceptInvitePage";
import { HomePage } from "@/pages/HomePage";
import { HelpCenter } from "@/pages/HelpCenter";
import { ForgotPasswordPage } from "@/pages/ForgotPasswordPage";
import { RecoverAccountPage } from "@/pages/RecoverAccountPage";
import { RecoveryCancelPage } from "@/pages/RecoveryCancelPage";
import { RecoveryEscrowPage } from "@/pages/RecoveryEscrowPage";
import { HubPrintPage } from "@/pages/HubPrintPage";
import { LoginPage } from "@/pages/LoginPage";
import { RegisterPage } from "@/pages/RegisterPage";
import { ReportPage } from "@/pages/ReportPage";
import { ReportPrintPage } from "@/pages/ReportPrintPage";
import { EmergencyCardPage } from "@/pages/EmergencyCardPage";
import { IntakeFillPage } from "@/pages/IntakeFillPage";
import { SharedDocumentPage } from "@/pages/SharedDocumentPage";
import { ResetPasswordPage } from "@/pages/ResetPasswordPage";
import { ClaimFamilyPage } from "@/pages/ClaimFamilyPage";
import { VerifyEmailPage } from "@/pages/VerifyEmailPage";
import { ConfirmSenderPage } from "@/pages/ConfirmSenderPage";
import { SecureAccountPage } from "@/pages/SecureAccountPage";
import { ConnectAuthorizePage } from "@/pages/ConnectAuthorizePage";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthProvider, useAuth } from "@/providers/AuthProvider";
import { ThemeProvider, useTheme } from "@/providers/ThemeProvider";
import { UnitProvider } from "@/providers/UnitProvider";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import { SharingAuthHost } from "@/lib/useRecentAuth";
import { useUpgradeRequired } from "@/lib/useUpgradeRequired";
import { UpdateRequiredScreen } from "@/components/UpdateRequiredScreen";
import { eeWeb } from "#extension/web";

// The pages behind the app shell load on first visit, so signing in never waits for them. Home and
// the public pages stay in the main bundle.
const PlanLimitsPage = lazyPage(() => import("@/pages/PlanLimitsPage").then((m) => m.PlanLimitsPage));
const ConnectionReviewPage = lazyPage(() => import("@/pages/ConnectionReviewPage").then((m) => m.ConnectionReviewPage));
const ConnectionsPage = lazyPage(() => import("@/pages/ConnectionsPage").then((m) => m.ConnectionsPage));
const NotificationsPage = lazyPage(() => import("@/pages/NotificationsPage").then((m) => m.NotificationsPage));
const CollectionPage = lazyPage(() => import("@/pages/CollectionPage").then((m) => m.CollectionPage));
const DocumentPage = lazyPage(() => import("@/pages/DocumentPage").then((m) => m.DocumentPage));
const AllergiesPage = lazyPage(() => import("@/pages/AllergiesPage").then((m) => m.AllergiesPage));
const DocumentsPage = lazyPage(() => import("@/pages/DocumentsPage").then((m) => m.DocumentsPage));
const InboxPage = lazyPage(() => import("@/pages/InboxPage").then((m) => m.InboxPage));
const EventPage = lazyPage(() => import("@/pages/EventPage").then((m) => m.EventPage));
const FamilyHistoryPage = lazyPage(() => import("@/pages/FamilyHistoryPage").then((m) => m.FamilyHistoryPage));
const IntegrationsPage = lazyPage(() => import("@/pages/IntegrationsPage").then((m) => m.IntegrationsPage));
const IntegrationsCallbackPage = lazyPage(() => import("@/pages/IntegrationsCallbackPage").then((m) => m.IntegrationsCallbackPage));
const ImportDataPage = lazyPage(() => import("@/pages/ImportDataPage").then((m) => m.ImportDataPage));
const DataExportPage = lazyPage(() => import("@/pages/DataExportPage").then((m) => m.DataExportPage));
const LogMeasurementPage = lazyPage(() => import("@/pages/LogMeasurementPage").then((m) => m.LogMeasurementPage));
const AssistantPage = lazyPage(() => import("@/pages/AssistantPage").then((m) => m.AssistantPage));
const MeasurementsPage = lazyPage(() => import("@/pages/MeasurementsPage").then((m) => m.MeasurementsPage));
const LabsPage = lazyPage(() => import("@/pages/LabsPage").then((m) => m.LabsPage));
const CareTeamPage = lazyPage(() => import("@/pages/CareTeamPage").then((m) => m.CareTeamPage));
const CaregiverPage = lazyPage(() => import("@/pages/CaregiverPage").then((m) => m.CaregiverPage));
const DataQualityPage = lazyPage(() => import("@/pages/DataQualityPage").then((m) => m.DataQualityPage));
const EpisodesPage = lazyPage(() => import("@/pages/EpisodesPage").then((m) => m.EpisodesPage));
const InsurancePage = lazyPage(() => import("@/pages/InsurancePage").then((m) => m.InsurancePage));
const NewbornPage = lazyPage(() => import("@/pages/NewbornPage").then((m) => m.NewbornPage));
const YearReviewPage = lazyPage(() => import("@/pages/YearReviewPage").then((m) => m.YearReviewPage));
const ScreeningPage = lazyPage(() => import("@/pages/ScreeningPage").then((m) => m.ScreeningPage));
const ConditionHubRedirect = lazyPage(() => import("@/pages/HubPage").then((m) => m.ConditionHubRedirect));
const HubPage = lazyPage(() => import("@/pages/HubPage").then((m) => m.HubPage));
const HubsPage = lazyPage(() => import("@/pages/HubsPage").then((m) => m.HubsPage));
const AssessmentsPage = lazyPage(() => import("@/pages/AssessmentsPage").then((m) => m.AssessmentsPage));
const MeasurementsTablePage = lazyPage(() => import("@/pages/MeasurementsTablePage").then((m) => m.MeasurementsTablePage));
const ParseDocumentPage = lazyPage(() => import("@/pages/ParseDocumentPage").then((m) => m.ParseDocumentPage));
const NutritionPage = lazyPage(() => import("@/pages/NutritionPage").then((m) => m.NutritionPage));
const NutritionTrendsPage = lazyPage(() => import("@/pages/NutritionTrendsPage").then((m) => m.NutritionTrendsPage));
const ExercisePage = lazyPage(() => import("@/pages/ExercisePage").then((m) => m.ExercisePage));
const PedigreePage = lazyPage(() => import("@/pages/PedigreePage").then((m) => m.PedigreePage));
const PeoplePage = lazyPage(() => import("@/pages/PeoplePage").then((m) => m.PeoplePage));
const PersonPage = lazyPage(() => import("@/pages/PersonPage").then((m) => m.PersonPage));
const JournalPage = lazyPage(() => import("@/pages/JournalPage").then((m) => m.JournalPage));
const ReportsPage = lazyPage(() => import("@/pages/ReportsPage").then((m) => m.ReportsPage));
const SchedulePage = lazyPage(() => import("@/pages/SchedulePage").then((m) => m.SchedulePage));
const AuditPage = lazyPage(() => import("@/pages/AuditPage").then((m) => m.AuditPage));
const DeveloperPage = lazyPage(() => import("@/pages/DeveloperPage").then((m) => m.DeveloperPage));
const AiAssistantsPage = lazyPage(() => import("@/pages/AiAssistantsPage").then((m) => m.AiAssistantsPage));
const SecurityPage = lazyPage(() => import("@/pages/SecurityPage").then((m) => m.SecurityPage));
const SettingsPage = lazyPage(() => import("@/pages/SettingsPage").then((m) => m.SettingsPage));
const SharingPage = lazyPage(() => import("@/pages/SharingPage").then((m) => m.SharingPage));
const SleepPage = lazyPage(() => import("@/pages/SleepPage").then((m) => m.SleepPage));
const CyclePageRoute = lazyPage(() => import("@/pages/CyclePage").then((m) => m.CyclePageRoute));
const IntimacyPage = lazyPage(() => import("@/pages/CyclePage").then((m) => m.IntimacyPage));
const PregnancyPage = lazyPage(() => import("@/pages/PregnancyPage").then((m) => m.PregnancyPage));
const GeneticsPage = lazyPage(() => import("@/pages/GeneticsPage").then((m) => m.GeneticsPage));
const TreatmentsPage = lazyPage(() => import("@/pages/TreatmentsPage").then((m) => m.TreatmentsPage));
const GrowthPage = lazyPage(() => import("@/pages/GrowthPage").then((m) => m.GrowthPage));
const ImmunizationsPage = lazyPage(() => import("@/pages/ImmunizationsPage").then((m) => m.ImmunizationsPage));
const TravelPage = lazyPage(() => import("@/pages/TravelPage").then((m) => m.TravelPage));
const MedicalHistoryPage = lazyPage(() => import("@/pages/MedicalHistoryPage").then((m) => m.MedicalHistoryPage));
const SupplementsPage = lazyPage(() => import("@/pages/SupplementsPage").then((m) => m.SupplementsPage));
const UsersPage = lazyPage(() => import("@/pages/UsersPage").then((m) => m.UsersPage));

const queryClient = createQueryClient();
// For the page's lifetime, like the client: nothing cached under one session survives into the next.
clearQueriesOnSessionBoundary(queryClient);
rereadWhenPrivateKeyArrives(queryClient);

export function PublicOnly({ children, allowSignedIn = false }: { children: React.ReactNode; allowSignedIn?: boolean }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) return <LoadingScreen />;
  if (user && !allowSignedIn) {
    const destination =
      location.pathname === "/register"
        ? eeWeb.signupPlan?.destination(new URLSearchParams(location.search))
        : null;
    return <Navigate to={destination ?? "/"} replace />;
  }
  return <>{children}</>;
}

function LoginRoute() {
  // Passive arrivals redirect; only an explicit demo attempt may keep the record notice here.
  const [demoIntent, setDemoIntent] = useState(false);
  return <PublicOnly allowSignedIn={demoIntent}><LoginPage onDemoIntent={() => setDemoIntent(true)} /></PublicOnly>;
}

function ThemedToaster() {
  const { resolved } = useTheme();
  return <Toaster theme={resolved} position="bottom-right" richColors closeButton />;
}

export const APP_ROUTES: RouteObject[] = createRoutesFromElements(
  <Route errorElement={<RouteErrorPage />} element={<><Outlet /><ThemedToaster /><SharingAuthHost /><SecretKeyPromptHost /></>}>

                <Route path="/accept-invite" element={<AcceptInvitePage />} />
                {/* Mailed-link landings are tokenless: src/main.tsx captures the
                    fragment and replaces it with these routes before React runs. A retired
                    /report/<token>, /s/<token>, /gift/<token> or /intake/<token> path is
                    cleared the same way and refused. */}
                <Route path="/report" element={<ReportPage />} />

                {/* Chrome-free print view (auth required, NO AppShell) so "Save as PDF"
                    captures only the report — the Reports builder + condition-hub
                    Print buttons land here. */}
                <Route
                  path="/reports/print"
                  element={
                    <ProtectedRoute>
                      {/* `redirect`: this route is chrome-free by design, so there is no
                          shell to frame an explanatory panel and no way back out of one. */}
                      <RequireFlag flag="reports" redirect>
                        <ReportPrintPage />
                      </RequireFlag>
                    </ProtectedRoute>
                  }
                />
                {/* Chrome-free hub print: hub-data in egress mode, on paper. */}
                <Route
                  path="/hubs/:hubId/print"
                  element={
                    <ProtectedRoute>
                      <RequireFlag flag="condition_hubs" redirect>
                        <RequireFlag flag="reports" redirect>
                          <HubPrintPage />
                        </RequireFlag>
                      </RequireFlag>
                    </ProtectedRoute>
                  }
                />

                {/* AI-assistant consent: the OAuth authorize step lands here with
                    ?request=<handle>; chrome-free like an auth page. A signed-out visitor returns
                    here after sign-in (registered return destination). */}
                <Route
                  path="/connect/authorize"
                  element={
                    <ProtectedRoute>
                      <ConnectAuthorizePage />
                    </ProtectedRoute>
                  }
                />
                <Route
                  path="/emergency/:memberId"
                  element={
                    <ProtectedRoute>
                      <EmergencyCardPage />
                    </ProtectedRoute>
                  }
                />
                <Route path="/share" element={<SharedDocumentPage />} />
                {/* The hosted pages: demo, gift claim, contact. None in a build without an extension. */}
                {eeWeb.publicRoutes.map(({ path, Page, flag }) => (
                  <Route key={path} path={path} element={flag ? <RequireFlag flag={flag}><Page /></RequireFlag> : <Page />} />
                ))}
                {/* Public health-history intake filler, opened from its captured link. */}
                <Route path="/intake" element={<IntakeFillPage />} />
                {/* Help center — public + crawlable; renders inside the app shell when
                    logged in (see HelpCenter). /docs kept as a redirect for old links. */}
                <Route path="/help" element={<HelpCenter />} />
                <Route path="/help/:slug" element={<HelpCenter />} />
                <Route path="/help/*" element={<HelpCenter />} />
                <Route path="/docs" element={<Navigate to="/help" replace />} />
                <Route path="/signin-link" element={<SigninLinkPage />} />
                <Route path="/login" element={<LoginRoute />} />
                <Route path="/register" element={<PublicOnly><RegisterPage /></PublicOnly>} />
                <Route path="/forgot" element={<PublicOnly><ForgotPasswordPage /></PublicOnly>} />
                <Route path="/recover" element={<PublicOnly><RecoverAccountPage /></PublicOnly>} />
                <Route path="/recovery/cancel" element={<RecoveryCancelPage />} />
                <Route path="/recovery" element={<RecoveryEscrowPage />} />
                <Route path="/reset" element={<ResetPasswordPage />} />
                {/* A family restored from a backup, opened with the operator's one-time link. */}
                <Route
                  path="/claim-family"
                  element={
                    <ProtectedRoute>
                      <ClaimFamilyPage />
                    </ProtectedRoute>
                  }
                />
                <Route path="/verify-email" element={<VerifyEmailPage />} />
                <Route path="/confirm-sender" element={<ConfirmSenderPage />} />
                {/* Not PublicOnly: the session it may be ending can be the one in this browser. */}
                <Route path="/secure-account" element={<SecureAccountPage />} />
                <Route
                  element={
                    <ProtectedRoute>
                      <LeaveFamilyResultProvider><SettingsDraftGuard><AppShell /></SettingsDraftGuard></LeaveFamilyResultProvider>
                    </ProtectedRoute>
                  }
                >
                  {/* Home replaced Me, What changed (/digest) and the Dashboard; the old
                      addresses redirect so bookmarks and the weekly digest email still land. */}
                  <Route index element={<HomePage />} />
                  <Route path="dashboard" element={<Navigate to="/" replace />} />
                  <Route path="digest" element={<Navigate to="/" replace />} />
                  <Route path="people" element={<PeoplePage />} />
                  <Route path="people/:memberId" element={<PersonPage />} />
                  <Route
                    path="caregiver"
                    element={
                      <RequireFlag flag="caregiver">
                        <CaregiverPage />
                      </RequireFlag>
                    }
                  />
                  <Route path="calendar" element={<SchedulePage />} />
                  <Route path="calendar/:eventId" element={<EventPage />} />
                  <Route path="reminders" element={<SchedulePage variant="reminders" />} />
                  <Route path="measurements/:memberId?" element={<MeasurementsPage />} />
                  <Route
                    path="journal/:memberId?"
                    element={
                      <RequireFlag flag="journal">
                        <JournalPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="reports"
                    element={
                      <RequireFlag flag="reports">
                        <ReportsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="assessments/:memberId?"
                    element={
                      <RequireFlag flag="assessments">
                        <AssessmentsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="episodes/:memberId?"
                    element={
                      <RequireFlag flag="episodes">
                        <EpisodesPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="screening/:memberId?"
                    element={
                      <RequireFlag flag="screening">
                        <ScreeningPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="hubs"
                    element={
                      <RequireFlag flag="condition_hubs">
                        <HubsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="hubs/:hubId"
                    element={
                      <RequireFlag flag="condition_hubs">
                        <HubPage />
                      </RequireFlag>
                    }
                  />

                  <Route
                    path="condition/:recordId"
                    element={
                      <RequireFlag flag="condition_hubs">
                        <ConditionHubRedirect />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="pedigree"
                    element={
                      <RequireFlag flag="family_history">
                        <PedigreePage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="treatments/:memberId?"
                    element={
                      <RequireFlag flag="treatments">
                        <TreatmentsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="genetics/:memberId?"
                    element={
                      <RequireFlag flag="genetics">
                        <GeneticsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="care-team"
                    element={
                      <RequireFlag flag="care_team">
                        <CareTeamPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="insurance"
                    element={
                      <RequireFlag flag="insurance">
                        <InsurancePage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="newborn/:memberId?"
                    element={
                      <RequireFlag flag="newborn">
                        <NewbornPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="year-review/:memberId?"
                    element={
                      <RequireFlag flag="year_review">
                        <YearReviewPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="data-quality"
                    element={
                      <RequireFlag flag="data_quality">
                        <DataQualityPage />
                      </RequireFlag>
                    }
                  />
                  <Route path="measurements/table" element={<MeasurementsTablePage />} />
                  <Route path="log/:eventId" element={<LogMeasurementPage />} />
                  <Route
                    path="assistant"
                    element={
                      <RequireFlag flag="assistant">
                        <AssistantPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="sleep/:memberId?"
                    element={
                      <RequireFlag flag="sleep">
                        <SleepPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="cycle/:memberId?"
                    element={
                      <CyclePageRoute />
                    }
                  />
                  <Route
                    path="intimacy/:memberId?"
                    element={
                      <RequireFlag flag="intimacy_log">
                        <IntimacyPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="pregnancy/:memberId?"
                    element={
                      <RequireFlag flag="pregnancy">
                        <PregnancyPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="growth/:memberId?"
                    element={
                      <RequireFlag flag="growth">
                        <GrowthPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="immunizations/:memberId?"
                    element={
                      <RequireFlag flag="immunizations">
                        <ImmunizationsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="travel/:memberId?"
                    element={
                      <RequireFlag flag="travel">
                        <TravelPage />
                      </RequireFlag>
                    }
                  />
                  <Route path="history/:memberId?" element={<MedicalHistoryPage />} />
                  <Route
                    path="labs/:memberId?"
                    element={
                      <RequireFlag flag="labs">
                        <LabsPage />
                      </RequireFlag>
                    }
                  />
                  {/* Nutrition is a nav hub: Today (single-day diary) + Trends (multi-day
                      analysis). "trends" must be declared before the bare :memberId? route
                      below, or it's swallowed as a member id. */}
                  <Route
                    path="nutrition/trends/:memberId?"
                    element={
                      <RequireFlag flag="nutrition">
                        <NutritionTrendsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="nutrition/:memberId?"
                    element={
                      <RequireFlag flag="nutrition">
                        <NutritionPage />
                      </RequireFlag>
                    }
                  />
                  {/* Exercise is a nav hub: an Overview at the root + one route per activity-type
                      view. Static sub-segments (strength/cardio/…) outrank the :memberId? param
                      in React-Router ranking, so they never collide with a member deep-link. */}
                  <Route
                    path="exercise/:memberId?"
                    element={
                      <RequireFlag flag="exercise">
                        <ExercisePage view="overview" />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="exercise/strength/:memberId?"
                    element={
                      <RequireFlag flag="exercise">
                        <ExercisePage view="strength" />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="exercise/cardio/:memberId?"
                    element={
                      <RequireFlag flag="exercise">
                        <ExercisePage view="cardio" />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="exercise/classes/:memberId?"
                    element={
                      <RequireFlag flag="exercise_classes">
                        <ExercisePage view="classes" />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="exercise/sport/:memberId?"
                    element={
                      <RequireFlag flag="exercise">
                        <ExercisePage view="sport" />
                      </RequireFlag>
                    }
                  />
                  {/* Member-scoped pages also accept a `/:memberId` deep-link segment
                      (see useMemberRoute); the bare path follows the globally selected person. */}
                  <Route
                    path="supplements/:memberId?"
                    element={
                      <RequireFlag flag="supplements">
                        <SupplementsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="medications/:memberId?"
                    element={
                      <RequireFlag flag="medications">
                        <SupplementsPage kind="medication" />
                      </RequireFlag>
                    }
                  />
                  <Route path="integrations" element={<IntegrationsPage />} />
                  <Route path="integrations/callback" element={<IntegrationsCallbackPage />} />
                  <Route path="import-data" element={<ImportDataPage />} />
                  <Route path="your-data" element={<DataExportPage />} />
                  <Route
                    path="documents"
                    element={
                      <RequireFlag flag="documents">
                        <DocumentsPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="documents/extract"
                    element={
                      <RequireFlag flag="lab_extraction">
                        <ParseDocumentPage />
                      </RequireFlag>
                    }
                  />
                  <Route path="allergies/:memberId?" element={<AllergiesPage />} />
                  <Route
                    path="documents/:documentId"
                    element={
                      <RequireFlag flag="documents">
                        <DocumentPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="collections/:collectionId"
                    element={
                      <RequireFlag flag="documents">
                        <CollectionPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="inbox"
                    element={
                      <InboxPage />
                    }
                  />
                  <Route
                    path="inbox/:itemId"
                    element={
                      <InboxPage />
                    }
                  />
                  <Route
                    path="family-history"
                    element={
                      <RequireFlag flag="family_history">
                        <FamilyHistoryPage />
                      </RequireFlag>
                    }
                  />
                  <Route
                    path="connections"
                    element={
                      <RequireFlag flag="connections">
                        <ConnectionsPage />
                      </RequireFlag>
                    }
                  />
                  <Route path="connections/:connectionId" element={<ConnectionReviewPage />} />
                  <Route path="notifications" element={<NotificationsPage />} />
                  <Route path="users" element={<UsersPage />} />
                  <Route path="sharing" element={<SharingPage />} />
                  <Route path="settings" element={<SettingsPage />} />
                  <Route path="plan" element={<PlanLimitsPage />} />
                  <Route path="security" element={<SecurityPage />} />
                  {/* Off the main nav by design: reached via the
                      subdued pointer at the bottom of Settings — most users never need it. */}
                  <Route
                    path="developer"
                    element={
                      <DeveloperPage />
                    }
                  />
                  {/* Reached from the AI assistants pointer in Settings → Advanced. */}
                  <Route
                    path="ai-assistants"
                    element={
                      <RequireFlag flag="mcp_connector" redirect>
                        <AiAssistantsPage />
                      </RequireFlag>
                    }
                  />
                  <Route path="audit" element={<AuditPage />} />
                  {/* The hosted pages inside the shell: support. None in a build without an extension. */}
                  {eeWeb.shellRoutes.map(({ path, Page, flag }) => (
                    <Route key={path} path={path} element={flag ? <RequireFlag flag={flag}><Page /></RequireFlag> : <Page />} />
                  ))}
                </Route>
                <Route path="*" element={<Navigate to="/" replace />} />
  </Route>,
);

export default function App() {
  const [router] = useState(() => createBrowserRouter(APP_ROUTES));
  // This build is too old for the server (ADR-0062): the one screen, instead of every route.
  const upgradeRequired = useUpgradeRequired();
  if (upgradeRequired) return <ThemeProvider><UpdateRequiredScreen /></ThemeProvider>;
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <UnitProvider>
            <FeatureFlagProvider>
              <ActiveMemberProvider>
                <RealtimeBridge />
                <RouterProvider router={router} />
              </ActiveMemberProvider>
            </FeatureFlagProvider>
          </UnitProvider>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

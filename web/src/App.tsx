import { PlanLimitsPage } from "@/pages/PlanLimitsPage";
import { SigninLinkPage } from "@/pages/SigninLinkPage";
import { SettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { Navigate, createBrowserRouter, createRoutesFromElements, Outlet, RouterProvider, Route, type RouteObject, useLocation } from "react-router-dom";
import { Toaster } from "sonner";
import { SecretKeyPromptHost } from "@/components/SecretKeyPrompt";
import { AppShell } from "@/components/AppShell";
import { ProtectedRoute } from "@/components/ProtectedRoute";
import { RealtimeBridge } from "@/components/RealtimeBridge";
import { LoadingScreen } from "@/components/ui/feedback";
import { FeatureFlagProvider, RequireFlag } from "@/lib/featureFlags";
import { clearQueriesOnSessionBoundary, createQueryClient } from "@/lib/queryClient";
import { AcceptInvitePage } from "@/pages/AcceptInvitePage";
import { ConnectionReviewPage } from "@/pages/ConnectionReviewPage";
import { ConnectionsPage } from "@/pages/ConnectionsPage";
import { HomePage } from "@/pages/HomePage";
import { NotificationsPage } from "@/pages/NotificationsPage";
import { HelpCenter } from "@/pages/HelpCenter";
import { CollectionPage } from "@/pages/CollectionPage";
import { DocumentPage } from "@/pages/DocumentPage";
import { AllergiesPage } from "@/pages/AllergiesPage";
import { DocumentsPage } from "@/pages/DocumentsPage";
import { InboxPage } from "@/pages/InboxPage";
import { EventPage } from "@/pages/EventPage";
import { FamilyHistoryPage } from "@/pages/FamilyHistoryPage";
import { ForgotPasswordPage } from "@/pages/ForgotPasswordPage";
import { RecoverAccountPage } from "@/pages/RecoverAccountPage";
import { RecoveryCancelPage } from "@/pages/RecoveryCancelPage";
import { RecoveryEscrowPage } from "@/pages/RecoveryEscrowPage";
import { IntegrationsPage } from "@/pages/IntegrationsPage";
import { IntegrationsCallbackPage } from "@/pages/IntegrationsCallbackPage";
import { ImportDataPage } from "@/pages/ImportDataPage";
import { DataExportPage } from "@/pages/DataExportPage";
import { LogMeasurementPage } from "@/pages/LogMeasurementPage";
import { AssistantPage } from "@/pages/AssistantPage";
import { MeasurementsPage } from "@/pages/MeasurementsPage";
import { LabsPage } from "@/pages/LabsPage";
import { CareTeamPage } from "@/pages/CareTeamPage";
import { CaregiverPage } from "@/pages/CaregiverPage";
import { DataQualityPage } from "@/pages/DataQualityPage";
import { EpisodesPage } from "@/pages/EpisodesPage";
import { InsurancePage } from "@/pages/InsurancePage";
import { NewbornPage } from "@/pages/NewbornPage";
import { YearReviewPage } from "@/pages/YearReviewPage";
import { ScreeningPage } from "@/pages/ScreeningPage";
import { HubPrintPage } from "@/pages/HubPrintPage";
import { ConditionHubRedirect, HubPage } from "@/pages/HubPage";
import { HubsPage } from "@/pages/HubsPage";
import { AssessmentsPage } from "@/pages/AssessmentsPage";
import { MeasurementsTablePage } from "@/pages/MeasurementsTablePage";
import { ParseDocumentPage } from "@/pages/ParseDocumentPage";
import { LoginPage } from "@/pages/LoginPage";
import { NutritionPage } from "@/pages/NutritionPage";
import { NutritionTrendsPage } from "@/pages/NutritionTrendsPage";
import { ExercisePage } from "@/pages/ExercisePage";
import { PedigreePage } from "@/pages/PedigreePage";
import { PeoplePage } from "@/pages/PeoplePage";
import { PersonPage } from "@/pages/PersonPage";
import { RegisterPage } from "@/pages/RegisterPage";
import { ReportPage } from "@/pages/ReportPage";
import { ReportPrintPage } from "@/pages/ReportPrintPage";
import { EmergencyCardPage } from "@/pages/EmergencyCardPage";
import { JournalPage } from "@/pages/JournalPage";
import { ReportsPage } from "@/pages/ReportsPage";
import { IntakeFillPage } from "@/pages/IntakeFillPage";
import { SharedDocumentPage } from "@/pages/SharedDocumentPage";
import { ResetPasswordPage } from "@/pages/ResetPasswordPage";
import { ClaimFamilyPage } from "@/pages/ClaimFamilyPage";
import { VerifyEmailPage } from "@/pages/VerifyEmailPage";
import { ConfirmSenderPage } from "@/pages/ConfirmSenderPage";
import { SecureAccountPage } from "@/pages/SecureAccountPage";
import { SchedulePage } from "@/pages/SchedulePage";
import { AuditPage } from "@/pages/AuditPage";
import { DeveloperPage } from "@/pages/DeveloperPage";
import { AiAssistantsPage } from "@/pages/AiAssistantsPage";
import { ConnectAuthorizePage } from "@/pages/ConnectAuthorizePage";
import { SecurityPage } from "@/pages/SecurityPage";
import { SettingsPage } from "@/pages/SettingsPage";
import { SharingPage } from "@/pages/SharingPage";
import { SleepPage } from "@/pages/SleepPage";
import { CyclePageRoute, IntimacyPage } from "@/pages/CyclePage";
import { PregnancyPage } from "@/pages/PregnancyPage";
import { GeneticsPage } from "@/pages/GeneticsPage";
import { TreatmentsPage } from "@/pages/TreatmentsPage";
import { GrowthPage } from "@/pages/GrowthPage";
import { ImmunizationsPage } from "@/pages/ImmunizationsPage";
import { TravelPage } from "@/pages/TravelPage";
import { MedicalHistoryPage } from "@/pages/MedicalHistoryPage";
import { SupplementsPage } from "@/pages/SupplementsPage";
import { UsersPage } from "@/pages/UsersPage";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthProvider, useAuth } from "@/providers/AuthProvider";
import { ThemeProvider, useTheme } from "@/providers/ThemeProvider";
import { UnitProvider } from "@/providers/UnitProvider";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import { SharingAuthHost } from "@/lib/useRecentAuth";
import { useUpgradeRequired } from "@/lib/useUpgradeRequired";
import { UpdateRequiredScreen } from "@/components/UpdateRequiredScreen";
import { eeWeb } from "#extension/web";

const queryClient = createQueryClient();
// For the page's lifetime, like the client: nothing cached under one session survives into the next.
clearQueriesOnSessionBoundary(queryClient);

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
  <Route element={<><Outlet /><ThemedToaster /><SharingAuthHost /><SecretKeyPromptHost /></>}>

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

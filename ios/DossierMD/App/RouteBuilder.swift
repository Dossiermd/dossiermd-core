import SwiftUI

// The single route registry — port of the Android NavHost graph in ui/AppRoot.kt.
// Routes are the SAME strings as Android ("person/<id>", "sleep?log=true", …).
// Every screen's Swift init signature is fixed HERE; screen files must conform
// (this is the contract that keeps the shell and ~50 screens consistent).

struct RouteView: View {
    let route: String
    let session: Session
    let navigate: (String) -> Void
    let goTop: (String) -> Void
    let notifChanged: () -> Void
    // Solo declutter (UI/Capabilities.swift): the single member's id when the unit is
    // 1-seat with exactly one person — the People route redirects there. Nil = no redirect.
    var soloPeopleOnlyId: String? = nil
    var assessmentRequestGeneration = 0

    @EnvironmentObject var vm: MainViewModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let (base, args, _) = parseRoute(route)
        VStack(spacing: 0) {
            FeatureAvailabilityNotice(session: session)
            // Every flagged page is gated, whatever opens it (a deep link, a notification, a
            // restored route), not only the routes that wrap their own RequireFlag below.
            if let flag = routeGateFlag(base, args) {
                RequireFlag(flag, session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                    routeContent
                }
            } else {
                routeContent
            }
        }.environment(\.currentFeatureSession, { vm.currentFeatureSession() })
            .environment(\.refreshFeatureAvailability, { vm.reloadSession() })
    }

    /// The flag that gates a route's page. TWIN: Android AppRoot `routeGateFlag`/`featureFlagForRoute`.
    /// Receiving can be off while existing Inbox data and sender revocation remain available.
    private func routeGateFlag(_ base: String, _ args: [String]) -> String? {
        if base == "inbox" { return nil }
        if base == "cycle" && args.dropFirst().first == "intimacy" { return "intimacy_log" }
        return flagByRoute[base]
    }

    /// A regimen row of the other kind opens on its own page (TWIN: Android AppRoot `openRegimenItem`).
    private func openRegimenItem(_ kind: String, _ memberId: String, _ itemId: String) {
        if let target = regimenSearchRoute(kind, memberId, itemId) { navigate(target) }
    }

    @ViewBuilder private var routeContent: some View {
        let (base, args, query) = parseRoute(route)
        let regimenItem = URLComponents(string: route)?.queryItems?.first { $0.name == "item" }?.value
        switch base {
        case "search":
            SearchScreen(
                repo: vm.repo,
                session: session,
                selfId: session.selfMemberId,
                gotoTargets: searchJumpTargets(session),
                onOpenPerson: { navigate("person/\($0)") },
                onOpen: { hit in
                    switch hit.kind {
                    case "supplement":
                        if let member = hit.member_id,
                           let target = regimenSearchRoute(hit.regimen_kind ?? "", member, hit.id) { navigate(target) }
                    case "collection":
                        navigate("collection/\(hit.id)")
                    case "lab_panel":
                        if session.flag("labs") {
                            navigate(hit.member_id.map { "labs/\($0)" } ?? Dest.Labs.route)
                        } else if let member = hit.member_id {
                            navigate("person/\(member)")
                        }
                    case "care_provider":
                        if session.flag("care_team") {
                            navigate(Dest.CareTeam.route)
                        } else if let member = hit.member_id {
                            navigate("person/\(member)")
                        }
                    case "event":
                        navigate(calendarEventRoute(eventId: hit.id, memberId: hit.member_id))
                    default:
                        navigate("document/\(hit.id)")
                    }
                },
                onJump: { goTop($0) },
                onQuickAdd: { route, key in
                    PendingAdd.shared.target = key
                    navigate(route)
                }
            )
        case "me":
            MeScreen(
                vm: vm,
                session: session,
                onOpenSecurity: { goTop(Dest.Security.route) },
                onOpenPerson: { navigate("person/\($0)") },
                onOpenMedications: { memberId in
                    goTop(memberScopedRoute(Dest.Medications.route, memberId: memberId))
                },
                onOpenSupplements: { memberId in
                    goTop(memberScopedRoute(Dest.Supplements.route, memberId: memberId))
                },
                onOpenAllergies: { memberId in
                    goTop(memberScopedRoute(Dest.Allergies.route, memberId: memberId))
                },
                onOpenCalendar: { memberId in
                    goTop(
                        memberScopedRoute(
                            Dest.Calendar.route,
                            memberId: memberId,
                            queryKey: "member"
                        )
                    )
                },
                onOpenMeasurements: { navigate("measurements/\($0)") },
                onOpenHistory: { memberId in
                    goTop(memberScopedRoute(Dest.MedicalHistory.route, memberId: memberId))
                },
                onOpenDocuments: { memberId in
                    goTop(
                        memberScopedRoute(
                            Dest.Documents.route,
                            memberId: memberId,
                            queryKey: "member"
                        )
                    )
                },
                onOpenImmunizations: { memberId in
                    goTop(memberScopedRoute(Dest.Immunizations.route, memberId: memberId))
                },
                onOpenDashboard: { goTop(Dest.Home.route) },
                // A "Running low" row opens its item (TWIN: Android TodayScreen → regimenSearchRoute).
                onOpenRegimen: { openRegimenItem($0.kind, $0.member_id, $0.id) }
            )
        case "home":
            DashboardScreen(
                vm: vm,
                session: session,
                onOpenHistory: { navigate("history") },
                onOpenConnections: { navigate("connections") },
                onOpenPeople: { navigate(Dest.People.route) },
                onOpenNotifications: { navigate("reminders") },
                onOpen: { navigate($0) }
            )
        case "health":
            VitalsScreen(vm: vm, session: session, onOpenReminders: { navigate("reminders") })
        case "people":
            // Solo declutter: a 1-seat unit holding just one person has no list/tree to
            // manage — People IS that person's page (the menu entry reads "My profile").
            // Twin: web PeoplePage `Navigate replace`; goTop swaps the root route so back
            // never bounces through the redirect.
            if let soloId = soloPeopleOnlyId {
                Color.clear.onAppear { goTop("person/\(soloId)") }
            } else {
                // Mobile shows the family tree directly (with Add person) — no separate list view.
                TreeScreen(vm: vm, session: session, onOpenPerson: { navigate("person/\($0)") })
                    .id("\(session.me.id)|\(session.activeFamilyId)") // Twin: Android TreeScreen account/unit key.
            }
        case "caregiver":
            CaregiverScreen(vm: vm, session: session, onOpenPerson: { navigate("person/\($0)") })
        case "person":
            let personId = args.first ?? ""
            PersonScreen(
                vm: vm,
                session: session,
                memberId: personId,
                onBack: { dismiss() },
                onOpenCollection: { navigate("collection/\($0)") },
                onOpenConnections: { navigate("connections") },
                onOpenSleep: { navigate("sleep/\($0)") },
                onOpenCycle: { navigate("cycle/\($0)") },
                onOpenNutrition: { navigate("nutrition/\($0)") },
                onOpenExercise: { navigate("exercise/\($0)") },
                onOpenMeasurements: { navigate("measurements/\($0)") },
                onOpenLabs: { navigate("labs/\($0)") },
                onOpenHub: { navigate(hubRoute($0)) },
                // The list route is the bare `hubs` and scopes to the header person.
                onOpenHubs: { id in
                    ActivePerson.shared.memberId = id
                    goTop(Dest.Hubs.route)
                },
                onOpenAllergies: { navigate("allergies/\($0)") },
                onOpenGrowth: { navigate("growth/\($0)") },
                onOpenAssistant: { id in
                    let ask = "Give me a health summary"
                        .addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
                    navigate("assistant?member=\(id)&ask=\(ask)")
                }
            )
        case "calendar":
            CalendarScreen(
                repo: vm.repo,
                session: session,
                preselectMemberId: query["member"],
                initialEventId: args.first,
                onInitialEventResolved: { event in
                    if let resolved = calendarRouteResolvingEvent(
                        currentRoute: route,
                        eventId: event.id,
                        memberId: event.member_id
                    ) {
                        goTop(resolved)
                    }
                },
                onOpenReminders: { navigate("reminders") },
                onChanged: notifChanged, unlocked: !vm.locked
            )
        case "reminders":
            RemindersScreen(repo: vm.repo, session: session, onChanged: notifChanged,
                onOpenCalendar: { navigate(memberScopedRoute(Dest.Calendar.route, memberId: $0, queryKey: "member")) }, onOpenRegimen: { navigate("medications/\($0)") }, unlocked: !vm.locked)
        case "assistant":
            AssistantScreen(
                repo: vm.repo,
                session: session,
                onOpenDocument: { navigate("document/\($0)") },
                initialMemberId: query["member"],
                initialAsk: query["ask"]
            )
        case "measurements":
            // TWIN: Android ui/AppRoot.kt measurements consumes metric with or without a member.
            MeasurementsScreen(
                vm: vm,
                session: session,
                preselectMemberId: args.first,
                preselectMetric: query["metric"],
                onOpenData: { navigate(Dest.MeasurementData.route) },
                onNavigate: { navigate($0) }
            )
        case "measurement-data":
            MeasurementDataScreen(vm: vm, session: session, onBack: { dismiss() })
        case "assessments":
            RequireFlag("assessments", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
            AssessmentsScreen(
                repo: vm.repo,
                session: session,
                preselectMemberId: args.first,
                initialTakeKey: query["take"],
                onOpenMeasurements: { mid, metric in
                    let encoded = metric.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? metric
                    navigate("measurements/\(mid)?metric=\(encoded)")
                }
            )
            .id("\(session.me.id)|\(session.activeFamilyId)|\(args.first ?? "")|\(query["take"] ?? "")|\(assessmentRequestGeneration)")
            }
        case "episodes":
            EpisodesScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
        case "screening":
            RequireFlag("screening", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                ScreeningScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
            }
        case "condition":
            // Existing deep links (record rows, check-in reminders) name a condition RECORD; its hub
            // is resolved server-side now. This route only redirects,
            // replacing itself (goTop) so Back doesn't bounce into it again.
            RequireFlag("condition_hubs", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                ConditionHubRedirect(
                    repo: vm.repo,
                    session: session,
                    recordId: args.first ?? "",
                    onResolved: { goTop(hubRoute($0, checkin: query["do"] == "checkin")) }
                )
            }
        case "hubs":
            // `hubs` = the person's list; `hubs/{hubId}` = one hub (a UUID or a percent-encoded
            // virtual `r:<record>:<n>` id — never a condition key).
            RequireFlag("condition_hubs", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                if let raw = args.first {
                    let hubId = raw.removingPercentEncoding ?? raw
                    HubScreen(
                        repo: vm.repo,
                        session: session,
                        hubId: hubId,
                        openCheckin: query["do"] == "checkin",
                        // Saving a virtual hub creates its row: swap the route to the new id in place.
                        onHubIdChanged: { goTop(hubRoute($0)) },
                        onBack: { goTop(Dest.Hubs.route) },
                        nav: HubNav(
                            onOpenDocument: { navigate("document/\($0)") },
                            onOpenMedications: { navigate("medications/\($0)") },
                            onOpenEpisodes: { navigate("episodes/\($0)") },
                            onOpenAssessments: { navigate("assessments/\($0)") },
                            onOpenLabs: { navigate("labs/\($0)") }
                        )
                    )
                    .id("\(session.me.id)|\(session.activeFamilyId)|\(hubId)")
                } else {
                    HubsScreen(
                        repo: vm.repo,
                        session: session,
                        onOpenHub: { navigate(hubRoute($0)) },
                        onMarkOnboarding: { vm.markOnboarding($0, $1) }
                    )
                    .id("\(session.me.id)|\(session.activeFamilyId)")
                }
            }
        case "sleep":
            SleepScreen(
                repo: vm.repo,
                session: session,
                preselectMemberId: args.first,
                openLogger: query["log"] == "true"
            )
        case "cycle":
            RequireFlag(args.dropFirst().first == "intimacy" ? "intimacy_log" : "cycle",
                session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) },
                onManageFeatures: { goTop("settings?panel=features") }) {
                CycleScreen(vm: vm, session: session, preselectMemberId: args.first,
                    intimacyOnly: args.dropFirst().first == "intimacy")
            }
        case "intimacy":
            // The Intimacy page: gated by `intimacy_log` alone. The old `cycle/<id>/intimacy` route above
            // renders the same list, so a saved link still works.
            RequireFlag("intimacy_log", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) },
                onManageFeatures: { goTop("settings?panel=features") }) {
                CycleScreen(vm: vm, session: session, preselectMemberId: args.first, intimacyOnly: true)
            }
        case "pregnancy":
            PregnancyScreen(
                repo: vm.repo,
                session: session,
                preselectMemberId: args.first,
                onOpenMeasurements: { navigate("measurements/\($0)") }
            )
        case "newborn":
            NewbornScreen(repo: vm.repo, session: session)
        case "labs":
            RequireFlag("labs", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                LabsScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
            }
        case "immunizations":
            ImmunizationsScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
        case "journal":
            JournalScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
        case "travel":
            RequireFlag("travel", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                TravelScreen(repo: vm.repo, session: session, preselectMemberId: args.first, onOpenRegimen: openRegimenItem)
            }
        case "growth":
            GrowthScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
        case "medical-history":
            MedicalHistoryScreen(vm: vm, session: session, preselectMemberId: args.first,
                onOpenConditionHub: { navigate(hubRoute($0)) },
                onOpenAllergies: { navigate("allergies/\($0)") })
        case "nutrition":
            NutritionScreen(vm: vm, session: session, preselectMemberId: args.first)
        case "exercise":
            // Exercise nav-hub sub-pages (one activity family each): a known view name
            // is a sub-page; anything else is the exercise/{memberId} deep-link.
            if let sub = args.first, ["strength", "cardio", "classes", "sport"].contains(sub) {
                ExerciseScreen(repo: vm.repo, session: session, view: sub)
            } else {
                ExerciseScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
            }
        case "supplements":
            RequireFlag("supplements", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                SupplementsScreen(vm: vm, session: session, preselectMemberId: args.first?.removingPercentEncoding, preselectItemId: regimenItem, onOpenItem: openRegimenItem)
            }
        case "medications":
            RequireFlag("medications", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                SupplementsScreen(vm: vm, session: session, kind: "medication", preselectMemberId: args.first?.removingPercentEncoding, preselectItemId: regimenItem, onOpenTreatments: { goTop(Dest.Treatments.route) }, onOpenItem: openRegimenItem)
            }
        case "careteam":
            CareTeamScreen(repo: vm.repo, session: session)
        case "insurance":
            RequireFlag("insurance", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                InsuranceScreen(repo: vm.repo, session: session, onOpenDocument: { navigate("document/\($0)") })
            }
        case "genetics":
            RequireFlag("genetics", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                GeneticsScreen(repo: vm.repo, session: session)
            }
        case "treatments":
            RequireFlag("treatments", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                TreatmentScreen(repo: vm.repo, session: session)
            }
        case "dataquality":
            DataQualityScreen(
                repo: vm.repo,
                session: session,
                onOpenPerson: { navigate("person/\($0)") },
                onOpenDocuments: { goTop(Dest.Documents.route) },
                onOpenCalendar: { goTop(Dest.Calendar.route) }
            )
        case "yearreview":
            RequireFlag("year_review", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                YearReviewScreen(repo: vm.repo, session: session)
            }
        case "integrations":
            IntegrationsScreen(
                vm: vm, session: session,
                onOpenImportData: { goTop(Dest.ImportData.route) }
            )
        case "import-data":
            // A measurement page's import link names the person and series (context only).
            ImportDataScreen(vm: vm, session: session, preselectMemberId: query["member"], preselectMetric: query["metric"])
        case "your-data":
            DataExportScreen(
                vm: vm, session: session,
                onFamilyErased: { goTop(Dest.Home.route) },
                onOpenSupport: session.flag("support") ? { navigate(Dest.Support.route) } : nil,
                onOpenImport: { navigate(Dest.ImportData.route) },
                onOpenIntegrations: { navigate(Dest.Integrations.route) }
            )
        case "reports":
            ReportsScreen(vm: vm, session: session)
                .id("\(session.me.id)|\(session.activeFamilyId)")
        case "users":
            UsersScreen(
                repo: vm.repo,
                session: session,
                onOpenPerson: { navigate("person/\($0)") },
                onOpenHelp: { navigate(Dest.Help.route) },
                onOpenPlan: { navigate(Dest.PlanLimits.route) },
                onOpenSecurity: { navigate(Dest.Security.route) }
            )
            .id("\(session.me.id)|\(session.activeFamilyId)")
        case "extract":
            RequireFlag("documents", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                ParseDocumentScreen(repo: vm.repo, session: session, currentSession: { vm.currentFeatureSession() }, preselectDocumentId: args.first)
            }
        case "log":
            LogMeasurementScreen(
                repo: vm.repo,
                session: session,
                eventId: args.first ?? "",
                onDone: { dismiss() }
            )
        case "documents":
            RequireFlag("documents", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                DocumentsScreen(
                    vm: vm,
                    session: session,
                    preselectMemberId: query["member"],
                    onOpenCollection: { navigate("collection/\($0)") },
                    onOpenExtract: { navigate("extract") },
                    onOpenDocument: { navigate("document/\($0)") },
                    onOpenInbox: { navigate("inbox") }
                )
            }
        case "record":
            // A linked record's canonical read detail — every role, no hub flag.
            // Twin: Android "record/{recordId}" (linkedDocumentRecordRoute).
            RecordDetailScreen(
                repo: vm.repo,
                session: session,
                recordId: args.first ?? "",
                onOpenDocument: { navigate("document/\($0)") },
                onOpenCollection: { navigate("collection/\($0)") }
            )
        case "collection":
            RequireFlag("documents", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                CollectionDetailScreen(
                    repo: vm.repo,
                    session: session,
                    collectionId: args.first ?? "",
                    onBack: { dismiss() },
                    onOpenLinkedRecord: { navigate("record/\($0.id)") }
                )
            }
        case "document":
            RequireFlag("documents", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                DocumentDetailScreen(
                    repo: vm.repo,
                    session: session,
                    documentId: args.first ?? "",
                    onBack: { dismiss() },
                    onOpenLinkedRecord: { navigate("record/\($0.id)") }
                )
            }
        case "inbox":
            // Authenticated, owned history remains reachable when receiving is off.
            if let itemId = args.first {
                InboxItemScreen(repo: vm.repo, session: session, itemId: itemId, onDone: { dismiss() })
            } else {
                InboxScreen(repo: vm.repo, session: session,
                            onOpenItem: { navigate("inbox/\($0)") },
                            onOpenHelp: { navigate(Dest.Help.route) })
            }
        case "history":
            // `history/person/<relative>?subject=<subject>` inspects a relative from a family
            // history. Base "history" is not a member-scoped route, so MainShell never adopts it as
            // the global selection. Twin: Android FAMILY_HISTORY_PERSON_ROUTE.
            if args.first == "person", let relative = args.dropFirst().first {
                PersonScreen(
                    vm: vm,
                    session: session,
                    memberId: relative.removingPercentEncoding ?? relative,
                    onBack: { dismiss() },
                    onOpenCollection: { navigate("collection/\($0)") },
                    onOpenConnections: { navigate("connections") },
                    onOpenSleep: { navigate("sleep/\($0)") },
                    onOpenCycle: { navigate("cycle/\($0)") },
                    onOpenNutrition: { navigate("nutrition/\($0)") },
                    onOpenExercise: { navigate("exercise/\($0)") },
                    onOpenMeasurements: { navigate("measurements/\($0)") },
                    onOpenLabs: { navigate("labs/\($0)") },
                    onOpenHub: { navigate(hubRoute($0)) },
                    onOpenAllergies: { navigate("allergies/\($0)") },
                    onOpenGrowth: { navigate("growth/\($0)") },
                    historySubjectId: query["subject"].flatMap { $0.isEmpty ? nil : $0 } ?? session.selfMemberId
                )
            } else {
                RequireFlag("family_history", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                    FamilyHistoryEntryRoute(repo: vm.repo, session: session,
                        onOpenRelative: { relative, subject in navigate(familyHistoryPersonRoute(relative, subjectId: subject)) })
                }
            }
        case "allergies":
            AllergiesScreen(repo: vm.repo, session: session, preselectMemberId: args.first)
        case "connections":
            ConnectionsScreen(repo: vm.repo, session: session)
        case "sharing":
            SharingScreen(repo: vm.repo, session: session,
                          onOpenPerson: { navigate("person/\($0)") },
                          onOpenHelp: { navigate(Dest.Help.route) },
                          onOpenSecurity: { navigate(Dest.Security.route) })
        case "notifications":
            NotificationsScreen(
                repo: vm.repo,
                session: session,
                onChanged: notifChanged,
                onNavigate: { navigate($0) }
            )
        case "plan":
            PlanLimitsScreen(vm: vm, session: session, onOpenSupport: session.flag("support") ? { navigate(Dest.Support.route) } : nil)
                .id("\(session.me.id)|\(session.activeFamilyId)")
        case "settings":
            SettingsScreen(
                vm: vm,
                session: session,
                onOpenSecurity: { navigate(Dest.Security.route) },
                onOpenApiKeys: { navigate(Dest.ApiKeys.route) },
                onOpenAiAssistants: { navigate(Dest.AiAssistants.route) },
                onOpenData: { navigate(Dest.DataExport.route) },
                onOpenHelp: { navigate(Dest.Help.route) },
                onOpenPlan: { navigate(Dest.PlanLimits.route) },
                onOpenSupport: session.flag("support") ? { navigate(Dest.Support.route) } : nil,
                onOpenInbox: { navigate("inbox") },
                onNavigate: navigate,
                onReplaySetup: { goTop(Dest.Home.route) },
                initialPanel: query["panel"]
            ).id(vm.settingsOwnerKey(family: true))
        case "security":
            SecurityScreen(
                vm: vm,
                session: session,
                onOpenData: { navigate(Dest.DataExport.route) },
                onOpenHelp: { navigate(Dest.Help.route) }
            )
        case "ai-assistants":
            // The help article stays visible with the feature off (no flagByRoute entry), like web.
            RequireFlag("mcp_connector", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                AiAssistantsScreen(repo: vm.repo, session: session, onOpenHelp: { navigate(Dest.Help.route) })
            }
        case "api-keys":
            ApiKeysScreen(vm: vm, session: session)
                .id("\(session.me.id)|\(session.activeFamilyId)")
        case "audit":
            AuditScreen(repo: vm.repo, session: session)
        case "help":
            HelpScreen(
                onNavigate: { goTop($0) },
                onVote: { slug, helpful in
                    Task {
                        _ = try? await vm.repo.api.voteHelpArticle(HelpVoteCreate(article_slug: slug, helpful: helpful))
                    }
                },
                // Hide articles ABOUT features this deployment doesn't ship, so help can't
                // advertise a page whose route bounces the reader home.
                //
                // Deliberately the RAW operator flag, not session.flag(): a page the user
                // decluttered still deserves its article — following the link lands on
                // FeatureOffPage, which offers to restore it. Only an operator switch means
                // "not in this build". Twin: web HelpCenter.tsx, Android ui/AppRoot.kt.
                isRouteEnabled: { route in
                    // Receiving can be off while existing Inbox data and sender revocation remain available.
                    if route == "inbox" { return true }
                    guard let flag = flagByRoute[route] else { return true }
                    return session.operatorFlag(flag)
                },
                // Votes go to the operators of a hosted service. Twin: web HelpCenter.tsx.
                showVotes: session.operatorFlag("feedback")
            )
        case "support":
            // A deep link, notification tap or restored route reaches here too, so the page is
            // gated like the nav entry (Android gates every route through its flag in appComposable).
            RequireFlag("support", session: session, vm: vm, onRedirect: { goTop(Dest.Me.route) }, onManageFeatures: { goTop("settings?panel=features") }) {
                if let ticketId = args.first {
                    SupportTicketScreen(repo: vm.repo, session: session, ticketId: ticketId)
                } else {
                    SupportScreen(repo: vm.repo, session: session, onOpenTicket: { navigate("support/\($0)") })
                }
            }
        default:
            // Unknown route (e.g. a stale deep link) — show a safe empty state rather
            // than crashing (mirrors the Android runCatching around navigate()).
            ContentUnavailableView("Page not found", systemImage: "questionmark.circle")
        }
    }
}

/// Route guard: render a destination only when its feature flag is on — so a switched-off
/// feature is unreachable by a stale pushed route or a restored navigation stack, not merely
/// hidden from the menu.
///
/// The two ways a feature can be off get different treatment, on purpose:
///
/// - **Operator switched it off** → redirect home, silently. A feature the operator has
///   disabled is meant to look ABSENT (the backend 404s rather than 403s it — `app/deps.py`
///   `require_flag`), so an explanatory panel naming it would advertise a feature this
///   deployment doesn't ship.
/// - **The user hid it themselves** (Settings → Menu features) → `FeatureOffPage`, which names
///   the page and offers one tap to restore it. A silent bounce for a preference the user set
///   and can undo is just confusing.
///
/// Twin: web `RequireFlag` (lib/featureFlags.tsx), Android `NavGraphBuilder.appComposable`
/// (ui/AppRoot.kt); all share operatorFlagValue for fail-closed flags.
struct RequireFlag<Content: View>: View {
    let flag: String
    let session: Session
    let vm: MainViewModel
    /// Where an operator-disabled feature bounces to — `goTop` swaps the root route so back
    /// never returns through the redirect (same idiom as the People solo-declutter redirect).
    let onRedirect: () -> Void
    let onManageFeatures: () -> Void
    @ViewBuilder let content: Content

    @State private var saving = false
    @State private var restoreError: String?

    init(
        _ flag: String,
        session: Session,
        vm: MainViewModel,
        onRedirect: @escaping () -> Void,
        onManageFeatures: @escaping () -> Void,
        @ViewBuilder content: () -> Content
    ) {
        self.flag = flag
        self.session = session
        self.vm = vm
        self.onRedirect = onRedirect
        self.onManageFeatures = onManageFeatures
        self.content = content()
    }

    var body: some View {
        // Each gate composes no quick-add consumer: a routed quick add waiting for this page
        // expires and the gate's heading takes focus (`focusDestinationGate`).
        if session.flagResolution == .pending {
            ScreenColumn("Checking page availability") { CenteredLoader() }
                .focusDestinationGate()
        } else if session.flagResolution == .error {
            ScreenColumn("Page availability") {
                MutedText("Couldn't check which pages are available. Try again.")
                Button("Try again") { vm.reloadSession() }
            }
            .focusDestinationGate()
        } else if session.operatorFlag(flag) {
            if session.me.hidden_features.contains(flag) {
                FeatureOffPage(
                    flag: flag,
                    saving: saving,
                    error: restoreError,
                    onRestore: restore,
                    onManageFeatures: onManageFeatures
                )
                .focusDestinationGate()
            } else {
                content
            }
        } else {
            Color.clear.onAppear { onRedirect() }
        }
    }

    /// The one write that restores the page — the SAME PATCH /me the Settings → Menu features
    /// toggle uses (Screens/SettingsScreen.swift).
    @MainActor
    private func restore() {
        saving = true
        restoreError = nil
        Task {
            do {
                _ = try await vm.setFeatureVisibility(flag, visible: true)
                saving = false
            } catch {
                saving = false
                let registryLabel = HIDEABLE_FEATURES.first { $0.key == flag }?.label ?? "this feature"
                let label = flag == "cycle" ? "Cycle" : registryLabel
                restoreError = "Couldn’t turn \(label) on. Try again."
            }
        }
    }
}

/// Split "base/arg1/arg2?k=v&k2=v2" into (base, path args, query map) — the
/// counterpart of the Android NavHost route patterns.
func parseRoute(_ route: String) -> (base: String, args: [String], query: [String: String]) {
    let parts = route.split(separator: "?", maxSplits: 1)
    let pathPart = String(parts.first ?? "")
    var query: [String: String] = [:]
    if parts.count > 1 {
        for pair in parts[1].split(separator: "&") {
            let kv = pair.split(separator: "=", maxSplits: 1)
            guard let key = kv.first else { continue }
            let raw = kv.count > 1 ? String(kv[1]) : ""
            query[String(key)] = raw.removingPercentEncoding ?? raw
        }
    }
    var segments = pathPart.split(separator: "/").map(String.init)
    let base = segments.isEmpty ? pathPart : segments.removeFirst()
    return (base, segments, query)
}

/// Build an explicit member-scoped destination instead of letting a screen fall back to the
/// persisted `ActivePerson`. Most screens use `base/<memberId>`; callers pass `queryKey` for
/// query-scoped routes such as Calendar and Documents.
func memberScopedRoute(_ base: String, memberId: String?, queryKey: String? = nil) -> String {
    guard let memberId, !memberId.isEmpty else { return base }
    if let queryKey { return "\(base)?\(queryKey)=\(memberId)" }
    return "\(base)/\(memberId)"
}

func calendarEventRoute(eventId: String, memberId: String?) -> String {
    memberScopedRoute("calendar/\(eventId)", memberId: memberId, queryKey: "member")
}

/// Canonicalize an exact-event route to the owner returned by the events API. Search results can
/// carry a missing/stale member id; the fetched event is authoritative.
func calendarRouteResolvingEvent(
    currentRoute: String,
    eventId: String,
    memberId: String
) -> String? {
    let resolved = calendarEventRoute(eventId: eventId, memberId: memberId)
    return resolved == currentRoute ? nil : resolved
}

// Twins: Android PersonNavigation.kt / web lib/linkedItem.ts.
func regimenSearchRoute(_ kind: String, _ memberId: String, _ itemId: String) -> String? {
    let page: String
    switch kind { case "medication": page = "medications"; case "supplement": page = "supplements"; default: return nil }
    let safe = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
    guard let member = memberId.addingPercentEncoding(withAllowedCharacters: safe),
          let item = itemId.addingPercentEncoding(withAllowedCharacters: safe) else { return nil }
    return "\(page)/\(member)?item=\(item)"
}

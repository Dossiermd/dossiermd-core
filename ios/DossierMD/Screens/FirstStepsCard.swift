import SwiftUI

// TWIN: web components/home/FirstStepsCard.tsx ↔ Android ui/FirstSteps.kt.

private let STEP_ICONS: [String: String] = [
    "medication": "pills",
    "lab": "testtube.2",
    "person": "person.2",
    "document": "doc.text",
    "device": "arrow.triangle.2.circlepath",
    "reading": "waveform.path.ecg",
]

/// Sources a person types in themselves; anything else came from a device or a file.
private let TYPED_SOURCES: Set<String> = ["manual", "home_test", "voice"]

func stepContext(_ session: Session) -> StepContext {
    StepContext(
        canManage: session.canManage,
        soloMembers: soloMembers(session.usage),
        medicationsEnabled: session.flag("medications"),
        labsEnabled: session.flag("labs"),
        documentsEnabled: session.flag("documents")
    )
}

/// Setup put the list on Me and nobody has hidden it.
func firstStepsWanted(_ session: Session) -> Bool {
    canEdit(session) && session.flagResolution == .resolved && session.onboarding[FIRST_STEPS_KEY] == "done"
}

/// The page that holds the app's own form for a step, and the key that opens the form there.
func firstStepRoute(_ step: String, selfId: String?) -> (route: String, key: String?) {
    switch step {
    case "medication": return (memberScopedRoute(Dest.Medications.route, memberId: selfId), "medication")
    case "lab": return (memberScopedRoute(Dest.Labs.route, memberId: selfId), "lab")
    case "person": return (Dest.People.route, "person")
    case "document": return (Dest.Documents.route, "document")
    case "reading": return (memberScopedRoute(Dest.Measurements.route, memberId: selfId), "measurement")
    default: return (Dest.Integrations.route, nil)
    }
}

/// The steps this account has already done. It asks the server only: the copy saved on the phone can be
/// empty or behind, and one failed read fails the whole answer.
func doneFirstSteps(_ api: ApiService, _ session: Session) async throws -> Set<String> {
    let fid = session.activeFamilyId
    let ctx = stepContext(session)
    var done: Set<String> = []
    if try await api.members(fid).count > 1 { done.insert("person") }
    if ctx.medicationsEnabled, try await !api.supplements(fid, includeInactive: true, kind: "medication").isEmpty {
        done.insert("medication")
    }
    if ctx.labsEnabled, try await !api.labPanels(fid, limit: 1).items.isEmpty { done.insert("lab") }
    if ctx.documentsEnabled, try await !api.documents(fid, limit: 1).isEmpty { done.insert("document") }
    let readings = try await api.measurements(fid, limit: 50)
    if !readings.isEmpty { done.insert("reading") }
    if readings.contains(where: { $0.source_id != nil && !TYPED_SOURCES.contains($0.source) }) { done.insert("device") }
    // A private entry this phone can't open is left out of the answer, but the account holds it.
    for (step, resource) in [("medication", "supplements"), ("lab", "lab-panels"), ("document", "documents")] {
        if await PrivateOmitted.shared.has([resource], nil) { done.insert(step) }
    }
    return done
}

/// The things to try first, from the goals picked in setup. A step leaves the list once the account holds
/// one (`done`), and the card goes with the last.
struct FirstStepsCard: View {
    let session: Session
    let done: Set<String>
    let onStep: (String) -> Void
    let onHide: () -> Void

    var body: some View {
        let steps = firstStepKeys(session.me.goals, stepContext(session))
        let open = steps.filter { !done.contains($0) }
        if !open.isEmpty {
            SectionCard("Good first steps", action: { MutedText("\(steps.count - open.count) of \(steps.count) done") }) {
                MutedText("Picked from what you told us. Do them in any order.")
                ForEach(open, id: \.self) { key in
                    if let copy = FIRST_STEP_COPY[key] {
                        RowItem(title: copy.title, subtitle: copy.blurb, onClick: { onStep(key) }, leading: {
                            Image(systemName: STEP_ICONS[key] ?? "circle")
                                .foregroundStyle(Color.brandPrimary)
                                .frame(width: 24)
                                .accessibilityHidden(true)
                        })
                    }
                }
                Button("Hide this list", action: onHide)
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
        }
    }
}

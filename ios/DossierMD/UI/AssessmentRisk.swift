import SwiftUI

/// The risk surface for a completed (or in-progress) assessment.
///
/// Two things live here because they only ever appear together:
///
/// - `AssessmentFlagCallout` — the item-level rules this take tripped. Bands answer "how bad
///   is the total"; some items matter on their own. PHQ-9 item 9 and EPDS item 10 (self-harm)
///   are the standard examples, and before this existed answering PHQ-9 q9 "Nearly every day"
///   and nothing else showed a green "Minimal depression" badge with no advice at all.
/// - `CrisisResources` — where to actually get help. The band text used to say "contact a
///   crisis line" while the product provided no number, link or component anywhere. We never
///   ship that instruction without the means again.
///
/// TWIN: web `components/AssessmentRisk.tsx`, Android `ui/AssessmentsScreen.kt`
/// (`AssessmentFlagCallout`). The trigger rule (`needsCrisisResources`) is shared.

/// What VoiceOver hears when an answer brings up a warning or, once every question is answered,
/// the band's advice. Empty when neither is on screen.
func riskAnnouncement(
    fired: [QuestionnaireItemFlagOut], bandSeverity: String?, category: String?, advice: String?
) -> String {
    var parts = fired.map { "\($0.label). \($0.advice)" }
    // A crisis answer already shows where to get help beside itself.
    if !fired.contains(where: \.crisis),
       needsCrisisResources(anyCrisisFlag: false, bandSeverity: bandSeverity, category: category) {
        parts.append("Where to get help.")
    }
    if let advice { parts.append(advice) }
    return parts.joined(separator: " ")
}

struct CrisisResources: View {
    let crisis: CrisisResourcesOut?

    var body: some View {
        if let crisis {
            VStack(alignment: .leading, spacing: 6) {
                Text("Where to get help").fontWeight(.semibold)
                ForEach(crisis.lines, id: \.number) { line in
                    // `tel:` needs the bare digits — "116 123" must dial, not 404.
                    if let url = URL(string: "tel:\(line.number.filter { $0.isNumber || $0 == "+" })") {
                        Link(destination: url) {
                            Text("\(line.number) · \(line.name)").fontWeight(.semibold)
                        }
                    } else {
                        Text("\(line.number) · \(line.name)").fontWeight(.semibold)
                    }
                    if let sms = line.sms { MutedText(sms) }
                }
                if let safe = safeAuthorizeUrl(crisis.fallback_url), let url = URL(string: safe) {
                    Link("Find a helpline near you", destination: url)
                }
                MutedText(crisis.emergency_hint)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.red.opacity(0.4)))
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Where to get help")
        }
    }
}

struct AssessmentFlagCallout: View {
    /// (question_id, label, advice) — a tuple so the same view serves catalog item flags
    /// (live preview) and a stored assessment's flags without a shared protocol.
    let flags: [(String, String, String)]
    let anyCrisis: Bool
    let bandSeverity: String?
    let category: String?
    /// The severe band's own advice (`severeAdvice`). A form shows it separately.
    var advice: String? = nil
    let crisis: CrisisResourcesOut?

    var body: some View {
        let showCrisis = needsCrisisResources(
            anyCrisisFlag: anyCrisis, bandSeverity: bandSeverity, category: category)
        if !flags.isEmpty || advice != nil || showCrisis {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(flags, id: \.0) { _, label, advice in
                    Text(label).fontWeight(.semibold)
                    // Body size, full contrast. This is the most important text on screen.
                    Text(advice)
                }
                if let advice { Text(advice) }
                if showCrisis { CrisisResources(crisis: crisis) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.red.opacity(0.4)))
        }
    }
}

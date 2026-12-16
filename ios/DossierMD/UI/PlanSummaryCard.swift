import SwiftUI

// Twins: web/src/components/PlanSummaryCard.tsx ↔ Android ui/PlanSummaryCard.kt.
// Billing failure/refresh state: UI/PlanRead.swift ↔ Android ui/PlanRead.kt.
func planSummaryTitle(_ usage: UsageOut) -> String {
    guard let summary = usage.plan_summary, ["early_access", "self_hosted", "billing"].contains(summary.mode ?? "") else { return "Plan details unavailable" }
    return summary.display_name
}
/// Whether this server sells plans: `GET /families/{id}/usage` says `billing_enabled`
/// and its summary is in "billing" mode. A server without the billing module, and one with
/// billing switched off, report false. Then no plan status, payment, plan-support, upgrade,
/// manage, referral, promo or gift entry point shows, and no `/billing` route is called (each
/// answers 404). The usage, seats and feature rows are not billing and stay.
/// Twin: Android ui/PlanSummaryCard.kt, same name and vectors (BillingEntryPointsTests ↔
/// BillingEntryPointsTest.kt).
func showsBillingEntryPoints(_ usage: UsageOut?) -> Bool {
    usage?.billing_enabled == true && usage?.plan_summary?.mode == "billing"
}
func planCanUpgrade(_ usage: UsageOut) -> Bool {
    showsBillingEntryPoints(usage) && usage.plan_summary?.upgrade_available == true
}
func planCanManage(_ usage: UsageOut) -> Bool {
    showsBillingEntryPoints(usage) && usage.plan_summary?.manage_available == true
}
func planBillingDate(_ iso: String?) -> String? {
    guard let iso, !iso.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
    return isoMillis(iso).map { fmtDay($0) }
}
func planStatusRow(_ u: UsageOut) -> String? {
    guard showsBillingEntryPoints(u) else { return nil }
    switch u.plan_status {
    case "trialing": return planBillingDate(u.trial_ends_at).map { "Trial — ends \($0)" } ?? "Trial"
    case "active":
        if u.cancel_at_period_end == true { return planBillingDate(u.current_period_end).map { "Ends \($0)" } }
        return planBillingDate(u.current_period_end).map { "Renews \($0)" }
    case "past_due", "unpaid": return "Payment issue"
    case "canceled": return "Subscription ended — on the free plan"
    default: return nil
    }
}

struct PlanSummaryCard: View {
    let usage: LoadState<UsageOut>
    var onRetry: () -> Void
    var onOpenSupport: (() -> Void)? = nil
    @ObservedObject var planRead: PlanRead

    var body: some View {
        SectionCard("Your plan") {
            switch usage {
            case .loading: MutedText("Loading usage…")
            case .failed:
                MutedText("Couldn't load usage.")
                Button("Retry usage", action: onRetry).buttonStyle(.bordered)
            case .loaded(let u):
                let missing = planRead.billingMissing && u.plan_summary?.mode == "billing"
                if planRead.usageRefreshFailed {
                    MutedText("Couldn't refresh plan and limits. Showing the last known usage.")
                    Button("Retry usage", action: onRetry).buttonStyle(.bordered).disabled(planRead.loading)
                }
                Text(missing ? "Plan details unavailable" : planSummaryTitle(u)).font(.headline)
                if !missing, let status = planStatusRow(u) { MutedText(status) }
                if planRead.billingFailed && showsBillingEntryPoints(u) {
                    if !missing { MutedText("Couldn't load payment details.") }
                    Button("Retry payment details", action: onRetry).buttonStyle(.bordered).disabled(planRead.loading)
                }
                MutedText("People: \(u.members_used)\(u.member_seats.map { " / \($0)" } ?? " (unlimited)")")
                MutedText("Users: \(u.users_used)\(u.user_seats.map { " / \($0)" } ?? " (unlimited)")")
                MutedText("Storage: \(formatBytes(Int64(u.storage_used_bytes)))" + (u.storage_quota_bytes.map { " / \(formatBytes(Int64($0)))" } ?? " (unlimited)"))
                if !missing, let summary = u.plan_summary, ["early_access", "self_hosted", "billing"].contains(summary.mode ?? "") {
                    if !summary.included_features.isEmpty || !summary.excluded_features.isEmpty {
                        Text("Feature highlights").font(.headline)
                        if !summary.included_features.isEmpty {
                            Text("Included").font(.subheadline)
                            ForEach(summary.included_features, id: \.key) { MutedText($0.label) }
                        }
                        if !summary.excluded_features.isEmpty {
                            Text("Not included or unavailable").font(.subheadline)
                            ForEach(summary.excluded_features, id: \.key) { MutedText($0.label) }
                        }
                    }
                    if showsBillingEntryPoints(u) {
                        MutedText("Contact support for plan help.")
                        if let onOpenSupport { Button("Contact support", action: onOpenSupport).buttonStyle(.bordered) }
                    }
                }
            }
            MutedText("Backup and export are available on every plan.")
        }
    }
}

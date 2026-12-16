import SwiftUI

// Twins: Android ui/PlanRead.kt ↔ web components/PlanSummaryCard.tsx usePlanQueries.
// Keep typed billing errors here, before LoadState turns them into display strings.
// A retry is not recovery: retain the failure until billing succeeds or no longer applies.
@MainActor final class PlanRead: ObservableObject {
    @Published private(set) var usage: LoadState<UsageOut> = .loading
    @Published private(set) var usageRefreshFailed = false
    @Published private(set) var billing: BillingStatusOut?
    @Published private(set) var billingMissing = false
    @Published private(set) var billingFailed = false
    @Published private(set) var loading = false
    @Published private(set) var owner: String?

    private var usageRevision = 0

    // The family writer has already checked a fresh raw usage receipt for this owner.
    func publishConfirmedUsage(_ confirmed: UsageOut, owner scope: String) {
        guard owner == scope else { return }
        usageRevision += 1
        usage = .loaded(confirmed)
        usageRefreshFailed = false
    }

    func refresh(_ repo: DossierMDRepository, _ session: Session) async {
        let scope = planReadOwner(repo, session)
        if owner != scope {
            usage = .loading
            usageRefreshFailed = false
            billingMissing = false
            billingFailed = false
            owner = scope
        }
        loading = true
        billing = nil
        defer { if !Task.isCancelled { loading = false } }
        guard await readUsage(repo, session.activeFamilyId) else { return }
        billingMissing = false
        guard let u = usage.value, showsBillingEntryPoints(u), !session.me.is_demo else {
            billingFailed = false
            return
        }
        let result = await LoadState<Result<BillingStatusOut, Error>>.bounded {
            do { return .success(try await repo.api.billingStatus(session.activeFamilyId)) }
            catch { return .failure(error) }
        }
        guard let result else { return }
        switch result {
        case .loaded(.success(let value)):
            billing = value
            billingFailed = false
        case .loaded(.failure(let error)):
            billingFailed = true
            if (error as? ApiError)?.status == 404 {
                billingMissing = true
                // One automatic refresh only; unchanged usage must not start a read loop.
                _ = await readUsage(repo, session.activeFamilyId)
            }
        case .failed: billingFailed = true
        case .loading: break
        }
    }

    private func readUsage(_ repo: DossierMDRepository, _ familyId: String) async -> Bool {
        let revision = usageRevision, scope = owner
        guard let result = await LoadState<UsageOut>.bounded({ try await repo.api.usage(familyId) }) else { return false }
        guard owner == scope else { return false }
        guard revision == usageRevision else { return usage.value != nil }
        usageRefreshFailed = result.error != nil && usage.value != nil
        if !usageRefreshFailed { usage = result }
        return result.value != nil
    }
}

// Android rememberPlanRead keys the same state on repository, user, family, role and demo.
func planReadOwner(_ repo: DossierMDRepository, _ session: Session) -> String {
    "\(ObjectIdentifier(repo))|\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(session.me.is_demo)"
}

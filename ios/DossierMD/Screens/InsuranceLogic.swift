import Foundation

// =============================================================================
// Shared insurance helpers — labels + the deductible/out-of-pocket tracker math.
// Port of the helper block at the top of android ui/InsuranceScreen.kt.
// TWIN: web `web/src/lib/insurance.ts` (keep the categories, status set, and the
// YTD/deductible computation in sync). Financial totals are computed CLIENT-SIDE
// because amounts are Tier-1 (the server can't sum encrypted values). Asserted by
// DossierMDTests/TwinLogicTests.swift — keep byte-identical across clients.
//
// Kotlin keeps these `internal` in InsuranceScreen.kt; the iOS port splits the
// screen/dialogs/logic into three files, so they live here at internal visibility
// (the "file-local helpers stay private" rule yields to the file split + the tests).
// =============================================================================

let CLAIM_STATUSES = [
    "submitted",
    "in_review",
    "approved",
    "partially_approved",
    "denied",
    "appealed",
    "paid",
    "closed",
]

func claimStatusLabel(_ s: String) -> String {
    switch s {
    case "submitted": return "Submitted"
    case "in_review": return "In review"
    case "approved": return "Approved"
    case "partially_approved": return "Partially approved"
    case "denied": return "Denied"
    case "appealed": return "Appealed"
    case "paid": return "Paid"
    case "closed": return "Closed"
    default: return s
    }
}

/// A UI tone bucket for the status pill: good / warn / bad / neutral.
func claimStatusTone(_ s: String) -> String {
    if s == "paid" || s == "approved" { return "good" }
    if s == "denied" { return "bad" }
    if s == "partially_approved" || s == "appealed" || s == "in_review" { return "warn" }
    return "neutral"
}

let EXPENSE_CATEGORIES = [
    "copay",
    "coinsurance",
    "deductible",
    "prescription",
    "dental",
    "vision",
    "equipment",
    "therapy",
    "hospital",
    "lab",
    "premium",
    "other",
]

func expenseCategoryLabel(_ c: String) -> String {
    switch c {
    case "coinsurance": return "Coinsurance"
    case "copay": return "Copay"
    case "other": return "Other"
    case "lab": return "Lab"
    default:
        guard let first = c.first else { return c }
        return String(first).uppercased() + String(c.dropFirst())
    }
}

let COVERAGE_TYPES = [
    "medical",
    "dental",
    "vision",
    "prescription",
    "travel",
    "life",
    "income",
    "other",
]

func coverageTypeLabel(_ c: String?) -> String {
    guard let c, !c.trimmingCharacters(in: .whitespaces).isEmpty else { return "" }
    guard let first = c.first else { return c }
    return String(first).uppercased() + String(c.dropFirst())
}

/// Format an amount with its currency. A 3-letter ISO code uses locale currency
/// formatting; anything else (a symbol, blank) is prefixed as-is. TWIN: `formatMoney`.
func formatMoney(_ amount: Double?, _ currency: String?) -> String {
    guard let amount else { return "—" }
    let cur = (currency ?? "").trimmingCharacters(in: .whitespaces)
    if cur.count == 3, cur.allSatisfy({ $0.isLetter && $0.isASCII }) {
        let nf = NumberFormatter()
        nf.numberStyle = .currency
        nf.currencyCode = cur.uppercased()
        nf.maximumFractionDigits = 2
        if let s = nf.string(from: NSNumber(value: amount)) { return s }
    }
    let nf = NumberFormatter()
    nf.numberStyle = .decimal
    nf.maximumFractionDigits = 2
    let n = nf.string(from: NSNumber(value: amount)) ?? String(amount)
    return cur.isEmpty ? n : "\(cur)\(n)"
}

/// A field worth a place in a row: nil when it is missing or blank, so it is skipped before it is
/// formatted — never a bare "#" or an empty date. The one trim-to-nil of the Insurance rows,
/// `claimLabel` and the Inbox's picker rows.
func filled(_ s: String?) -> String? {
    s.flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 }
}

/// A claim's own label, as its row on the Insurance page heads it — and the Inbox names it (its
/// picker, an update card's summary): the provider, else "Claim". Twin: Android
/// ui/InsuranceScreen.kt `claimLabel`.
func claimLabel(_ c: InsuranceClaimOut) -> String {
    filled(c.provider) ?? "Claim"
}

/// An expense's own label, as its row on the Insurance page heads it: the amount. Twin: Android
/// ui/InsuranceScreen.kt `expenseLabel`.
func expenseLabel(_ e: MedicalExpenseOut) -> String { formatMoney(e.amount, e.currency) }

/// The claim editor's body as an update sends it — exactly the fields the editor manages
/// (web InsuranceClaimDialog `body()`), a blank as an explicit `.null`, so a field the person emptied
/// clears. Never `description`, `member_id` or `document_id`: the editor doesn't manage them, and a
/// null there would clear them. The Inbox sends its change set (`claimChanges`); the Insurance page's
/// own edit sends it whole, with the person (`pageEditBody`). Twin: android ui/InsuranceScreen.kt `claimUpdateBody`.
func claimUpdateBody(_ c: InsuranceClaimCreate) -> [String: JSONValue] {
    [
        "policy_id": jsonText(c.policy_id),
        "service_date": jsonText(c.service_date),
        "status": jsonText(c.status),
        "provider": jsonText(c.provider),
        "claim_number": jsonText(c.claim_number),
        "billed_amount": jsonNumber(c.billed_amount),
        "allowed_amount": jsonNumber(c.allowed_amount),
        "insurer_paid": jsonNumber(c.insurer_paid),
        "patient_owes": jsonNumber(c.patient_owes),
        "currency": jsonText(c.currency),
        "notes": jsonText(c.notes),
    ]
}

/// `claimUpdateBody` for the expense editor (web MedicalExpenseDialog `body()`). Twin: android
/// ui/InsuranceScreen.kt `expenseUpdateBody`.
func expenseUpdateBody(_ e: MedicalExpenseCreate) -> [String: JSONValue] {
    [
        "policy_id": jsonText(e.policy_id),
        "claim_id": jsonText(e.claim_id),
        "expense_date": jsonText(e.expense_date),
        "category": jsonText(e.category),
        "reimbursable": e.reimbursable.map(JSONValue.bool) ?? .null,
        "amount": jsonNumber(e.amount),
        "currency": jsonText(e.currency),
        "paid_to": jsonText(e.paid_to),
        "reimbursed_amount": jsonNumber(e.reimbursed_amount),
        "notes": jsonText(e.notes),
    ]
}

/// An Insurance page edit's PATCH: the editor's fields and the person it covers (nil = the whole
/// family). `notOffered` names the links whose recorded id the list didn't hold: a long list can be
/// read only in part, so such a link is left out rather than cleared unseen.
/// Twin: Android ui/InsuranceScreen.kt `pageEditBody`; web's dialogs' `submit`.
func pageEditBody(_ fields: [String: JSONValue], memberId: String?, notOffered: Set<String>) -> [String: JSONValue] {
    fields.merging(["member_id": jsonText(memberId)]) { _, person in person }
        .filter { !(notOffered.contains($0.key) && $0.value == .null) }
}

private func jsonText(_ s: String?) -> JSONValue { filled(s).map(JSONValue.string) ?? .null }

private func jsonNumber(_ d: Double?) -> JSONValue { d.map(JSONValue.number) ?? .null }

private func inYear(_ iso: String, _ year: Int) -> Bool {
    String(iso.prefix(4)) == String(year)
}

/// Total out-of-pocket expense amount for a year, optionally scoped to one policy.
func ytdOutOfPocket(_ expenses: [MedicalExpenseOut], _ year: Int, _ policyId: String? = nil) -> Double {
    expenses
        .filter { inYear($0.expense_date, year) && (policyId == nil || $0.policy_id == policyId) }
        .reduce(0.0) { $0 + $1.amount }
}

/// Amount still owed back to the family: reimbursable expenses minus what's been reimbursed.
func reimbursableOwed(_ expenses: [MedicalExpenseOut]) -> Double {
    expenses
        .filter { $0.reimbursable }
        .reduce(0.0) { $0 + max(0.0, $1.amount - ($1.reimbursed_amount ?? 0.0)) }
}

struct PolicyProgress {
    let ytd: Double
    let deductiblePct: Double? // nil when no deductible set
    let oopPct: Double?
}

/// YTD spend attributed to a policy + progress toward its deductible / out-of-pocket max.
func policyProgress(_ policy: InsurancePolicyOut, _ expenses: [MedicalExpenseOut], _ year: Int) -> PolicyProgress {
    let ytd = ytdOutOfPocket(expenses, year, policy.id)
    func clamp(_ v: Double) -> Double { max(0.0, min(1.0, v)) }
    return PolicyProgress(
        ytd: ytd,
        deductiblePct: policy.deductible.flatMap { $0 != 0.0 ? clamp(ytd / $0) : nil },
        oopPct: policy.out_of_pocket_max.flatMap { $0 != 0.0 ? clamp(ytd / $0) : nil }
    )
}

extension MedicalExpenseOut {
    /// Convenience constructor in the field order the twin tests (and the Kotlin
    /// `MedicalExpenseOut(...)` named-argument call sites) use — the memberwise init
    /// requires declaration order, which puts `policy_id` before `expense_date`.
    init(
        id: String,
        expense_date: String,
        category: String,
        amount: Double,
        reimbursable: Bool,
        reimbursed_amount: Double?,
        policy_id: String?
    ) {
        self.init(
            id: id,
            policy_id: policy_id,
            expense_date: expense_date,
            category: category,
            amount: amount,
            reimbursable: reimbursable,
            reimbursed_amount: reimbursed_amount
        )
    }
}

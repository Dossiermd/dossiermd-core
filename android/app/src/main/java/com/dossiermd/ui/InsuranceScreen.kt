package com.dossiermd.ui

import com.dossiermd.data.insurancePolicyHistory
import com.dossiermd.data.insuranceClaimHistory
import com.dossiermd.data.medicalExpenseHistory
import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AttachFile
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.NotificationAdd
import androidx.compose.material.icons.outlined.Payments
import androidx.compose.material.icons.outlined.Shield
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.FormDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.key
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventCreate
import com.dossiermd.data.InsuranceClaimCreate
import com.dossiermd.data.InsuranceClaimOut
import com.dossiermd.data.InsuranceClaimUpdate
import com.dossiermd.data.InsurancePolicyCreate
import com.dossiermd.data.InsurancePolicyOut
import com.dossiermd.data.MedicalExpenseCreate
import com.dossiermd.data.MedicalExpenseOut
import com.dossiermd.data.MedicalExpenseUpdate
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.google.gson.JsonNull
import com.google.gson.JsonObject
import com.google.gson.JsonPrimitive
import kotlinx.coroutines.launch

// =============================================================================
// Shared insurance helpers — labels + the deductible/out-of-pocket tracker math.
// TWIN: web `web/src/lib/insurance.ts` (keep the categories, status set, and the
// YTD/deductible computation in sync). Financial totals are computed CLIENT-SIDE
// because amounts are Tier-1 (the server can't sum encrypted values).
// =============================================================================

private val CLAIM_STATUSES = listOf(
    "submitted",
    "in_review",
    "approved",
    "partially_approved",
    "denied",
    "appealed",
    "paid",
    "closed",
)

internal fun claimStatusLabel(s: String): String = when (s) {
    "submitted" -> "Submitted"
    "in_review" -> "In review"
    "approved" -> "Approved"
    "partially_approved" -> "Partially approved"
    "denied" -> "Denied"
    "appealed" -> "Appealed"
    "paid" -> "Paid"
    "closed" -> "Closed"
    else -> s
}

/** A UI tone bucket for the status pill: good / warn / bad / neutral. */
internal fun claimStatusTone(s: String): String = when {
    s == "paid" || s == "approved" -> "good"
    s == "denied" -> "bad"
    s == "partially_approved" || s == "appealed" || s == "in_review" -> "warn"
    else -> "neutral"
}

private val EXPENSE_CATEGORIES = listOf(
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
)

internal fun expenseCategoryLabel(c: String): String = when (c) {
    "coinsurance" -> "Coinsurance"
    "copay" -> "Copay"
    "other" -> "Other"
    "lab" -> "Lab"
    else -> c.replaceFirstChar { it.uppercase() }
}

private val COVERAGE_TYPES = listOf(
    "medical",
    "dental",
    "vision",
    "prescription",
    "travel",
    "life",
    "income",
    "other",
)

internal fun coverageTypeLabel(c: String?): String =
    if (c.isNullOrBlank()) "" else c.replaceFirstChar { it.uppercase() }

/** Format an amount with its currency. A 3-letter ISO code uses locale currency
 *  formatting; anything else (a symbol, blank) is prefixed as-is. TWIN: `formatMoney`. */
internal fun formatMoney(amount: Double?, currency: String?): String {
    if (amount == null) return "—"
    val cur = (currency ?: "").trim()
    if (Regex("^[A-Za-z]{3}$").matches(cur)) {
        runCatching {
            val nf = java.text.NumberFormat.getCurrencyInstance()
            nf.currency = java.util.Currency.getInstance(cur.uppercase())
            nf.maximumFractionDigits = 2
            return nf.format(amount)
        }
    }
    val nf = java.text.NumberFormat.getNumberInstance()
    nf.maximumFractionDigits = 2
    val n = nf.format(amount)
    return if (cur.isNotEmpty()) "$cur$n" else n
}

/** A claim's own label, as its row on this page heads it — and the Inbox names it (its picker, an
 *  update card's summary): the provider, else "Claim".
 *  TWIN: iOS Screens/InsuranceLogic.swift `claimLabel`. */
internal fun claimLabel(c: InsuranceClaimOut): String = c.provider?.takeIf { it.isNotBlank() } ?: "Claim"

/** An expense's own label, as its row on this page heads it: the amount.
 *  TWIN: iOS Screens/InsuranceLogic.swift `expenseLabel`. */
internal fun expenseLabel(e: MedicalExpenseOut): String = formatMoney(e.amount, e.currency)

/** The dominant currency in a set of records (for the Overview header), else "". */
private fun primaryCurrency(currencies: List<String?>): String {
    val counts = LinkedHashMap<String, Int>()
    for (c in currencies) {
        val t = (c ?: "").trim()
        if (t.isNotEmpty()) counts[t] = (counts[t] ?: 0) + 1
    }
    var best = ""
    var n = 0
    for ((c, k) in counts) if (k > n) {
        best = c
        n = k
    }
    return best
}

private fun inYear(iso: String, year: Int): Boolean = iso.take(4) == year.toString()

/** Total out-of-pocket expense amount for a year, optionally scoped to one policy. */
internal fun ytdOutOfPocket(expenses: List<MedicalExpenseOut>, year: Int, policyId: String? = null): Double =
    expenses
        .filter { inYear(it.expense_date, year) && (policyId == null || it.policy_id == policyId) }
        .sumOf { it.amount }

/** Amount still owed back to the family: reimbursable expenses minus what's been reimbursed. */
internal fun reimbursableOwed(expenses: List<MedicalExpenseOut>): Double =
    expenses
        .filter { it.reimbursable }
        .sumOf { maxOf(0.0, it.amount - (it.reimbursed_amount ?: 0.0)) }

internal data class PolicyProgress(
    val ytd: Double,
    val deductiblePct: Double?, // null when no deductible set
    val oopPct: Double?,
)

/** YTD spend attributed to a policy + progress toward its deductible / out-of-pocket max. */
internal fun policyProgress(policy: InsurancePolicyOut, expenses: List<MedicalExpenseOut>, year: Int): PolicyProgress {
    val ytd = ytdOutOfPocket(expenses, year, policy.id)
    fun clamp(v: Double) = maxOf(0.0, minOf(1.0, v))
    return PolicyProgress(
        ytd = ytd,
        deductiblePct = policy.deductible?.takeIf { it != 0.0 }?.let { clamp(ytd / it) },
        oopPct = policy.out_of_pocket_max?.takeIf { it != 0.0 }?.let { clamp(ytd / it) },
    )
}

/** Web `num()` — blank means "leave unset" (Gson drops null, so a number can't be
 *  cleared on edit); malformed nonblank values are blocked by the form before saving. */
private fun num(s: String): Double? = parseNumber(s)

/** Days until a renewal date (negative = lapsed), computed on local calendar days.
 *  TWIN: web `InsurancePage` `daysUntil`. */
private fun daysUntil(iso: String): Long = runCatching {
    java.time.temporal.ChronoUnit.DAYS.between(
        todayDate(),
        java.time.LocalDate.parse(iso.take(10)),
    )
}.getOrDefault(0L)

// The claim/expense dialogs collect fields into a Create body; on edit we map it to
// the matching Update DTO (same fields) so the PATCH endpoint gets the right type. Internal so
// an Inbox update draft (the editors in draft mode) is mapped by this same one mapping.
internal fun InsuranceClaimCreate.asUpdate() = InsuranceClaimUpdate(
    member_id = member_id, policy_id = policy_id, provider = provider, status = status,
    service_date = service_date, claim_number = claim_number, billed_amount = billed_amount,
    allowed_amount = allowed_amount, insurer_paid = insurer_paid, patient_owes = patient_owes,
    currency = currency, description = description, notes = notes, document_id = document_id,
)

internal fun MedicalExpenseCreate.asUpdate() = MedicalExpenseUpdate(
    member_id = member_id, policy_id = policy_id, claim_id = claim_id, expense_date = expense_date,
    category = category, amount = amount, currency = currency, paid_to = paid_to,
    reimbursable = reimbursable, reimbursed_amount = reimbursed_amount, description = description,
    notes = notes, document_id = document_id,
)

/** The claim editor's body as an Inbox update sends it — exactly the fields the editor manages
 *  (web `InsuranceClaimDialog` `body()`), a blank as an explicit JSON null, so a field the person
 *  emptied clears. Never `description`, `member_id` or `document_id`: the editor doesn't manage
 *  them, and a null there would clear them. Its change set is what goes ([claimChanges]); the
 *  Insurance page's own edit keeps [asUpdate]. Twin: iOS Screens/InsuranceLogic.swift `claimUpdateBody`. */
internal fun claimUpdateBody(c: InsuranceClaimCreate): JsonObject = JsonObject().apply {
    putText("policy_id", c.policy_id)
    putText("service_date", c.service_date)
    putText("status", c.status)
    putText("provider", c.provider)
    putText("claim_number", c.claim_number)
    putNumber("billed_amount", c.billed_amount)
    putNumber("allowed_amount", c.allowed_amount)
    putNumber("insurer_paid", c.insurer_paid)
    putNumber("patient_owes", c.patient_owes)
    putText("currency", c.currency)
    putText("notes", c.notes)
}

/** [claimUpdateBody] for the expense editor (web `MedicalExpenseDialog` `body()`). Twin: iOS
 *  Screens/InsuranceLogic.swift `expenseUpdateBody`. */
internal fun expenseUpdateBody(e: MedicalExpenseCreate): JsonObject = JsonObject().apply {
    putText("policy_id", e.policy_id)
    putText("claim_id", e.claim_id)
    putText("expense_date", e.expense_date)
    putText("category", e.category)
    add("reimbursable", e.reimbursable?.let(::JsonPrimitive) ?: JsonNull.INSTANCE)
    putNumber("amount", e.amount)
    putText("currency", e.currency)
    putText("paid_to", e.paid_to)
    putNumber("reimbursed_amount", e.reimbursed_amount)
    putText("notes", e.notes)
}

private fun JsonObject.putText(key: String, value: String?) =
    add(key, value?.takeIf { it.isNotBlank() }?.let(::JsonPrimitive) ?: JsonNull.INSTANCE)

private fun JsonObject.putNumber(key: String, value: Double?) = add(key, value?.let(::JsonPrimitive) ?: JsonNull.INSTANCE)

/**
 * Insurance summary — deductible/out-of-pocket progress, policies and claims in the
 * shared record-list layout. The existing editors and expense tools live under disclosure. Only dates, claim status and expense category are
 * Tier-0 (the server never learns amounts/insurers); the tracker totals are computed
 * here, over the decrypted data.
 */
@Composable
fun InsuranceScreen(
    repo: DossierMDRepository,
    session: Session,
    /** Opens a document by id — the "Attached file" on a claim or expense row. */
    onOpenDocument: (String) -> Unit = {},
    /** Read at each use, so a screen left open past midnight moves on. */
    today: () -> java.time.LocalDate = ::todayDate,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    var refresh by remember { mutableStateOf(0) }

    val members by load(fid) { repo.api.members(fid) }
    val policies by load(fid to refresh) { repo.api.insurancePolicyHistory(fid) }
    val claims by load(fid to refresh) { repo.api.insuranceClaimHistory(fid) }
    val expenses by load(fid to refresh) { repo.api.medicalExpenseHistory(fid) }
    // Every page read so far, plus "Load more".
    val policyHistory = rememberHistoryContinuation(policies?.getOrNull(), { it.id }) { c -> repo.api.insurancePolicyHistory(fid, cursor = c) }
    val claimHistory = rememberHistoryContinuation(claims?.getOrNull(), { it.id }) { c -> repo.api.insuranceClaimHistory(fid, cursor = c) }
    val expenseHistory = rememberHistoryContinuation(expenses?.getOrNull(), { it.id }) { c -> repo.api.medicalExpenseHistory(fid, cursor = c) }

    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    val policyList = policyHistory.items.orEmpty()
    val claimList = claimHistory.items.orEmpty()
    val expenseList = expenseHistory.items.orEmpty()
    // Deductible / out-of-pocket / owed are sums over every claim and expense: never over a prefix.
    val totalsComplete = policyHistory.complete && claimHistory.complete && expenseHistory.complete
    fun memberName(id: String?): String =
        if (id.isNullOrBlank()) "Whole family" else memberList.firstOrNull { it.id == id }?.display_name ?: "One person"

    val onChanged: () -> Unit = { refresh++ }

    // "Add a policy" is the screen's primary action, so it lives on the screen — the empty state
    // said "Add a policy…" while the only button was inside a disclosure that is closed by
    // default, and a unit with no policies had no way to make one without finding that toggle.
    var addPolicyOpen by remember(fid) { mutableStateOf(false) }
    val policiesLoaded = policies?.isSuccess == true

    // Keep claim/expense attempts above the collapsible sections (web/iOS tabs do the same).
    val claimMemory = rememberCreateFormMemory(repo, fid, "claim")
    val expenseMemory = rememberCreateFormMemory(repo, fid, "expense")

    ScreenColumn("Insurance", eyebrow = "Records",
        intro = "Policies, claims and what you have paid out of pocket.",
        footer = if (editable && policiesLoaded) ({
            Button(
                onClick = { addPolicyOpen = true },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
            ) { Text("Add policy") }
        }) else null,
    ) {
        when {
            policies == null || claims == null || expenses == null -> CenteredLoader()
            policies?.isFailure == true || claims?.isFailure == true || expenses?.isFailure == true ->
                MutedText("Could not load insurance. Please try again.")
            policyList.isEmpty() && claimList.isEmpty() && expenseList.isEmpty() ->
                BlurredPreview(icon = Icons.Outlined.Shield, title = "Nothing tracked yet",
                    description = "Add a policy, then log claims and out-of-pocket costs to see your deductible progress.",
                    // No action here: the pinned footer IS the one "Add policy", and two of them
                    // on one screen is the duplicate affordance the component rule forbids.
                    sample = SampleKind.LIST)
            else -> {
                if (!totalsComplete) MutedText(HISTORY_TOTALS_INCOMPLETE)
                RecordListBody(insuranceRecordSections(policyList, claimList, expenseList, today().year,
                    totalsComplete = totalsComplete, onOpenDocument = onOpenDocument))
                HistoryContinuation(policyHistory)
                HistoryContinuation(claimHistory)
                HistoryContinuation(expenseHistory)
            }
        }
        ExpandSection("Manage policies") {
            PoliciesTab(repo, session, fid, editable, policyList, memberList, policies == null, ::memberName, onChanged) { addPolicyOpen = true }
        }
        ExpandSection("Manage claims") {
            ClaimsTab(repo, fid, editable, claimList, policyList, memberList, claims == null, ::memberName, onChanged, claimMemory, onOpenDocument)
        }
        ExpandSection("Expenses & spending") {
            OverviewTab(policyList, claimList, expenseList, policies == null || claims == null || expenses == null, today().year, totalsComplete)
            ExpensesTab(repo, fid, editable, expenseList, policyList, claimList, memberList, expenses == null, ::memberName, onChanged, expenseMemory, onOpenDocument, today)
        }
    }

    // Created at screen level so the editor opens from the footer whether or not the "Manage
    // policies" disclosure is open — its content is not composed while it is closed.
    val policyMemory = rememberCreateFormMemory(repo, fid, "add-policy")
    val addWrite = rememberCreateFormWrite(repo, fid, "add-policy", memory = policyMemory)
    run {
        PolicyDialog(
            existing = null,
            members = memberList,
            busy = addWrite.busy, error = addWrite.error,
            createWrite = addWrite, visible = addPolicyOpen, memory = policyMemory,
            onDismiss = { if (!addWrite.busy) addPolicyOpen = false },
            onSave = { body ->
                addWrite.runKeyed(repo, fid, "", "insurance-policies", body,
                    write = { frozen -> repo.api.createInsurancePolicy(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { policyMemory.clearForm(); addPolicyOpen = false; onChanged() })
            },
        )
    }
}

/** The v3 list hierarchy; money and progress use the existing client-side insurance math. A claim
 *  with a `document_id` carries [AttachedFileLink], which hands the id to [onOpenDocument]. */
internal fun insuranceRecordSections(
    policies: List<InsurancePolicyOut>,
    claims: List<InsuranceClaimOut>,
    expenses: List<MedicalExpenseOut>,
    year: Int = todayDate().year,
    /** False while older claims/expenses are unread: the progress rows are then left out. */
    totalsComplete: Boolean = true,
    onOpenDocument: (String) -> Unit = {},
): List<RecordSection> = buildList {
    val trackable = if (totalsComplete) policies.filter { it.deductible != null || it.out_of_pocket_max != null } else emptyList()
    val progressRows = trackable.flatMap { policy ->
        val progress = policyProgress(policy, expenses, year)
        val suffix = if (trackable.size > 1) " · ${policy.insurer}" else ""
        buildList {
            progress.deductiblePct?.let { pct -> add(RecordRow("Deductible$suffix",
                "${formatMoney(progress.ytd, policy.currency)} of ${formatMoney(policy.deductible, policy.currency)} met",
                RowTrail.Tag("${(pct * 100).toInt()}%", Tone.SAGE))) }
            progress.oopPct?.let { pct -> add(RecordRow("Out-of-pocket maximum$suffix",
                "${formatMoney(progress.ytd, policy.currency)} of ${formatMoney(policy.out_of_pocket_max, policy.currency)} met",
                RowTrail.Plain("${(pct * 100).toInt()}%"))) }
        }
    }
    if (progressRows.isNotEmpty()) add(RecordSection("Deductible & out-of-pocket · $year", progressRows))
    if (policies.isNotEmpty()) add(RecordSection("Policies", policies.map { policy ->
        RecordRow(listOfNotNull(policy.insurer, policy.plan_name?.takeIf { it.isNotBlank() }).joinToString(" — "),
            listOfNotNull(policy.policy_number?.let { "Policy $it" },
                policy.renewal_date?.let { "renews ${fmtDate(it)}" }).joinToString(" · "),
            // A renewal date is not a coverage-end date; the API supplies no active/lapsed status.
            policy.coverage_type?.let { RowTrail.Plain(coverageTypeLabel(it)) })
    }))
    if (claims.isNotEmpty()) add(RecordSection("Claims", claims.map { claim ->
        val file = claim.document_id
        RecordRow(claim.description?.takeIf { it.isNotBlank() } ?: claim.provider ?: "Claim",
            listOfNotNull(claim.service_date?.let { "Service ${fmtDate(it)}" },
                claim.billed_amount?.let { formatMoney(it, claim.currency) } ?: claim.notes?.takeIf { it.isNotBlank() }).joinToString(" · "),
            RowTrail.Tag(when (claim.status) {
                "submitted", "in_review" -> "Pending"
                "denied" -> "Rejected"
                else -> claimStatusLabel(claim.status)
            }, when (claim.status) {
                "paid", "approved" -> Tone.SAGE
                "denied" -> Tone.CLAY
                "submitted", "in_review", "appealed", "partially_approved" -> Tone.OCHRE
                else -> Tone.MUTED
            }),
            extra = if (file != null) ({ AttachedFileLink { onOpenDocument(file) } }) else null)
    }))
}

/**
 * "Attached file" on a claim or expense row: opens the document the record links to (the
 * Inbox files a bill or an explanation of benefits with its email or attachment linked). A read
 * affordance, so it shows for viewers too. Twins: the web Insurance page's row link, iOS
 * `InsuranceScreen`.
 */
@Composable
private fun AttachedFileLink(onOpen: () -> Unit) {
    TextButton(onClick = onOpen, modifier = Modifier.semantics { contentDescription = "Open attached file" }) {
        Icon(Icons.Outlined.AttachFile, contentDescription = null, modifier = Modifier.size(ButtonDefaults.IconSize))
        Spacer(Modifier.width(ButtonDefaults.IconSpacing))
        Text("Attached file")
    }
}

// --- Overview ----------------------------------------------------------------

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun OverviewTab(
    policies: List<InsurancePolicyOut>,
    claims: List<InsuranceClaimOut>,
    expenses: List<MedicalExpenseOut>,
    loading: Boolean,
    year: Int,
    totalsComplete: Boolean = true,
) {
    if (loading) {
        CenteredLoader()
        return
    }
    // Sums over a prefix of the history would understate what was spent.
    if (!totalsComplete) {
        MutedText(HISTORY_TOTALS_INCOMPLETE)
        return
    }
    if (policies.isEmpty() && claims.isEmpty() && expenses.isEmpty()) {
        BlurredPreview(
            icon = Icons.Outlined.Shield,
            title = "Nothing tracked yet",
            description = "Add a policy, then log claims and out-of-pocket costs to see your " +
                "deductible progress and what's owed back.",
            sample = SampleKind.LIST,
        )
        return
    }
    val cur = primaryCurrency(expenses.map { it.currency } + claims.map { it.currency } + policies.map { it.currency })
    val ytd = ytdOutOfPocket(expenses, year)
    val owed = reimbursableOwed(expenses)
    val openClaims = claims.count { it.status != "paid" && it.status != "closed" }
    val byStatus = claims.groupingBy { it.status }.eachCount()
    val trackable = policies.filter { it.deductible != null || it.out_of_pocket_max != null }

    val tiles = listOf(
        Triple("Out-of-pocket $year", formatMoney(ytd, cur), Icons.Outlined.Payments),
        Triple("Reimbursable owed", formatMoney(owed, cur), Icons.Outlined.Payments),
        Triple("Open claims", openClaims.toString(), Icons.Outlined.Description),
    )
    tiles.chunked(2).forEach { rowTiles ->
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            rowTiles.forEach { (label, value, icon) ->
                StatCard(label, value, icon, Modifier.weight(1f))
            }
            if (rowTiles.size == 1) Spacer(Modifier.weight(1f))
        }
    }

    if (trackable.isNotEmpty()) {
        SectionCard("Deductible & out-of-pocket · $year") {
            trackable.forEachIndexed { i, p ->
                val prog = policyProgress(p, expenses, year)
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            p.insurer + (p.coverage_type?.let { " · ${coverageTypeLabel(it)}" } ?: ""),
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = FontWeight.Medium,
                        )
                        MutedText("${formatMoney(prog.ytd, p.currency ?: cur)} spent")
                    }
                    prog.deductiblePct?.let { pct ->
                        val label = "Deductible ${formatMoney(prog.ytd, p.currency ?: cur)} of " +
                            "${formatMoney(p.deductible, p.currency ?: cur)} · ${(pct * 100).toInt()}%"
                        ProgressBar(pct, MaterialTheme.colorScheme.primary, label)
                        MutedText(label)
                    }
                    prog.oopPct?.let { pct ->
                        val label = "Out-of-pocket max ${formatMoney(prog.ytd, p.currency ?: cur)} of " +
                            "${formatMoney(p.out_of_pocket_max, p.currency ?: cur)} · ${(pct * 100).toInt()}%"
                        ProgressBar(pct, toneColor(Tone.OCHRE), label)
                        MutedText(label)
                    }
                }
                if (i != trackable.lastIndex) {
                    Spacer(Modifier.padding(top = 2.dp))
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                }
            }
        }
    }

    if (claims.isNotEmpty()) {
        SectionCard("Claims by status") {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                byStatus.forEach { (s, n) ->
                    ToneBadge("${claimStatusLabel(s)} · $n", claimStatusTone(s))
                }
            }
        }
    }
}

@Composable
private fun ProgressBar(pct: Double, color: Color, description: String) {
    LinearProgressIndicator(
        progress = { pct.toFloat() },
        color = color,
        modifier = Modifier.fillMaxWidth().semantics { contentDescription = description },
    )
}

/** A tone-coloured status/count pill. TWIN: web `StatusPill` / the status chips. */
@Composable
private fun ToneBadge(text: String, tone: String) {
    StatusTag(text, when (tone) {
        "good" -> Tone.SAGE
        "warn" -> Tone.OCHRE
        "bad" -> Tone.CLAY
        else -> Tone.MUTED
    })
}

// --- Policies ----------------------------------------------------------------

@Composable
private fun PoliciesTab(
    repo: DossierMDRepository,
    session: Session,
    fid: String,
    editable: Boolean,
    policies: List<InsurancePolicyOut>,
    members: List<MemberDto>,
    loading: Boolean,
    memberName: (String?) -> String,
    onChanged: () -> Unit,
    /** The screen owns "Add policy" so it is reachable without opening this disclosure. */
    onAddPolicy: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var editing by remember { mutableStateOf<InsurancePolicyOut?>(null) }
    var confirmDelete by remember { mutableStateOf<InsurancePolicyOut?>(null) }
    // A one-tap create keys on its tap target — the policy — and takes a fresh key once its
    // reminder lands: a tap retried after a lost answer replays instead of adding a second one.
    val reminderWrites = remember(repo, fid) { mutableMapOf<String, FormWriteState>() }
    val generation = repo.tokens.refreshOwner()?.generation
    androidx.compose.runtime.DisposableEffect(repo, fid, generation) {
        onDispose { reminderWrites.values.forEach { it.invalidate() } }
    }
    fun reminderWrite(id: String): FormWriteState = reminderWrites.getOrPut(id) {
        FormWriteState(scope, isCurrent = { owner -> repo.tokens.refreshOwner()?.generation == owner.epoch &&
            (repo.offlineScope()?.let { it.first == owner.userId && it.second == owner.familyId } ?: true) })
    }
    fun addRenewalReminder(p: InsurancePolicyOut) {
        val renewal = p.renewal_date ?: return
        val mid = p.member_id ?: session.selfMemberId ?: members.firstOrNull()?.id ?: return
        reminderWrite(p.id).runKeyed(repo, fid, mid, "events",
            EventCreate(member_id = mid, event_type = "other", scheduled_for = renewal,
                title = "Insurance renewal — ${p.insurer}", recurrence_interval = 1,
                recurrence_unit = "year", reminder_days_before = 14),
            write = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
            onSuccess = { Toast.makeText(context, "Yearly renewal reminder added to the calendar", Toast.LENGTH_SHORT).show() })
    }

    if (loading) {
        CenteredLoader()
    } else if (policies.isEmpty()) {
        // The screen's pinned footer carries the one "Add policy"; this disclosure only manages
        // the policies that exist.
        BlurredPreview(
            icon = Icons.Outlined.Shield,
            title = "No policies yet",
            description = "Keep policy and member numbers at hand, and get a nudge before each renewal.",
            sample = SampleKind.LIST,
        )
    } else {
        SectionCard("Policies") {
            policies.forEachIndexed { i, p ->
                val renewalWrite = reminderWrite(p.id)
                FormActionMessage(renewalWrite.error, onRetry = if (renewalWrite.canRetry) ({ renewalWrite.retry() }) else null, failureRevision = renewalWrite.failureRevision, onStartNewAfterReview = if (renewalWrite.phase == WritePhase.PARKED) ({ renewalWrite.startNewAfterReview() }) else null)
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    Column(Modifier.weight(1f)) {
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(p.insurer, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                            p.coverage_type?.takeIf { it.isNotBlank() }?.let { ToneBadge(coverageTypeLabel(it), "neutral") }
                            RenewalBadge(p)
                        }
                        MutedText(
                            listOfNotNull(
                                p.plan_name?.takeIf { it.isNotBlank() },
                                p.policy_number?.takeIf { it.isNotBlank() }?.let { "Policy $it" },
                                p.member_number?.takeIf { it.isNotBlank() }?.let { "Member $it" },
                                memberName(p.member_id),
                                p.deductible?.let { "Deductible ${formatMoney(it, p.currency)}" },
                                p.out_of_pocket_max?.let { "OOP max ${formatMoney(it, p.currency)}" },
                                p.premium?.let { "Premium ${formatMoney(it, p.currency)}" },
                            ).joinToString(" · "),
                        )
                        p.coverage_notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                    }
                    if (editable) {
                        if (p.renewal_date != null) {
                            IconButton(enabled = !renewalWrite.editsLocked && !OfflineState.offline, onClick = { addRenewalReminder(p) }) {
                                Icon(Icons.Outlined.NotificationAdd, contentDescription = "Add a renewal reminder for ${p.insurer}")
                            }
                        }
                        IconButton(onClick = { editing = p }) {
                            Icon(Icons.Outlined.Edit, contentDescription = "Edit ${p.insurer}")
                        }
                        IconButton(onClick = { confirmDelete = p }) {
                            Icon(Icons.Outlined.Close, contentDescription = "Remove ${p.insurer}")
                        }
                    }
                }
                if (i != policies.lastIndex) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }

    val formWrite = rememberFormWrite(listOf(fid, "policy", editing?.id))
    val removeWrite = rememberFormWrite(listOf(fid, "remove-policy", confirmDelete?.id))
    editing?.let { target ->
        PolicyDialog(
            existing = target,
            members = members,
            busy = formWrite.busy, error = formWrite.error,
            onDismiss = { if (!formWrite.busy) editing = null },
            onSave = { body ->
                formWrite.run("Could not save this policy. Your details are still here.", write = {
                    repo.api.updateInsurancePolicy(fid, target.id, body)
                }, onSuccess = { editing = null; onChanged() })
            },
        )
    }

    confirmDelete?.let { p ->
        ConfirmDialog(
            title = "Remove this policy?",
            body = "The ${p.insurer} policy will be removed.",
            confirmLabel = "Remove",
            destructive = true,
            busy = removeWrite.busy,
            error = removeWrite.error,
            onDismiss = { if (!removeWrite.busy) { confirmDelete = null; removeWrite.clear() } },
            onConfirm = {
                removeWrite.run("Could not remove this policy. Try again.",
                    write = { repo.api.deleteInsurancePolicy(fid, p.id) },
                    onSuccess = { confirmDelete = null; onChanged() })
            },
        )
    }
}

/** "Lapsed <date>" / "Renews today" / "Renews in N d" pill — amber when ≤30 days, red
 *  when lapsed. TWIN: web `renewalBadge`. */
@Composable
private fun RenewalBadge(policy: InsurancePolicyOut) {
    val renewal = policy.renewal_date ?: return
    val days = daysUntil(renewal)
    val label = when {
        days < 0 -> "Lapsed ${fmtDate(renewal)}"
        days == 0L -> "Renews today"
        else -> "Renews in $days d"
    }
    StatusTag(label, when {
        days < 0 -> Tone.CLAY
        days <= 30 -> Tone.OCHRE
        else -> Tone.MUTED
    })
}

// --- Claims ------------------------------------------------------------------

@Composable
private fun ClaimsTab(
    repo: DossierMDRepository,
    fid: String,
    editable: Boolean,
    claims: List<InsuranceClaimOut>,
    policies: List<InsurancePolicyOut>,
    members: List<MemberDto>,
    loading: Boolean,
    memberName: (String?) -> String,
    onChanged: () -> Unit,
    createMemory: CreateFormMemory,
    onOpenDocument: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    // Held with the attempt (not in this section's composition): a Retry that lands after the section was
    // collapsed and reopened closes THIS form, not the disposed composition's.
    var addOpen by createMemory.state("open") { false }
    var editing by remember { mutableStateOf<InsuranceClaimOut?>(null) }
    var confirmDelete by remember { mutableStateOf<InsuranceClaimOut?>(null) }
    fun policyName(id: String?): String? = policies.firstOrNull { it.id == id }?.insurer

    val addButton: @Composable () -> Unit = {
        if (editable) {
            OutlinedButton(onClick = { addOpen = true }, modifier = Modifier.fillMaxWidth()) {
                Text("Add claim")
            }
        }
    }

    if (loading) {
        CenteredLoader()
    } else if (claims.isEmpty()) {
        BlurredPreview(
            icon = Icons.Outlined.Description,
            title = "No claims yet",
            description = "Track a claim from submission to payment — billed, allowed, insurer-paid and what you owe.",
            sample = SampleKind.LIST,
            action = { addButton() },
        )
    } else {
        addButton()
        SectionCard("Claims") {
            claims.forEachIndexed { i, c ->
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    Column(Modifier.weight(1f)) {
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                claimLabel(c),
                                style = MaterialTheme.typography.bodyLarge,
                                fontWeight = FontWeight.Medium,
                            )
                            ToneBadge(claimStatusLabel(c.status), claimStatusTone(c.status))
                        }
                        MutedText(
                            listOfNotNull(
                                c.service_date?.takeIf { it.isNotBlank() }?.let { fmtDate(it) },
                                policyName(c.policy_id),
                                memberName(c.member_id),
                                c.claim_number?.takeIf { it.isNotBlank() }?.let { "#$it" },
                                c.billed_amount?.let { "Billed ${formatMoney(it, c.currency)}" },
                                c.insurer_paid?.let { "Insurer ${formatMoney(it, c.currency)}" },
                                c.patient_owes?.let { "You owe ${formatMoney(it, c.currency)}" },
                            ).joinToString(" · "),
                        )
                        c.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                        c.document_id?.let { id -> AttachedFileLink { onOpenDocument(id) } }
                    }
                    if (editable) {
                        IconButton(onClick = { editing = c }) {
                            Icon(Icons.Outlined.Edit, contentDescription = "Edit claim")
                        }
                        IconButton(onClick = { confirmDelete = c }) {
                            Icon(Icons.Outlined.Close, contentDescription = "Remove claim")
                        }
                    }
                }
                if (i != claims.lastIndex) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }

    // TWIN: web separate create/edit dialogs / iOS retained create owner plus edit sheet.
    val formWrite = rememberCreateFormWrite(repo, fid, "claim", memory = createMemory)
    val removeWrite = rememberFormWrite(listOf(fid, "remove-claim", confirmDelete?.id))
    ClaimDialog(
        existing = null,
        policies = policies,
        members = members,
        busy = formWrite.busy, error = formWrite.error,
        createWrite = formWrite, visible = addOpen, memory = createMemory,
        onDismiss = { if (!formWrite.busy) addOpen = false },
        onSave = { body ->
            formWrite.runKeyed(repo, fid, "", "insurance-claims", body,
                write = { frozen -> repo.api.createInsuranceClaim(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { createMemory.clearForm(); addOpen = false; onChanged() })
        },
    )
    editing?.let { target ->
        key(target.id) {
            val editWrite = rememberFormWrite(listOf(repo, fid, "claim", target.id))
            ClaimDialog(
                existing = target,
                policies = policies,
                members = members,
                busy = editWrite.busy, error = editWrite.error,
                onDismiss = { if (!editWrite.busy) editing = null },
                onSave = { body ->
                    editWrite.run("Could not save this claim. Your details are still here.",
                        write = { repo.api.updateInsuranceClaim(fid, target.id, body.asUpdate()) },
                        onSuccess = { editing = null; onChanged() })
                },
            )
        }
    }

    confirmDelete?.let { c ->
        ConfirmDialog(
            title = "Remove this claim?",
            body = "The claim will be removed.",
            confirmLabel = "Remove",
            destructive = true,
            busy = removeWrite.busy,
            error = removeWrite.error,
            onDismiss = { if (!removeWrite.busy) { confirmDelete = null; removeWrite.clear() } },
            onConfirm = {
                removeWrite.run("Could not remove this claim. Try again.",
                    write = { repo.api.deleteInsuranceClaim(fid, c.id) },
                    onSuccess = { confirmDelete = null; onChanged() })
            },
        )
    }
}

// --- Expenses ----------------------------------------------------------------

@Composable
private fun ExpensesTab(
    repo: DossierMDRepository,
    fid: String,
    editable: Boolean,
    expenses: List<MedicalExpenseOut>,
    policies: List<InsurancePolicyOut>,
    claims: List<InsuranceClaimOut>,
    members: List<MemberDto>,
    loading: Boolean,
    memberName: (String?) -> String,
    onChanged: () -> Unit,
    createMemory: CreateFormMemory,
    onOpenDocument: (String) -> Unit,
    today: () -> java.time.LocalDate,
) {
    val scope = rememberCoroutineScope()
    // Held with the attempt: see ClaimsTab.
    var addOpen by createMemory.state("open") { false }
    var editing by remember { mutableStateOf<MedicalExpenseOut?>(null) }
    var confirmDelete by remember { mutableStateOf<MedicalExpenseOut?>(null) }

    val addButton: @Composable () -> Unit = {
        if (editable) {
            OutlinedButton(onClick = { addOpen = true }, modifier = Modifier.fillMaxWidth()) {
                Text("Add expense")
            }
        }
    }

    if (loading) {
        CenteredLoader()
    } else if (expenses.isEmpty()) {
        BlurredPreview(
            icon = Icons.Outlined.Payments,
            title = "No expenses yet",
            description = "Log copays, prescriptions and non-covered costs — and flag the ones you can claim back.",
            sample = SampleKind.LIST,
            action = { addButton() },
        )
    } else {
        addButton()
        SectionCard("Out-of-pocket expenses") {
            expenses.forEachIndexed { i, e ->
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    Column(Modifier.weight(1f)) {
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                expenseLabel(e),
                                style = MaterialTheme.typography.bodyLarge,
                                fontWeight = FontWeight.Medium,
                            )
                            ToneBadge(expenseCategoryLabel(e.category), "neutral")
                            if (e.reimbursable) {
                                StatusTag(if (e.reimbursed_amount != null) "Reimbursed" else "Claimable", Tone.STEEL)
                            }
                        }
                        MutedText(
                            listOfNotNull(
                                fmtDate(e.expense_date),
                                e.paid_to?.takeIf { it.isNotBlank() },
                                memberName(e.member_id),
                            ).joinToString(" · "),
                        )
                        e.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                        e.document_id?.let { id -> AttachedFileLink { onOpenDocument(id) } }
                    }
                    if (editable) {
                        IconButton(onClick = { editing = e }) {
                            Icon(Icons.Outlined.Edit, contentDescription = "Edit expense")
                        }
                        IconButton(onClick = { confirmDelete = e }) {
                            Icon(Icons.Outlined.Close, contentDescription = "Remove expense")
                        }
                    }
                }
                if (i != expenses.lastIndex) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }

    // TWIN: web separate create/edit dialogs / iOS retained create owner plus edit sheet.
    val formWrite = rememberCreateFormWrite(repo, fid, "expense", memory = createMemory)
    val removeWrite = rememberFormWrite(listOf(fid, "remove-expense", confirmDelete?.id))
    ExpenseDialog(
        existing = null,
        policies = policies,
        claims = claims,
        members = members,
        busy = formWrite.busy, error = formWrite.error,
        createWrite = formWrite, visible = addOpen, memory = createMemory,
        defaultDate = today().toString(),
        onDismiss = { if (!formWrite.busy) addOpen = false },
        onSave = { body ->
            formWrite.runKeyed(repo, fid, "", "medical-expenses", body,
                write = { frozen -> repo.api.createMedicalExpense(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { createMemory.clearForm(); addOpen = false; onChanged() })
        },
    )
    editing?.let { target ->
        key(target.id) {
            val editWrite = rememberFormWrite(listOf(repo, fid, "expense", target.id))
            ExpenseDialog(
                existing = target,
                policies = policies,
                claims = claims,
                members = members,
                busy = editWrite.busy, error = editWrite.error,
                onDismiss = { if (!editWrite.busy) editing = null },
                onSave = { body ->
                    editWrite.run("Could not save this expense. Your details are still here.",
                        write = { repo.api.updateMedicalExpense(fid, target.id, body.asUpdate()) },
                        onSuccess = { editing = null; onChanged() })
                },
            )
        }
    }

    confirmDelete?.let { e ->
        ConfirmDialog(
            title = "Remove this expense?",
            body = "The expense will be removed.",
            confirmLabel = "Remove",
            destructive = true,
            busy = removeWrite.busy,
            error = removeWrite.error,
            onDismiss = { if (!removeWrite.busy) { confirmDelete = null; removeWrite.clear() } },
            onConfirm = {
                removeWrite.run("Could not remove this expense. Try again.",
                    write = { repo.api.deleteMedicalExpense(fid, e.id) },
                    onSuccess = { confirmDelete = null; onChanged() })
            },
        )
    }
}

// --- shared dialog bits ------------------------------------------------------

@Composable
private fun MoneyField(label: String, value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    DecimalField(value = value, label = "${label}", onChange = { raw, _ -> onChange(raw) },
        error = if (value.isNotBlank() && parseNumber(value) == null) "Enter a number." else null,
        modifier = Modifier.fillMaxWidth(), enabled = enabled)
}

@Composable
private fun MemberPicker(members: List<MemberDto>, value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    MutedText("Covers")
    ChipRow(listOf("" to "Whole family") + members.map { it.id to it.display_name }, value, enabled = enabled, onSelect = onChange)
}

// --- Policy dialog -----------------------------------------------------------

@Composable
private fun PolicyDialog(
    existing: InsurancePolicyOut?,
    members: List<MemberDto>,
    onDismiss: () -> Unit,
    onSave: (InsurancePolicyCreate) -> Unit,
    busy: Boolean = false,
    error: String? = null,
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
) {
    var insurer by remember(memory) { memory?.state("insurer") { existing?.insurer ?: "" } ?: mutableStateOf(existing?.insurer ?: "") }
    var planName by remember(memory) { memory?.state("planName") { existing?.plan_name ?: "" } ?: mutableStateOf(existing?.plan_name ?: "") }
    var coverageType by remember(memory) { memory?.state("coverageType") { existing?.coverage_type ?: "" } ?: mutableStateOf(existing?.coverage_type ?: "") }
    var policyNumber by remember(memory) { memory?.state("policyNumber") { existing?.policy_number ?: "" } ?: mutableStateOf(existing?.policy_number ?: "") }
    var memberNumber by remember(memory) { memory?.state("memberNumber") { existing?.member_number ?: "" } ?: mutableStateOf(existing?.member_number ?: "") }
    var deductible by remember(memory) { memory?.state("deductible") { existing?.deductible?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf(existing?.deductible?.let { formatDecimalInput(it) } ?: "") }
    var oopMax by remember(memory) { memory?.state("oopMax") { existing?.out_of_pocket_max?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf(existing?.out_of_pocket_max?.let { formatDecimalInput(it) } ?: "") }
    var premium by remember(memory) { memory?.state("premium") { existing?.premium?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf(existing?.premium?.let { formatDecimalInput(it) } ?: "") }
    var currency by remember(memory) { memory?.state("currency") { existing?.currency ?: "" } ?: mutableStateOf(existing?.currency ?: "") }
    var renewalDate by remember(memory) { memory?.state("renewalDate") { existing?.renewal_date ?: "" } ?: mutableStateOf(existing?.renewal_date ?: "") }
    var memberId by remember(memory) { memory?.state("memberId") { existing?.member_id ?: "" } ?: mutableStateOf(existing?.member_id ?: "") }
    var notes by remember(memory) { memory?.state("notes") { existing?.coverage_notes ?: "" } ?: mutableStateOf(existing?.coverage_notes ?: "") }
    val valid = insurer.trim().isNotBlank() && listOf(deductible, oopMax, premium).all { it.isBlank() || num(it) != null }

    // opt() (not ifBlank{null}) so an EDIT that clears a text field sends "" — Gson drops
    // null, so null can never clear a value on PATCH.
    fun opt(v: String): String? = v.trim().ifBlank { if (existing != null) "" else null }

    val locked = createWrite?.editsLocked ?: busy
    var confirmLeave by remember { mutableStateOf(false) }
    val close = {
        if (!busy) {
            if (createWrite?.snapshot != null) confirmLeave = true else onDismiss()
        }
    }
    if (confirmLeave) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Your details stay here while this page is open. Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = { confirmLeave = false; onDismiss() }, onDismiss = { confirmLeave = false },
    )
    if (visible) FormDialog(
        onDismissRequest = close,
        confirmButton = {
            TextButton(
                enabled = valid && !locked,
                onClick = {
                    onSave(
                        InsurancePolicyCreate(
                            member_id = memberId.ifBlank { null },
                            renewal_date = renewalDate.ifBlank { null },
                            insurer = insurer.trim(),
                            plan_name = opt(planName),
                            coverage_type = opt(coverageType),
                            policy_number = opt(policyNumber),
                            member_number = opt(memberNumber),
                            premium = num(premium),
                            deductible = num(deductible),
                            out_of_pocket_max = num(oopMax),
                            currency = opt(currency),
                            coverage_notes = opt(notes),
                        ),
                    )
                },
            ) { Text(if (existing != null) "Save changes" else "Add policy") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text(if (existing != null) "Edit policy" else "Add a policy") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FormActionMessage(error = error, blockedReason = if (createWrite != null) networkFormBlockReason(OfflineState.offline) else null,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } }, retryEnabled = !busy,
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                MutedText("Your medical data is encrypted with a key unique to your family.")
                OutlinedTextField(
                    value = insurer,
                    onValueChange = { if (!locked) insurer = it },
                    label = { Text("Insurer") },
                    placeholder = { Text("e.g. Aegis Health") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
                field(planName, "Plan name (optional)", enabled = !locked) { if (!locked) planName = it }
                MutedText("Coverage")
                ChipRow(listOf("" to "—") + COVERAGE_TYPES.map { it to coverageTypeLabel(it) }, coverageType, enabled = !locked) { if (!locked) coverageType = it }
                field(policyNumber, "Policy number (optional)", enabled = !locked) { if (!locked) policyNumber = it }
                field(memberNumber, "Member number (optional)", enabled = !locked) { if (!locked) memberNumber = it }
                MoneyField("Deductible (optional)", deductible, enabled = !locked) { if (!locked) deductible = it }
                MoneyField("Out-of-pocket max (optional)", oopMax, enabled = !locked) { if (!locked) oopMax = it }
                MoneyField("Premium (optional)", premium, enabled = !locked) { if (!locked) premium = it }
                field(currency, "Currency (e.g. USD)", enabled = !locked) { if (!locked) currency = it }
                DateField("Renews on (optional)", renewalDate, enabled = !locked) { if (!locked) renewalDate = it }
                MemberPicker(members, memberId, enabled = !locked) { if (!locked) memberId = it }
                OutlinedTextField(
                    value = notes,
                    onValueChange = { if (!locked) notes = it },
                    label = { Text("Coverage notes (optional — exclusions, excess)") },
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
            }
        },
    )
}

// --- Claim dialog ------------------------------------------------------------

/** [id] when [options] offer it, else "" (none) — how a claim or expense editor seeds a policy or
 *  claim link, so a deleted one never rides along unseen. Twin: iOS Screens/InsuranceDialogs.swift. */
private fun offered(id: String?, options: List<String>): String = id?.takeIf { it in options }.orEmpty()

/**
 * Add or edit a claim; the caller writes the body [onSave] is handed.
 *
 * Draft mode (the Inbox's "Add to your records"): with [onDraft] set, Save hands
 * the body to it instead, and nothing is written until the email is filed. The Inbox's "File to"
 * owns the person, so the picker is hidden and the body names no one (the server sets the filing
 * person; an update may not carry one). Title, fields and confirm label stay the editor's own.
 * [draft] reopens a saved draft and wins over [existing] field by field, so an update draft reopens
 * with [existing] = the picked claim and [draft] = what was saved. TWIN: web
 * `components/insurance/InsuranceClaimDialog.tsx` (`draft`/`onSubmitDraft`) ↔ iOS
 * `Screens/InsuranceDialogs.swift` `ClaimDialog(draft:)`.
 */
@Composable
internal fun ClaimDialog(
    existing: InsuranceClaimOut?,
    policies: List<InsurancePolicyOut>,
    members: List<MemberDto>,
    onDismiss: () -> Unit,
    onSave: (InsuranceClaimCreate) -> Unit,
    busy: Boolean = false,
    error: String? = null,
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
    draft: InsuranceClaimCreate? = null,
    onDraft: ((InsuranceClaimCreate) -> Unit)? = null,
) {
    val draftMode = onDraft != null
    var provider by remember(memory) { memory?.state("provider") { draft?.provider ?: existing?.provider ?: "" } ?: mutableStateOf(draft?.provider ?: existing?.provider ?: "") }
    var statusV by remember(memory) { memory?.state("statusV") { draft?.status ?: existing?.status ?: "submitted" } ?: mutableStateOf(draft?.status ?: existing?.status ?: "submitted") }
    // A policy the list doesn't offer (deleted since the claim was read) opens as none: what the
    // chips show is what Save sends.
    var policyId by remember(memory) { memory?.state("policyId") { offered(draft?.policy_id ?: existing?.policy_id, policies.map { it.id }) } ?: mutableStateOf(offered(draft?.policy_id ?: existing?.policy_id, policies.map { it.id })) }
    var serviceDate by remember(memory) { memory?.state("serviceDate") { draft?.service_date ?: existing?.service_date ?: "" } ?: mutableStateOf(draft?.service_date ?: existing?.service_date ?: "") }
    var billed by remember(memory) { memory?.state("billed") { (draft?.billed_amount ?: existing?.billed_amount)?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf((draft?.billed_amount ?: existing?.billed_amount)?.let { formatDecimalInput(it) } ?: "") }
    var allowed by remember(memory) { memory?.state("allowed") { (draft?.allowed_amount ?: existing?.allowed_amount)?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf((draft?.allowed_amount ?: existing?.allowed_amount)?.let { formatDecimalInput(it) } ?: "") }
    var insurerPaid by remember(memory) { memory?.state("insurerPaid") { (draft?.insurer_paid ?: existing?.insurer_paid)?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf((draft?.insurer_paid ?: existing?.insurer_paid)?.let { formatDecimalInput(it) } ?: "") }
    var owes by remember(memory) { memory?.state("owes") { (draft?.patient_owes ?: existing?.patient_owes)?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf((draft?.patient_owes ?: existing?.patient_owes)?.let { formatDecimalInput(it) } ?: "") }
    var claimNumber by remember(memory) { memory?.state("claimNumber") { draft?.claim_number ?: existing?.claim_number ?: "" } ?: mutableStateOf(draft?.claim_number ?: existing?.claim_number ?: "") }
    var currency by remember(memory) { memory?.state("currency") { draft?.currency ?: existing?.currency ?: "" } ?: mutableStateOf(draft?.currency ?: existing?.currency ?: "") }
    var memberId by remember(memory) { memory?.state("memberId") { draft?.member_id ?: existing?.member_id ?: "" } ?: mutableStateOf(draft?.member_id ?: existing?.member_id ?: "") }
    var notes by remember(memory) { memory?.state("notes") { draft?.notes ?: existing?.notes ?: "" } ?: mutableStateOf(draft?.notes ?: existing?.notes ?: "") }

    fun opt(v: String): String? = v.trim().ifBlank { if (existing != null) "" else null }

    val locked = createWrite?.editsLocked ?: busy
    var confirmLeave by remember { mutableStateOf(false) }
    val close = {
        if (!busy) {
            if (createWrite?.snapshot != null) confirmLeave = true else onDismiss()
        }
    }
    if (confirmLeave) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Your details stay here while this page is open. Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = { confirmLeave = false; onDismiss() }, onDismiss = { confirmLeave = false },
    )
    if (visible) FormDialog(
        onDismissRequest = close,
        confirmButton = {
            TextButton(enabled = !locked && listOf(billed, allowed, insurerPaid, owes).all { it.isBlank() || num(it) != null }, onClick = {
                val body = InsuranceClaimCreate(
                    member_id = if (draftMode) null else memberId.ifBlank { null },
                    policy_id = policyId.ifBlank { null },
                    service_date = serviceDate.ifBlank { null },
                    status = statusV,
                    provider = opt(provider),
                    claim_number = opt(claimNumber),
                    billed_amount = num(billed),
                    allowed_amount = num(allowed),
                    insurer_paid = num(insurerPaid),
                    patient_owes = num(owes),
                    currency = opt(currency),
                    notes = opt(notes),
                )
                if (onDraft != null) onDraft(body) else onSave(body)
            }) { Text(if (existing != null) "Save changes" else "Add claim") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text(if (existing != null) "Edit claim" else "Add a claim") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FormActionMessage(error = error, blockedReason = if (createWrite != null) networkFormBlockReason(OfflineState.offline) else null,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } }, retryEnabled = !busy,
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                MutedText("Your medical data is encrypted with a key unique to your family.")
                field(provider, "Provider (who billed)", enabled = !locked) { if (!locked) provider = it }
                MutedText("Status")
                ChipRow(CLAIM_STATUSES.map { it to claimStatusLabel(it) }, statusV, enabled = !locked) { if (!locked) statusV = it }
                MutedText("Policy")
                ChipRow(listOf("" to "—") + policies.map { it.id to it.insurer }, policyId, enabled = !locked) { if (!locked) policyId = it }
                DateField("Service date (optional)", serviceDate, enabled = !locked) { if (!locked) serviceDate = it }
                MoneyField("Billed (optional)", billed, enabled = !locked) { if (!locked) billed = it }
                MoneyField("Allowed (optional)", allowed, enabled = !locked) { if (!locked) allowed = it }
                MoneyField("Insurer paid (optional)", insurerPaid, enabled = !locked) { if (!locked) insurerPaid = it }
                MoneyField("You owe (patient responsibility)", owes, enabled = !locked) { if (!locked) owes = it }
                field(claimNumber, "Claim # (optional)", enabled = !locked) { if (!locked) claimNumber = it }
                field(currency, "Currency (e.g. USD)", enabled = !locked) { if (!locked) currency = it }
                if (!draftMode) MemberPicker(members, memberId, enabled = !locked) { if (!locked) memberId = it }
                OutlinedTextField(
                    value = notes,
                    onValueChange = { if (!locked) notes = it },
                    label = { Text("Notes (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
            }
        },
    )
}

// --- Expense dialog ----------------------------------------------------------

/**
 * Add or edit an out-of-pocket expense; the caller writes the body [onSave] is handed. A new
 * expense opens on [defaultDate] — today in the account zone, or the email's date when the Inbox
 * opens it. Draft mode ([onDraft], [draft]) is [ClaimDialog]'s. TWIN: web
 * `components/insurance/MedicalExpenseDialog.tsx` ↔ iOS `Screens/InsuranceDialogs.swift`
 * `ExpenseDialog(draft:)`.
 */
@Composable
internal fun ExpenseDialog(
    existing: MedicalExpenseOut?,
    policies: List<InsurancePolicyOut>,
    claims: List<InsuranceClaimOut>,
    members: List<MemberDto>,
    onDismiss: () -> Unit,
    onSave: (MedicalExpenseCreate) -> Unit,
    busy: Boolean = false,
    error: String? = null,
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
    defaultDate: String = today(),
    draft: MedicalExpenseCreate? = null,
    onDraft: ((MedicalExpenseCreate) -> Unit)? = null,
) {
    val draftMode = onDraft != null
    var amount by remember(memory) { memory?.state("amount") { (draft?.amount ?: existing?.amount)?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf((draft?.amount ?: existing?.amount)?.let { formatDecimalInput(it) } ?: "") }
    var category by remember(memory) { memory?.state("category") { draft?.category ?: existing?.category ?: "copay" } ?: mutableStateOf(draft?.category ?: existing?.category ?: "copay") }
    var expenseDate by remember(memory) { memory?.state("expenseDate") { draft?.expense_date ?: existing?.expense_date ?: defaultDate } ?: mutableStateOf(draft?.expense_date ?: existing?.expense_date ?: defaultDate) }
    var paidTo by remember(memory) { memory?.state("paidTo") { draft?.paid_to ?: existing?.paid_to ?: "" } ?: mutableStateOf(draft?.paid_to ?: existing?.paid_to ?: "") }
    var currency by remember(memory) { memory?.state("currency") { draft?.currency ?: existing?.currency ?: "" } ?: mutableStateOf(draft?.currency ?: existing?.currency ?: "") }
    var reimbursable by remember(memory) { memory?.state("reimbursable") { draft?.reimbursable ?: existing?.reimbursable ?: false } ?: mutableStateOf(draft?.reimbursable ?: existing?.reimbursable ?: false) }
    var reimbursed by remember(memory) { memory?.state("reimbursed") { (draft?.reimbursed_amount ?: existing?.reimbursed_amount)?.let { formatDecimalInput(it) } ?: "" } ?: mutableStateOf((draft?.reimbursed_amount ?: existing?.reimbursed_amount)?.let { formatDecimalInput(it) } ?: "") }
    // A policy or claim the lists don't offer opens as none, as in the claim editor.
    var policyId by remember(memory) { memory?.state("policyId") { offered(draft?.policy_id ?: existing?.policy_id, policies.map { it.id }) } ?: mutableStateOf(offered(draft?.policy_id ?: existing?.policy_id, policies.map { it.id })) }
    var claimId by remember(memory) { memory?.state("claimId") { offered(draft?.claim_id ?: existing?.claim_id, claims.map { it.id }) } ?: mutableStateOf(offered(draft?.claim_id ?: existing?.claim_id, claims.map { it.id })) }
    var memberId by remember(memory) { memory?.state("memberId") { draft?.member_id ?: existing?.member_id ?: "" } ?: mutableStateOf(draft?.member_id ?: existing?.member_id ?: "") }
    var notes by remember(memory) { memory?.state("notes") { draft?.notes ?: existing?.notes ?: "" } ?: mutableStateOf(draft?.notes ?: existing?.notes ?: "") }
    val parsedAmount = parseNumber(amount)
    // An expense is dated: without one the server refuses it, and a draft the whole filing.
    val valid = parsedAmount != null && parsedAmount >= 0.0 && expenseDate.isNotBlank() &&
        (!reimbursable || reimbursed.isBlank() || num(reimbursed) != null)

    fun opt(v: String): String? = v.trim().ifBlank { if (existing != null) "" else null }

    val locked = createWrite?.editsLocked ?: busy
    var confirmLeave by remember { mutableStateOf(false) }
    val close = {
        if (!busy) {
            if (createWrite?.snapshot != null) confirmLeave = true else onDismiss()
        }
    }
    if (confirmLeave) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Your details stay here while this page is open. Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = { confirmLeave = false; onDismiss() }, onDismiss = { confirmLeave = false },
    )
    if (visible) FormDialog(
        onDismissRequest = close,
        confirmButton = {
            TextButton(
                enabled = valid && !locked,
                onClick = {
                    val body = MedicalExpenseCreate(
                        member_id = if (draftMode) null else memberId.ifBlank { null },
                        policy_id = policyId.ifBlank { null },
                        claim_id = claimId.ifBlank { null },
                        expense_date = expenseDate,
                        category = category,
                        reimbursable = reimbursable,
                        amount = parsedAmount ?: return@TextButton,
                        currency = opt(currency),
                        paid_to = opt(paidTo),
                        reimbursed_amount = if (reimbursable) num(reimbursed) else null,
                        notes = opt(notes),
                    )
                    if (onDraft != null) onDraft(body) else onSave(body)
                },
            ) { Text(if (existing != null) "Save changes" else "Add expense") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text(if (existing != null) "Edit expense" else "Add an expense") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FormActionMessage(error = error, blockedReason = if (createWrite != null) networkFormBlockReason(OfflineState.offline) else null,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } }, retryEnabled = !busy,
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                MutedText("Your medical data is encrypted with a key unique to your family.")
                MoneyField("Amount", amount, enabled = !locked) { if (!locked) amount = it }
                MutedText("Category")
                ChipRow(EXPENSE_CATEGORIES.map { it to expenseCategoryLabel(it) }, category, enabled = !locked) { if (!locked) category = it }
                DateField("Date", expenseDate, enabled = !locked) { if (!locked) expenseDate = it }
                field(paidTo, "Paid to (optional)", enabled = !locked) { if (!locked) paidTo = it }
                field(currency, "Currency (e.g. USD)", enabled = !locked) { if (!locked) currency = it }
                ToggleRow("Claimable back (reimbursable)", reimbursable, enabled = !locked) { if (!locked) reimbursable = it }
                if (reimbursable) {
                    MoneyField("Reimbursed so far (optional)", reimbursed, enabled = !locked) { if (!locked) reimbursed = it }
                }
                MutedText("Policy")
                ChipRow(listOf("" to "—") + policies.map { it.id to it.insurer }, policyId, enabled = !locked) { if (!locked) policyId = it }
                MutedText("Claim")
                ChipRow(
                    listOf("" to "—") + claims.map { c ->
                        c.id to (c.provider?.takeIf { it.isNotBlank() } ?: c.claim_number?.takeIf { it.isNotBlank() } ?: "Claim")
                    },
                    claimId,
                enabled = !locked,) { if (!locked) claimId = it }
                if (!draftMode) MemberPicker(members, memberId, enabled = !locked) { if (!locked) memberId = it }
                OutlinedTextField(
                    value = notes,
                    onValueChange = { if (!locked) notes = it },
                    label = { Text("Notes (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
            }
        },
    )
}

package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular

// Twins: web/src/components/PlanSummaryCard.tsx ↔ iOS UI/PlanSummaryCard.swift.
// Billing failure/refresh state: PlanRead.kt ↔ iOS UI/PlanRead.swift.
internal fun planSummaryTitle(usage: UsageOut): String = usage.plan_summary
    ?.takeIf { it.mode in setOf("early_access", "self_hosted", "billing") }?.display_name
    ?: "Plan details unavailable"
/** Whether this server sells plans: `GET /families/{id}/usage` says `billing_enabled`
 *  and its summary is in "billing" mode. A server without the billing module, and one with
 *  billing switched off, report false. Then no plan status, payment, plan-support, upgrade,
 *  manage, referral, promo or gift entry point shows, and no `/billing` route is called (each
 *  answers 404). The usage, seats and feature rows are not billing and stay.
 *  Twin: iOS UI/PlanSummaryCard.swift, same name and vectors (BillingEntryPointsTest ↔
 *  BillingEntryPointsTests.swift). */
internal fun showsBillingEntryPoints(usage: UsageOut?): Boolean =
    usage?.billing_enabled == true && usage.plan_summary?.mode == "billing"
internal fun planCanUpgrade(usage: UsageOut): Boolean =
    showsBillingEntryPoints(usage) && usage.plan_summary?.upgrade_available == true
internal fun planCanManage(usage: UsageOut): Boolean =
    showsBillingEntryPoints(usage) && usage.plan_summary?.manage_available == true
internal fun planBillingDate(iso: String?): String? = iso?.takeIf { it.isNotBlank() }?.let {
    runCatching { fmtDay(java.time.OffsetDateTime.parse(it).toInstant().toEpochMilli()) }.getOrNull()
}

/** Quotas describe distinct resources; null is unlimited and zero is a real zero allowance. */
internal fun usageFraction(used: Long, limit: Long?): Float? = when {
    limit == null -> null
    limit <= 0L -> if (used > 0L) 1f else 0f
    else -> (used.toDouble() / limit.toDouble()).coerceIn(0.0, 1.0).toFloat()
}

internal fun planUsageStatus(u: UsageOut): String? = if (!showsBillingEntryPoints(u)) null else when (u.plan_status) {
    "trialing" -> planBillingDate(u.trial_ends_at)?.let { "Trial ends $it" } ?: "Trial"
    "active" -> if (u.cancel_at_period_end == true) planBillingDate(u.current_period_end)?.let { "Ends $it" } ?: "Cancels at the end of this billing period"
        else planBillingDate(u.current_period_end)?.let { "Renews $it" } ?: "Active"
    // Payment issues have their own visible card; native actions remain support-only.
    "canceled" -> "Subscription ended — on the free plan"
    else -> null
}

/** Whether access may lapse for a billing reason Android can't otherwise show. */
internal fun planPaymentIssue(u: UsageOut): Boolean =
    showsBillingEntryPoints(u) && u.plan_status in setOf("past_due", "unpaid")

@Composable
internal fun PlanSummaryCard(
    usage: Result<UsageOut>?, onRetry: () -> Unit,
    summary: Boolean = false,
    seatsContent: @Composable () -> Unit = {},
    onOpenSupport: (() -> Unit)? = null,
    seatsAction: (@Composable () -> Unit)? = null,
    planRead: PlanRead? = null,
) {
    val u = usage?.getOrNull()
    if (u == null) {
        SectionCard("Plan & limits") {
            MutedText(if (usage == null) "Loading usage…" else "Couldn't load usage.")
            if (usage?.isFailure == true) TextButton(onClick = onRetry) { Text("Retry usage") }
        }
        return
    }
    val missing = planRead?.billingMissing == true && u.plan_summary?.mode == "billing"
    val billingFailed = planRead?.billingFailed == true && showsBillingEntryPoints(u)
    if (planRead?.usageRefreshFailed == true) {
        MutedText("Couldn't refresh plan and limits. Showing the last known usage.")
        TextButton(onClick = onRetry, enabled = !planRead.loading) { Text("Retry usage") }
    }
    SectionCard("Your plan") {
        Text(if (missing) "Plan details unavailable" else planSummaryTitle(u), style = MaterialTheme.typography.titleMedium)
        if (!missing) planUsageStatus(u)?.let { MutedText(it) }
        if (billingFailed) {
            if (!missing) MutedText("Couldn't load payment details.")
            TextButton(onClick = onRetry, enabled = planRead?.loading != true) { Text("Retry payment details") }
        }
        MutedText("Backup and export are available on every plan.")
    }
    if (!missing && planPaymentIssue(u)) {
        SectionCard(
            "Payment issue",
            tone = if (u.plan_status == "unpaid") Tone.CLAY else Tone.OCHRE,
        ) {
            Text("We couldn't process your last payment.")
        }
    }
    if (summary) {
        SectionCard("Usage") {
            MutedText("People: ${u.members_used}" + (u.member_seats?.let { " / $it" } ?: " (unlimited)"))
            MutedText("Users: ${u.users_used}" + (u.user_seats?.let { " / $it" } ?: " (unlimited)"))
            MutedText("Storage: ${formatBytes(u.storage_used_bytes)}" + (u.storage_quota_bytes?.let { " / ${formatBytes(it)}" } ?: " (unlimited)"))
        }
    } else {
    UsageQuotaCard("Storage", u.storage_used_bytes, u.storage_quota_bytes, formatBytes(u.storage_used_bytes), u.storage_quota_bytes?.let(::formatBytes))
    val memberSpare = u.member_seats?.let { limit -> (limit - u.members_used).takeIf { it > 0 } }
    UsageQuotaCard(
        "Tracked people", u.members_used.toLong(), u.member_seats?.toLong(),
        u.members_used.toString(), u.member_seats?.toString(),
        spareNote = memberSpare?.let { "$it spare" },
    )
    SectionCard("Seats", action = seatsAction) {
        seatsContent()
        MutedText(seatUsageSummary(u.users_used, u.user_seats))
        val spare = u.user_seats?.minus(u.users_used)
        when {
            spare == null -> RowItem("Additional seats", "Unlimited", showDivider = false)
            spare == 1 -> RowItem("One seat spare", "Allowance: ${u.user_seats}", showDivider = false)
            spare > 1 -> RowItem("$spare seats spare", "Allowance: ${u.user_seats}", showDivider = false)
            spare == 0 -> RowItem("No seats spare", "Allowance: ${u.user_seats}", showDivider = false)
            else -> RowItem("${-spare} ${if (spare == -1) "seat" else "seats"} over allowance", "Allowance: ${u.user_seats}", showDivider = false)
        }
    }
    }
    u.plan_summary?.takeIf { !missing && it.mode in setOf("early_access", "self_hosted", "billing") }?.let { summary ->
        if (summary.included_features.isNotEmpty() || summary.excluded_features.isNotEmpty()) {
            SectionCard("Feature highlights") {
                if (summary.included_features.isNotEmpty()) {
                    Text("Included", style = MaterialTheme.typography.titleSmall)
                    summary.included_features.forEach { MutedText(it.label) }
                }
                if (summary.excluded_features.isNotEmpty()) {
                    Text("Not included or unavailable", style = MaterialTheme.typography.titleSmall)
                    summary.excluded_features.forEach { MutedText(it.label) }
                }
            }
        }
        if (showsBillingEntryPoints(u)) {
            MutedText("Contact support for plan help.")
            onOpenSupport?.let { TextButton(onClick = it) { Text("Contact support") } }
        }
    }
}

@Composable
private fun UsageQuotaCard(label: String, used: Long, limit: Long?, value: String, quota: String?, spareNote: String? = null) {
    SectionCard(label) {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.Bottom) {
                Text(value, style = MaterialTheme.typography.headlineMedium.copy(fontFamily = MaterialTheme.typography.bodyLarge.fontFamily, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold).tabular())
                MutedText(quota?.let { " of $it" } ?: " Unlimited")
            }
            usageFraction(used, limit)?.let { fraction ->
                LinearProgressIndicator(progress = { fraction }, gapSize = 0.dp, drawStopIndicator = {}, modifier = Modifier.fillMaxWidth().height(6.dp))
            }
            if (limit != null && used > limit) MutedText("Over allowance")
            // The Seats card one row below already shows its own spare-seat figure.
            else spareNote?.let { MutedText(it) }
        }
    }
}


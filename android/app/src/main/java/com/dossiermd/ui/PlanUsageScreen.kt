package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.key
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MembershipOut
import com.dossiermd.data.Session
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.StatusTagPlacement
import com.dossiermd.ui.theme.Tone

@Composable
fun PlanUsageScreen(vm: MainViewModel, session: Session, onBack: () -> Unit, onOpenUsers: () -> Unit, onOpenSupport: (() -> Unit)? = null) =
    key(vm.repo, session.me.id, session.activeFamilyId, session.role) {
        ScopedPlanUsageScreen(vm, session, onBack, onOpenUsers, onOpenSupport)
    }

@Composable
private fun ScopedPlanUsageScreen(vm: MainViewModel, session: Session, onBack: () -> Unit, onOpenUsers: () -> Unit, onOpenSupport: (() -> Unit)?) {
    var membershipRefresh by remember { mutableStateOf(0) }
    val memberships by load(membershipRefresh) { vm.repo.api.memberships(session.activeFamilyId) }
    var refresh by remember(session.activeFamilyId) { mutableStateOf(0) }
    val planRead = rememberPlanRead(vm.repo, session, refresh)
    val usage = planRead.usage
    ScreenColumn("Plan & limits", onBack = onBack,
        titleVariant = ScreenTitleVariant.PROMINENT,
        footer = if (canManage(session)) ({ OutlinedButton(onClick = onOpenUsers, modifier = Modifier.fillMaxWidth()) { Text("Invite a co-member") } }) else null,
    ) {
        PlanSummaryCard(usage, onRetry = { refresh++ }, onOpenSupport = onOpenSupport, planRead = planRead, seatsContent = {
            PlanMembershipRows(memberships, canManage(session), onOpenUsers, onRetry = { membershipRefresh++ })
        }, seatsAction = if (canManage(session)) ({ TextButton(onClick = onOpenUsers) { Text("Manage users") } }) else null)
        // Memberships and quota totals are independent reads. A quota outage must not
        // hide a successfully loaded roster or its own retry action on this route.
        if (usage?.getOrNull() == null) SectionCard("Seats") {
            MutedText("Seat usage and allowance unavailable until usage loads.")
            PlanMembershipRows(memberships, canManage(session), onOpenUsers, onRetry = { membershipRefresh++ })
            if (canManage(session)) TextButton(onClick = onOpenUsers) { Text("Manage users") }
        }
        planRead.billing?.takeIf { showsBillingEntryPoints(usage?.getOrNull()) }?.let {
            BillingGrowthCards(vm.repo, session, session.activeFamilyId, it)
        }
    }
}

/** Quota counts are authoritative; the roster may omit unavailable or incomplete logins. */
internal fun seatUsageSummary(used: Int, limit: Int?): String = when {
    limit == null -> "$used used · unlimited seats"
    used > limit -> "$used used · ${used.toLong() - limit} over allowance"
    else -> "$used used · ${limit.toLong() - used} spare"
}

/**
 * A seat row is name / what that seat may do, with the role as a trailing [StatusTag] and —
 * for a co-member an owner or admin can act on — a Manage link straight into Users.
 * The permission sentence is the subtitle rather than the bare role name: "Can edit" alone does
 * not tell a household what the seat costs them.
 */
@Composable
private fun PlanMembershipRows(
    memberships: Result<List<MembershipOut>>?,
    canManage: Boolean,
    onOpenUsers: () -> Unit,
    onRetry: () -> Unit,
) {
    when {
        memberships == null -> MutedText("Loading seat users…")
        memberships.isFailure -> {
            MutedText("Couldn't load seat users.")
            TextButton(onClick = onRetry) { Text("Retry seat users") }
        }
        memberships.getOrThrow().isEmpty() -> MutedText("No users returned for this household.")
        else -> {
            // Past 1.3x a trailing pill starts squeezing the name into two words, so the role
            // moves into the sentence and only the action stays on the trailing edge
            // (StatusTagPlacement — the component's own rule, applied here rather than reinvented).
            val tagBelow = StatusTagPlacement.forFontScale(LocalDensity.current.fontScale) ==
                StatusTagPlacement.BelowValue
            val rows = memberships.getOrThrow()
            rows.forEachIndexed { index, membership ->
                val manageable = canManage && !membership.is_self
                RowItem(
                    membership.display_name,
                    listOfNotNull(
                        if (membership.is_self) "You" else null,
                        if (tagBelow) roleLabel(membership.role) else null,
                        membershipAccessSummary(membership.role),
                    ).joinToString(" · "),
                    trailing = if (!tagBelow || manageable) ({
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            if (!tagBelow) StatusTag(roleLabel(membership.role), Tone.MUTED)
                            if (manageable) TextButton(onClick = onOpenUsers) { Text("Manage") }
                        }
                    }) else null,
                    // A divider between rows only, never after the last — whatever the
                    // caller renders next here is never another row of this same list.
                    showDivider = index < rows.lastIndex,
                )
            }
        }
    }
}

package com.dossiermd.ui

import androidx.compose.runtime.*
import com.dossiermd.data.BillingStatusOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.UsageOut
import retrofit2.HttpException
import kotlinx.coroutines.isActive

// Twins: iOS UI/PlanRead.swift ↔ web components/PlanSummaryCard.tsx usePlanQueries.
// One owner for usage + billing on both plan mounts; growth cards consume its successful read.
// A retry is not recovery: retain the failure until billing succeeds or no longer applies.
internal class PlanRead {
    var usage by mutableStateOf<Result<UsageOut>?>(null); private set
    var usageRefreshFailed by mutableStateOf(false); private set
    var billing by mutableStateOf<BillingStatusOut?>(null); private set
    var billingMissing by mutableStateOf(false); private set
    var billingFailed by mutableStateOf(false); private set
    var loading by mutableStateOf(false); private set

    private var usageRevision = 0

    // The family writer has already checked a fresh raw usage receipt for this owner.
    fun publishConfirmedUsage(confirmed: UsageOut) {
        usageRevision++
        usage = Result.success(confirmed)
        usageRefreshFailed = false
    }

    suspend fun refresh(repo: DossierMDRepository, session: Session) {
        loading = true
        billing = null
        try {
            if (!readUsage(repo, session.activeFamilyId)) return
            billingMissing = false
            val u = usage?.getOrNull() ?: return
            if (!showsBillingEntryPoints(u) || session.me.is_demo) {
                billingFailed = false
                return
            }
            val result = boundedRead { repo.api.billingStatus(session.activeFamilyId) }
            billing = result.getOrNull()
            billingFailed = result.isFailure
            if ((result.exceptionOrNull() as? HttpException)?.code() == 404) {
                billingMissing = true
                // Exactly one automatic availability refresh; unchanged/stale usage stays
                // unavailable until an explicit retry. Never recursively read billing.
                readUsage(repo, session.activeFamilyId)
            }
        } finally {
            if (kotlinx.coroutines.currentCoroutineContext().isActive) loading = false
        }
    }

    private suspend fun readUsage(repo: DossierMDRepository, familyId: String): Boolean {
        val revision = usageRevision
        val result = boundedRead { repo.api.usage(familyId) }
        if (revision != usageRevision) return usage?.isSuccess == true
        usageRefreshFailed = result.isFailure && usage?.isSuccess == true
        if (!usageRefreshFailed) usage = result
        return result.isSuccess
    }
}

@Composable
internal fun rememberPlanRead(repo: DossierMDRepository, session: Session, refresh: Int): PlanRead {
    val state = remember(repo, session.me.id, session.activeFamilyId, session.role, session.me.is_demo) { PlanRead() }
    LaunchedEffect(state, refresh, OfflineState.recoveryVersion) { state.refresh(repo, session) }
    return state
}

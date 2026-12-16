package com.dossiermd.ui

import androidx.compose.runtime.Composable
import com.dossiermd.data.Session

// The legacy plan-usage route and the new account route share the existing roster owner.
@Composable
fun PlanLimitsScreen(vm: MainViewModel, session: Session, onBack: () -> Unit, onOpenUsers: () -> Unit,
    onOpenSupport: (() -> Unit)? = null,
) = PlanUsageScreen(vm, session, onBack, onOpenUsers, onOpenSupport)

package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone

// Twins: web components/BetaBadge.tsx ↔ iOS UI/BetaBadge.swift.
@Composable
fun BetaBadge(modifier: Modifier = Modifier) {
    StatusTag("Beta", Tone.OCHRE, modifier)
}

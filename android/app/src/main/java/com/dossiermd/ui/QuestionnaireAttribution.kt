package com.dossiermd.ui

import androidx.compose.runtime.Composable

/** Twin: web QuestionnaireAttribution.tsx ↔ iOS UI/QuestionnaireAttribution.swift. */
@Composable
fun QuestionnaireAttribution(attribution: String?) {
    attribution?.takeIf { it.isNotBlank() }?.let { MutedText("Source: $it") }
}

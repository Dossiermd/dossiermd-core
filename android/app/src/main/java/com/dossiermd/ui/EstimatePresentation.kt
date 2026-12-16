package com.dossiermd.ui

// Twin: ios/DossierMD/UI/EstimatePresentation.swift. Shared by Trends, Today and Cycle cards.
internal enum class EstimateKind { PERIOD, DUE_DATE }

/** Signed offsets describe an estimate, never a negative countdown or a changed health record. */
internal fun estimateLabel(days: Int, kind: EstimateKind): String {
    val n = kotlin.math.abs(days.toLong())
    val span = "$n day${if (n == 1L) "" else "s"}"
    return when (kind) {
        EstimateKind.PERIOD -> when {
            days < 0 -> "Period estimate $span ago"
            days == 0 -> "Period estimated today"
            else -> "Next period estimated in $span"
        }
        EstimateKind.DUE_DATE -> when {
            days < 0 -> "Estimated due date $span ago · Review pregnancy record"
            days == 0 -> "Estimated due date today"
            else -> "Estimated due date in $span"
        }
    }
}

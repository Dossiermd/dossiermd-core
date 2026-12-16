package com.dossiermd.data

import android.content.Context
import android.net.ConnectivityManager

/**
 * Whether the phone's active network is metered — the platform read that feeds
 * [allowBackgroundRun]/[shouldConfirmLargeTransfer]. First use of [ConnectivityManager] in the app.
 *
 * Fail-open: no manager and no active network both read as unmetered rather than throwing; a
 * truly offline call fails naturally further down the stack.
 */
fun isMetered(context: Context): Boolean =
    context.getSystemService(ConnectivityManager::class.java)?.isActiveNetworkMetered == true

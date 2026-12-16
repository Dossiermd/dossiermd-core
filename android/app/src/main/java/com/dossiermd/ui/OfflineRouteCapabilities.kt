package com.dossiermd.ui

import androidx.compose.runtime.Composable
import com.dossiermd.ui.design.ListReadError
import java.io.IOException

/** Read availability is independent of network writes. A mounted online destination keeps
 * its state through an outage; a fresh destination needs local data or a saved snapshot.
 * iOS RouteView has no connectivity-based unmount; its read states own their availability. */
internal fun offlineRouteCanRender(route: String, offline: Boolean, openedOnline: Boolean): Boolean =
    !offline || openedOnline || offlineRouteAvailable(route)

internal fun offlineMissingReadDescription(route: String): String = when (route.substringBefore('?')) {
    "labs", "labs/{memberId}" -> "Lab results are not cached on this device."
    "family-tree" -> "The family tree and relationships are not cached on this device."
    "medical-history", "medical-history/{memberId}" -> "The complete condition history is not cached on this device."
    "history" -> "Family history is not cached on this device."
    "allergies", "allergies/{memberId}" -> "The complete allergy list is not cached on this device."
    "immunizations", "immunizations/{memberId}" -> "Immunisation records are not cached on this device."
    "assistant" -> "The assistant needs a connection to process your request."
    "reports" -> "Reports need a connection to be generated and downloaded."
    "extract", "extract/{documentId}" -> "Document processing needs a connection to DossierMD."
    else -> "${destinationLabelForRoute(route) ?: "This destination"} data is not cached on this device."
}

@Composable
internal fun OfflineReadUnavailableRoute(route: String, onRetry: () -> Unit) {
    ScreenColumn(destinationLabelForRoute(route) ?: "Unavailable offline") {
        ListReadError(
            "You're offline",
            offlineMissingReadDescription(route) + " Reconnect to load this destination.",
            IOException("DossierMD is offline"),
            attemptedAt = null,
            onRetry = onRetry,
        )
    }
}

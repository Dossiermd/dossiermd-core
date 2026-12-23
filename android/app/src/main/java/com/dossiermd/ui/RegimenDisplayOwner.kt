package com.dossiermd.ui

import androidx.compose.runtime.*
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy

// TWIN: web RegimenEventDisplay provider / iOS RegimenDisplayOwner.
internal val LocalRegimenEventDisplay = compositionLocalOf<(EventOut) -> RegimenEventDisplay> {
    { event -> RegimenEventDisplay(event.title, false) }
}
private val LocalRegimenDisplayRead = compositionLocalOf<RegimenEventDisplayRead?> { null }

// TWIN: iOS UI/RegimenDisplayOwner.swift RegimenDisplayFeedback. Call with the rows actually
// rendered, after person/date/section filters; an unrelated offline screen needs no warning.
@Composable
internal fun RegimenDisplayFeedback(hasLinkedRegimen: Boolean) {
    val read = LocalRegimenDisplayRead.current
    if (hasLinkedRegimen && read?.error == true) {
        MutedText("Couldn't load private reminder details.")
        androidx.compose.material3.TextButton(onClick = read.retry) { androidx.compose.material3.Text("Retry") }
    }
}

/** Display read shared by the owner's rows, month cells and detail dialog. */
@Composable
internal fun RegimenDisplayContent(repo: DossierMDRepository, session: Session, unlocked: Boolean,
    countsOnly: Boolean, onAuthorizationError: (Throwable) -> Boolean, content: @Composable () -> Unit) {
    val read = rememberRegimenEventDisplay(repo, session, unlocked, countsOnly, onAuthorizationError)
    CompositionLocalProvider(LocalRegimenEventDisplay provides read.display, LocalRegimenDisplayRead provides read) {
        androidx.compose.foundation.layout.Column { content() }
    }
}

/** Home/Me own the denial UI; calendar supplies its existing protected-content callback. */
@Composable
internal fun RegimenDisplayOwner(repo: DossierMDRepository, session: Session, unlocked: Boolean,
    countsOnly: Boolean = false, content: @Composable () -> Unit) {
    // By login, so an app lock keeps the page's place; the private read itself is dropped at the lock
    // and made again after it (rememberRegimenEventDisplay).
    val login by repo.tokens.formEpoch.collectAsState()
    key(repo, session.me.id, session.activeFamilyId, session.selfMemberId, login, countsOnly) {
        var denied by remember { mutableStateOf(false) }
        var retry by remember { mutableStateOf(0) }
        if (denied) {
            ScreenColumn("Your health") {
                MutedText("Access to this record was rejected. Retry before showing protected health data again.")
                androidx.compose.material3.TextButton(onClick = { denied = false; retry++ }) { androidx.compose.material3.Text("Retry") }
            }
        } else key(retry) {
            RegimenDisplayContent(repo, session, unlocked, countsOnly, { error ->
                OfflinePolicy.isSessionRejected(error).also { if (it) denied = true }
            }, content)
        }
    }
}

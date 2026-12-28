package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.dossiermd.data.ConnectionCodeIssued
import java.time.Instant

// TWIN: iOS Screens/ConnectionCodeState.swift; web ConnectionsPage.tsx in-memory issue owner.
// Screen-local only: never vaulted, queued, saved or included in an observable repository payload.
class ConnectionCodeState {
    private var owner: String? = null
    private var generation = 0
    var issued by mutableStateOf<ConnectionCodeIssued?>(null)
        private set

    fun begin(owner: String): Int {
        if (this.owner != owner) clear()
        this.owner = owner
        return ++generation
    }
    fun isCurrent(owner: String, generation: Int): Boolean = this.owner == owner && this.generation == generation
    fun publish(owner: String, generation: Int, issued: ConnectionCodeIssued): Boolean {
        if (!isCurrent(owner, generation) || !Instant.parse(issued.expires_at).isAfter(Instant.now())) return false
        this.issued = issued
        return true
    }
    fun expire() { issued = null }
    /** The display timer of [shown]. A replacement that arrived meanwhile stays. */
    fun expire(shown: ConnectionCodeIssued) { if (issued?.code == shown.code) expire() }
    fun clear() { generation++; owner = null; expire() }
}

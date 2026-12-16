package com.dossiermd.data

/**
 * The uploader's in-memory local copy of a file still being virus-checked, so they can open what
 * they just uploaded. Never persisted; cleared on sign-out via `LocalPhi.clearAll`.
 * Twin: web lib/pendingUploads.ts ↔ ios Data/PendingUploads.swift — caps identical:
 * 25 MB per file, 100 MB in total, oldest evicted first.
 */
object PendingUploads {
    const val PENDING_UPLOAD_MAX_BYTES = 25 * 1024 * 1024
    const val PENDING_UPLOADS_TOTAL_BYTES = 100 * 1024 * 1024

    private class Entry(val bytes: ByteArray, val contentType: String)

    // Insertion-ordered, so the first key is the oldest.
    private val entries = LinkedHashMap<String, Entry>()

    /** False when the file exceeds the per-file cap (nothing is stored). */
    fun put(id: String, bytes: ByteArray, contentType: String): Boolean = synchronized(this) {
        if (bytes.size > PENDING_UPLOAD_MAX_BYTES) return@synchronized false
        entries.remove(id)
        var total = bytes.size.toLong() + entries.values.sumOf { it.bytes.size.toLong() }
        val oldestFirst = entries.entries.iterator()
        while (total > PENDING_UPLOADS_TOTAL_BYTES && oldestFirst.hasNext()) {
            total -= oldestFirst.next().value.bytes.size
            oldestFirst.remove()
        }
        entries[id] = Entry(bytes, contentType)
        true
    }

    fun get(id: String): Pair<ByteArray, String>? = synchronized(this) {
        entries[id]?.let { it.bytes to it.contentType }
    }

    fun evict(id: String) {
        synchronized(this) { entries.remove(id) }
    }

    fun clear() {
        synchronized(this) { entries.clear() }
    }
}

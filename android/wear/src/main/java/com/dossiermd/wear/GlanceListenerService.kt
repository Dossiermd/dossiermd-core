package com.dossiermd.wear

import com.google.android.gms.wearable.DataEvent
import com.google.android.gms.wearable.DataEventBuffer
import com.google.android.gms.wearable.DataMapItem
import com.google.android.gms.wearable.WearableListenerService

/**
 * The watch's only inbound path: the phone put a new glance payload on the Data Layer.
 *
 * Persist it, then ask the complications and the tile to re-read. Nothing is fetched, decrypted
 * or decided here — the phone already did all of that, and everything that arrives is already
 * safe to display (see `WearSnapshot.kt`).
 */
class GlanceListenerService : WearableListenerService() {

    override fun onDataChanged(dataEvents: DataEventBuffer) {
        var touched = false
        for (event in dataEvents) {
            if (event.dataItem.uri.path != WEAR_GLANCE_PATH) continue
            when (event.type) {
                DataEvent.TYPE_CHANGED -> {
                    val json = runCatching {
                        DataMapItem.fromDataItem(event.dataItem).dataMap.getString(WEAR_PAYLOAD_KEY)
                    }.getOrNull()
                    writeWearPayload(this, json)
                }
                // The duress wipe overwrites with an empty payload rather than deleting, but
                // handle the delete too — either way the wrist must end up showing nothing.
                DataEvent.TYPE_DELETED -> writeWearPayload(this, null)
                else -> continue
            }
            touched = true
        }
        if (touched) refreshWearSurfaces(this)
    }
}

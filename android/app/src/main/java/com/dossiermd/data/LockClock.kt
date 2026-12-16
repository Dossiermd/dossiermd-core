package com.dossiermd.data

import android.content.Context
import android.os.SystemClock
import android.provider.Settings
import com.dossiermd.widget.LockClock

/** elapsedRealtime counts deep sleep; BOOT_COUNT prevents reusing a previous boot's deadline. */
fun lockClock(context: Context): LockClock = LockClock(
    System.currentTimeMillis(), SystemClock.elapsedRealtime(),
    runCatching { Settings.Global.getInt(context.contentResolver, Settings.Global.BOOT_COUNT).toString() }.getOrNull(),
)

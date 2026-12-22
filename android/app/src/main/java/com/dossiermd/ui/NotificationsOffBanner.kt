package com.dossiermd.ui

import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.dossiermd.notify.CHANNEL_MEDICATION
import com.dossiermd.notify.CHANNEL_REMINDERS
import com.dossiermd.ui.theme.Tone

// TWIN: iOS UI/NotificationsOffBanner.swift (byte-identical copy; iOS has no channels, so there one
// answer covers both kinds of reminder).
internal const val NOTIFICATIONS_OFF = "Notifications are off for DossierMD, so reminders won't appear."
internal const val OPEN_NOTIFICATION_SETTINGS = "Open notification settings"
internal const val REMINDER_BLOCKED = "Blocked"

/** Which reminders the system settings keep from appearing: dose reminders and the rest have a channel each. */
internal data class BlockedReminders(val doses: Boolean, val others: Boolean)

internal fun blockedReminders(context: Context): BlockedReminders {
    val manager = context.getSystemService(NotificationManager::class.java)
    val appOff = !manager.areNotificationsEnabled()
    fun off(id: String): Boolean {
        val channel = manager.getNotificationChannel(id) ?: return appOff
        return appOff || channel.importance == NotificationManager.IMPORTANCE_NONE ||
            channel.group?.let { manager.getNotificationChannelGroup(it) }?.isBlocked == true
    }
    return BlockedReminders(off(CHANNEL_MEDICATION), off(CHANNEL_REMINDERS))
}

/** Read again on every resume, so coming back from the system settings updates the screen. */
@Composable
internal fun rememberBlockedReminders(): BlockedReminders {
    val context = LocalContext.current
    var blocked by remember { mutableStateOf(blockedReminders(context)) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { blocked = blockedReminders(context) }
    return blocked
}

@Composable
internal fun NotificationsOffBanner() {
    val context = LocalContext.current
    val blocked = rememberBlockedReminders()
    if (!blocked.doses && !blocked.others) return
    SectionCard(tone = Tone.OCHRE) {
        Text(NOTIFICATIONS_OFF)
        OutlinedButton(modifier = Modifier.fillMaxWidth(), onClick = {
            context.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName))
        }) { Text(OPEN_NOTIFICATION_SETTINGS) }
    }
}

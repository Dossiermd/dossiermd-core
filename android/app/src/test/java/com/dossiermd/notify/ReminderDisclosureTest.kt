package com.dossiermd.notify

import android.app.Notification
import androidx.core.app.NotificationCompat
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.NotificationOut
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * How much of a reminder may reach the **lock screen**.
 *
 * The defect this pins was not a missing call but a missing *question*: `Reminders.post` set the
 * decrypted event title and the person's name, and never asked whether either belonged on a
 * surface anyone who picks the phone up can read. A phone face-up on a desk showed
 * "Levonorgestrel · Sarah" with a live "✓ Taken" button — and the app lock was irrelevant,
 * because the content never went through it.
 *
 * Pure, so the three answers are pinned without a device — the `widgetMode` precedent, and for
 * the same reason: this is the one place that decides it.
 */
class ReminderDisclosureTest {

    @Test
    fun `an armed app lock hides the reminder outright`() {
        // Strongest and unconditional. VISIBILITY_SECRET is the only value that does not depend
        // on the user's "Lock screen notifications" choice, and an app lock is precisely the
        // user saying "not without me".
        assertEquals(
            LockScreenDisclosure.HIDDEN,
            reminderDisclosure(lockArmed = true, lockScreenDetail = true),
        )
        assertEquals(
            LockScreenDisclosure.HIDDEN,
            reminderDisclosure(lockArmed = true, lockScreenDetail = false),
        )
    }

    @Test
    fun `turning lock-screen detail off redacts reminders too`() {
        // The same device-local switch that redacts a lock-screen widget. One control, every
        // glanceable surface — the point of the fix is that notifications were the surface it
        // did not reach.
        assertEquals(
            LockScreenDisclosure.REDACTED,
            reminderDisclosure(lockArmed = false, lockScreenDetail = false),
        )
    }

    @Test
    fun `with no lock and detail on, the reminder reads in full`() {
        // Matches the product decision recorded on `lockScreenDetailEnabled` (on by default):
        // these surfaces are more useful showing the real thing. Stated here so that a later
        // change to that default is a deliberate edit to this line, not a silent drift.
        assertEquals(
            LockScreenDisclosure.FULL,
            reminderDisclosure(lockArmed = false, lockScreenDetail = true),
        )
    }

    @Test
    fun `the lock outranks the detail switch, never the other way round`() {
        // The ordering IS the fix. Checked the other way, a user who left lock-screen detail on
        // would keep publishing medication names from behind an armed lock.
        for (detail in listOf(true, false)) {
            assertEquals(
                "lockArmed must win for lockScreenDetail=$detail",
                LockScreenDisclosure.HIDDEN,
                reminderDisclosure(lockArmed = true, lockScreenDetail = detail),
            )
        }
    }

    @Test
    fun `armed delivery copy is the iOS twin, byte for byte`() {
        // TWIN: iOS Data/AppPrivacy.swift reminderDeliveryText(lockArmed:kind:title:body:).
        assertEquals("DossierMD" to "1 reminder due",
            reminderDeliveryText(true, "reminder", "Take Sertraline", "Alex · 2026-11-09 · 8:00 AM"))
        assertEquals("DossierMD" to "1 reminder due", reminderDeliveryText(true, null, "Clinic", "Alex"))
        for (kind in listOf("family_history", "adherence_drop", "inbox", "inbox_held", "supply_low", "supply_out")) {
            assertEquals("Fixed title" to "Open DossierMD to see it.",
                reminderDeliveryText(true, kind, "Fixed title", "Alex · something"))
        }
        for (kind in listOf("support", "security", "security_api_token", "file_blocked", "session_reuse",
            "twofa_enable", "twofa_disable", "twofa_reissue", "security_reset_hold", "share_used")) {
            assertEquals("T" to "B", reminderDeliveryText(true, kind, "T", "B"))
        }
        assertEquals("Take Sertraline" to "Alex",
            reminderDeliveryText(false, "reminder", "Take Sertraline", "Alex"))
    }
}

/**
 * What each disclosure actually PUTS in the notification, not just which enum it picks. The enum
 * was pinned while `post` ignored REDACTED and posted the real title with VISIBILITY_SECRET as the
 * only change for an armed lock — which hides the keyguard, never the unlocked shade.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReminderNotificationContentTest {
    private val context = ApplicationProvider.getApplicationContext<android.content.Context>()
    private val dose = NotificationOut(
        id = "n-1", kind = "reminder", member_name = "Alex", due_on = "2026-11-09",
        event_type = "supplement", supplement_id = "s-1", title = "Take Sertraline",
    )

    private fun build(d: LockScreenDisclosure, n: NotificationOut = dose) =
        buildReminderNotification(context, n, "fam-1", d, "owner-1")

    private fun Notification.title() = extras.getCharSequence(NotificationCompat.EXTRA_TITLE)?.toString()
    private fun Notification.text() = extras.getCharSequence(NotificationCompat.EXTRA_TEXT)?.toString()

    @Test
    fun `an armed lock posts neutral copy into the shade and stays off the keyguard`() {
        val n = build(LockScreenDisclosure.HIDDEN)
        assertEquals("DossierMD", n.title())
        assertEquals("1 reminder due", n.text())
        assertEquals(NotificationCompat.VISIBILITY_SECRET, n.visibility)
    }

    @Test
    fun `lock-screen detail off posts neutral copy and drops the Taken action`() {
        val n = build(LockScreenDisclosure.REDACTED)
        assertEquals("DossierMD", n.title())
        assertEquals("1 reminder due", n.text())
        assertNull("no ✓ Taken on a reminder anyone at the keyguard can tap", n.actions)
        assertEquals("DossierMD", n.publicVersion?.extras?.getCharSequence(NotificationCompat.EXTRA_TITLE)?.toString())
    }

    @Test
    fun `full detail keeps the real reminder and its Taken action`() {
        val n = build(LockScreenDisclosure.FULL)
        assertEquals("Take Sertraline", n.title())
        assertEquals("Alex · 2026-11-09", n.text())
        assertEquals(NotificationCompat.VISIBILITY_PRIVATE, n.visibility)
        assertEquals(listOf("✓ Taken"), n.actions?.map { it.title.toString() })
    }

    @Test
    fun `fixed security copy survives an armed lock`() {
        val n = build(LockScreenDisclosure.HIDDEN, NotificationOut(id = "n-2", kind = "security"))
        assertEquals("New sign-in to your account", n.title())
    }

    /** A supply alert: neutral title, no item name,
     *  no date and no ✓ Taken — it carries a supplement_id, but nothing here logs a dose. */
    @Test
    fun `a supply alert names no item, no date and offers no Taken action at any disclosure`() {
        for ((kind, title) in listOf("supply_low" to "Supply running low", "supply_out" to "Supply ran out")) {
            val alert = NotificationOut(
                id = "n-$kind", kind = kind, member_name = "Alex", due_on = "2026-11-09",
                supplement_id = "s-1", regimen_kind = "medication", title = "Sertraline",
            )
            for (d in LockScreenDisclosure.entries) {
                val n = build(d, alert)
                assertEquals("$kind $d", title, n.title())
                assertEquals("$kind $d", "Open DossierMD to see it.", n.text())
                assertNull("$kind $d: no ✓ Taken on a supply alert", n.actions)
            }
        }
    }

    @Test
    fun `each kind of notice has its own channel, so muting one never mutes doses`() {
        val expected = mapOf(
            dose to CHANNEL_MEDICATION,
            NotificationOut(id = "a", kind = "reminder", event_type = "medication") to CHANNEL_MEDICATION,
            NotificationOut(id = "b", kind = "reminder", event_type = "appointment") to CHANNEL_REMINDERS,
            NotificationOut(id = "c", kind = "reminder", event_type = "measurement") to CHANNEL_REMINDERS,
            NotificationOut(id = "d", kind = "family_history") to CHANNEL_HEALTH,
            // Carries a supplement_id, but it is not a dose reminder.
            NotificationOut(id = "e", kind = "supply_low", supplement_id = "s-1") to CHANNEL_HEALTH,
            NotificationOut(id = "f", kind = "security") to CHANNEL_ACCOUNT,
            NotificationOut(id = "g", kind = "break_glass") to CHANNEL_ACCOUNT,
            NotificationOut(id = "h", kind = "from_a_newer_server") to CHANNEL_REMINDERS,
        )
        for ((note, channel) in expected) {
            val n = build(LockScreenDisclosure.FULL, note)
            assertEquals(note.kind, channel, n.channelId)
            assertEquals("${note.kind} on the lock screen", channel, n.publicVersion?.channelId)
            assertEquals(note.kind, if (channel == CHANNEL_MEDICATION || channel == CHANNEL_REMINDERS)
                NotificationCompat.CATEGORY_REMINDER else null, n.category)
        }
    }

    @Test
    fun `losing Health Connect access is a status notice, and arming a lock clears every channel`() {
        val manager = context.getSystemService(android.app.NotificationManager::class.java)
        org.robolectric.Shadows.shadowOf(context as android.app.Application)
            .grantPermissions(android.Manifest.permission.POST_NOTIFICATIONS)
        ensureNotificationChannel(context)
        assertEquals(setOf("DossierMD"), manager.notificationChannelGroups.map { it.name.toString() }.toSet())
        val ours = manager.notificationChannels.filter { it.group != null }.map { it.id }
        assertEquals(5, ours.size)
        postHealthAccessLost(context)
        val lost = manager.activeNotifications.single().notification
        assertEquals(CHANNEL_STATUS, lost.channelId)
        assertEquals(NotificationCompat.CATEGORY_STATUS, lost.category)
        (ours + CHANNEL_CGM_LIVE).forEachIndexed { i, channel ->
            manager.notify(i, Notification.Builder(context, channel)
                .setSmallIcon(android.R.drawable.ic_dialog_info).build())
        }
        Reminders.clearShadeForAppLock(context)
        assertEquals(listOf(CHANNEL_CGM_LIVE), manager.activeNotifications.map { it.notification.channelId })
    }
}

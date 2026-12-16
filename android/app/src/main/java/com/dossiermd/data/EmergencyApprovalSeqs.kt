package com.dossiermd.data

import android.content.Context

/**
 * The highest emergency-approval `seq` this device has sealed or accepted, per signed-in user and
 * grant. Not secret: it only lets the automatic pass refuse an older approval a
 * server replays after a newer one was seen here. Ordinary preferences, cleared at sign-out with
 * the other local state (`LocalPhi.clearAll`). TWIN: web / iOS remembered approval seq.
 *
 * Beside it, the highest emergency key epoch this device made keys for or accepted a snapshot
 * prepare at, per user and grant: a snapshot prepare at a lower epoch is refused, so a server that
 * kept an older epoch's wrapped key (one a contact may already hold) cannot have fresh data sealed
 * under it. Same file, same clearing. TWIN: iOS `EmergencyApprovalSeqs` epoch.
 */
object EmergencyApprovalSeqs {
    private const val PREFS = "emergency_approval_seq"

    private fun key(userId: String, grantId: String) = "${userId.lowercase()}|${grantId.lowercase()}"

    /** The remembered seq, 0 when none (or no context, or the store is unreadable). */
    fun remembered(context: Context?, userId: String, grantId: String): Int = context?.let {
        runCatching { it.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getInt(key(userId, grantId), 0) }.getOrDefault(0)
    } ?: 0

    /** Remember [seq] when it is higher than what is remembered; never lowers it. */
    fun remember(context: Context?, userId: String, grantId: String, seq: Int) {
        context ?: return
        runCatching {
            val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            synchronized(this) {
                if (seq > prefs.getInt(key(userId, grantId), 0)) prefs.edit().putInt(key(userId, grantId), seq).commit()
            }
        }
    }

    private fun epochKey(userId: String, grantId: String) = "epoch|${key(userId, grantId)}"

    /** The remembered key epoch, 0 when none (a device with no memory accepts any). */
    fun rememberedEpoch(context: Context?, userId: String, grantId: String): Int = context?.let {
        runCatching { it.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getInt(epochKey(userId, grantId), 0) }.getOrDefault(0)
    } ?: 0

    /** Remember [epoch] when it is higher than what is remembered; never lowers it. */
    fun rememberEpoch(context: Context?, userId: String, grantId: String, epoch: Int) {
        context ?: return
        runCatching {
            val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            synchronized(this) {
                if (epoch > prefs.getInt(epochKey(userId, grantId), 0)) prefs.edit().putInt(epochKey(userId, grantId), epoch).commit()
            }
        }
    }

    fun clear(context: Context) {
        runCatching { context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().commit() }
    }
}

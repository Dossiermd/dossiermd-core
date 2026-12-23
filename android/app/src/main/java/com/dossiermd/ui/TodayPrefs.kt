package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.ui.design.AddTarget

/** Today's cards, in the order Today draws them. Worth a look can be hidden but never pinned:
 *  it has nothing to say when nothing is flagged. */
internal enum class TodayCard(val key: String, val label: String, val description: String, val pinnable: Boolean) {
    SHORTCUTS("shortcuts", "Shortcuts", "Condition hubs you've starred", pinnable = true),
    WORTH_A_LOOK("worth_a_look", "Worth a look", "Only when something needs attention", false),
    DUE_NOW("due_now", "Due now", "Doses and treatment days", true),
    QUICK_LOG("quick_log", "Quick log", "Four one-tap logs", true),
    DAY_SO_FAR("day_so_far", "The day so far", "Figures with data in the last 14 days", true),
    LIFE_STAGE("life_stage", "Life stages", "Cycle, pregnancy and newborn while active", true),
    COMING_UP("coming_up", "Coming up", "Your next three events", true),
}

internal const val QUICK_MODE_LEARNED = "learned"
internal const val QUICK_MODE_CHOSEN = "chosen"
internal const val QUICK_LOG_LIMIT = 4
internal const val QUICK_LOG_WINDOW_MS = 30L * 24 * 60 * 60 * 1000
internal const val QUICK_LOG_MAX_PICKS = 200

private val GSON = AppGson

/** Gson bypasses Kotlin constructors, so the wire shape is all-nullable — the lists' elements too, as
 *  a corrupt store can hold a null — and mapped explicitly. */
private data class TodayPrefsWire(
    val hidden: List<String?>? = null,
    val pinned: List<String?>? = null,
    val quickMode: String? = null,
    val quickChosen: List<String?>? = null,
)

/** A person's light edits to Today. Device-local, per signed-in user, wiped on sign-out. */
internal data class TodayPrefs(
    val hidden: Set<String> = emptySet(),
    val pinned: Set<String> = emptySet(),
    val quickMode: String = QUICK_MODE_LEARNED,
    val quickChosen: List<String> = emptyList(),
) {
    fun isHidden(card: TodayCard): Boolean = card.key in hidden
    fun isPinned(card: TodayCard): Boolean = card.pinnable && card.key in pinned && !isHidden(card)

    /** Never when hidden; pinned cards may be empty except Shortcuts, which needs a resolved hub. */
    fun shows(card: TodayCard, hasContent: Boolean): Boolean =
        !isHidden(card) && (hasContent || (card != TodayCard.SHORTCUTS && isPinned(card)))

    fun toggleHidden(card: TodayCard): TodayPrefs =
        copy(hidden = if (card.key in hidden) hidden - card.key else hidden + card.key)

    fun togglePinned(card: TodayCard): TodayPrefs = if (!card.pinnable) this else
        copy(pinned = if (card.key in pinned) pinned - card.key else pinned + card.key)

    fun withQuickMode(mode: String): TodayPrefs =
        copy(quickMode = if (mode == QUICK_MODE_CHOSEN) QUICK_MODE_CHOSEN else QUICK_MODE_LEARNED)

    fun toggleChosen(key: String, max: Int = QUICK_LOG_LIMIT): TodayPrefs = when {
        key in quickChosen -> copy(quickChosen = quickChosen - key)
        quickChosen.size >= max -> this
        else -> copy(quickChosen = quickChosen + key)
    }

    fun encode(): String = GSON.toJson(TodayPrefsWire(hidden.sorted(), pinned.sorted(), quickMode, quickChosen))

    companion object {
        /** Null elements are dropped: one kept would throw from [encode]'s sort on the next save. */
        fun decode(raw: String?): TodayPrefs {
            val wire = raw?.let { runCatching { GSON.fromJson(it, TodayPrefsWire::class.java) }.getOrNull() } ?: return TodayPrefs()
            return TodayPrefs(
                hidden = wire.hidden.orEmpty().filterNotNull().toSet(),
                pinned = wire.pinned.orEmpty().filterNotNull().toSet(),
                quickMode = if (wire.quickMode == QUICK_MODE_CHOSEN) QUICK_MODE_CHOSEN else QUICK_MODE_LEARNED,
                quickChosen = wire.quickChosen.orEmpty().filterNotNull().distinct().take(QUICK_LOG_LIMIT),
            )
        }
    }
}

/** One pick from the add sheet or a Quick log tile. The key names a KIND of health data, so the list lives
 *  in the session store and dies with the session. */
internal data class QuickLogPick(val key: String, val at: Long)

internal fun recordQuickLogPick(usage: List<QuickLogPick>, key: String, now: Long): List<QuickLogPick> =
    (usage.filter { now - it.at < QUICK_LOG_WINDOW_MS } + QuickLogPick(key, now)).takeLast(QUICK_LOG_MAX_PICKS)

internal fun encodeQuickLogUsage(usage: List<QuickLogPick>): String = usage.joinToString(";") { "${it.key}@${it.at}" }

internal fun decodeQuickLogUsage(raw: String?): List<QuickLogPick> =
    raw.orEmpty().split(';').mapNotNull { part ->
        val key = part.substringBeforeLast('@', missingDelimiterValue = "")
        val at = part.substringAfterLast('@', missingDelimiterValue = "").toLongOrNull()
        if (key.isBlank() || at == null) null else QuickLogPick(key, at)
    }

/** The four tiles: the user's own choice, or the most-picked in 30 days with ties in candidate order. */
internal fun rankQuickLogTargets(
    candidates: List<AddTarget>,
    usage: List<QuickLogPick>,
    now: Long,
    prefs: TodayPrefs,
    limit: Int = QUICK_LOG_LIMIT,
): List<AddTarget> {
    if (prefs.quickMode == QUICK_MODE_CHOSEN) {
        return prefs.quickChosen.mapNotNull { key -> candidates.firstOrNull { it.key == key } }.take(limit)
    }
    val counts = usage.filter { now - it.at < QUICK_LOG_WINDOW_MS }.groupingBy { it.key }.eachCount()
    return candidates.withIndex()
        .sortedWith(compareByDescending<IndexedValue<AddTarget>> { counts[it.value.key] ?: 0 }.thenBy { it.index })
        .map { it.value }
        .take(limit)
}

package com.dossiermd.ui

import com.dossiermd.data.RecordOut

/**
 * When two condition records are "the same condition" for one person. The server is the authority
 * (409 `condition_exists`); this copy only lets the picker mark "Already added" before it has to
 * refuse. TWIN: web `lib/conditionIdentity.ts` <-> backend `app/services/condition_identity.py`
 * <-> iOS `UI/ConditionIdentity.swift`; pinned on shared vectors by `ConditionIdentityTest.kt`.
 *
 * Identity is the catalogue code when BOTH records carry one in the same system, else the
 * normalised name (lowercased, trimmed, whitespace collapsed).
 */
internal data class ConditionKey(val name: String, val codeSystem: String?, val code: String?)

/** Shown on a picker row for a condition the person already has. Byte-identical on every client. */
internal const val ALREADY_ADDED_LABEL = "Already added"
internal const val CONDITION_EXISTS_CODE = "condition_exists"

/** The server's own refusal sentence, so a lost-race 409 reads the same as the proactive notice. */
internal const val CONDITION_EXISTS_MESSAGE = "That condition is already on this person's record."

// Unicode white space for a character class. Spelled out: on Android `\s` is ASCII only and `(?U)` makes the pattern throw.
internal const val UNICODE_SPACE = "\\s\\u0085\\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029\\u202F\\u205F\\u3000"
private val NAME_WHITESPACE = Regex("[$UNICODE_SPACE]+")

internal fun normaliseConditionName(name: String): String =
    java.text.Normalizer.normalize(name, java.text.Normalizer.Form.NFC)
        .replace(NAME_WHITESPACE, " ").trim().lowercase(java.util.Locale.ROOT)

internal fun conditionKey(title: String, codeSystem: String?, code: String?): ConditionKey {
    val coded = !codeSystem.isNullOrEmpty() && !code.isNullOrBlank()
    return ConditionKey(
        name = normaliseConditionName(title),
        codeSystem = if (coded) codeSystem!!.trim().lowercase(java.util.Locale.ROOT) else null,
        code = if (coded) code!!.trim().lowercase(java.util.Locale.ROOT) else null,
    )
}

internal fun sameCondition(a: ConditionKey, b: ConditionKey): Boolean {
    if (a.code != null && b.code != null && a.codeSystem == b.codeSystem) return a.code == b.code
    return a.name.isNotEmpty() && a.name == b.name
}

/**
 * Groups condition records: for each item, the index of the first item that is the same condition.
 * Items with the same code are placed together first, then uncoded ones, so a title never pulls one
 * code apart whatever the order, and two different codes in one system never share a group. An item is the keys of one
 * record, or of records already merged. TWIN: web `lib/conditionIdentity.ts` <-> iOS
 * `UI/ConditionIdentity.swift`, pinned on `condition_groups` in `tests/fixtures/family_history_v1.json`.
 */
internal fun conditionGroups(items: List<List<ConditionKey>>): List<Int> {
    val (coded, uncoded) = items.indices.partition { i -> items[i].any { it.code != null } }
    // An item merged from two code systems can agree with another on one code and differ on the other.
    val byCode = mutableListOf<MutableList<Int>>()
    for (i in coded) {
        val part = byCode.find { p ->
            val held = p.flatMap { items[it] }
            items[i].any { a -> a.code != null && held.any { it.codeSystem == a.codeSystem && it.code == a.code } } &&
                !conflicting(items[i], held)
        }
        if (part != null) part += i else byCode += mutableListOf(i)
    }
    val groups = mutableListOf<MutableList<Int>>()
    for (part in byCode + uncoded.map { listOf(it) }) {
        val keys = part.flatMap { items[it] }
        val group = groups.find { g -> fits(keys, g.flatMap { items[it] }) }
        if (group != null) group += part else groups += part.toMutableList()
    }
    return items.indices.map { i -> groups.first { i in it }.min() }
}

private fun conflicting(a: List<ConditionKey>, b: List<ConditionKey>) = a.any { x ->
    b.any { x.code != null && it.code != null && x.codeSystem == it.codeSystem && x.code != it.code }
}

private fun fits(a: List<ConditionKey>, b: List<ConditionKey>) =
    !conflicting(a, b) && a.any { x -> b.any { sameCondition(x, it) } }

/**
 * [conditionGroups] across several people (Android's cards; the other clients list one row per
 * person). An item that fits two others which rule each other out ("Diabetes" beside E10 and E11)
 * says nothing about which one it is, so it is grouped only with items recorded exactly alike:
 * nobody is counted under a code not recorded for them, whatever the order.
 */
internal fun conditionGroupsAcrossPeople(items: List<List<ConditionKey>>): List<Int> {
    fun identity(i: Int): Set<Any> = items[i].filter { it.code != null }.map { it.codeSystem to it.code }.toSet()
        .ifEmpty { items[i].map { it.name }.toSet() }
    val unclearIdentities = items.indices.filter { i ->
        val rivals = items.filter { fits(items[i], it) }
        rivals.any { a -> rivals.any { conflicting(a, it) } }
    }.map(::identity).toSet()
    val (unclear, clear) = items.indices.partition { identity(it) in unclearIdentities }
    val first = conditionGroups(clear.map(items::get)).map(clear::get)
    return items.indices.map { i ->
        if (i in unclear) unclear.first { identity(it) == identity(i) } else first[clear.indexOf(i)]
    }
}

/** Active = no end date, or an end date still in the future. Mirrors the server's `is_active_condition`. */
internal fun isActiveCondition(endedOn: String?, today: String = todayDate().toString()): Boolean =
    endedOn.isNullOrEmpty() || endedOn > today

/**
 * The person's ACTIVE condition with this identity that a NEW record would duplicate. A new record
 * that is itself resolved (`newEndedOn` in the past) duplicates nothing, exactly as on the server.
 * When several match, the oldest by diagnosis date wins (undated last, ties to the later row of the
 * newest-first list): the closest the client gets to the server's oldest-created copy, which is the
 * one the hub list keeps. TWIN: web `activeConditionMatch`.
 */
internal fun activeConditionMatch(
    records: List<RecordOut>,
    title: String,
    codeSystem: String?,
    code: String?,
    newEndedOn: String? = null,
    today: String = todayDate().toString(),
): RecordOut? {
    if (!isActiveCondition(newEndedOn, today)) return null
    val key = conditionKey(title, codeSystem, code)
    var oldest: RecordOut? = null
    for (r in records) {
        if (r.record_type != "condition" || !isActiveCondition(r.ended_on, today)) continue
        if (!sameCondition(key, conditionKey(r.title, r.code_system, r.code))) continue
        if (oldest == null || (r.occurred_on ?: "9999") <= (oldest.occurred_on ?: "9999")) oldest = r
    }
    return oldest
}

/** Byte-identical on every client. */
internal fun conditionExistsCopy(personName: String): String =
    "$personName already has this condition on their record."

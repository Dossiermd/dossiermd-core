package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import java.util.Locale

/*
 * Which reads came back without their private entries. A phone that holds no private key (after a
 * 72-hour recovery) gets every list less its private entries, and the server says so in this
 * response header; a page then says so too, because a list that looks whole can hide a medicine.
 *
 * TWIN: web `lib/privateOmitted.ts` ↔ iOS `UI/PrivateOmitted.swift`: the header, the copy, the path
 * rule and the reset, and for the two phones the pages, pinned by
 * tests/fixtures/private_omitted_v1.json.
 */
const val PRIVATE_OMITTED_HEADER = "X-Vault-Private-Omitted"
const val PRIVATE_OMITTED_MESSAGE =
    "Private entries are left out, because this device doesn't have the key for them."
/** What an empty list says then: nothing found is no proof that there is nothing. */
internal const val PRIVATE_NONE_SHOWN = "None shown. Private entries are left out."
/** For the widgets, where every character counts. TWIN: iOS WidgetSnapshot.swift. */
internal const val PRIVATE_OMITTED_SHORT = "Private entries left out."

private const val LINKS = "document-links"
/** The resource of one record's linked files. */
internal fun linkedDocumentsOf(recordId: String) = "$LINKS/${recordId.lowercase(Locale.ROOT)}"

private val UUID_PART = Regex("^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")

/** [resource] is the last part of the path that isn't an id ("lab-panels"); [memberId] is whose
 *  entries, or null for a read of the whole family. */
data class OmittedRead(val resource: String, val memberId: String?)

/** What the read at [key] (a path with its query, and `#<hub id>` for a condition page) was for. */
internal fun omittedRead(key: String): OmittedRead? {
    val hubId = key.substringAfter('#', "")
    val address = key.substringBefore('#')
    val parts = address.substringBefore('?').split('/').filter { it.isNotEmpty() }
    val last = parts.lastOrNull { !UUID_PART.matches(it) } ?: return null
    // One record's linked files say so on that record only.
    val resource = if (last == LINKS) linkedDocumentsOf(parts[parts.indexOf("records") + 1]) else last
    val inQuery = address.substringAfter('?', "").split('&')
        .firstOrNull { it.startsWith("member_id=") }?.substringAfter('=')
    val inPath = parts.getOrNull(parts.indexOf("members") + 1).takeIf { "members" in parts }
    return OmittedRead(
        if (hubId.isEmpty()) resource else "$resource/$hubId",
        (inQuery ?: inPath)?.lowercase(Locale.ROOT),
    )
}

/** What a page changes while it asks the same question. */
private val MOVING = setOf("start", "end", "since", "until", "q")

/** The same question asked again, whatever its dates or search words are now: the same list, person,
 *  filters and page. */
internal fun omittedReadShape(key: String): String {
    val address = key.substringBefore('#')
    val names = address.substringAfter('?', "").split('&').filter { it.isNotEmpty() }
        .map { if (it.substringBefore('=') in MOVING) it.substringBefore('=') else it }
    return "${address.substringBefore('?')}?${names.sorted().joinToString("&")}#${key.substringAfter('#', "")}"
        .lowercase(Locale.ROOT)
}

/** Snapshot state, so it is safe to write from the OkHttp threads, like [OfflineState]. */
object PrivateOmitted {
    private var reads by mutableStateOf<Set<String>>(emptySet())
    /** The offline copies of [family] that lack private entries: dataset to resource. Each entry
     *  changes only when its copy is written again ([com.dossiermd.data.offline.VaultSync]). */
    private var saved by mutableStateOf<Map<String, String>>(emptyMap())
    /** The resources of [saved] when the phone came back online: rows from those copies can still
     *  be on screen, so each counts until the page's own read of that list ([readLive]) or the
     *  next page. */
    private var fromCopies by mutableStateOf<Set<String>>(emptySet())
    private var readLive by mutableStateOf<Set<OmittedRead>>(emptySet())
    /** The family on screen. */
    private var family by mutableStateOf<String?>(null)
    /** The [reads] answered before the private key arrived: their rows are still short. */
    private val beforeKey = mutableSetOf<String>()

    /** How often a private key has arrived: taken when a read is sent, for [note]. */
    @Volatile
    var arrivals = 0
        private set
    private val answers = mutableMapOf<OmittedRead, Int>()

    /** Remember what the latest answer to this read said. A condition page's tiles are one address
     *  for every page of a person, so they are kept by [hubId]. */
    @Synchronized
    fun note(path: String, omitted: Boolean, hubId: String? = null, sentAt: Int = arrivals) {
        val families = path.indexOf("/families/").takeIf { it >= 0 } ?: return
        val key = path.substring(families) + hubId?.let { "#$it" }.orEmpty()
        val read = omittedRead(key)
        if (omitted && read != null) answers.merge(read, 1, Int::plus)
        if (read != null && read.resource in fromCopies && wholeList(key) && family?.let { isOf(it, key) } == true) readLive += read
        if (omitted) {
            if (sentAt == arrivals) beforeKey -= key else beforeKey += key
            if (key !in reads) reads = reads + key
            if (sentAt != arrivals) OfflineState.refreshReads()
            return
        }
        // A page can ask again with other dates, and never repeat the address noted before the key.
        val again = if (beforeKey.isEmpty()) null else omittedReadShape(key)
        val ended = reads.filterTo(mutableSetOf()) { it == key || (it in beforeKey && omittedReadShape(it) == again) }
        beforeKey -= ended
        if (ended.isNotEmpty()) reads = reads - ended
    }

    /** How many answers so far left something out of [resource]: a rise across a fetch means that
     *  fetch did (or one beside it, which errs towards saying so). */
    @Synchronized
    fun answers(resource: String): Int = answers.entries.sumOf { if (it.key.resource == resource) it.value else 0 }

    /** The same for the reads of one person, or with null of the whole family. */
    @Synchronized
    fun answers(resource: String, memberId: String?): Int =
        answers[OmittedRead(resource, memberId?.lowercase(Locale.ROOT))] ?: 0

    /** Forget everything: another login's lists. */
    @Synchronized
    fun clear() {
        reads = emptySet()
        beforeKey.clear()
        saved = emptyMap()
        fromCopies = emptySet()
        readLive = emptySet()
        family = null
    }

    /** This phone now holds the family's private key. Rows already read are still short, so each
     *  note stays until its list is read again, which is asked for here. */
    fun keyArrived(familyId: String) {
        synchronized(this) {
            arrivals++
            val short = reads.filter { isOf(familyId, it) }
            if (short.isEmpty()) return
            beforeKey += short
        }
        OfflineState.refreshReads()
    }

    /** The phone is back online, with rows from the offline copies still on screen. */
    @Synchronized
    fun backOnline() {
        fromCopies = saved.values.toSet()
        readLive = emptySet()
    }

    /** Another page is on screen, and it reads its own lists: rows short from before the key or
     *  from an offline copy went with the page before it. */
    @Synchronized
    fun pageOpened() {
        reads = reads - beforeKey
        beforeKey.clear()
        fromCopies = emptySet()
    }

    /** The family on screen, and which of its offline copies lack private entries. */
    @Synchronized
    fun show(familyId: String, copies: Map<String, String>) {
        if (family != familyId) fromCopies = emptySet()
        family = familyId
        saved = copies
    }

    /** Whether a read of one of [resources] left private entries out. With a person, only reads of
     *  that person count: a whole-family read can't say whose entries are missing. The offline copy
     *  is read as a whole family, so offline it counts for everyone. */
    fun has(resources: List<String>, memberId: String?): Boolean {
        val offline = OfflineState.offline
        if (offline && saved.values.any { it in resources }) return true
        if (!offline && fromCopies.any { it in resources && OmittedRead(it, memberId?.lowercase(Locale.ROOT)) !in readLive }) return true
        val person = memberId?.takeUnless { offline }?.lowercase(Locale.ROOT)
        return reads.any { key ->
            val read = omittedRead(key)
            read != null && read.resource in resources &&
                if (person == null) family?.let { isOf(it, key) } ?: true else read.memberId == person
        }
    }

    /** Whether the page of [resource] at [offset] left private entries out: it can then be short,
     *  or empty, without being the last. */
    fun pageLeftOut(familyId: String, resource: String, offset: Int): Boolean = reads.any { key ->
        isOf(familyId, key) && omittedRead(key)?.resource == resource &&
            (Regex("[?&]offset=(\\d+)").find(key)?.groupValues?.get(1)?.toIntOrNull() ?: 0) == offset
    }

    /** Not a count or one filtered part, which says nothing about the rows on screen. */
    private fun wholeList(key: String) = key.substringAfter('?', "").split('&')
        .none { it == "limit=1" || (it.isNotEmpty() && it.substringBefore('=') !in MOVING + setOf("member_id", "limit", "offset")) }

    private fun isOf(familyId: String, key: String) = key.startsWith("/families/$familyId/", ignoreCase = true)
}

/** [resources] are the lists a page shows that can hold private entries. [family]: it shows the
 *  whole family, or reads it whole and picks one person's entries out. */
internal data class PageReads(val resources: List<String>, val family: Boolean = false)

private val EVERYTHING = listOf(
    "records", "documents", "collections", "lab-panels", "lab-results", "supplements", "supplement-intakes",
    "events", "cycle-logs", "pregnancies", "treatment-cycles", "genetic-variants", "hubs", "hereditary-risk",
)

/** By the first part of the route. TWIN: iOS `PAGES_WITH_PRIVATE_ENTRIES`. */
internal val PAGES_WITH_PRIVATE_ENTRIES: Map<String, PageReads> = mapOf(
    "home" to PageReads(listOf("records", "supplements", "supplement-intakes", "events", "treatment-cycles", "cycle-logs", "pregnancies"), family = true),
    "me" to PageReads(listOf("records", "supplements", "supplement-intakes", "events")),
    "trends" to PageReads(listOf("supplements", "supplement-intakes", "treatment-cycles", "cycle-logs", "pregnancies")),
    "records" to PageReads(listOf("records", "supplements", "lab-panels", "documents")),
    "all-entries" to PageReads(listOf("supplements", "supplement-intakes")),
    "people" to PageReads(EVERYTHING, family = true),
    "person" to PageReads(EVERYTHING),
    "family-tree" to PageReads(listOf("records"), family = true),
    "history" to PageReads(listOf("family-history", "hereditary-risk", "records"), family = true),
    "caregiver" to PageReads(listOf("overview"), family = true),
    "calendar" to PageReads(listOf("events"), family = true),
    "reminders" to PageReads(listOf("events", "supplements", "treatment-cycles"), family = true),
    "log" to PageReads(listOf("events"), family = true),
    "measurements" to PageReads(listOf("supplements", "supplement-intakes")),
    "sleep" to PageReads(listOf("events")),
    "journal" to PageReads(listOf("records")),
    "screening" to PageReads(listOf("events", "hereditary-risk")),
    "exercise" to PageReads(listOf("events")),
    "assessments" to PageReads(listOf("events")),
    "nutrition" to PageReads(listOf("supplements")),
    "hubs" to PageReads(listOf("hubs")),
    "condition" to PageReads(listOf("records", "hubs"), family = true),
    "treatments" to PageReads(listOf("treatment-cycles")),
    "genetics" to PageReads(listOf("genetic-variants")),
    "careteam" to PageReads(listOf("records"), family = true),
    "allergies" to PageReads(listOf("records"), family = true),
    "yearreview" to PageReads(listOf("events", "supplements")),
    "cycle" to PageReads(listOf("cycle-logs", "events", "pregnancies")),
    "intimacy" to PageReads(listOf("cycle-logs")),
    "pregnancy" to PageReads(listOf("pregnancies")),
    "medical-history" to PageReads(listOf("records", "events", "lab-panels", "hubs")),
    "labs" to PageReads(listOf("lab-panels", "lab-results")),
    "supplements" to PageReads(listOf("supplements", "supplement-intakes")),
    "medications" to PageReads(listOf("supplements", "supplement-intakes")),
    "documents" to PageReads(listOf("documents", "collections", "records"), family = true),
    "document" to PageReads(listOf("records"), family = true),
    "collection" to PageReads(listOf("collections", "records"), family = true),
    "extract" to PageReads(listOf("documents"), family = true),
    "search" to PageReads(listOf("search"), family = true),
    "notifications" to PageReads(listOf("notifications"), family = true),
)

/** One quiet line: this page left private entries out. Never dismissible, because a page that looks
 *  whole could hide a medicine. TWIN: web `PrivateOmittedLine` ↔ iOS `PrivateOmittedLine`. */
@Composable
fun PrivateOmittedLine(resources: List<String>, memberId: String?, modifier: Modifier = Modifier) {
    if (!PrivateOmitted.has(resources, memberId)) return
    Row(
        modifier.fillMaxWidth().padding(vertical = 6.dp).testTag("private.omitted"),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(
            Icons.Outlined.Lock,
            contentDescription = null,
            modifier = Modifier.size(16.dp),
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(
            PRIVATE_OMITTED_MESSAGE,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f).semantics { liveRegion = LiveRegionMode.Polite },
        )
    }
}

/** The line for the page at [route], mounted once in the shell. */
@Composable
internal fun PagePrivateOmittedLine(route: String?, memberId: String?, hubId: String?) {
    val page = route.orEmpty().substringBefore('?').substringBefore('/')
    val reads = PAGES_WITH_PRIVATE_ENTRIES[page] ?: return
    val hub = hubId.takeIf { page == "hubs" }
    PrivateOmittedLine(
        if (hub != null) listOf("hub-data/$hub") else reads.resources,
        memberId.takeUnless { reads.family || hub != null },
        Modifier.padding(horizontal = 18.dp),
    )
}

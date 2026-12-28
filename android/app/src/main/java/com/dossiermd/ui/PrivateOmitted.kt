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
import androidx.compose.runtime.DisposableEffect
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

/** Snapshot state, so it is safe to write from the OkHttp threads, like [OfflineState]. */
object PrivateOmitted {
    private var reads by mutableStateOf<Set<String>>(emptySet())
    /** The offline copies of [family] that lack private entries: dataset to resource. Each entry
     *  changes only when its copy is written again ([com.dossiermd.data.offline.VaultSync]). */
    private var saved by mutableStateOf<Map<String, String>>(emptyMap())
    /** The family on screen. */
    private var family by mutableStateOf<String?>(null)

    // Rows already on screen can lack private entries that the next answer will hold: those read
    // before the private key arrived ([old]) and those from an offline copy once the phone is back
    // online ([fromCopies], resources). Both start a round, and count until every open list has
    // been read again in it, or closed.
    private var old by mutableStateOf<Set<String>>(emptySet())
    private var fromCopies by mutableStateOf<Set<String>>(emptySet())
    private var round = 0
    /** The open lists, and the round each was last read in (or first asked for). */
    private val lists = mutableMapOf<Any, Int>()

    /** How often a private key has arrived: taken when a read is sent, for [note]. */
    @Volatile
    var arrivals = 0
        private set
    /** The arrival the open lists were last read again for. */
    var rereadFor by mutableStateOf(0)
        private set
    /** Reads answered short after a key they were sent without had arrived, for [pageLeftOut]. */
    private val lateReads = mutableSetOf<String>()
    private val answers = mutableMapOf<OmittedRead, Int>()

    /** Remember what the latest answer to this read said. A condition page's tiles are one address
     *  for every page of a person, so they are kept by [hubId]. */
    @Synchronized
    fun note(path: String, omitted: Boolean, hubId: String? = null, sentAt: Int = arrivals) {
        val families = path.indexOf("/families/").takeIf { it >= 0 } ?: return
        val key = path.substring(families) + hubId?.let { "#$it" }.orEmpty()
        if (omitted) omittedRead(key)?.let { answers.merge(it, 1, Int::plus) }
        if (omitted && sentAt != arrivals) {
            // Sent without the key that has arrived since. Reading the lists again drops this
            // answer, and every other one still on its way.
            lateReads += key
            if (rereadFor == arrivals) return
            old = old + key
            readAgain()
            return
        }
        lateReads -= key
        if ((key in reads) != omitted) reads = if (omitted) reads + key else reads - key
    }

    private fun readAgain() {
        rereadFor = arrivals
        startRound()
        OfflineState.refreshReads()
    }

    private fun startRound() {
        round++
        settle()
    }

    private fun settle() {
        if (lists.values.any { it < round }) return
        old = emptySet()
        fromCopies = emptySet()
    }

    /** A read of [list] starts, in the round returned, for [answered]. */
    @Synchronized
    fun begin(list: Any): Int {
        lists.putIfAbsent(list, round)
        return round
    }

    /** The rows of [list] now come from a read that started in round [begun]. */
    @Synchronized
    fun answered(list: Any, begun: Int) {
        lists[list] = begun
        settle()
    }

    /** [list] and its rows left the screen. */
    @Synchronized
    fun closed(list: Any) {
        lists.remove(list)
        settle()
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
        old = emptySet()
        lateReads.clear()
        saved = emptyMap()
        fromCopies = emptySet()
        family = null
    }

    /** This phone now holds the family's private key. Rows already read are still short, so their
     *  notes stay until the open lists are read again, which is asked for here. */
    @Synchronized
    fun keyArrived(familyId: String) {
        arrivals++
        val short = reads.filterTo(mutableSetOf()) { isOf(familyId, it) }
        if (short.isEmpty()) return
        reads = reads - short
        old = old + short
        readAgain()
    }

    /** The phone is back online, with rows from the offline copies still on screen. */
    @Synchronized
    fun backOnline() {
        fromCopies = saved.values.toSet()
        startRound()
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
        if (!offline && fromCopies.any { it in resources }) return true
        val person = memberId?.takeUnless { offline }?.lowercase(Locale.ROOT)
        return (reads + old).any { key ->
            val read = omittedRead(key)
            read != null && read.resource in resources &&
                if (person == null) family?.let { isOf(it, key) } ?: true else read.memberId == person
        }
    }

    /** Whether the page of [resource] at [offset] left private entries out: it can then be short,
     *  or empty, without being the last. */
    @Synchronized
    fun pageLeftOut(familyId: String, resource: String, offset: Int): Boolean = (reads + lateReads).any { key ->
        isOf(familyId, key) && omittedRead(key)?.resource == resource &&
            (Regex("[?&]offset=(\\d+)").find(key)?.groupValues?.get(1)?.toIntOrNull() ?: 0) == offset
    }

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

/** Tells [PrivateOmitted] when the rows of [list] leave the screen. */
@Composable
internal fun ForgetClosedList(list: Any) {
    DisposableEffect(list) { onDispose { PrivateOmitted.closed(list) } }
}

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

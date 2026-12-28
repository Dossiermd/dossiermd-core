package com.dossiermd.data.offline

import com.dossiermd.data.AppGson
import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.google.gson.reflect.TypeToken
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.updateAndGet
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import retrofit2.HttpException
import retrofit2.Response

/**
 * People DossierMD itself has said are gone (404) or not allowed (403). No saved copy may show them,
 * after a restart too, until DossierMD answers for them again: a lost connection is not permission.
 * A refusal is held in memory before it is written, so a full disk can't undo it.
 * TWIN: iOS Data/Offline/RefusedPeople.swift.
 */
class RefusedPeople internal constructor(private val vault: OfflineVault) {
    /** By (user, family): each refused person's id and the status DossierMD answered with. */
    val states = MutableStateFlow<Map<Pair<String, String>, Map<String, Int>>>(emptyMap())

    /** Moves with every refusal. An answer asked for before the last one can't lift it. */
    @Volatile var epoch: Long = 0L
        private set

    /** Throws [SavedCopyUnreadableException] when the list is there and doesn't open: nobody saved may
     *  be shown then, because nothing says who was refused. */
    fun of(userId: String, familyId: String): Map<String, Int> {
        val owner = userId to familyId
        states.value[owner]?.let { return it }
        val stored = vault.read(userId, familyId, VaultDatasets.REFUSED_PEOPLE)?.first
        if (stored == null && vault.hasSnapshot(userId, familyId, VaultDatasets.REFUSED_PEOPLE)) throw SavedCopyUnreadableException()
        val people: Map<String, Int> = if (stored == null) emptyMap() else runCatching {
            AppGson.fromJson(stored, object : TypeToken<Map<String, Int>>() {})
        }.getOrNull() ?: throw SavedCopyUnreadableException()
        // A refusal that landed while the file was being read is newer than the file.
        return states.updateAndGet { if (owner in it) it else it + (owner to people) }.getValue(owner)
    }

    fun refuse(userId: String, familyId: String, memberId: String, status: Int): Unit = synchronized(vault) {
        val owner = userId to familyId
        if (vault.activeScope() != owner) return
        epoch++
        val before = runCatching { of(userId, familyId) }.getOrNull()
        if (before?.get(memberId) == status) return
        val after = before.orEmpty() + (memberId to status)
        states.value += (owner to after)
        // Saved explanations are found by record, not by person, and are only a cache.
        RecordExplanationCache(vault).forgetAll(userId, familyId)
        val written = runCatching { vault.write(userId, familyId, VaultDatasets.REFUSED_PEOPLE, AppGson.toJson(after)) }.isSuccess
        // What can't be remembered after a restart must have nothing left to show.
        if (before == null || !written) forgetCopies(userId, familyId)
    }

    /** DossierMD answered for [memberIds] in a read that was sent when the epoch was [asked]. */
    fun answered(userId: String, familyId: String, memberIds: Collection<String>, asked: Long): Unit = synchronized(vault) {
        val owner = userId to familyId
        if (vault.activeScope() != owner || epoch != asked) return
        val before = try {
            of(userId, familyId)
        } catch (_: SavedCopyUnreadableException) {
            // A key store that fails for a moment is not damage: the list stands, and is read again later.
            if (vault.open(userId, familyId, VaultDatasets.REFUSED_PEOPLE) == SavedFile.CannotOpen(damaged = false)) return
            // Start again: whoever was on the list can't be told apart, so no older copy may stay.
            RecordExplanationCache(vault).forgetAll(userId, familyId)
            forgetCopies(userId, familyId)
            null
        }
        val after = before.orEmpty() - memberIds.toSet()
        if (after == before) return
        states.value += (owner to after)
        runCatching {
            if (after.isEmpty()) vault.remove(userId, familyId, VaultDatasets.REFUSED_PEOPLE)
            else vault.write(userId, familyId, VaultDatasets.REFUSED_PEOPLE, AppGson.toJson(after))
        }
    }

    /** Deletes every copy that holds people. The next refresh writes them again. */
    private fun forgetCopies(userId: String, familyId: String) {
        val copies = vault.datasetFiles(userId, familyId, "").filter { name ->
            name in VaultDatasets.OF_PEOPLE || VaultDatasets.OF_PEOPLE_PREFIXES.any(name::startsWith)
        }
        copies.forEach { runCatching { vault.remove(userId, familyId, it) } }
    }

    internal fun forget(userId: String? = null) {
        states.value = if (userId == null) emptyMap() else states.value.filterKeys { it.first != userId }
    }
}

/** What a read about a refused person answers, with the status DossierMD gave. */
internal fun personRefusal(status: Int) = HttpException(Response.error<Any>(
    status, "{\"detail\":\"This person isn't available.\"}".toResponseBody("application/json".toMediaType()),
))

/** A saved answer less every row about a [refused] person, or null when all of it is about one.
 *  A person's own row is known by its `id`, every other by its `member_id`. */
internal fun withoutPeople(json: String, refused: Set<String>, dataset: String): String? {
    val key = if (dataset == VaultDatasets.MEMBERS) "id" else "member_id"
    var leftOut = false
    fun about(row: JsonElement): Boolean =
        row is JsonObject && row[key]?.takeIf { it.isJsonPrimitive }?.asString in refused
    fun kept(value: JsonElement): JsonElement = when (value) {
        is JsonArray -> JsonArray().apply { value.forEach { if (about(it)) leftOut = true else add(kept(it)) } }
        is JsonObject -> JsonObject().apply { value.entrySet().forEach { (name, part) -> add(name, kept(part)) } }
        else -> value
    }
    val answer = JsonParser.parseString(json)
    if (about(answer)) return null
    val rest = kept(answer)
    // The records of everyone else are then not all the records of the family ([RecordsSnapshot]).
    if (leftOut && dataset == VaultDatasets.RECORDS) rest.asJsonObject.addProperty("people_left_out", true)
    return rest.toString()
}

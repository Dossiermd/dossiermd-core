package com.dossiermd.data

import android.util.Base64
import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.TypeAdapter
import com.google.gson.TypeAdapterFactory
import com.google.gson.reflect.TypeToken
import com.google.gson.stream.JsonReader
import com.google.gson.stream.JsonToken
import com.google.gson.stream.JsonWriter
import java.io.IOException
import java.io.StringReader
import java.net.URI
import java.security.SecureRandom
import java.time.OffsetDateTime

// TWIN: ios/DossierMD/Data/NativeCredentials.swift. Representation only; no storage/network.
private fun unavailable(): Nothing = throw IOException("Credentials unavailable")

// UTF-8 limits: 256 KiB per encoded item, 128 KiB per payload or seal (including
// lock-mode payloads). Bound JSON before parsing, fields before nested parsing/decryption.
// These leave room for two 16-KiB tokens, JSON escaping and base64/sealer overhead.
private const val CREDENTIAL_ITEM_MAX_BYTES = 256 * 1024
private const val CREDENTIAL_FIELD_MAX_BYTES = 128 * 1024

private fun credentialSize(value: String, maxBytes: Int) {
    // Count without allocating an encoded copy, stopping as soon as the limit is exceeded.
    var bytes = 0
    var index = 0
    while (index < value.length) {
        val point = Character.codePointAt(value, index)
        if (point in 0xD800..0xDFFF) unavailable()
        bytes += when {
            point <= 0x7F -> 1
            point <= 0x7FF -> 2
            point <= 0xFFFF -> 3
            else -> 4
        }
        if (bytes > maxBytes) unavailable()
        index += Character.charCount(point)
    }
}

private fun credentialText(value: String?): String {
    if (value == null) unavailable()
    credentialSize(value, 16 * 1024)
    if (value.isBlank() || value.any { Character.isISOControl(it) }) unavailable()
    return value
}

internal fun normalizedApiBase(value: String): String {
    val base = value.trim().let { if (it.endsWith('/')) it else "$it/" }
    val uri = try { URI(base) } catch (_: Exception) { unavailable() }
    if (uri.scheme !in setOf("https", "http") || uri.host.isNullOrBlank() ||
        uri.rawUserInfo != null || uri.rawQuery != null || uri.rawFragment != null) unavailable()
    return base
}

private fun normalizedTokenType(value: String?): String = value ?: "bearer"

data class SessionMetadata(
    val session_id: String,
    val refresh_generation: Long,
    val session_expires_at: String,
    val idle_expires_at: String,
)

private fun metadata(
    sid: String?, generation: Long?, absolute: String?, idle: String?,
): SessionMetadata? {
    if (listOf(sid, generation, absolute, idle).all { it == null }) return null
    if (sid == null || generation == null || absolute == null || idle == null || generation < 0 ||
        !sid.matches(Regex("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"))) unavailable()
    try {
        // Parse shape only. Neither these dates nor a refresh JWT determine local expiry.
        val shape = Regex("[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})")
        if (!absolute.matches(shape) || !idle.matches(shape)) unavailable()
        OffsetDateTime.parse(absolute)
        OffsetDateTime.parse(idle)
    } catch (_: Exception) { unavailable() }
    return SessionMetadata(sid, generation, absolute, idle)
}

fun TokenPair.sessionMetadata(): SessionMetadata? {
    credentialText(access_token)
    credentialText(refresh_token)
    if ((transport ?: "native") != "native" || normalizedTokenType(token_type) != "bearer") unavailable()
    val group = metadata(session_id, refresh_generation, session_expires_at, idle_expires_at) ?: return null
    // Reconcile the complete native group with the server's actual wire DTO, never BrowserSessionOut.
    val native = NativeSessionOut(
        access_token, refresh_token, group.session_id, group.refresh_generation,
        group.session_expires_at, group.idle_expires_at, transport ?: "native", normalizedTokenType(token_type),
    )
    return SessionMetadata(native.session_id, native.refresh_generation, native.session_expires_at, native.idle_expires_at)
}

fun LoginResult.tokenPair(): TokenPair = TokenPair(
    credentialText(access_token), credentialText(refresh_token), normalizedTokenType(token_type),
    session_id, refresh_generation, session_expires_at, idle_expires_at, transport ?: "native",
)

private const val BASE64_FLAGS = Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING

internal fun newRefreshRequestId(): String = try {
    val bytes = ByteArray(32)
    SecureRandom().nextBytes(bytes)
    Base64.encodeToString(bytes, BASE64_FLAGS)
} catch (_: Exception) { unavailable() }

private fun validateRequestId(value: String) {
    if (!value.matches(Regex("[A-Za-z0-9_-]{43}"))) unavailable()
    val bytes = try { Base64.decode(value, BASE64_FLAGS) } catch (_: Exception) { unavailable() }
    if (bytes.size != 32 || Base64.encodeToString(bytes, BASE64_FLAGS) != value) unavailable()
}

/** Gson's Long adapter may truncate fractions. Keep only this response bridge strict. */
class NativeCredentialResponseAdapter : TypeAdapterFactory {
    override fun <T> create(gson: Gson, type: TypeToken<T>): TypeAdapter<T>? {
        if (type.rawType != TokenPair::class.java && type.rawType != LoginResult::class.java) return null
        val delegate = gson.getDelegateAdapter(this, type)
        val jsonAdapter = gson.getAdapter(JsonElement::class.java)
        return object : TypeAdapter<T>() {
            override fun read(input: JsonReader): T {
                try {
                    val json = jsonAdapter.read(input)
                    if (json.isJsonObject) json.asJsonObject.optionalLong("refresh_generation")
                    return delegate.fromJsonTree(json)
                } catch (_: Exception) { unavailable() }
            }
            override fun write(output: JsonWriter, value: T) = delegate.write(output, value)
        }
    }
}

private fun JsonObject.optionalLong(key: String): Long? {
    val value = get(key)?.takeUnless { it.isJsonNull } ?: return null
    if (!value.isJsonPrimitive || !value.asJsonPrimitive.isNumber) unavailable()
    return try { value.asBigDecimal.longValueExact() } catch (_: Exception) { unavailable() }
}

private fun JsonObject.optionalString(key: String): String? {
    val value = get(key)?.takeUnless { it.isJsonNull } ?: return null
    if (!value.isJsonPrimitive || !value.asJsonPrimitive.isString) unavailable()
    return value.asString
}

private fun jsonObject(value: String): JsonObject = try {
    credentialSize(value, CREDENTIAL_ITEM_MAX_BYTES)
    JsonReader(StringReader(value)).use { input ->
        val json = AppGson.getAdapter(JsonElement::class.java).read(input)
        if (!json.isJsonObject || input.peek() != JsonToken.END_DOCUMENT) unavailable()
        json.asJsonObject
    }
} catch (_: Exception) { unavailable() }

data class CredentialRecord(
    val api_base: String,
    val refresh_token: String,
    val version: Int = 1,
    val access_token: String? = null,
    val session_id: String? = null,
    val refresh_generation: Long? = null,
    val session_expires_at: String? = null,
    val idle_expires_at: String? = null,
    val pending_request_id: String? = null,
    val refresh_superseded: Boolean = false,
    // A password change that was sent and has no known outcome yet ([TokenStore.beginPasswordChange]).
    val pending_change_id: String? = null,
) {
    override fun toString() = "CredentialRecord([redacted])"

    private fun validate(apiBase: String) {
        if (version != 1 || api_base != normalizedApiBase(apiBase)) unavailable()
        credentialText(refresh_token)
        access_token?.let { credentialText(it) }
        metadata(session_id, refresh_generation, session_expires_at, idle_expires_at)
        pending_request_id?.let { validateRequestId(it) }
        pending_change_id?.let { validateRequestId(it) }
    }

    fun encode(includeAccess: Boolean): String {
        validate(api_base)
        val json = AppGson.toJsonTree(this).asJsonObject
        if (!includeAccess) json.remove("access_token")
        return json.toString().also { credentialSize(it, CREDENTIAL_ITEM_MAX_BYTES) }
    }

    companion object {
        fun fromPair(pair: TokenPair, apiBase: String): CredentialRecord {
            val group = pair.sessionMetadata()
            return CredentialRecord(
                api_base = normalizedApiBase(apiBase), refresh_token = pair.refresh_token,
                access_token = pair.access_token, session_id = group?.session_id,
                refresh_generation = group?.refresh_generation, session_expires_at = group?.session_expires_at,
                idle_expires_at = group?.idle_expires_at,
            )
        }

        fun decode(value: String, apiBase: String): CredentialRecord {
            val json = jsonObject(value)
            if (json.optionalLong("version") != 1L) unavailable()
            val superseded = json.get("refresh_superseded")
            if (superseded != null && (!superseded.isJsonPrimitive || !superseded.asJsonPrimitive.isBoolean)) unavailable()
            return CredentialRecord(
                api_base = json.optionalString("api_base") ?: unavailable(),
                refresh_token = json.optionalString("refresh_token") ?: unavailable(),
                access_token = json.optionalString("access_token"), session_id = json.optionalString("session_id"),
                refresh_generation = json.optionalLong("refresh_generation"),
                session_expires_at = json.optionalString("session_expires_at"),
                idle_expires_at = json.optionalString("idle_expires_at"),
                pending_request_id = json.optionalString("pending_request_id"),
                refresh_superseded = superseded?.asBoolean ?: false,
                pending_change_id = json.optionalString("pending_change_id"),
            ).also { it.validate(apiBase) }
        }

        /** Only authenticated, already-unlocked old blob plaintext may enter this migration path. */
        fun decodeUnlocked(value: String, apiBase: String): CredentialRecord {
            credentialSize(value, CREDENTIAL_ITEM_MAX_BYTES)
            if (value.trimStart().startsWith('{') || value.trimStart().startsWith('[')) return decode(value, apiBase)
            return CredentialRecord(normalizedApiBase(apiBase), credentialText(value))
        }
    }
}

data class StoredCredentials(
    val mode: String,
    val payload: String,
    val version: Int = 1,
    val duress_seal: String? = null,
) {
    override fun toString() = "StoredCredentials([redacted])"

    private fun validate() {
        credentialSize(payload, CREDENTIAL_FIELD_MAX_BYTES)
        duress_seal?.let { credentialSize(it, CREDENTIAL_FIELD_MAX_BYTES) }
        if (version != 1 || mode !in setOf("none", "pin", "biometric") || payload.isBlank()) unavailable()
    }

    fun encode(): String {
        validate()
        return AppGson.toJson(this).also { credentialSize(it, CREDENTIAL_ITEM_MAX_BYTES) }
    }

    companion object {
        fun decode(value: String): StoredCredentials {
            val json = jsonObject(value)
            if (json.optionalLong("version") != 1L) unavailable()
            return StoredCredentials(
                mode = json.optionalString("mode") ?: unavailable(),
                payload = json.optionalString("payload") ?: unavailable(),
                duress_seal = json.optionalString("duress_seal"),
            ).also { it.validate() }
        }
    }
}

// TWIN: iOS NativeCredentials.swift; only the captured credential fence, or a refresh that asked
// about a password change ([TokenStore.saveRefreshed]), may replace a sid.
internal fun isSameSessionSuccessor(current: CredentialRecord, incoming: TokenPair): Boolean {
    val metadata = incoming.sessionMetadata() ?: return false
    val generation = current.refresh_generation ?: return false
    return metadata.session_id == current.session_id && (metadata.refresh_generation > generation ||
        (metadata.refresh_generation == generation && incoming.refresh_token == current.refresh_token))
}

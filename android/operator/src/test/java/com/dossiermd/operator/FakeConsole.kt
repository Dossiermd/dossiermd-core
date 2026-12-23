package com.dossiermd.operator

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy

/** A console that keeps the real one's rules for headers, cookies and epochs, and refuses what breaks them. */
class FakeConsole : Dispatcher() {
    private val server = MockWebServer().also { it.dispatcher = this }
    val origin get() = server.url("/").toString().removeSuffix("/")
    val calls = CopyOnWriteArrayList<String>()
    val broken = CopyOnWriteArrayList<String>()

    @Volatile var passwordRequired = false
    @Volatile var phoneKnown = true
    @Volatile var refreshStatus = 200
    /** A proxy in front of the console answers a renewal with its own page. */
    @Volatile var refreshPage = false
    @Volatile var loseNext: String? = null
    @Volatile var role = "super_admin"
    /** The pages' answers, by method and path. */
    val answers = ConcurrentHashMap<String, String>()
    /** What was sent, by path. */
    val sent = ConcurrentHashMap<String, JsonObject>()
    /** What the last confirmation was for. */
    @Volatile var confirmed: JsonObject? = null
    @Volatile var stepUpPassword = false
    @Volatile private var receipt: String? = null
    @Volatile private var receipts = 0
    @Volatile private var epoch = 0L
    @Volatile private var generation = 0

    /** Ends the access the app holds now, as its few minutes running out does. */
    fun expireAccess() { generation++ }

    fun close() = server.shutdown()

    fun count(path: String) = calls.count { it == path }

    override fun dispatch(request: RecordedRequest): MockResponse {
        val path = request.path!!.removePrefix("/api/").substringBefore("?")
        calls += path
        if (path == loseNext) {
            loseNext = null
            return MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        }
        val body = request.body.readUtf8().takeIf { it.isNotEmpty() }?.let { JsonParser.parseString(it).asJsonObject }
        if (request.method == "GET") {
            if (request.getHeader("Authorization") != "Bearer access-$generation") return refused(401, "token_invalid")
            return when (path) {
                "admin/auth/me" -> json("""{"id":"1","email":"ops@example.com","display_name":"Ops","role":"$role","is_active":true}""")
                "admin/auth/security-notices" -> json("""[{"id":"n","kind":"phone_added","created_at":"2026-12-23T10:00:00Z"}]""")
                "admin/stats" -> json(
                    """{"users":9,"active_users":7,"members":1,"records":1,"documents":1,"storage_bytes":2048,
                    "measurements":1,"lab_panels":1,"events":1,"connections":1,"shares":1,"audit_events":1,"superusers":0}""",
                )
                else -> answers["GET $path"]?.let(::json) ?: MockResponse().setResponseCode(404)
            }
        }
        body?.let { sent[path] = it }
        if (request.getHeader("X-Session-Transport") == null) return change(request, path)
        rule(path, "origin") { request.getHeader("Origin") == origin }
        rule(path, "csrf") { request.getHeader("X-DossierMD-CSRF") == "1" }
        rule(path, "transport") { request.getHeader("X-Session-Transport") == "browser" }
        val signedIn = path.startsWith("admin/auth/step-up/")
        rule(path, "bearer") { request.getHeader("Authorization") == "Bearer access-$generation".takeIf { signedIn } }
        val reading = path == "admin/auth/browser-context" && body!!["action"].asString == "read"
        if (!reading) {
            rule(path, "epoch") { request.getHeader("X-Auth-Context-Epoch") == epoch.toString() }
            rule(path, "context cookie") { "context=ctx" in request.getHeader("Cookie").orEmpty() }
        }
        return when (path) {
            "admin/auth/browser-context" -> {
                if (!reading) epoch = body!!["expected_epoch"].asLong + 1
                json("""{"context_id":"ctx","epoch":$epoch}""").addHeader("Set-Cookie", "context=ctx; Path=/; HttpOnly")
            }
            "admin/auth/phone/pair/options" ->
                if (body!!["password"].asString == PASSWORD) challenge(false) else refused(400, "operator_factor_invalid")
            "admin/auth/phone/pair/complete" -> json("""{"id":"p"}""").setResponseCode(201)
            "admin/auth/phone/options" -> challenge(passwordRequired)
            "admin/auth/factor/complete" -> when {
                !phoneKnown -> refused(400, "operator_factor_invalid")
                passwordRequired && body!!["password"]?.asString != PASSWORD ->
                    refused(400, "current_password_invalid", "The password is not right.")
                else -> session()
            }
            "admin/auth/step-up/options" -> { confirmed = body; challenge(stepUpPassword) }
            "admin/auth/step-up/complete" -> when {
                stepUpPassword && body!!["password"]?.asString != PASSWORD ->
                    refused(400, "current_password_invalid", "The password is not right.")
                else -> json("""{"receipt":"${"receipt-${++receipts}".also { receipt = it }}"}""")
            }
            "admin/auth/refresh" -> {
                rule(path, "refresh cookie") { "refresh=r" in request.getHeader("Cookie").orEmpty() }
                if (refreshPage) MockResponse().setBody("<html>Sign in</html>")
                else if (refreshStatus == 200) session() else refused(refreshStatus, "refused")
            }
            "admin/auth/logout" -> {
                rule(path, "target") { body!!["target_epoch"].asLong == epoch && body["context_id"].asString == "ctx" }
                MockResponse().setResponseCode(204)
            }
            else -> MockResponse().setResponseCode(404)
        }
    }

    /** A change: signed in, with the receipt of the confirmation just made, or none when none was. */
    private fun change(request: RecordedRequest, path: String): MockResponse {
        if (request.getHeader("Authorization") != "Bearer access-$generation") return refused(401, "token_invalid")
        rule(path, "receipt") { request.getHeader("X-Operator-Step-Up") == receipt }
        receipt = null
        val answer = answers["${request.method} $path"] ?: return MockResponse().setResponseCode(404)
        if (answer == LOST) return MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        return if (answer.isEmpty()) MockResponse().setResponseCode(204) else json(answer)
    }

    private fun rule(path: String, name: String, holds: () -> Boolean) {
        if (!holds()) broken += "$path: $name"
    }

    private fun session() = json("""{"access_token":"access-$generation"}""")
        .addHeader("Set-Cookie", "refresh=r$generation; Path=/api/admin/auth; HttpOnly")

    private fun challenge(password: Boolean) =
        json("""{"challenge_id":"c","options":{"challenge":"abc"},"password_required":$password}""")

    private fun json(body: String) = MockResponse().setHeader("Content-Type", "application/json").setBody(body)

    private fun refused(status: Int, code: String, message: String? = null) = json(
        JsonObject().apply {
            add("detail", JsonObject().apply { addProperty("code", code); message?.let { addProperty("message", it) } })
        }.toString(),
    ).setResponseCode(status)

    companion object {
        const val LOST = "lost"
        const val PASSWORD = "correct horse"
        val CODE = "A".repeat(43)
    }
}

/** Keys without a Keystore. [invalidated] is what a newly added fingerprint does. */
class FakeKeys : PhoneKeys {
    val held = mutableMapOf<String, KeyPair>()
    var invalidated = false

    override fun create(alias: String): ECPublicKey =
        KeyPairGenerator.getInstance("EC").apply { initialize(256) }.generateKeyPair().also { held[alias] = it }.public as ECPublicKey

    override fun signature(alias: String): Signature? =
        held[alias]?.takeUnless { invalidated }?.let { Signature.getInstance("SHA256withECDSA").apply { initSign(it.private) } }

    override fun delete(alias: String) { held.remove(alias) }
}

package com.dossiermd.data

import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * ADR-0062. TWIN: tests/test_client_signal.py ↔ web clientSignal.test.ts ↔ iOS
 * ClientSignalTests.swift, all on tests/fixtures/client_signal_v1.json. Every fixture table has a
 * check here, and [everyFixtureTableHasACheck] fails when the fixture gains one nothing reads.
 */
class ClientSignalTest {
    private val fixture: JsonObject =
        sequenceOf(File("../tests/fixtures/client_signal_v1.json"), File("../../tests/fixtures/client_signal_v1.json"))
            .first { it.exists() }.readText().let { JsonParser.parseString(it).asJsonObject }

    private fun rows(table: String) = fixture.getAsJsonArray(table).map { it.asJsonObject }
        .also { assertTrue("fixture table $table is empty", it.isNotEmpty()) }

    private fun JsonElement.stringOrNull(): String? = if (isJsonNull) null else asString

    /** A fixture value as the JVM value Gson would hand the app: string, number, null. */
    private fun JsonElement?.plain(): Any? = when {
        this == null || isJsonNull -> null
        isJsonPrimitive && asJsonPrimitive.isString -> asString
        isJsonPrimitive && asJsonPrimitive.isNumber -> asDouble
        isJsonPrimitive && asJsonPrimitive.isBoolean -> asBoolean
        else -> toString()
    }

    private val checks: Map<String, () -> Unit> = mapOf(
        "headers" to {
            val headers = fixture.getAsJsonObject("headers")
            assertEquals(setOf("kind", "version", "capabilities"), headers.keySet())
            assertEquals(headers["kind"].asString, CLIENT_KIND_HEADER)
            assertEquals(headers["version"].asString, CLIENT_VERSION_HEADER)
            assertEquals(headers["capabilities"].asString, CLIENT_CAPABILITIES_HEADER)
            assertEquals(
                mapOf(
                    CLIENT_KIND_HEADER to "android",
                    CLIENT_VERSION_HEADER to "v1.4.2",
                    CLIENT_CAPABILITIES_HEADER to fixture.getAsJsonArray("capabilities").joinToString(",") { it.asString },
                ),
                clientSignalHeaders("v1.4.2"),
            )
        },
        "kinds" to {
            assertEquals(fixture.getAsJsonArray("kinds").map { it.asString }, CLIENT_KINDS)
            assertTrue(CLIENT_KIND in CLIENT_KINDS)
            assertEquals("android", CLIENT_KIND)
        },
        "capabilities" to {
            val capabilities = fixture.getAsJsonArray("capabilities").map { it.asString }
            assertEquals(capabilities, CLIENT_CAPABILITIES)
            // What this build sends reads back as itself under the server's own parser rules.
            assertEquals(capabilities, parseClientCapabilities(clientSignalHeaders("1.0")[CLIENT_CAPABILITIES_HEADER]))
        },
        "upgrade_status" to { assertEquals(fixture["upgrade_status"].asInt, UPGRADE_STATUS) },
        "upgrade_code" to { assertEquals(fixture["upgrade_code"].asString, UPGRADE_CODE) },
        "policy_path" to { assertEquals(fixture["policy_path"].asString, CLIENT_POLICY_PATH) },
        "limits" to {
            assertEquals(
                mapOf(
                    "version_max_chars" to VERSION_MAX_CHARS,
                    "version_max_parts" to VERSION_MAX_PARTS,
                    "version_part_max_digits" to VERSION_PART_MAX_DIGITS,
                    "capability_max_chars" to CAPABILITY_MAX_CHARS,
                    "capabilities_max_count" to CAPABILITIES_MAX_COUNT,
                    "capabilities_header_max_chars" to CAPABILITIES_HEADER_MAX_CHARS,
                ),
                fixture.getAsJsonObject("limits").entrySet().associate { it.key to it.value.asInt },
            )
            assertEquals(emptyList<String>(), parseClientCapabilities("a".repeat(CAPABILITIES_HEADER_MAX_CHARS + 1)))
            val many = (1..CAPABILITIES_MAX_COUNT + 5).map { "c$it" }
            assertEquals(many.take(CAPABILITIES_MAX_COUNT), parseClientCapabilities(many.joinToString(",")))
        },
        "copy" to {
            val copy = fixture.getAsJsonObject("copy")
            val android = mapOf(
                "UPDATE_REQUIRED_TITLE" to UPDATE_REQUIRED_TITLE,
                "UPDATE_REQUIRED_BODY_ANDROID" to UPDATE_REQUIRED_BODY_ANDROID,
                "UPDATE_REQUIRED_KEPT_NOTE" to UPDATE_REQUIRED_KEPT_NOTE,
                "UPDATE_REQUIRED_OPEN_STORE_ANDROID" to UPDATE_REQUIRED_OPEN_STORE_ANDROID,
                "UPDATE_REQUIRED_CHECK_AGAIN" to UPDATE_REQUIRED_CHECK_AGAIN,
                "UPDATE_REQUIRED_STILL" to UPDATE_REQUIRED_STILL,
                "UPDATE_REQUIRED_CHECK_FAILED" to UPDATE_REQUIRED_CHECK_FAILED,
                "UPDATE_REQUIRED_VIEW_OFFLINE" to UPDATE_REQUIRED_VIEW_OFFLINE,
                "UPDATE_REQUIRED_OFFLINE_BANNER" to UPDATE_REQUIRED_OFFLINE_BANNER,
                "UPDATE_REQUIRED_OFFLINE_BACK" to UPDATE_REQUIRED_OFFLINE_BACK,
                "SERVER_NEEDS_NEWER_APP" to SERVER_NEEDS_NEWER_APP,
                "VAULT_KEYS_CHANGED" to VAULT_KEYS_CHANGED,
            )
            for ((key, value) in android) assertEquals(key, copy[key].asString, value)
            // Every other string belongs to another client by name.
            val others = copy.keySet() - android.keys
            assertEquals(
                setOf("UPDATE_REQUIRED_BODY_WEB", "UPDATE_REQUIRED_BODY_IOS", "UPDATE_REQUIRED_RELOAD", "UPDATE_REQUIRED_OPEN_STORE_IOS"),
                others,
            )
        },
        "parse_version" to {
            for (row in rows("parse_version")) {
                val input = row["input"].asString
                val expected = row["parts"].takeIf { !it.isJsonNull }?.asJsonArray?.map { it.asInt }
                assertEquals("parse_version \"$input\"", expected, parseClientVersion(input))
            }
            assertNull(parseClientVersion(null))
        },
        "compare_versions" to {
            for (row in rows("compare_versions")) {
                val a = requireNotNull(parseClientVersion(row["a"].asString))
                val b = requireNotNull(parseClientVersion(row["b"].asString))
                val result = row["result"].asInt
                assertEquals("${row["a"]} vs ${row["b"]}", result, compareClientVersions(a, b))
                assertEquals("${row["b"]} vs ${row["a"]}", -result, compareClientVersions(b, a))
            }
        },
        "parse_capabilities" to {
            for (row in rows("parse_capabilities")) {
                assertEquals(
                    "parse_capabilities \"${row["input"].asString}\"",
                    row["result"].asJsonArray.map { it.asString },
                    parseClientCapabilities(row["input"].asString),
                )
            }
            assertEquals(emptyList<String>(), parseClientCapabilities(null))
        },
        "below_floor" to {
            for (row in rows("below_floor")) {
                val floors = row["minimum_versions"].takeIf { !it.isJsonNull }?.asJsonObject
                    ?.entrySet()?.associate { it.key to it.value.plain() }
                assertEquals(
                    row.toString(),
                    row["result"].asBoolean,
                    clientBelowFloor(row["kind"].asString, row["version"].asString, floors),
                )
            }
        },
        "upgrade_required" to {
            for (row in rows("upgrade_required")) {
                val body = row["body"]
                val raw = when {
                    body.isJsonNull -> null
                    body.isJsonPrimitive && body.asJsonPrimitive.isString -> body.asString
                    else -> body.toString()
                }
                assertEquals(row.toString(), row["result"].asBoolean, isClientUpgradeRequired(row["status"].asInt, raw))
            }
            assertFalse(isClientUpgradeRequired(UPGRADE_STATUS, "{\"detail\":"))
            assertFalse(isClientUpgradeRequired(UPGRADE_STATUS, "[]"))
        },
        "vault_key_epoch" to {
            val table = fixture.getAsJsonObject("vault_key_epoch")
            assertEquals(setOf("status", "code", "cases"), table.keySet())
            assertEquals(table["status"].asInt, VAULT_KEY_EPOCH_STATUS)
            assertEquals(table["code"].asString, VAULT_KEY_EPOCH_CODE)
            val cases = table.getAsJsonArray("cases").map { it.asJsonObject }
            assertTrue(cases.isNotEmpty())
            for (case in cases) {
                val body = case["body"]
                val raw = when {
                    body.isJsonNull -> null
                    body.isJsonPrimitive && body.asJsonPrimitive.isString -> body.asString
                    else -> body.toString()
                }
                assertEquals(case.toString(), case["result"].asBoolean, isVaultKeyEpochMismatch(case["status"].asInt, raw))
            }
        },
        "tno_mode" to {
            val table = fixture.getAsJsonObject("tno_mode")
            assertEquals(setOf("known", "cases"), table.keySet())
            assertEquals(
                table.getAsJsonArray("known").map { it.asString },
                TnoMode.entries.filter { it != TnoMode.UPDATE_REQUIRED }.map { it.wire },
            )
            val cases = table.getAsJsonArray("cases").map { it.asJsonObject }
            assertTrue(cases.isNotEmpty())
            for (case in cases) {
                assertEquals(case.toString(), case["result"].asString, tnoModeOf(case["value"].plain()).wire)
            }
            // A JSON number read through the String-typed DTO field arrives as text: still unknown.
            assertEquals(TnoMode.UPDATE_REQUIRED, tnoModeOf("1"))
        },
    )

    @Test fun headerNames() = checks.getValue("headers")()
    @Test fun clientKinds() = checks.getValue("kinds")()
    @Test fun capabilitiesThisBuildSends() = checks.getValue("capabilities")()
    @Test fun upgradeStatus() = checks.getValue("upgrade_status")()
    @Test fun upgradeCode() = checks.getValue("upgrade_code")()
    @Test fun policyPath() = checks.getValue("policy_path")()
    @Test fun limits() = checks.getValue("limits")()
    @Test fun copyIsTheFixturesVerbatim() = checks.getValue("copy")()
    @Test fun parseVersion() = checks.getValue("parse_version")()
    @Test fun compareVersionsBothDirections() = checks.getValue("compare_versions")()
    @Test fun parseCapabilities() = checks.getValue("parse_capabilities")()
    @Test fun belowFloorIsLenient() = checks.getValue("below_floor")()
    @Test fun upgradeRequiredIsOnlyDossierMDsOwn426() = checks.getValue("upgrade_required")()
    @Test fun aVaultKeyEpochMismatchIsOnlyDossierMDsOwn428() = checks.getValue("vault_key_epoch")()
    @Test fun anUnknownTnoModeIsUpdateRequired() = checks.getValue("tno_mode")()

    /** Web's consumed-table guard, order-independent: every table but version/about has a check. */
    @Test fun everyFixtureTableHasACheck() {
        assertEquals(fixture.keySet() - setOf("version", "about"), checks.keys)
        assertEquals(1, fixture["version"].asInt)
    }

    @Test fun theUpgradeFailureIsUnreachableAndNeverASessionRejection() {
        val error = ClientUpgradeRequiredException()
        assertTrue(com.dossiermd.data.offline.OfflinePolicy.isUnreachable(error))
        assertTrue(com.dossiermd.data.offline.OfflinePolicy.isTransportFailure(error))
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(error))
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.isApiRejection(error))
        assertNull(authRetry(error, 0.0))
    }
}

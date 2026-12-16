package com.dossiermd.data

import android.util.Base64
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.io.IOException
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

// TWIN: ios/DossierMDTests/NativeCredentialsTests.swift. No storage or network involved.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class NativeCredentialsTest {
    private val gson = Gson()
    private val base = NativeRefreshFixtures.BASE

    @Test fun wholeItemByteLimitAppliesBeforeCanonicalAndUnlockedParsing() {
        val record = NativeRefreshFixtures.record().encode(true)
        val stored = NativeRefreshFixtures.storedJson("pin", "x")
        for (bytes in listOf(NativeRefreshFixtures.ITEM_LIMIT, NativeRefreshFixtures.ITEM_LIMIT + 1)) {
            val recordItem = NativeRefreshFixtures.paddedItem(record, bytes)
            val storedItem = NativeRefreshFixtures.paddedItem(stored, bytes)
            if (bytes == NativeRefreshFixtures.ITEM_LIMIT) {
                assertTrue(CredentialRecord.decode(recordItem, base).refresh_token == NativeRefreshFixtures.R0)
                assertTrue(CredentialRecord.decodeUnlocked(recordItem, base).refresh_token == NativeRefreshFixtures.R0)
                assertTrue(StoredCredentials.decode(storedItem).payload == "x")
            } else {
                assertThrows(IOException::class.java) { CredentialRecord.decode(recordItem, base) }
                assertThrows(IOException::class.java) { CredentialRecord.decodeUnlocked(recordItem, base) }
                assertThrows(IOException::class.java) { StoredCredentials.decode(storedItem) }
            }
        }
        // Same character count, different UTF-8 size: padding is in an ignored JSON string.
        val prefix = record.dropLast(1) + ",\"padding\":\""
        val atLimit = prefix + "é".repeat((NativeRefreshFixtures.ITEM_LIMIT - prefix.length - 2) / 2) + "\"}"
        val exact = atLimit + " ".repeat(NativeRefreshFixtures.ITEM_LIMIT - atLimit.toByteArray(Charsets.UTF_8).size)
        assertNotNull(CredentialRecord.decode(exact, base))
        assertThrows(IOException::class.java) { CredentialRecord.decode(exact + " ", base) }

        val overhead = NativeRefreshFixtures.storedJson("pin", "", "").length
        val combined = StoredCredentials("pin", "x".repeat(NativeRefreshFixtures.FIELD_LIMIT),
            duress_seal = "x".repeat(NativeRefreshFixtures.ITEM_LIMIT - NativeRefreshFixtures.FIELD_LIMIT - overhead))
        assertEquals(NativeRefreshFixtures.ITEM_LIMIT, combined.encode().toByteArray(Charsets.UTF_8).size)
        assertThrows(IOException::class.java) { combined.copy(duress_seal = combined.duress_seal + "x").encode() }
    }

    @Test fun nestedPayloadAndEverySealHaveUtf8ByteLimitsOnReadAndWrite() {
        for (mode in listOf("none", "pin", "biometric")) {
            for (field in listOf("payload", "duress_seal")) {
                for (text in listOf(
                    "x".repeat(NativeRefreshFixtures.FIELD_LIMIT), "é".repeat(NativeRefreshFixtures.FIELD_LIMIT / 2),
                    "€".repeat(NativeRefreshFixtures.FIELD_LIMIT / 3) + "xx", "🙂".repeat(NativeRefreshFixtures.FIELD_LIMIT / 4),
                )) {
                    val valid = StoredCredentials(mode, if (field == "payload") text else "x",
                        duress_seal = if (field == "duress_seal") text else "x")
                    val json = NativeRefreshFixtures.storedJson(mode, valid.payload, valid.duress_seal!!)
                    assertTrue(StoredCredentials.decode(json).encode().isNotEmpty())
                    assertTrue(valid.encode().isNotEmpty())
                    val oversized = if (field == "payload") valid.copy(payload = text + "x")
                        else valid.copy(duress_seal = text + "x")
                    val nested = NativeRefreshFixtures.storedJson(mode, oversized.payload, oversized.duress_seal!!)
                    assertTrue(nested.toByteArray(Charsets.UTF_8).size < NativeRefreshFixtures.ITEM_LIMIT)
                    assertThrows(IOException::class.java) { StoredCredentials.decode(nested) }
                    assertThrows(IOException::class.java) { oversized.encode() }
                    // Rejection leaves the original value usable, with no storage/session side effects.
                    assertTrue(StoredCredentials.decode(json).payload == valid.payload)
                }
            }
        }
    }

    @Test fun tokenTypeDefaultsOnlyWhenMissingOrNull() {
        for (value in listOf(null, "null", "\"bearer\"")) {
            val json = NativeRefreshFixtures.tokenTypeJson(value)
            assertNull(gson.fromJson(json, TokenPair::class.java).sessionMetadata())
            assertNull(gson.fromJson(json, LoginResult::class.java).tokenPair().sessionMetadata())
        }
        for (value in NativeRefreshFixtures.MALFORMED_TOKEN_TYPES) {
            val json = NativeRefreshFixtures.tokenTypeJson(value)
            assertTrue("malformed pair token type accepted", runCatching {
                gson.fromJson(json, TokenPair::class.java).sessionMetadata()
            }.isFailure)
            assertTrue("malformed login token type accepted", runCatching {
                gson.fromJson(json, LoginResult::class.java).tokenPair().sessionMetadata()
            }.isFailure)
        }
    }

    @Test fun opaqueAndPendingRoundTripWithoutAccessInLockMode() {
        val record = NativeRefreshFixtures.record(NativeRefreshFixtures.RID)
        val encoded = record.encode(includeAccess = false)
        assertFalse(JsonParser.parseString(encoded).asJsonObject.has("access_token"))
        val decoded = CredentialRecord.decode(encoded, base)
        assertTrue(decoded.refresh_token == NativeRefreshFixtures.R0)
        assertTrue(decoded.pending_request_id == NativeRefreshFixtures.RID)
        assertEquals(7L, decoded.refresh_generation)
        assertNull(decoded.access_token)
        assertNull(NativeRefreshFixtures.legacyPair().sessionMetadata())
        val unlocked = CredentialRecord.decode(record.encode(includeAccess = true), base)
        assertTrue(unlocked.access_token == "fixture-access-0")
        assertEquals(NativeRefreshFixtures.SID, unlocked.session_id)
        assertEquals(NativeRefreshFixtures.ABSOLUTE, unlocked.session_expires_at)
        assertEquals(NativeRefreshFixtures.IDLE, unlocked.idle_expires_at)
        assertFalse(unlocked.refresh_superseded)
    }

    @Test fun missingNativeMetadataIsNotLegacy() {
        assertThrows(IOException::class.java) {
            NativeRefreshFixtures.pair().copy(idle_expires_at = null).sessionMetadata()
        }
    }

    @Test fun invalidNativePair() {
        val pair = NativeRefreshFixtures.pair()
        val cases = listOf(
            "empty access" to pair.copy(access_token = ""),
            "empty refresh" to pair.copy(refresh_token = " "),
            "partial metadata" to pair.copy(session_id = null),
            "negative generation" to pair.copy(refresh_generation = -1),
            "invalid UUID" to pair.copy(session_id = "1-1-1-1-1"),
            "UUID trailing control" to pair.copy(session_id = NativeRefreshFixtures.SID + "\n"),
            "invalid date" to pair.copy(idle_expires_at = "2026-02-30T12:00:00Z"),
            "date without zone" to pair.copy(session_expires_at = "2027-01-16T12:00:00"),
            "date trailing control" to pair.copy(session_expires_at = NativeRefreshFixtures.ABSOLUTE + "\n"),
            "invalid clock" to pair.copy(session_expires_at = "2027-01-16T24:00:00Z"),
            "invalid zone" to pair.copy(session_expires_at = "2027-01-16T12:00:00+18:01"),
            "browser transport" to pair.copy(transport = "browser"),
            "wrong token type" to pair.copy(token_type = "cookie"),
        )
        for ((name, invalid) in cases) {
            assertThrows(name, IOException::class.java) { invalid.sessionMetadata() }
            val login = gson.fromJson(gson.toJson(invalid), LoginResult::class.java)
            assertThrows(name, IOException::class.java) { login.tokenPair().sessionMetadata() }
        }
    }

    @Test fun generationJsonMustBeAnInt64() {
        for (number in listOf("7.5", "-0.5", "9223372036854775808", "true", "\"7\"")) {
            // Ignore exception details: parser diagnostics must never become test artifacts.
            val rejected = runCatching {
                gson.fromJson(NativeRefreshFixtures.pairJson(number), TokenPair::class.java).sessionMetadata()
            }.isFailure
            assertTrue("invalid generation accepted", rejected)
            assertTrue("login generation truncated", runCatching {
                gson.fromJson(NativeRefreshFixtures.pairJson(number), LoginResult::class.java).tokenPair().sessionMetadata()
            }.isFailure)
        }
        val pair = gson.fromJson(NativeRefreshFixtures.pairJson("1099511627776"), TokenPair::class.java)
        assertEquals(1_099_511_627_776L, pair.sessionMetadata()?.refresh_generation)
        val large = CredentialRecord.fromPair(pair, base)
        assertEquals(1_099_511_627_776L, CredentialRecord.decode(large.encode(false), base).refresh_generation)
        val native = gson.fromJson(NativeRefreshFixtures.pairJson(), NativeSessionOut::class.java)
        assertEquals(7L, native.refresh_generation)
        assertEquals(7L, gson.fromJson(NativeRefreshFixtures.pairJson(), TokenPair::class.java).sessionMetadata()?.refresh_generation)
    }

    @Test fun loginConversionPreservesNativeFieldsAndLegacyTotpStillDecodes() {
        val login = gson.fromJson(NativeRefreshFixtures.pairJson(), LoginResult::class.java)
        val pair = login.tokenPair()
        assertTrue(pair.access_token == "fixture-access-0")
        assertTrue(pair.refresh_token == NativeRefreshFixtures.R0)
        assertEquals(NativeRefreshFixtures.SID, pair.session_id)
        assertEquals(7L, pair.refresh_generation)
        assertEquals(NativeRefreshFixtures.ABSOLUTE, pair.session_expires_at)
        assertEquals(NativeRefreshFixtures.IDLE, pair.idle_expires_at)
        assertEquals("native", pair.transport)
        assertEquals("bearer", pair.token_type)
        val legacy = gson.fromJson("""{"access_token":"a","refresh_token":"r"}""", LoginResult::class.java).tokenPair()
        assertNull(legacy.sessionMetadata())
        val challenge = gson.fromJson("""{"totp_required":true,"challenge":"fictional-challenge"}""", LoginResult::class.java)
        assertTrue(challenge.totp_required)
        assertTrue(challenge.challenge == "fictional-challenge")
        assertThrows(IOException::class.java) { challenge.tokenPair() }
    }

    @Test fun deadlinesAreInformationalAndLegacyRecordsRoundTrip() {
        val old = NativeRefreshFixtures.pair().copy(
            session_expires_at = "2000-01-01T00:00:00Z", idle_expires_at = "1999-12-31T23:59:59Z",
        )
        assertNotNull(old.sessionMetadata())
        assertNotNull(old.copy(session_expires_at = "2027-01-16T12:00:00.123456+05:45").sessionMetadata())
        val legacy = CredentialRecord.fromPair(NativeRefreshFixtures.legacyPair(), base)
        val decoded = CredentialRecord.decode(legacy.encode(true), base)
        assertTrue(decoded.refresh_token == "fictional.legacy.refresh")
        assertNull(decoded.session_id)
        assertNull(decoded.refresh_generation)
        assertNull(decoded.pending_request_id)
    }

    @Test fun legacyUnlockedTextIsBoundedAndCanonicalDecodeNeverFallsBack() {
        for (text in listOf(NativeRefreshFixtures.R0, "fictional.legacy.refresh", "no-dots", "é".repeat(8192))) {
            val record = CredentialRecord.decodeUnlocked(text, base)
            assertTrue(record.refresh_token == text)
            assertNull(record.session_id)
        }
        for (text in listOf("", " ", "bad\ntext", "bad\u007ftext", "x".repeat(16385), "é".repeat(8193), "\uD800", "{}", "{broken", "[]")) {
            assertThrows(IOException::class.java) { CredentialRecord.decodeUnlocked(text, base) }
        }
        assertThrows(IOException::class.java) { CredentialRecord.decode(NativeRefreshFixtures.R0, base) }
    }

    @Test fun invalidCanonicalRecordIsUnavailableRatherThanLegacy() {
        val encoded = NativeRefreshFixtures.record().encode(includeAccess = true)
        assertThrows(IOException::class.java) { CredentialRecord.decode(encoded.replace("\"version\"", "'version'"), base) }
        for ((key, value) in listOf(
            "version" to "2", "version" to "1.5", "version" to "null",
            "api_base" to "\"https://other.example.org/\"",
            "refresh_generation" to "7.5", "idle_expires_at" to "null",
            "pending_request_id" to "\"${NativeRefreshFixtures.RID.dropLast(1)}9\"",
            "refresh_superseded" to "\"false\"", "refresh_superseded" to "null", "refresh_token" to "null",
        )) {
            val json = JsonParser.parseString(encoded).asJsonObject
            json.add(key, JsonParser.parseString(value))
            assertThrows("invalid record accepted", IOException::class.java) { CredentialRecord.decode(json.toString(), base) }
        }
        val pending = NativeRefreshFixtures.record(NativeRefreshFixtures.RID).copy(refresh_superseded = true)
        assertTrue(CredentialRecord.decode(pending.encode(false), base).refresh_superseded)
        assertEquals(base, CredentialRecord.fromPair(NativeRefreshFixtures.pair(), base.dropLast(1)).api_base)
    }

    @Test fun requestIdsAreCanonical32ByteValues() {
        repeat(8) {
            val id = newRefreshRequestId()
            assertEquals(43, id.length)
            assertTrue(id.matches(Regex("[A-Za-z0-9_-]{43}")))
            val bytes = Base64.decode(id, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
            assertEquals(32, bytes.size)
            assertTrue(Base64.encodeToString(bytes, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING) == id)
        }
    }

    @Test fun storedContainersRoundTripAndDiagnosticsAreRedacted() {
        for (mode in listOf("none", "pin", "biometric")) {
            val payload = if (mode == "none") NativeRefreshFixtures.record().encode(true) else "fictional-sealed-payload"
            val stored = StoredCredentials(mode = mode, payload = payload, duress_seal = "fictional-duress")
            assertTrue(StoredCredentials.decode(stored.encode()).payload == payload)
            assertFalse(stored.toString().contains(payload))
        }
        assertThrows(IOException::class.java) { StoredCredentials.decode("""{"version":2,"mode":"none","payload":"x"}""") }
        assertThrows(IOException::class.java) { StoredCredentials.decode("""{"version":1,"mode":"other","payload":"x"}""") }
        val record = NativeRefreshFixtures.record(NativeRefreshFixtures.RID)
        val login = gson.fromJson(NativeRefreshFixtures.pairJson(), LoginResult::class.java)
        for (diagnostic in listOf(record.toString(), NativeRefreshFixtures.pair().toString(), login.toString())) {
            assertFalse(diagnostic.contains(NativeRefreshFixtures.R0))
            assertFalse(diagnostic.contains("fixture-access-0"))
            assertFalse(diagnostic.contains(NativeRefreshFixtures.RID))
        }
    }
}

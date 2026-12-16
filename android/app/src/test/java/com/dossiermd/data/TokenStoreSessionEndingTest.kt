package com.dossiermd.data

import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.runSessionIo
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

// TWIN: iOS TokenStoreSessionEndingTests.swift.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TokenStoreSessionEndingTest {
    @get:org.junit.Rule val compose = createComposeRule()

    private val tokens = TokenStore(RuntimeEnvironment.getApplication())
    private var calls = 0
    private var reservedEnding = false
    @Before fun setup() {
        compose.runSessionIo {
            tokens.clear()
            tokens.save(TokenPair("access", "refresh"))
            tokens.onSessionEnding = {
                assertEquals(android.os.Looper.getMainLooper(), android.os.Looper.myLooper())
                if (reservedEnding) {
                    assertNull(tokens.accessBlocking())
                    assertNull(tokens.refreshBlocking())
                    val raw = kotlinx.coroutines.runBlocking { NativeRefreshFixtures.credentialBytes(tokens) }
                    val stored = StoredCredentials.decode(String(raw, Charsets.UTF_8))
                    val record = CredentialRecord.decode(stored.payload, ApiEnvironment.baseUrl)
                    assertEquals("access", record.access_token)
                    assertEquals("refresh", record.refresh_token)
                } else {
                    assertEquals("access", tokens.accessBlocking())
                    assertEquals("refresh", tokens.refreshBlocking())
                }
                calls++
            }
        }
    }
    @After fun teardown() {
        compose.runSessionIo {
            tokens.onSessionEnding = null
            tokens.clear()
            tokens.reminderPublication.currentRetirement?.finish()
        }
    }

    @Test fun policyConflictAndValidationRefusalsKeepCredentials() = compose.runSessionIo {
        val fake = com.dossiermd.ui.FakeApi().strict()
        try {
            val repo = fake.repository()
            for (status in listOf(404, 409, 422)) {
                fake.on("feature-flags", """{"detail":"feature not available"}""", statusCode = status)
                val error = runCatching { repo.rawApi.featureFlags("B") }.exceptionOrNull()
                assertEquals(status, (error as retrofit2.HttpException).code())
                assertFalse(com.dossiermd.data.offline.OfflinePolicy.isApiRejection(error))
                assertEquals("access", tokens.accessBlocking())
                assertEquals("refresh", tokens.refreshBlocking())
                assertEquals(0, calls)
            }
        } finally { fake.stop() }
    }

    @Test fun logoutClearFiresBeforeTokenMutation() = compose.runSessionIo {
        tokens.clear()
        assertEquals(1, calls)
        assertNull(tokens.accessBlocking())
        assertNull(tokens.refreshBlocking())
    }

    @Test fun explicitRepositoryTeardownHookDoesNotClearTokens() = compose.runSessionIo {
        tokens.notifySessionEnding()
        assertEquals(1, calls)
        assertEquals("access", tokens.accessBlocking())
        assertEquals("refresh", tokens.refreshBlocking())
    }

    @Test fun duressFiresTheHookButAnOrdinaryLockDoesNot() = compose.runSessionIo {
        tokens.setMemoryTokens("access", "refresh")
        tokens.enablePinLock("sealed", "duress")
        tokens.clearMemory()
        assertEquals(0, calls)
        tokens.setMemoryTokens("access", "refresh")
        tokens.clearMemory(sessionEnding = true)
        assertEquals(1, calls)
        assertNull(tokens.accessBlocking())
        assertEquals("sealed", tokens.pinSealedRefresh())
    }

    @Test fun staleRefusalCannotFireTheHookForANewerSession() = compose.runSessionIo {
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.save(TokenPair("new-access", "new-refresh"))
        assertFalse(tokens.rejectRefresh(owner, RefreshRefusal.REVOKED))
        assertEquals(0, calls)
        assertEquals("new-access", tokens.accessBlocking())
    }

    @Test fun aRotatedPairMakesTheOldRefusalStaleWithoutFiringTheHook() = compose.runSessionIo {
        val owner = requireNotNull(tokens.refreshOwner())
        assertTrue(tokens.saveRefreshed(owner, TokenPair("new-access", "new-refresh")))
        assertFalse(tokens.rejectRefresh(owner, RefreshRefusal.REVOKED))
        assertEquals(0, calls)
        assertEquals("new-access", tokens.accessBlocking())
    }

    @Test fun aDeferredCredentialChangeRefusalFiresOnlyWhenApplied() = compose.runSessionIo {
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        assertFalse(tokens.rejectRefresh(owner, RefreshRefusal.REVOKED))
        assertEquals(0, calls)
        assertEquals("access", tokens.accessBlocking())
        reservedEnding = true
        tokens.endCredentialChange(owner, published = false)
        assertEquals(1, calls)
        assertNull(tokens.accessBlocking())
    }

    @Test fun aPublishedCredentialChangeDiscardsTheDeferredHook() = compose.runSessionIo {
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        assertFalse(tokens.rejectRefresh(owner, RefreshRefusal.REVOKED))
        assertTrue(tokens.publishCredentialPair(owner, TokenPair("new-access", "new-refresh")))
        tokens.endCredentialChange(owner, published = true)
        assertEquals(0, calls)
        assertEquals("new-access", tokens.accessBlocking())
    }
    @Test fun ordinaryLockRetiresPublicationWithoutEndingTheHeldSession() = compose.runSessionIo {
        tokens.setMemoryTokens("access", "refresh")
        tokens.enablePinLock("sealed", "duress")
        val publication = tokens.reminderPublication
        publication.currentRetirement?.finish()
        assertTrue(publication.bind(com.dossiermd.notify.ReminderScope("user-1", "fam-1"), requireNotNull(tokens.reminderAdoptionIdentity())))
        val lease = requireNotNull(publication.capture())
        tokens.addShownNotificationIds(listOf("old"))
        tokens.clearMemory()
        assertFalse(publication.isCurrent(lease))
        requireNotNull(publication.currentRetirement).finish()
        assertEquals(0, calls)
        assertTrue(tokens.shownNotificationIds().isEmpty())
        assertEquals("sealed", tokens.pinSealedRefresh())
    }

    @Test fun loginSavePermanentlyClosesColdStartActionEligibility() = compose.runSessionIo {
        val fresh = TokenStore(org.robolectric.RuntimeEnvironment.getApplication())
        val publication = fresh.reminderPublication
        val owner = publication.captureActionOwner("fam-1", null)
        assertTrue(publication.isCurrent(owner))
        fresh.save(TokenPair("next-access", "next-refresh"))
        requireNotNull(publication.currentRetirement).finish()
        assertFalse(publication.isCurrent(owner))
        assertFalse(publication.isCurrent(publication.captureActionOwner("fam-1", null)))
    }

}

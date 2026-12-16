package com.dossiermd

import com.dossiermd.data.ApiService
import com.dossiermd.data.MemberDto
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.OfflineState
import java.io.File
import java.lang.reflect.Proxy
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * The exit dwell at the call sites that report a background answer.
 *
 * [OfflineState.markOnline] is the AUTHORITATIVE return online: it clears at once and forgets the
 * flap history. An automatic answer must go through [OfflineState.markReachable] instead. A vaulted
 * read that calls `markOnline` on every success does two things. It resets the dwell ladder on a
 * flapping link, so the dwell never grows past [OfflineState.MIN_DWELL_MS]. And a read that was
 * already in flight when a heavier one stalled ends that offline episode at once, with no dwell.
 * Either way the ~12 s flap is back.
 *
 * Pure: [OfflineState.nowMs] is the clock, and the delegate answers at once.
 */
class OfflineFlapLadderTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private val vault by lazy { OfflineVault(tmp.root) { key } }
    private var now = 1_000_000L

    @Before fun setUp() {
        OfflineState.nowMs = { now }
        OfflineState.markOnline()
    }

    @After fun tearDown() {
        OfflineState.markOnline()
        OfflineState.nowMs = System::currentTimeMillis
    }

    /** A server that answers the roster at once; [during] runs while the call is on the wire. */
    private fun answeringApi(during: () -> Unit = {}): ApiService {
        val unexpected = Proxy.newProxyInstance(
            ApiService::class.java.classLoader,
            arrayOf(ApiService::class.java),
        ) { _, method, _ -> throw UnsupportedOperationException("unexpected call: ${method.name}") } as ApiService
        return object : ApiService by unexpected {
            override suspend fun members(familyId: String): List<MemberDto> {
                during()
                return listOf(MemberDto("m1", "Live person", is_self = true))
            }
        }
    }

    @Test fun aSuccessfulVaultedReadWhileOnlineDoesNotResetTheFlapLadder() = runBlocking {
        // One lap of the flap: a stall takes the app offline, and recovery leaves once the dwell has passed.
        OfflineState.markOffline(null)
        now += OfflineState.MIN_DWELL_MS
        assertTrue(OfflineState.markReachable())

        // The recovery sweep re-runs every mounted read, and the light ones answer.
        OfflineFallbackApi(answeringApi(), vault).members("f")

        // The heavy read stalls again, 12 s after the exit. That is the same link flapping.
        now += OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS
        OfflineState.markOffline(null)
        assertEquals(
            "an ordinary answer while online wiped the flap history, so the dwell cannot grow",
            2 * OfflineState.MIN_DWELL_MS,
            OfflineState.dwellRemainingMs(),
        )
    }

    @Test fun aReadThatAnswersJustAfterAStallCannotEndTheEpisodeBeforeTheDwell() = runBlocking {
        // A light read is on the wire when a heavy one runs out its vault attempt and marks offline.
        val api = OfflineFallbackApi(answeringApi(during = { OfflineState.markOffline(null) }), vault)

        api.members("f")

        assertTrue(
            "an answer to a read issued before the stall ended the offline episode with no dwell",
            OfflineState.offline,
        )
    }

    /**
     * The same rule for every automatic path, including the ones that do not go through
     * [OfflineFallbackApi]. A document download that answers is automatic evidence too.
     * Only four places may make the authoritative call: a session restored live, an unlock that
     * loaded the session, a vault wipe or hold, and every sign-out (finishLoggedOutState — the
     * sign-in form must start online whether or not the vault was wiped).
     */
    @Test fun onlyAuthoritativeReturnsOnlineCallMarkOnline() {
        val allowed = mapOf(
            // restore(), finishUnlock, finishLoggedOutState (a sign-out: the sign-in form starts online)
            "ui/MainViewModel.kt" to 3,
            "data/DossierMDRepository.kt" to 1, // wipeOfflineVault
        )
        val call = Regex("""\bOfflineState\.markOnline\(\)""")
        val root = moduleFile("src/main/java/com/dossiermd")
        val calls = root.walkTopDown()
            .filter { it.isFile && it.extension == "kt" }
            .associate { file ->
                file.relativeTo(root).invariantSeparatorsPath to file.readLines().count { line ->
                    val code = line.trim()
                    !code.startsWith("//") && !code.startsWith("*") && !code.startsWith("/*") && call.containsMatchIn(code)
                }
            }
            .filterValues { it > 0 }
        assertEquals(
            "an automatic answer must call OfflineState.markReachable(); markOnline() ends an episode " +
                "with no dwell and forgets the flap history",
            allowed,
            calls,
        )
    }

    private fun moduleFile(relative: String): File {
        var dir = File(".").absoluteFile
        repeat(8) {
            if (File(dir, "src/main/AndroidManifest.xml").isFile) return File(dir, relative)
            dir = dir.parentFile ?: return@repeat
        }
        error("could not find the :app module dir from ${File(".").absolutePath}")
    }
}

package com.dossiermd

import com.dossiermd.data.ApiService
import com.dossiermd.data.MemberDto
import com.dossiermd.data.offline.KnownOfflineApi
import com.dossiermd.ui.OfflineState
import java.io.IOException
import java.lang.reflect.Proxy
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The known-offline short-circuit ([KnownOfflineApi]) is a JDK dynamic proxy, so EVERY method
 * call on the wrapped client lands in one invocation handler — including `toString`, `hashCode`
 * and `equals`, none of which carries a continuation to fail (`toString`/`hashCode` arrive with
 * `args == null`, `equals` with the other object). The offline branch used to run for those too,
 * so logging this client, putting it in a map or letting a debugger inspect it threw "DossierMD
 * is offline" while the app was offline.
 *
 * [ApiService] is far too large to hand-implement, so both the delegate and the assertions go
 * through [Proxy] as the other offline-vault tests do.
 */
class KnownOfflineApiTest {
    private val calls = CopyOnWriteArrayList<String>()
    private val dispatches = AtomicInteger()

    /** A live server stand-in: answers every endpoint with an empty member list, and — like the
     *  wrapper under test — answers the Object methods for ITSELF rather than for a delegate. */
    private fun liveDelegate(): ApiService = Proxy.newProxyInstance(
        ApiService::class.java.classLoader,
        arrayOf(ApiService::class.java),
    ) { self, method, args ->
        if (method.declaringClass == Any::class.java) {
            when (method.name) {
                "equals" -> self === args?.firstOrNull()
                "hashCode" -> System.identityHashCode(self)
                else -> "liveDelegate"
            }
        } else {
            calls.add(method.name)
            // A suspend function may return its value directly instead of suspending; that is
            // what a Retrofit call that completed without parking looks like on the JVM.
            emptyList<MemberDto>()
        }
    } as ApiService

    /** A live client whose transport fails, for the wrapper's second resume site. The IOException
     *  has to come out of the delegate's OWN method so `Method.invoke` surfaces it as an
     *  InvocationTargetException; a [Proxy] delegate cannot stand in, because a suspend fun
     *  declares no `throws` clause, so the JDK would wrap a checked exception thrown from an
     *  InvocationHandler in UndeclaredThrowableException before the wrapper ever saw it. */
    private fun failingDelegate(error: IOException): ApiService =
        object : ApiService by liveDelegate() {
            override suspend fun members(familyId: String): List<MemberDto> = throw error
        }

    /** A dispatcher that counts dispatches, on a thread of its own. This is the only way the two
     *  resumptions are observable: an intercepted resume becomes a DispatchedContinuation and
     *  reaches the dispatcher, a raw one re-enters invokeSuspend inline and never does. */
    private fun countingDispatcher(executor: ExecutorService) = object : CoroutineDispatcher() {
        override fun dispatch(context: CoroutineContext, block: Runnable) {
            dispatches.incrementAndGet()
            executor.execute(block)
        }
    }

    /** [OfflineState] is a process-wide singleton, so leaving it offline would poison every
     *  other test sharing this JVM fork. */
    @After fun goBackOnline() = OfflineState.markOnline()

    @Test fun objectMethodsAnswerForTheProxyItselfInsteadOfShortCircuitingWhileOffline() {
        val delegate = liveDelegate()
        val api = KnownOfflineApi.wrap(delegate)
        val other = KnownOfflineApi.wrap(liveDelegate())
        OfflineState.markOffline(null)

        // Each of these went through the offline branch before the fix and threw.
        val alias: Any = api
        assertTrue(api.toString().isNotEmpty())
        assertEquals(api.hashCode(), api.hashCode())
        assertTrue(api == alias)
        assertFalse(api == other)
        // The proxy must never claim to BE the client it wraps — a short-circuiting api and a
        // live one are not interchangeable, in either direction.
        assertFalse(api == delegate)
        assertFalse(delegate == api)
        assertTrue(calls.isEmpty())
    }

    @Test fun objectMethodsKeepIdentitySemanticsWhileOnline() {
        // Explicit rather than assumed: this singleton is shared with every other test in the fork.
        OfflineState.markOnline()
        val delegate = liveDelegate()
        val api = KnownOfflineApi.wrap(delegate)
        val alias: Any = api

        assertTrue(api.toString().isNotEmpty())
        assertEquals(System.identityHashCode(api), api.hashCode())
        assertTrue(api == alias)
        assertFalse(api == delegate)
        assertTrue(calls.isEmpty())
    }

    /**
     * A retry the user asked for is the one case that must get through.
     *
     * "Try again" reissues the same call the short-circuit just failed, so while the app is
     * known-offline it could only ever reproduce the error the user tapped on — one of the three
     * reasons a transient error read as permanent. [OfflineState.retry] suspends the
     * short-circuit for that round WITHOUT clearing [OfflineState.offline], so the banner, the
     * offline route wall and the recovery backoff loop are all left exactly as they were.
     */
    @Test fun aRetryTheUserAskedForReachesTheDelegateWhileStillKnownOffline() = runBlocking {
        val api = KnownOfflineApi.wrap(liveDelegate())
        OfflineState.markOffline(null)
        assertTrue(runCatching { api.members("f") }.exceptionOrNull() is IOException)
        assertTrue(calls.isEmpty())

        OfflineState.retry()
        assertTrue("the app must not claim to be online on a retry", OfflineState.offline)
        assertEquals(emptyList<MemberDto>(), api.members("f"))
        assertEquals(listOf("members"), calls.toList())

        // Answered, by a failure: the short-circuit goes straight back on, or every later read
        // would pay a socket timeout to learn what the vault already knows.
        OfflineState.markOffline(null)
        assertTrue(runCatching { api.members("f") }.exceptionOrNull() is IOException)
        assertEquals(listOf("members"), calls.toList())
    }

    @Test fun offlineSuspendCallFailsTheCallerWithTheOfflineSentinelAndNeverReachesTheDelegate() = runBlocking {
        val api = KnownOfflineApi.wrap(liveDelegate())
        OfflineState.markOffline(null)

        // Called from a real coroutine so the continuation resumption is genuinely exercised
        // rather than asserted on a hand-rolled Continuation that has no interceptor.
        val failure = runCatching { api.members("f") }.exceptionOrNull()
        assertTrue("Expected the offline sentinel, got $failure", failure is IOException)
        assertEquals("DossierMD is offline", failure!!.message)
        assertTrue(calls.isEmpty())
    }

    /**
     * The resumption must go through the caller's ContinuationInterceptor. The continuation the
     * compiler hands a suspend function is the caller's UN-intercepted state machine, so resuming
     * it directly re-enters invokeSuspend on this very stack while the frame that called invoke()
     * has not yet received COROUTINE_SUSPENDED. Counting dispatches is how that is observable: an
     * intercepted resume is handed to the dispatcher, a raw one never reaches it.
     */
    @Test fun theOfflineFailureIsHandedToTheCallersInterceptorNotResumedOnTheCallingStack() {
        val executor = Executors.newSingleThreadExecutor()
        val api = KnownOfflineApi.wrap(liveDelegate())
        OfflineState.markOffline(null)
        try {
            runBlocking(countingDispatcher(executor)) {
                val before = dispatches.get()
                val failure = runCatching { api.members("f") }.exceptionOrNull()
                assertTrue("Expected the offline sentinel, got $failure", failure is IOException)
                assertEquals(
                    "the offline failure must reach the caller through its dispatcher",
                    before + 1,
                    dispatches.get(),
                )
            }
        } finally {
            executor.shutdownNow()
        }
    }

    /**
     * The SECOND resume site, which nothing else covers. A transport failure raised by the live
     * client is handed to the caller through its continuation rather than rethrown — the same
     * resume-then-return-COROUTINE_SUSPENDED shape as the offline branch, so it needs the same
     * interceptor for the same reason.
     */
    @Test fun aTransportFailureFromTheLiveClientIsHandedOverThroughTheInterceptorToo() {
        val executor = Executors.newSingleThreadExecutor()
        val boom = IOException("connection reset")
        val api = KnownOfflineApi.wrap(failingDelegate(boom))
        OfflineState.markOnline()
        try {
            runBlocking(countingDispatcher(executor)) {
                val before = dispatches.get()
                val failure = runCatching { api.members("f") }.exceptionOrNull()
                // The client's own exception, not a sentinel: only known-offline mode invents one.
                assertSame(boom, failure)
                assertEquals(
                    "a transport failure must reach the caller through its dispatcher too",
                    before + 1,
                    dispatches.get(),
                )
            }
        } finally {
            executor.shutdownNow()
        }
    }

    @Test fun onlineCallReachesTheDelegate() = runBlocking {
        OfflineState.markOnline()
        val api = KnownOfflineApi.wrap(liveDelegate())

        assertEquals(emptyList<MemberDto>(), api.members("f"))
        assertEquals(listOf("members"), calls.toList())
    }
}

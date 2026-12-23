package com.dossiermd.data.offline

import com.dossiermd.data.ApiService
import com.dossiermd.ui.OfflineState
import java.io.IOException
import java.lang.reflect.InvocationTargetException
import java.lang.reflect.Proxy
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
import kotlin.coroutines.intrinsics.intercepted

/**
 * Stops ordinary API calls from entering Retrofit after the app has already entered known-offline
 * mode. The repository keeps its separate raw client for explicit Retry/foreground recovery and
 * exact online-only reads. Every ApiService operation is a suspend function, so failure is resumed
 * through its continuation exactly as Retrofit would deliver a transport error.
 */
// TWIN: iOS Data/Offline/OfflinePolicy.swift KnownOfflineError; only pre-dispatch refusals use it.
internal open class KnownOfflineException : IOException("DossierMD is offline")

/** A request made while the app lock covers the open login ([com.dossiermd.data.TokenStore.lockedInPlace]).
 *  It never left the device and says nothing about the connection: no saved copy answers for it and
 *  the app is not marked offline. */
internal class AppLockedException : KnownOfflineException()

internal object KnownOfflineApi {
    fun wrap(delegate: ApiService): ApiService = Proxy.newProxyInstance(
        ApiService::class.java.classLoader,
        arrayOf(ApiService::class.java),
    ) { proxy, method, args ->
        if (method.declaringClass == Any::class.java) {
            // equals/hashCode/toString are the only Object methods a JDK proxy routes here, and
            // none of them carries a continuation — toString/hashCode arrive with `args == null`,
            // equals with the other object — so they used to fall into the offline branch, find
            // nothing to resume and throw, meaning that merely logging this client, putting it in
            // a map or letting a debugger inspect it crashed while offline. They answer for the
            // PROXY itself, never for the delegate: an equals() that claimed to be the wrapped
            // service would make a short-circuiting client and a live one look interchangeable.
            when (method.name) {
                "equals" -> proxy === args?.firstOrNull()
                "hashCode" -> System.identityHashCode(proxy)
                else -> "KnownOfflineApi(ApiService)"
            }
            // `shortCircuit` is `offline` MINUS a retry the user asked for: without that, "Try
            // again" could never reach the network and would reproduce the error it was tapped on.
        } else if (OfflineState.shortCircuit) {
            @Suppress("UNCHECKED_CAST")
            val continuation = args?.lastOrNull() as? Continuation<Any?>
                ?: throw KnownOfflineException()
            // Resume through `intercepted()`, never the raw continuation. The raw one is the
            // CALLER'S un-intercepted state machine, so resuming it re-enters invokeSuspend on
            // this very stack while the frame that called us has not yet received
            // COROUTINE_SUSPENDED — the exact hazard `intercepted()` exists to avoid. Going
            // through the interceptor hands the resumption to the caller's dispatcher instead.
            continuation.intercepted().resumeWith(Result.failure(KnownOfflineException()))
            COROUTINE_SUSPENDED
        } else {
            try {
                method.invoke(delegate, *(args ?: emptyArray()))
            } catch (error: InvocationTargetException) {
                val cause = error.targetException
                if (cause is IOException) {
                    @Suppress("UNCHECKED_CAST")
                    val continuation = args?.lastOrNull() as? Continuation<Any?>
                        ?: throw cause
                    continuation.intercepted().resumeWith(Result.failure(cause))
                    COROUTINE_SUSPENDED
                } else {
                    throw cause
                }
            }
        }
    } as ApiService
}

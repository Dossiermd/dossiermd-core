package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.flow.first

/** ADB traversal only. The release source-set counterpart is inert. */
internal object DebugRouteEntry {
    const val EXTRA_ROUTE = "debug_nav_route"
    private val registered = linkedSetOf<String>()
    var pendingRoute: String? by mutableStateOf(null)
        private set

    fun register(template: String) { registered += template }
    fun receive(route: String?) { if (route != null) pendingRoute = route }
    suspend fun deliver(nav: androidx.navigation.NavHostController, activeMemberId: String? = null) {
        if (pendingRoute == null) return
        // MainActivity can queue the extra before NavHost installs/restores its graph.
        // Do not consume it until there is an actual destination to navigate from.
        if (nav.currentBackStackEntry == null) nav.currentBackStackEntryFlow.first()
        consume(activeMemberId)?.let { target ->
            runCatching { nav.navigate(target) { launchSingleTop = true } }
        }
    }
    fun consume(activeMemberId: String? = null): String? {
        val target = pendingRoute
        pendingRoute = null
        return target?.let { resolveDebugRoute(it, activeMemberId, registered) }
    }
}

/** Resolve an entire path segment or query value only; never rewrite prompt substrings. */
internal fun resolveDebugRoute(target: String, activeMemberId: String?, registered: Set<String>): String? {
    val pathParts = target.substringBefore('?').split('/')
    val queryParts = target.substringAfter('?', "").split('&')
    val needsMember = "_active" in pathParts || queryParts.any {
        '=' in it && it.substringAfter('=') == "_active"
    }
    if (needsMember && (activeMemberId == null || !Regex("[A-Za-z0-9_-]+").matches(activeMemberId) || activeMemberId == "_active")) return null
    val path = pathParts.joinToString("/") { if (it == "_active") activeMemberId!! else it }
    val query = queryParts.joinToString("&") { part ->
        if ('=' in part && part.substringAfter('=') == "_active") "${part.substringBefore('=')}=$activeMemberId" else part
    }
    val resolved = path + if ('?' in target) "?$query" else ""
    return resolved.takeIf { validDebugRoute(it, registered) }
}

/** Only concrete registered paths and their declared optional query keys are accepted. No URI,
 * path escapes, fragments, control characters, unresolved placeholders or unknown query keys. */
internal fun validDebugRoute(target: String, registered: Set<String>): Boolean {
    if (target.length !in 1..4096 || target.any { it.isWhitespace() || it.isISOControl() } ||
        target.count { it == '?' } > 1 || '#' in target) return false
    val path = target.substringBefore('?')
    if (!Regex("[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*").matches(path)) return false
    val query = target.substringAfter('?', "")
    if ('?' in target && query.isEmpty()) return false
    val pairs = if (query.isEmpty()) emptyList() else query.split('&')
    val keys = pairs.map { it.substringBefore('=') }
    if (keys.distinct().size != keys.size || pairs.any { '=' !in it }) return false
    if (pairs.any { pair ->
        val value = pair.substringAfter('=')
        !Regex("(?:[A-Za-z0-9_.~+-]|%[0-9A-Fa-f]{2})*").matches(value) ||
            android.net.Uri.decode(value).any { it.isISOControl() }
    }) return false
    return registered.any { template ->
        val templateParts = template.substringBefore('?').split('/')
        val pathParts = path.split('/')
        templateParts.size == pathParts.size && templateParts.zip(pathParts).all { (expected, actual) ->
            expected == actual || (expected.startsWith('{') && expected.endsWith('}'))
        } && keys.all { key ->
            key in template.substringAfter('?', "").split('&').map { it.substringBefore('=') }
        }
    }
}

package com.dossiermd.ui

/** Release builds never accept or retain the debug traversal extra. */
internal object DebugRouteEntry {
    const val EXTRA_ROUTE = "debug_nav_route"
    val pendingRoute: String? = null
    fun register(@Suppress("UNUSED_PARAMETER") template: String) = Unit
    fun receive(@Suppress("UNUSED_PARAMETER") route: String?) = Unit
    suspend fun deliver(
        @Suppress("UNUSED_PARAMETER") nav: androidx.navigation.NavHostController,
        @Suppress("UNUSED_PARAMETER") activeMemberId: String? = null,
    ) = Unit
    fun consume(@Suppress("UNUSED_PARAMETER") activeMemberId: String? = null): String? = null
}

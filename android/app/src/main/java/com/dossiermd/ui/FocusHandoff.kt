package com.dossiermd.ui

import androidx.compose.foundation.focusGroup
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.focusRestorer
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** Final-close policy. Twin: iOS UI/FocusHandoff.swift; web shared/src/ui/focus.tsx. */
class FocusReturnTarget(val isAvailable: () -> Boolean, val requestFocus: () -> Boolean) {
    internal var attachment: FocusAttachment? = null
    internal fun focus(): Boolean = isAvailable() && requestFocus()
}

class FocusHandoff {
    private var active = false
    private var launcher: FocusReturnTarget? = null
    // The route the launcher was begun on. A page's launcher (or area capture) departs with its
    // page, which navigation-compose keeps attached while it fades out; only a launcher begun
    // without a route (the shell's Add) outlives a route change.
    private var launchRoute: String? = null

    fun begin(target: FocusReturnTarget?, route: String? = null) { launcher = target; launchRoute = route; active = true }
    fun handoff() { /* The same presentation retains its original launcher. */ }
    /** [route] is the current route. Returns false only when a return was owed and nothing took focus. */
    fun finish(fallback: FocusReturnTarget, route: String? = launchRoute): Boolean {
        if (!active) return true
        val target = launcher?.takeIf { launchesOn(route) }
        clear() // Consume before calling out: a callback cannot restore twice.
        return target?.focus() == true || fallback.focus()
    }
    fun clear() { active = false; launcher = null; launchRoute = null }
    private fun launchesOn(route: String?) = launchRoute == null || launchRoute == route
    /** Owed to a registered, enabled launcher that is detached for now, as the shell's Add is
     *  while a full-page route hides the bar; it may re-attach. Areas and callbacks never wait. */
    internal fun awaitsLauncher(route: String?): Boolean =
        active && launchesOn(route) && launcher?.attachment?.let { it.enabled && !it.attached } == true
}

internal class FocusAttachment {
    val requester = FocusRequester()
    var attached = false
    var enabled = true
    var requesting = false
}

@Composable
fun rememberFocusReturnTarget(enabled: Boolean = true): FocusReturnTarget {
    val attachment = remember { FocusAttachment() }
    SideEffect { attachment.enabled = enabled }
    return remember {
        FocusReturnTarget({ attachment.attached && attachment.enabled }) {
            // A synchronous gate for headings, equivalent to web's tabIndex=-1. This is not
            // snapshot state: resetting it must not invalidate and clear the accepted focus.
            attachment.requesting = true
            try { attachment.requester.requestFocus(FocusDirection.Enter) }
            finally { attachment.requesting = false }
        }.also { it.attachment = attachment }
    }
}

/** Apply before the existing clickable/focusable node; no duplicate traversal node is added. */
fun Modifier.focusReturnTarget(target: FocusReturnTarget, programmaticOnly: Boolean = false): Modifier = composed {
    val attachment = requireNotNull(target.attachment)
    DisposableEffect(attachment) { onDispose { attachment.attached = false } }
    this.focusRequester(attachment.requester).focusProperties {
        // Override clickable's touch-mode restriction for an explicit launcher return.
        // Headings accept only the synchronous request, never hardware-keyboard traversal.
        canFocus = attachment.enabled && (!programmaticOnly || attachment.requesting)
    }.onGloballyPositioned {
        attachment.attached = it.isAttached && !it.boundsInWindow().isEmpty
    }
}

internal class FocusArea {
    val requester = FocusRequester()
    var attached = false
    var heading: FocusReturnTarget? = null
    val target = FocusReturnTarget({ attached }) { requester.restoreFocusedChild() }
    val fallback = FocusReturnTarget({ attached }) { heading?.focus() == true }
    fun capture(): FocusReturnTarget {
        if (attached) requester.saveFocusedChild()
        return target
    }
}

internal sealed interface QuickAddResolution {
    /** A [FocusPresentation] mounts next and claims the routed launch. */
    object Opened : QuickAddResolution
    object Declined : QuickAddResolution
    /** The form opened inside the page itself (Cycle's day editor), so no presentation can claim
     *  the launch: it expires without restoring the launcher and the arrival heading takes focus. */
    object Inline : QuickAddResolution
    data class ContinuesTo(val path: String) : QuickAddResolution
}

internal typealias QuickAddResolver = (QuickAddResolution) -> Unit

internal class FocusPresentationState(
    private val host: FocusHandoffHost,
    private val enclosing: FocusPresentationState?,
    val route: String?,
) : RememberObserver {
    var flow = FocusHandoff()
        private set
    var parent: FocusPresentationState? = enclosing
        private set
    private var parentResolved = enclosing != null
    val area = FocusArea()
    var mounted = false
    var transferring = false

    override fun onRemembered() { host.enter(this, enclosing) }
    override fun onForgotten() { host.leave(this) }
    override fun onAbandoned() { /* No host state exists until onRemembered. */ }

    fun attach(flow: FocusHandoff, previous: FocusPresentationState?) {
        this.flow = flow
        parent = enclosing ?: previous
        mounted = true
    }

    fun resolveParent() {
        if (parentResolved) return
        // Resolve after composition disposal: a surviving sibling is a nested confirmation;
        // a departing sibling is a replacement. Freeze that choice so dismissing a real
        // parent/child together never restores twice. Twin: shared/src/ui/dialog.tsx ownership.
        parent = parent?.takeIf { it.mounted }
        parentResolved = true
    }
}

/** Frames a final close waits for its launcher to re-attach before the heading fallback. */
private const val LAUNCHER_REATTACH_FRAMES = 10

/** One shell/session owns the pending callbacks; no view, patient data or saved-state persistence. */
internal class FocusHandoffHost(private val scope: CoroutineScope) {
    val root = FocusArea()
    private val presentations = mutableListOf<FocusPresentationState>()
    private val headings = linkedMapOf<Any, Pair<String?, FocusReturnTarget>>()
    private var pending: FocusHandoff? = null
    private var pendingParent: FocusPresentationState? = null
    private var destination: String? = null
    private var pendingAtRoot = true
    private var pendingRouted = false
    // A destination consumer took the routed intent; its resolution may follow a later read.
    private var pendingClaimed = false
    private var destinationReached = false
    private var alive = true
    var route: String? = null
        private set
    private var routePath: String? = null
    private var headingRequest: String? = null
    // Final closes whose return is still running: arrival-heading focus must not race them. When the
    // count reaches zero, a heading request still owed (one such return placed nothing) is issued.
    private var finishing = 0

    fun begin(target: FocusReturnTarget, route: String? = null) {
        pending?.clear()
        pending = FocusHandoff().also { it.begin(target, route) }
        pendingParent = null
        destination = routePath
        pendingAtRoot = route == null
        pendingRouted = false
        pendingClaimed = false
        destinationReached = true
    }

    fun handoff(path: String? = null) {
        val current = presentations.lastOrNull { it.mounted } ?: return
        current.transferring = true
        current.flow.handoff()
        pending = current.flow
        pendingParent = current.parent
        destination = path ?: routePath
        pendingAtRoot = path == null && current.route == null
        pendingRouted = path != null
        pendingClaimed = false
        destinationReached = destination == routePath
        headingRequest = null
    }

    private fun matchesDestination(): Boolean = destination == null || destination == routePath

    fun enter(presentation: FocusPresentationState, parent: FocusPresentationState?) {
        // Explicit root launches/replacements take precedence over a sibling still disposing.
        // Structural children keep their enclosing scope; legacy sibling confirmations return
        // locally only while their previous editor remains mounted (see FocusPresentationState).
        val route = presentation.route
        val ownsPending = if (pendingAtRoot) route == null else route == this.route
        val transfer = pending?.takeIf { ownsPending && matchesDestination() && parent === pendingParent }
        val previous = if (parent == null && transfer == null) {
            presentations.lastOrNull { it.mounted && !it.transferring && it.route == route }
        } else null
        val flow = transfer ?: FocusHandoff().also { it.begin((parent?.area ?: previous?.area ?: root).capture(), route) }
        if (transfer != null) clearPending()
        headingRequest = null
        presentation.attach(flow, previous)
        presentations += presentation
        scope.launch { withFrameNanos { }; presentation.resolveParent() }
    }

    fun leave(presentation: FocusPresentationState) {
        presentation.mounted = false
        presentation.area.attached = false
        // A final close counts from this apply: the shell may see its route change later in it.
        var counted = !presentation.transferring
        if (counted) finishing++
        scope.launch {
            try {
                // Dialog windows have detached and the destination has been placed before returning.
                withFrameNanos { }
                presentations.remove(presentation)
                if (!alive) return@launch
                if (presentation.transferring) {
                    // Local replacements commit in this frame (a Dialog-hosted form's presentation
                    // sits outside its window, see FullPageForm). Routed quick-add forms wait for
                    // RESUMED; their expiry belongs to destinationConsumed, after the trigger.
                    if (pending !== presentation.flow || pendingRouted) return@launch
                    clearPending()
                    // Nothing claimed the transfer, so this is the final close after all.
                    finishing++; counted = true
                }
                finish(presentation.flow, presentation.parent)
            } finally {
                if (counted) finalDone()
            }
        }
    }

    /** Called by the destination after its own consumer decides not to open a presentation.
     * Twin: web QuickActions releases heading focus when a routed intent has no editor. */
    fun destinationConsumed(id: String?) {
        val flow = pending?.takeIf { pendingRouted && id == route && matchesDestination() } ?: return
        val parent = pendingParent
        scope.launch {
            withFrameNanos { }
            // A committed editor, route change, new launch or session teardown supersedes this.
            if (!alive || pending !== flow || id != route || !matchesDestination()) return@launch
            clearPending()
            // From here it is a final close, whose return may wait for Add: count it like one.
            finishing++
            try { finish(flow, parent) } finally { finalDone() }
        }
    }

    /** Move the retained launcher before a consumed intent navigates to its actual editor.
     *  Twin: web QuickActions keeps AddMeasurementDialog in the shell and needs no route bridge. */
    fun destinationContinues(id: String?, path: String) {
        if (pending?.let { pendingRouted && id == route && matchesDestination() } != true) return
        destination = path
        destinationReached = false
        headingRequest = null
        // The claim carries over: the continuation route is the form, and its presentation claims.
    }

    /** A destination took the routed intent (or waits on a read before its form can mount), so
     *  the resume backstop below leaves the launch to that consumer's own resolution. */
    fun destinationClaimed(id: String?) {
        if (pending?.let { pendingRouted && id == route && matchesDestination() } == true) pendingClaimed = true
    }

    /** [QuickAddResolution.Inline]: the form is part of the page, which nothing presents. */
    fun destinationInline(id: String?) = expireRouted(id)

    /** Backstop, one frame after a routed destination resumed (MainShell's route wrapper). A gate
     *  (feature off, operator-disabled, offline-unavailable) composes no consumer; content that
     *  neither claimed the intent nor still has one waiting in PendingAdd never will. Either way
     *  the launch expires, rather than donating its launcher to the next dialog on this route.
     *  Twin: web QuickActions' arrival frame focuses the heading when no dialog opened. */
    fun destinationResumed(id: String?, gated: Boolean, intentWaiting: Boolean) {
        if (!gated && (pendingClaimed || intentWaiting)) return
        expireRouted(id)
    }

    /** Retire a routed launch without restoring its launcher; the destination is then an ordinary
     *  arrival, whose heading takes focus unless a presentation already owns it. */
    private fun expireRouted(id: String?) {
        val flow = pending?.takeIf { pendingRouted && id == route && matchesDestination() } ?: return
        flow.clear(); clearPending()
        if (id == null || presentations.any { it.mounted && !it.transferring }) return
        // Deferred while a final close is returning (requestHeading); finalDone re-issues it unless
        // that close placed focus.
        headingRequest = id
        requestHeading(id)
    }

    private fun clearPending() {
        pending = null; pendingParent = null; destination = null; pendingRouted = false; pendingClaimed = false
    }

    private suspend fun finish(flow: FocusHandoff, parent: FocusPresentationState?) {
        if (!finishable(flow, parent)) return
        // The launcher may be re-attaching: closing a full-page route (the reading page) brings
        // back the shell bar that holds Add a frame or two later. Wait for it, bounded; then the
        // fallback (the current heading) takes focus.
        var frames = 0
        while (flow.awaitsLauncher(route) && frames++ < LAUNCHER_REATTACH_FRAMES) {
            withFrameNanos { }
            if (!alive) { flow.clear(); return }
        }
        if (!finishable(flow, parent)) return
        // A launcher begun on another route is skipped (FocusHandoff.launchRoute): a final close
        // that navigated away (Remove person pops the page) hands focus to the arrival's heading.
        val placed = flow.finish(parent?.area?.fallback ?: currentHeading(), route)
        if (parent != null) return
        // That heading may not be placed yet: owe it, issued when the last return is done (finalDone)
        // or when it registers. A close that placed focus supersedes an arrival request.
        headingRequest = if (placed) null else route
    }

    private fun finalDone() {
        if (--finishing == 0 && alive) headingRequest?.let { requestHeading(it) }
    }

    /** A departed parent or a newer presentation on top owns focus instead: retire the flow. */
    private fun finishable(flow: FocusHandoff, parent: FocusPresentationState?): Boolean {
        if ((parent != null && !parent.mounted) || presentations.lastOrNull { it.mounted } !== parent) {
            flow.clear()
            return false
        }
        return true
    }

    private fun currentHeading() = FocusReturnTarget({ alive }) {
        headings.values.lastOrNull { it.first == route && it.second.isAvailable() }?.second?.focus() == true
    }

    fun registerHeading(key: Any, route: String?, target: FocusReturnTarget) {
        headings[key] = route to target
        if (route != null && headingRequest == route) requestHeading(route)
    }
    fun removeHeading(key: Any) { headings.remove(key) }

    fun routeChanged(id: String?, path: String?) {
        val changed = route != id
        route = id
        routePath = path
        if (!changed) return
        if (pending != null) {
            if (matchesDestination()) destinationReached = true
            else if (destinationReached) { pending?.clear(); clearPending() }
        }
        headingRequest = null
        // A final disposal owns its return; route focus must not race it on the next frame.
        if (id == null || pendingRouted || finishing > 0 || presentations.any { it.mounted && !it.transferring }) return
        headingRequest = id
        requestHeading(id)
    }

    private fun requestHeading(id: String) {
        scope.launch {
            withFrameNanos { }
            if (alive && route == id && headingRequest == id && !pendingRouted && finishing == 0 &&
                presentations.none { it.mounted }) {
                if (currentHeading().focus()) headingRequest = null
            }
        }
    }

    fun clear() {
        alive = false
        headingRequest = null
        pending?.clear(); clearPending()
        presentations.forEach { it.flow.clear() }
        presentations.clear(); headings.clear()
        root.attached = false
    }
}

internal val LocalFocusHandoff = compositionLocalOf<FocusHandoffHost?> { null }
private val LocalFocusArea = compositionLocalOf<FocusArea?> { null }
private val LocalFocusPresentation = compositionLocalOf<FocusPresentationState?> { null }
internal val LocalFocusRoute = compositionLocalOf<String?> { null }

private fun Modifier.focusArea(area: FocusArea): Modifier = composed {
    DisposableEffect(area) { onDispose { area.attached = false } }
    this.onGloballyPositioned { area.attached = it.isAttached }
        .focusRequester(area.requester).focusRestorer().focusGroup()
}

@Composable
fun ProvideFocusHandoff(owner: Any, content: @Composable () -> Unit) {
    val scope = rememberCoroutineScope()
    // Only focus belongs to this owner. Consumers retain their own state keys (in particular
    // MainShell's accepted family erasure belongs to the login, not the adopted family).
    val host = remember(owner) { FocusHandoffHost(scope) }
    DisposableEffect(host) { onDispose { host.clear() } }
    CompositionLocalProvider(LocalFocusHandoff provides host, LocalFocusArea provides host.root,
        LocalFocusPresentation provides null) {
        Box(Modifier.focusArea(host.root), propagateMinConstraints = true) { content() }
    }
}

/** Call at the presentation boundary, not in an onDismiss request which can be refused. */
@Composable
internal fun FocusPresentation(content: @Composable (Modifier) -> Unit) {
    val host = LocalFocusHandoff.current
    if (host == null) { content(Modifier); return }
    val route = LocalFocusRoute.current
    val parent = LocalFocusPresentation.current
    // Construction is inert: abandoned compositions cannot claim flows or leave phantom owners.
    val presentation = remember(host, parent, route) { FocusPresentationState(host, parent, route) }
    CompositionLocalProvider(LocalFocusArea provides presentation.area, LocalFocusPresentation provides presentation) {
        content(Modifier.focusArea(presentation.area))
    }
}

/** For a destination whose form mounts only after a read (the reading page while its person
 *  loads): keeps a routed quick-add past the shell's resume backstop for that form to claim. */
@Composable
internal fun HoldRoutedQuickAdd() {
    val host = LocalFocusHandoff.current
    val route = LocalFocusRoute.current
    SideEffect { host?.destinationClaimed(route) }
}

fun Modifier.routeFocusFallback(): Modifier = composed {
    val host = LocalFocusHandoff.current
    val area = LocalFocusArea.current
    val route = LocalFocusRoute.current
    val target = rememberFocusReturnTarget()
    val key = remember { Any() }
    DisposableEffect(host, area, route, target) {
        area?.heading = target
        if (area === host?.root) host?.registerHeading(key, route, target)
        onDispose {
            if (area != null && area.heading === target) area.heading = null
            host?.removeHeading(key)
        }
    }
    // Twin: web RouteFocusFallback headings use tabIndex=-1.
    this.focusReturnTarget(target, programmaticOnly = true).semantics(mergeDescendants = true) { heading() }.focusable()
}

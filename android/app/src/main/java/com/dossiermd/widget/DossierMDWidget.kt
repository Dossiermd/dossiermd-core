package com.dossiermd.widget

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProviderInfo
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.GlanceTheme
import androidx.glance.Image
import androidx.glance.ImageProvider
import androidx.glance.LocalContext
import androidx.glance.LocalSize
import androidx.glance.action.Action
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetManager
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.action.actionStartActivity
import androidx.glance.appwidget.cornerRadius
import androidx.glance.appwidget.provideContent
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.size
import androidx.glance.layout.width
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import com.dossiermd.ui.PRIVATE_OMITTED_SHORT
import com.dossiermd.DossierMDApp
import com.dossiermd.MainActivity
import com.dossiermd.ui.WATER_VISUAL_REFERENCE_ML
import com.dossiermd.ui.displayZone
import com.dossiermd.ui.fmtTime
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update

/**
 * DossierMD's home-screen widgets.
 *
 * **Responsive, not one provider per footprint.** The design lays out 2×1, 2×2, 4×2 and 4×4
 * variants; rather than ship a provider per cell size (and a home-screen picker full of near
 * duplicates) each widget declares `SizeMode.Responsive` and picks its layout from the box it has
 * actually been given. That is also what the design's own note asks for — "Material You
 * resizable" — and it means one widget grows from a strip into a full day plan as the user drags
 * its handle.
 *
 * **Everything here reads; only the tagged actions write.** The widget process holds no session
 * and no key material: it renders one cached JSON blob (`WidgetRefresh.kt` keeps it fresh from the
 * authenticated worker). The quick-log taps are `ActionCallback`s that run back in the app process
 * — see `WidgetActions.kt` for the rules those follow.
 *
 * **Charts are bitmaps.** Glance has no Canvas, so rings and sparklines are rasterised
 * (`WidgetGraphics.kt`) and composed under live `Text`, which keeps the numbers readable by
 * TalkBack instead of baking them into an image.
 */

// Breakpoints, chosen to sit just under the real cell sizes so a widget dragged to 4 columns
// reliably lands on WIDE rather than flickering between two layouts at the boundary.
private val TINY = DpSize(180.dp, 56.dp)
private val SMALL = DpSize(140.dp, 140.dp)
private val WIDE = DpSize(300.dp, 140.dp)
private val LARGE = DpSize(300.dp, 300.dp)

private enum class Fit { TINY, SMALL, WIDE, LARGE }

@Composable
private fun fit(): Fit {
    val s = LocalSize.current
    return when {
        s.height < 100.dp -> Fit.TINY
        s.width >= 240.dp && s.height >= 240.dp -> Fit.LARGE
        s.width >= 240.dp -> Fit.WIDE
        else -> Fit.SMALL
    }
}

@Composable
private fun px(dp: Dp): Int =
    (dp.value * LocalContext.current.resources.displayMetrics.density).toInt().coerceAtLeast(1)

private suspend fun snapshot(context: Context): WidgetSnapshot =
    WidgetSnapshot.parse(
        runCatching {
            (context.applicationContext as DossierMDApp).repository.tokens.widgetSnapshot()
        }.getOrNull(),
    )

/**
 * Whether the system placed THIS widget instance on the lock screen.
 *
 * Android 16 offers home-screen widgets in its lock-screen panel and the behaviour is opt-OUT, so
 * a medical app has to ask at render time rather than assume the home screen. Glance hands us a
 * [GlanceId]; the host category lives on the platform AppWidget options bundle behind the integer
 * id. A failure or a missing category answers `true` ([hostIsKeyguard]), never a crash.
 */
private suspend fun onKeyguard(context: Context, id: GlanceId): Boolean = runCatching {
    val appWidgetId = GlanceAppWidgetManager(context).getAppWidgetId(id)
    val options = AppWidgetManager.getInstance(context).getAppWidgetOptions(appWidgetId)
    hostIsKeyguard(options.getInt(AppWidgetManager.OPTION_APPWIDGET_HOST_CATEGORY, 0))
}.getOrDefault(true)

/**
 * Resolve how much this widget may reveal. Reads the lock flags through the DIRECT DataStore
 * accessors, not `TokenStore.lockMode` — that volatile is primed only by `MainViewModel.restore()`
 * and is therefore always false in a headless widget process.
 */
internal suspend fun mode(context: Context, id: GlanceId): WidgetMode = runCatching {
    val repo = (context.applicationContext as DossierMDApp).repository
    val tokens = repo.tokens
    widgetMode(
        lockArmed = tokens.biometricEnabled() || tokens.pinLockEnabled(),
        hasSession = repo.hasSession(),
        onKeyguard = onKeyguard(context, id),
        lockScreenDetail = tokens.lockScreenDetailEnabled(),
        lockDueAtMs = tokens.lockDueAtMs(),
        lockDeadline = tokens.widgetLockDeadline(),
        clock = com.dossiermd.data.lockClock(context),
    )
}.getOrDefault(WidgetMode.LOCKED) // fail closed: reveal nothing if we can't tell

/** Whether the app lock is shut, so a tap opens the app instead of logging. Fails closed. */
private suspend fun lockShut(context: Context): Boolean = runCatching {
    val repo = (context.applicationContext as DossierMDApp).repository
    val tokens = repo.tokens
    appLockShut(
        lockArmed = tokens.biometricEnabled() || tokens.pinLockEnabled(),
        hasSession = repo.hasSession(),
        lockDueAtMs = tokens.lockDueAtMs(),
        lockDeadline = tokens.widgetLockDeadline(),
        clock = com.dossiermd.data.lockClock(context),
    )
}.getOrDefault(true)

/** Everything one render shows, privacy mode included; see [provideLive].
 *  [lockShut]: a log button opens the app, which asks for the unlock.
 *  [fresh] is read against the clock at render time: which of [snap]'s day figures are still today's ([widgetFreshness]).
 *  [headNote] is what the head vital's figure says instead of standing as current, or null
 *  ([staleReadingNote]). */
private data class Ctx(
    val mode: WidgetMode,
    val lockShut: Boolean,
    val snap: WidgetSnapshot,
    val theming: WidgetTheming,
    val fresh: WidgetFreshness,
    val headNote: String?,
)

// The single choke point for all seven provideGlance bodies, so priming the account zone here
// covers every widget render. Wrapped: `DossierMDApp.repository` is a lateinit var assigned in
// onCreate, so an early render would otherwise throw UninitializedPropertyAccessException
// BEFORE the repository's own runCatching could catch anything.
private suspend fun ctx(context: Context, id: GlanceId): Ctx {
    val formatContext = runCatching { (context.applicationContext as? DossierMDApp)?.repository?.applyStoredDisplayPrefs() }.getOrNull()
        ?: com.dossiermd.ui.resolveFormatContext(com.dossiermd.ui.AccountFormatPreferences(), com.dossiermd.ui.deviceDisplayRuntime())
    val zone = displayZone(formatContext)
    // Before the snapshot: a sign-out between the two reads must not show locked figures unlocked.
    val mode = mode(context, id)
    val lockShut = lockShut(context)
    val snap = snapshot(context)
    val now = System.currentTimeMillis()
    return Ctx(
        mode,
        lockShut,
        snap,
        resolveWidgetTheming(context),
        widgetFreshness(snap, now, zone),
        snap.vitals.firstOrNull()?.let { staleReadingNote(snap, it.key, now, zone) { time -> fmtTime(time, formatContext) } },
    )
}

/** Moves on every [updateAllWidgets] and when a widget's options change; a live composition resolves its [Ctx] again when it does. */
internal val widgetRevision = MutableStateFlow(0)

/**
 * What a widget shows, kept current while its Glance session lives.
 *
 * A session runs `provideGlance` once and then stays up for most of a minute, and `update()` on it
 * only recomposes. A [Ctx] captured there kept showing the old readings after a refresh or a tap.
 * The privacy mode and the figures are resolved together, so no frame pairs one person's figures
 * with the next one's mode.
 */
private suspend fun GlanceAppWidget.provideLive(context: Context, id: GlanceId, content: @Composable (Ctx) -> Unit): Nothing =
    coroutineScope {
        // Resolved once per change here, not in the content: Glance composes that once per size.
        val live = widgetRevision.map { ctx(context, id) }.stateIn(this)
        provideContent {
            val c by live.collectAsState()
            GlanceTheme(colors = c.theming.colors) { content(c) }
        }
    }

// ─────────────────────────────────────────────────────────────────────────────
// Widgets
// ─────────────────────────────────────────────────────────────────────────────

/** What an empty list of events says. */
internal fun emptyEvents(snap: WidgetSnapshot, none: String): String =
    if (snap.eventsLeftOut) PRIVATE_OMITTED_SHORT else none

/** Appointments, tests, vaccinations — grows into the design's full day plan at 4×4. */
class CalendarWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(setOf(TINY, SMALL, WIDE, LARGE))
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        provideLive(context, id) { c ->
            AgendaWidgetBody(
                c = c,
                title = "Calendar",
                items = c.snap.events,
                total = c.snap.eventsTotal,
                empty = emptyEvents(c.snap, "Nothing scheduled."),
                redacted = redactedCount(c.snap.eventsTotal, "appointment", "appointments", "coming up"),
                dayPlan = true,
            )
        }
    }
}

/** Due / upcoming self-log reminders (measurements, supplements, sleep). */
class RemindersWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(setOf(TINY, SMALL, WIDE, LARGE))
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        provideLive(context, id) { c ->
            AgendaWidgetBody(
                c = c,
                title = "Reminders",
                items = c.snap.reminders,
                total = c.snap.remindersTotal,
                empty = emptyEvents(c.snap, "No reminders due."),
                redacted = redactedCount(c.snap.remindersTotal, "reminder", "reminders", "due"),
                dayPlan = false,
            )
        }
    }
}

/** Latest readings — a strip at 2×1, the four-up vitals grid at 4×2, the trend band at 4×4. */
class MeasurementsWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(setOf(TINY, SMALL, WIDE, LARGE))
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        provideLive(context, id) { c -> VitalsBody(c) }
    }
}

/**
 * Today's readiness — the one surface worth a glance on a day when nothing happened.
 *
 * A score is not PHI, so unlike the list widgets it renders identically on the lock screen; only
 * the LOCKED state (the lock screen while the app lock is shut) hides it.
 */
class ReadinessWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(setOf(TINY, SMALL))
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        provideLive(context, id) { c -> ReadinessBody(c) }
    }
}

/** Hydration — pips at 2×1, the ring with a one-tap quick-add at 2×2. */
class WaterWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(setOf(TINY, SMALL))
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        provideLive(context, id) { c -> WaterBody(c) }
    }
}

/** The dose ring at 2×1; the tap-to-tick checklist at 2×2. */
class MedsWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(setOf(TINY, SMALL))
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        provideLive(context, id) { c -> MedsBody(c) }
    }
}

/** The four-button quick-log bar. */
class QuickLogWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(setOf(SMALL, WIDE))
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        provideLive(context, id) { c -> QuickLogBody(c) }
    }
}

/** The privacy mode depends on the options (which screen the widget is on), so a change of them draws the
 *  widget again: the revision for a live session, [onUpdate] for a widget without one. From Android 13 on
 *  Glance itself does nothing then, because a [SizeMode.Responsive] widget already holds every size. */
abstract class LiveWidgetReceiver : GlanceAppWidgetReceiver() {
    override fun onAppWidgetOptionsChanged(context: Context, manager: AppWidgetManager, id: Int, newOptions: Bundle) {
        widgetRevision.update { it + 1 }
        // Not both: each finishes the broadcast.
        if (Build.VERSION.SDK_INT > Build.VERSION_CODES.S) onUpdate(context, manager, intArrayOf(id))
        else super.onAppWidgetOptionsChanged(context, manager, id, newOptions)
    }
}

class CalendarWidgetReceiver : LiveWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = CalendarWidget()
}

class RemindersWidgetReceiver : LiveWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = RemindersWidget()
}

class MeasurementsWidgetReceiver : LiveWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = MeasurementsWidget()
}

class ReadinessWidgetReceiver : LiveWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = ReadinessWidget()
}

class WaterWidgetReceiver : LiveWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = WaterWidget()
}

class MedsWidgetReceiver : LiveWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = MedsWidget()
}

class QuickLogWidgetReceiver : LiveWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = QuickLogWidget()
}

// ─────────────────────────────────────────────────────────────────────────────
// Shared building blocks — one definition each, reused by every widget above.
// ─────────────────────────────────────────────────────────────────────────────

/**
 * The card: DossierMD's own surface and 28 dp corner, tapping through to the app.
 *
 * The content lambda is `ColumnScope`-scoped so bodies can use `defaultWeight()` to push a footer
 * down or centre a ring — that modifier only exists inside a Row/Column scope.
 */
@Composable
private fun WidgetCard(
    p: WidgetPalette,
    pad: Dp = 14.dp,
    onClick: Action? = null,
    content: @Composable androidx.glance.layout.ColumnScope.() -> Unit,
) {
    val context = LocalContext.current
    val open = onClick ?: actionStartActivity(Intent(context, MainActivity::class.java))
    Column(
        GlanceModifier
            .fillMaxSize()
            .background(p.card)
            // cornerRadius is an API 31+ modifier; on older devices the card is simply square,
            // which is the platform's own widget look there anyway.
            .cornerRadius(28.dp)
            .padding(pad)
            .clickable(open),
    ) { content() }
}

/** The 9 sp letterspaced caption the design uses above every block. */
@Composable
private fun Caption(text: String, p: WidgetPalette) {
    Text(
        text.uppercase(),
        maxLines = 1,
        style = TextStyle(
            color = ColorProvider(p.mutedFg),
            fontSize = 10.sp,
            fontWeight = FontWeight.Bold,
        ),
    )
}

@Composable
private fun Body(text: String, p: WidgetPalette, color: Color? = null, size: Int = 13, bold: Boolean = false) {
    Text(
        text,
        maxLines = 1,
        style = TextStyle(
            color = ColorProvider(color ?: p.foreground),
            fontSize = size.sp,
            fontWeight = if (bold) FontWeight.Bold else FontWeight.Normal,
        ),
    )
}

/** The big tabular figure. Glance can't set `font-variant-numeric`, so figures may not be
 *  strictly tabular on every device font — noted rather than faked. */
@Composable
private fun Figure(text: String, p: WidgetPalette, size: Int = 28, color: Color? = null) {
    Text(
        text,
        maxLines = 1,
        style = TextStyle(
            color = ColorProvider(color ?: p.foreground),
            fontSize = size.sp,
            fontWeight = FontWeight.Bold,
        ),
    )
}

/** The locked state: no counts, no scores, nothing. */
@Composable
private fun LockedBody(title: String, p: WidgetPalette) {
    WidgetCard(p) {
        Body(title, p, bold = true)
        Spacer(GlanceModifier.height(6.dp))
        Body("Unlock DossierMD to see this.", p, p.mutedFg, size = 12)
    }
}

/** What a day's figure says once its day has ended with no sync — never the figure itself. */
private const val NOT_SYNCED_TODAY = "Not synced today."

/**
 * A widget whose day figures describe a day that has ended ([Ctx.fresh]). Yesterday's "1/1" and "✓"
 * rows, drawn as today's, read as doses already taken. The card still taps through to the app, whose
 * next refresh rebuilds them.
 */
@Composable
private fun NotSyncedBody(title: String, p: WidgetPalette) {
    WidgetCard(p) {
        Caption(title, p)
        Spacer(GlanceModifier.height(6.dp))
        Body(NOT_SYNCED_TODAY, p, p.mutedFg, size = 12)
    }
}

/** A hairline rule. */
@Composable
private fun Rule(p: WidgetPalette) {
    val w = px(LocalSize.current.width)
    Image(
        provider = ImageProvider(ruleBitmap(w, p.argb(p.border))),
        contentDescription = null,
        modifier = GlanceModifier.fillMaxWidth().height(1.dp),
    )
}

/**
 * A progress ring with content in the middle. The number stays live `Text` on top of the bitmap
 * so a screen reader can read it — see the file header.
 */
@Composable
private fun RingStat(
    p: WidgetPalette,
    diameter: Dp,
    fraction: Float,
    ink: Color,
    description: String,
    segmented: Boolean = false,
    content: @Composable () -> Unit,
) {
    val d = px(diameter)
    val stroke = d * 0.11f
    val bmp = if (segmented) {
        goalRingBitmap(d, stroke, fraction, segments = 14, p.argb(p.track), p.argb(ink))
    } else {
        ringBitmap(d, stroke, fraction, p.argb(p.track), p.argb(ink))
    }
    Box(
        modifier = GlanceModifier.size(diameter),
        contentAlignment = Alignment.Center,
    ) {
        Image(
            provider = ImageProvider(bmp),
            contentDescription = description,
            modifier = GlanceModifier.size(diameter),
        )
        Column(horizontalAlignment = Alignment.CenterHorizontally) { content() }
    }
}

/** One sparkline, sized to the box it's given, with its reference band shaded behind it. */
@Composable
private fun Spark(v: VitalSnap, p: WidgetPalette, width: Dp, height: Dp) {
    if (v.series.isEmpty()) {
        Spacer(GlanceModifier.height(height))
        return
    }
    val ink = p.tone(v.tone)
    val bmp = sparklineBitmap(
        wPx = px(width),
        hPx = px(height),
        values = v.series,
        inkColor = p.argb(ink),
        bandColor = if (v.bandLow != null && v.bandHigh != null) p.argb(p.toneTint(v.tone)) else null,
        bandLow = v.bandLow,
        bandHigh = v.bandHigh,
        strokePx = px(2.dp).toFloat(),
    )
    Image(
        provider = ImageProvider(bmp),
        // The text alternative charts are required to carry (CLAUDE.md accessibility rules) —
        // a Glance Image is otherwise completely invisible to TalkBack.
        contentDescription = buildString {
            append("${v.label} trend, ${v.series.size} readings, latest ${v.value} ${v.unit}")
            if (v.status.isNotBlank()) append(", ${v.status.lowercase()}")
        },
        modifier = GlanceModifier.width(width).height(height),
    )
}

/** A time · rail · title · status row — the agenda line, shared by every list surface. */
@Composable
private fun AgendaRow(item: WidgetItem, p: WidgetPalette, showTime: Boolean) {
    Row(
        GlanceModifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (showTime && item.time.isNotBlank()) {
            Text(
                item.time,
                maxLines = 1,
                style = TextStyle(
                    color = ColorProvider(p.foreground),
                    fontSize = 13.sp,
                    fontWeight = FontWeight.Bold,
                ),
                modifier = GlanceModifier.width(44.dp),
            )
        }
        Box(
            GlanceModifier.width(3.dp).height(24.dp).cornerRadius(2.dp)
                .background(p.tone(item.tone.ifBlank { "primary" })),
        ) {}
        Spacer(GlanceModifier.width(9.dp))
        Column(GlanceModifier.defaultWeight()) {
            Body(item.title.ifBlank { "(untitled)" }, p, size = 13, bold = true)
            if (item.sub.isNotBlank()) Body(item.sub, p, p.mutedFg, size = 11)
        }
        if (item.mark.isNotBlank()) {
            Spacer(GlanceModifier.width(6.dp))
            Body(item.mark, p, if (item.done) p.sage else p.mutedFg, size = 11, bold = true)
        }
    }
}

/** A tinted pill button — the design's quick-action tile. */
@Composable
private fun TintButton(
    label: String,
    detail: String,
    toneKey: String,
    p: WidgetPalette,
    action: Action,
    modifier: GlanceModifier = GlanceModifier,
) {
    Column(
        modifier = modifier
            .background(p.toneTint(toneKey))
            .cornerRadius(18.dp)
            .padding(vertical = 10.dp, horizontal = 8.dp)
            .clickable(action),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Body(label, p, p.tone(toneKey), size = 12, bold = true)
        if (detail.isNotBlank()) {
            Body(detail, p, p.tone(toneKey), size = 11)
        }
    }
}

/** Open the app at a named destination (the route allowlist in `AppRoot` gates what's reachable). */
@Composable
private fun openRoute(route: String): Action {
    val context = LocalContext.current
    return actionStartActivity(
        Intent(context, MainActivity::class.java).putExtra(MainActivity.EXTRA_NAV_ROUTE, route),
    )
}

// ─────────────────────────────────────────────────────────────────────────────
// Bodies
// ─────────────────────────────────────────────────────────────────────────────

@Composable
private fun AgendaWidgetBody(
    c: Ctx,
    title: String,
    items: List<WidgetItem>,
    total: Int,
    empty: String,
    redacted: String,
    dayPlan: Boolean,
) {
    val p = c.theming.palette
    if (c.mode == WidgetMode.LOCKED) {
        LockedBody(title, p)
        return
    }
    // Counts only — never a medication name, event title or reading value.
    if (c.mode == WidgetMode.REDACTED) {
        WidgetCard(p) {
            Caption(title, p)
            Spacer(GlanceModifier.height(6.dp))
            Body(if (total == 0) empty else redacted, p, p.mutedFg, size = 13)
        }
        return
    }
    when (fit()) {
        Fit.TINY -> WidgetCard(p, pad = 12.dp) {
            val next = items.firstOrNull()
            // This size draws no date, so another day's item would read as today's.
            if (!c.fresh.day) {
                Body(NOT_SYNCED_TODAY, p, p.mutedFg, size = 12)
            } else if (next == null) {
                Body(empty, p, p.mutedFg, size = 12)
            } else {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(
                        GlanceModifier.width(3.dp).height(26.dp).cornerRadius(2.dp)
                            .background(p.tone(next.tone.ifBlank { "primary" })),
                    ) {}
                    Spacer(GlanceModifier.width(9.dp))
                    Column {
                        Figure(next.time.ifBlank { title }, p, size = 17)
                        Body(next.title, p, p.mutedFg, size = 11)
                    }
                }
            }
        }
        Fit.SMALL -> WidgetCard(p) {
            Caption(title, p)
            Spacer(GlanceModifier.height(4.dp))
            if (items.isEmpty()) Body(empty, p, p.mutedFg, size = 12)
            items.take(3).forEach { AgendaRow(it, p, showTime = false) }
        }
        Fit.WIDE -> WidgetCard(p, pad = 15.dp) {
            Row(GlanceModifier.fillMaxWidth()) {
                Caption("$title · $total", p)
            }
            Spacer(GlanceModifier.height(4.dp))
            if (items.isEmpty()) Body(empty, p, p.mutedFg, size = 12)
            items.take(3).forEach { AgendaRow(it, p, showTime = true) }
        }
        Fit.LARGE -> WidgetCard(p, pad = 16.dp) {
            val rows = if (dayPlan && c.snap.agenda.isNotEmpty()) c.snap.agenda else items
            // RemoteViews limits a Glance Column to ten direct children. Five agenda rows plus
            // the heading, spacing and optional adherence footer exceeded that limit on a real
            // launcher. Group the unchanged header/list and footer into their own containers.
            Column {
                Caption(if (dayPlan) "Today" else title, p)
                Spacer(GlanceModifier.height(2.dp))
                Figure(
                    runCatching { com.dossiermd.ui.fmtDate(com.dossiermd.ui.today()) }
                        .getOrDefault(title),
                    p,
                    size = 22,
                )
                Spacer(GlanceModifier.height(8.dp))
                // The day plan heads its rows with TODAY's date; past the day they were built for
                // they are another day's, so they are withheld rather than shown under this one.
                when {
                    dayPlan && !c.fresh.day -> Body(NOT_SYNCED_TODAY, p, p.mutedFg, size = 12)
                    rows.isEmpty() -> Body(empty, p, p.mutedFg, size = 12)
                    else -> rows.take(5).forEach { AgendaRow(it, p, showTime = true) }
                }
            }
            Spacer(GlanceModifier.defaultWeight())
            c.snap.adherencePct?.let { pct ->
                Column {
                    Rule(p)
                    Spacer(GlanceModifier.height(8.dp))
                    Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Body("Adherence · 30 d", p, p.mutedFg, size = 11)
                        Spacer(GlanceModifier.defaultWeight())
                        Body("$pct%", p, size = 12, bold = true)
                    }
                }
            }
        }
    }
}

@Composable
private fun VitalsBody(c: Ctx) {
    val p = c.theming.palette
    if (c.mode == WidgetMode.LOCKED) {
        LockedBody("Latest readings", p)
        return
    }
    if (c.mode == WidgetMode.REDACTED) {
        WidgetCard(p) {
            Caption("Latest readings", p)
            Spacer(GlanceModifier.height(6.dp))
            Body(
                if (c.snap.measurementsTotal == 0) {
                    "No readings yet."
                } else {
                    redactedCount(c.snap.measurementsTotal, "reading", "readings", "logged")
                },
                p, p.mutedFg, size = 13,
            )
        }
        return
    }
    val vitals = c.snap.vitals
    if (vitals.isEmpty()) {
        WidgetCard(p) {
            Caption("Latest readings", p)
            Spacer(GlanceModifier.height(6.dp))
            Body("No readings yet.", p, p.mutedFg, size = 12)
        }
        return
    }
    // The head figure past its deadline — a glucose over 30 minutes old, any other reading from an
    // earlier day — is drawn muted beside when it was taken, never as the current reading.
    val note = c.headNote
    val headInk = if (note != null) p.mutedFg else null
    when (fit()) {
        Fit.TINY -> WidgetCard(p, pad = 12.dp) {
            val v = vitals.first()
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column {
                    Row(verticalAlignment = Alignment.Bottom) {
                        Figure(v.value, p, size = 20, color = headInk)
                        Spacer(GlanceModifier.width(3.dp))
                        Body(if (note != null) "${v.unit} · $note" else v.unit, p, p.mutedFg, size = 11)
                    }
                    Caption(v.label, p)
                }
                Spacer(GlanceModifier.defaultWeight())
                Spark(v, p, width = 74.dp, height = 28.dp)
            }
        }
        Fit.SMALL -> WidgetCard(p) {
            val v = vitals.first()
            Caption(v.label, p)
            Spacer(GlanceModifier.defaultWeight())
            // A metric with a per-person TARGET (`MetricRange.target`) is progress toward a goal,
            // so it gets the design's segmented goal ring — a goal is counted, and discrete ticks
            // read as progress in a way a smooth arc doesn't. Everything else is a measurement,
            // and gets the figure + sparkline. We never invent a target to force the ring.
            val target = v.target
            if (target != null && v.latest != null) {
                Box(GlanceModifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    RingStat(
                        p = p,
                        diameter = 76.dp,
                        fraction = ringFraction(v.latest, target),
                        ink = p.tone(v.tone),
                        description = "${v.label}: ${v.value} ${v.unit} of a ${com.dossiermd.ui.fmtReadingValue(target)} target",
                        segmented = true,
                    ) {
                        Figure(v.value, p, size = 20, color = headInk)
                        Body(v.unit, p, p.mutedFg, size = 9, bold = true)
                    }
                }
                note?.let { Body(it, p, p.mutedFg, size = 11, bold = true) }
            } else {
                Row(verticalAlignment = Alignment.Bottom) {
                    Figure(v.value, p, size = 30, color = headInk)
                    Spacer(GlanceModifier.width(4.dp))
                    Body(v.unit, p, p.mutedFg, size = 13)
                }
                if (note != null) {
                    Body(note, p, p.mutedFg, size = 11, bold = true)
                } else if (v.delta.isNotBlank()) {
                    Body("${v.delta}  ${v.status.lowercase()}", p, p.tone(v.deltaTone), size = 11, bold = true)
                }
                Spacer(GlanceModifier.height(6.dp))
                Spark(v, p, width = 116.dp, height = 30.dp)
            }
        }
        Fit.WIDE -> WidgetCard(p, pad = 15.dp) {
            Caption("Vitals", p)
            Spacer(GlanceModifier.height(8.dp))
            Row(GlanceModifier.fillMaxWidth()) {
                vitals.take(4).forEachIndexed { i, v ->
                    val stale = if (i == 0) note else null
                    Column(GlanceModifier.defaultWeight().padding(end = 8.dp)) {
                        Caption(v.label, p)
                        Row(verticalAlignment = Alignment.Bottom) {
                            Figure(v.value, p, size = 19, color = if (stale != null) p.mutedFg else null)
                        }
                        if (stale != null) {
                            Body(stale, p, p.mutedFg, size = 10, bold = true)
                        } else {
                            Body(v.delta.ifBlank { "—" }, p, p.tone(v.deltaTone), size = 10, bold = true)
                        }
                        Spacer(GlanceModifier.height(4.dp))
                        Spark(v, p, width = 62.dp, height = 24.dp)
                    }
                }
            }
        }
        Fit.LARGE -> WidgetCard(p, pad = 16.dp) {
            Caption("Vitals · trend", p)
            Spacer(GlanceModifier.height(8.dp))
            vitals.take(4).forEachIndexed { i, v ->
                val stale = if (i == 0) note else null
                Rule(p)
                Row(
                    GlanceModifier.fillMaxWidth().padding(vertical = 9.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(GlanceModifier.width(96.dp)) {
                        Caption(v.label, p)
                        Row(verticalAlignment = Alignment.Bottom) {
                            Figure(v.value, p, size = 20, color = if (stale != null) p.mutedFg else null)
                            Spacer(GlanceModifier.width(3.dp))
                            Body(v.unit, p, p.mutedFg, size = 10)
                        }
                        stale?.let { Body(it, p, p.mutedFg, size = 9) }
                    }
                    Spacer(GlanceModifier.defaultWeight())
                    Spark(v, p, width = 100.dp, height = 30.dp)
                    Spacer(GlanceModifier.width(8.dp))
                    Column(GlanceModifier.width(54.dp), horizontalAlignment = Alignment.End) {
                        Body(v.delta.ifBlank { "—" }, p, p.tone(v.deltaTone), size = 12, bold = true)
                        Body(v.status, p, p.mutedFg, size = 9)
                    }
                }
            }
        }
    }
}

@Composable
private fun ReadinessBody(c: Ctx) {
    val p = c.theming.palette
    if (c.mode == WidgetMode.LOCKED) {
        LockedBody("Readiness", p)
        return
    }
    if (!c.fresh.day) {
        NotSyncedBody("Readiness", p)
        return
    }
    val r = c.snap.readiness
    WidgetCard(p) {
        Caption("Readiness", p)
        if (r == null) {
            Spacer(GlanceModifier.height(6.dp))
            Body("Not enough signal yet.", p, p.mutedFg, size = 12)
            return@WidgetCard
        }
        // Band → tone, matching ui/ReadinessCard.kt so the widget and the Me screen agree.
        val toneKey = when (r.band) {
            "ready", "primed" -> "sage"
            "steady" -> "steel"
            else -> "ochre"
        }
        Spacer(GlanceModifier.defaultWeight())
        Box(GlanceModifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
            RingStat(
                p = p,
                diameter = if (fit() == Fit.TINY) 44.dp else 78.dp,
                fraction = r.score.coerceIn(0, 100) / 100f,
                ink = p.tone(toneKey),
                description = "Readiness ${r.score} out of 100, ${r.band}",
            ) {
                Figure("${r.score}", p, size = if (fit() == Fit.TINY) 15 else 26)
            }
        }
        Spacer(GlanceModifier.defaultWeight())
        if (fit() != Fit.TINY) {
            Body(r.headline, p, p.mutedFg, size = 11)
        }
    }
}

@Composable
private fun WaterBody(c: Ctx) {
    val p = c.theming.palette
    if (c.mode == WidgetMode.LOCKED) {
        LockedBody("Water", p)
        return
    }
    val w = c.snap.water
    if (!c.fresh.water) {
        // Yesterday's total is withheld; the glass is not — it is stamped today and queued offline.
        WidgetCard(p) {
            Caption("Water", p)
            Spacer(GlanceModifier.height(6.dp))
            Body(NOT_SYNCED_TODAY, p, p.mutedFg, size = 12)
            if (w != null && fit() != Fit.TINY && c.mode != WidgetMode.REDACTED) {
                Spacer(GlanceModifier.defaultWeight())
                WaterQuickAdd(c, w, p)
            }
        }
        return
    }
    if (w == null) {
        WidgetCard(p) {
            Caption("Water", p)
            Spacer(GlanceModifier.height(6.dp))
            Body("Nothing logged today.", p, p.mutedFg, size = 12)
        }
        return
    }
    // With no goal set the ring still fills against a soft 2 L reference, but no target and no
    // percentage are shown — the app's rule that the reference is a gauge, never a goal.
    val fillRef = if (w.targetMl > 0) w.targetMl.toDouble() else WATER_VISUAL_REFERENCE_ML
    val fraction = ringFraction(w.loggedMl, fillRef)
    // A volume is a reading, so the keyguard gets the ring without the number.
    val redacted = c.mode == WidgetMode.REDACTED

    WidgetCard(p) {
        Caption("Water", p)
        Spacer(GlanceModifier.defaultWeight())
        Box(GlanceModifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
            RingStat(
                p = p,
                diameter = if (fit() == Fit.TINY) 40.dp else 72.dp,
                fraction = fraction,
                ink = p.steel,
                description = if (redacted) "Hydration logged today" else "Hydration ${w.display}" +
                    if (w.unit.isNotBlank()) " of ${w.unit}" else "",
            ) {
                if (!redacted) {
                    Figure(w.display.substringBefore(" "), p, size = if (fit() == Fit.TINY) 13 else 20)
                    if (w.unit.isNotBlank() && fit() != Fit.TINY) {
                        Body("/ ${w.unit.substringBefore(" ")}", p, p.mutedFg, size = 9, bold = true)
                    }
                }
            }
        }
        Spacer(GlanceModifier.defaultWeight())
        if (fit() != Fit.TINY && !redacted) {
            Spacer(GlanceModifier.height(6.dp))
            WaterQuickAdd(c, w, p)
        }
    }
}

/** Water's one-tap "+N ml" — the same button whether or not today's total can be shown. */
@Composable
private fun WaterQuickAdd(c: Ctx, w: WaterSnap, p: WidgetPalette) {
    Box(
        GlanceModifier.fillMaxWidth().cornerRadius(14.dp).background(p.primary)
            .padding(vertical = 9.dp)
            .clickable(if (c.lockShut) openRoute("nutrition") else logWaterAction(w.quickAddMl)),
        contentAlignment = Alignment.Center,
    ) {
        Body(w.quickAddLabel, p, p.primaryFg, size = 12, bold = true)
    }
}

@Composable
private fun MedsBody(c: Ctx) {
    val p = c.theming.palette
    if (c.mode == WidgetMode.LOCKED) {
        LockedBody("Meds", p)
        return
    }
    // Past its day the checklist is another day's: its "✓" rows would say a dose is taken, and its
    // "○" rows would log one against a list nobody has seen today.
    if (!c.fresh.day) {
        NotSyncedBody("Meds", p)
        return
    }
    val d = c.snap.doses
    val meds = c.snap.meds
    if (d == null && meds.isEmpty()) {
        WidgetCard(p) {
            Caption("Meds", p)
            Spacer(GlanceModifier.height(6.dp))
            Body(if (c.snap.medsLeftOut) PRIVATE_OMITTED_SHORT else "No regimen today.", p, p.mutedFg, size = 12)
        }
        return
    }
    // A list short of its private medications has no tally: "3/3" would call the day done.
    val leftOut = c.snap.medsLeftOut
    val taken = d?.taken ?: meds.count { it.taken }
    val target = d?.target ?: meds.size
    // A dose TALLY carries no name and is already treated as safe on the wrist, so it survives
    // redaction; the medication NAMES do not, so the checklist collapses to the ring.
    val namesAllowed = c.mode == WidgetMode.FULL

    WidgetCard(p) {
        Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Caption("Meds", p)
            Spacer(GlanceModifier.defaultWeight())
            if (!leftOut) Body("$taken/$target", p, p.plum, size = 11, bold = true)
        }
        if (leftOut) {
            Spacer(GlanceModifier.height(4.dp))
            Body(PRIVATE_OMITTED_SHORT, p, p.mutedFg, size = 11)
            if (!namesAllowed || fit() == Fit.TINY) return@WidgetCard
        }
        if (!namesAllowed || fit() == Fit.TINY || meds.isEmpty()) {
            Spacer(GlanceModifier.defaultWeight())
            Box(GlanceModifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                RingStat(
                    p = p,
                    diameter = if (fit() == Fit.TINY) 40.dp else 72.dp,
                    fraction = ringFraction(taken, target),
                    ink = p.plum,
                    description = "$taken of $target doses taken today",
                ) {
                    Figure("$taken/$target", p, size = if (fit() == Fit.TINY) 13 else 18)
                }
            }
            Spacer(GlanceModifier.defaultWeight())
            return@WidgetCard
        }
        Spacer(GlanceModifier.height(6.dp))
        meds.take(4).forEach { m ->
            Row(
                GlanceModifier.fillMaxWidth().padding(vertical = 3.dp)
                    .cornerRadius(12.dp)
                    .background(if (m.taken) p.plumTint else p.card)
                    .padding(horizontal = 7.dp, vertical = 5.dp)
                    .clickable(if (m.taken || c.lockShut) openRoute("medications") else logDoseAction(m.id)),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Body(if (m.taken) "✓" else "○", p, if (m.taken) p.plum else p.mutedFg, size = 12, bold = true)
                Spacer(GlanceModifier.width(7.dp))
                if (m.time.isNotBlank()) {
                    Text(
                        m.time,
                        maxLines = 1,
                        style = TextStyle(color = ColorProvider(p.mutedFg), fontSize = 11.sp),
                        modifier = GlanceModifier.width(36.dp),
                    )
                }
                Body(m.name, p, size = 11, bold = true)
            }
        }
    }
}

@Composable
private fun QuickLogBody(c: Ctx) {
    val p = c.theming.palette
    if (c.mode == WidgetMode.LOCKED) {
        LockedBody("Quick log", p)
        return
    }
    val w = c.snap.water
    val d = c.snap.doses
    // Past its day the checklist is another day's, so the Meds button opens the list rather than
    // logging the dose it would have named, and neither count is shown.
    val nextMed = if (c.fresh.day) c.snap.meds.firstOrNull { !it.taken } else null
    // Quick log stays available on the keyguard — logging a glass of water reveals nothing — but
    // the per-button counts are readings, so they drop.
    val counts = c.mode == WidgetMode.FULL

    WidgetCard(p, pad = 14.dp) {
        Caption("Quick log", p)
        Spacer(GlanceModifier.height(8.dp))
        Row(GlanceModifier.fillMaxWidth().defaultWeight()) {
            TintButton(
                label = "Water",
                detail = if (counts && c.fresh.water && w != null) w.display else "",
                toneKey = "steel",
                p = p,
                action = if (w != null && !c.lockShut) logWaterAction(w.quickAddMl) else openRoute("nutrition"),
                modifier = GlanceModifier.defaultWeight().fillMaxSize(),
            )
            Spacer(GlanceModifier.width(8.dp))
            TintButton(
                label = "Meds",
                detail = if (counts && c.fresh.day && d != null) "${d.taken} / ${d.target}" else "",
                toneKey = "plum",
                p = p,
                action = if (nextMed != null && !c.lockShut) logDoseAction(nextMed.id) else openRoute("medications"),
                modifier = GlanceModifier.defaultWeight().fillMaxSize(),
            )
            if (fit() == Fit.WIDE) {
                Spacer(GlanceModifier.width(8.dp))
                // Journal and Measurements DEEP-LINK rather than write: a mood entry and a blood
                // pressure both need a value, and a widget that logged a blank one would be worse
                // than useless. Only the two genuinely one-tap logs write from here.
                TintButton("Journal", "", "clay", p, openRoute("journal"), GlanceModifier.defaultWeight().fillMaxSize())
                Spacer(GlanceModifier.width(8.dp))
                TintButton("Reading", "", "ochre", p, openRoute("measurements"), GlanceModifier.defaultWeight().fillMaxSize())
            }
        }
        if (fit() != Fit.WIDE) {
            Spacer(GlanceModifier.height(8.dp))
            Row(GlanceModifier.fillMaxWidth().defaultWeight()) {
                TintButton("Journal", "", "clay", p, openRoute("journal"), GlanceModifier.defaultWeight().fillMaxSize())
                Spacer(GlanceModifier.width(8.dp))
                TintButton("Reading", "", "ochre", p, openRoute("measurements"), GlanceModifier.defaultWeight().fillMaxSize())
            }
        }
    }
}

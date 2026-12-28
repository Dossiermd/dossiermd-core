package com.dossiermd

import android.content.Context
import android.content.ContextWrapper
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.RemoteViews
import android.widget.TextView
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.datastore.preferences.core.emptyPreferences
import androidx.glance.ExperimentalGlanceApi
import androidx.glance.appwidget.runComposition
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.realApp
import com.dossiermd.widget.WaterSnap
import com.dossiermd.widget.WaterWidget
import com.dossiermd.widget.WidgetSnapshot
import com.dossiermd.widget.clearWidgets
import com.dossiermd.widget.updateAllWidgets
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

/**
 * A widget's content while its Glance session lives, composed by Glance itself.
 *
 * A session runs `provideGlance` once and stays up for most of a minute. A widget just added said
 * "Unlock DossierMD" with no app lock set, and one already up kept its old figures after a refresh.
 */
@OptIn(ExperimentalGlanceApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WidgetLiveContentTest {
    private val api = FakeApi()
    private val appContext: android.app.Application get() = ApplicationProvider.getApplicationContext()
    private lateinit var tokens: TokenStore
    private lateinit var context: Context
    private var session: Job? = null
    private val latest = AtomicReference<RemoteViews?>()

    @Before fun setup() {
        val repo = DossierMDRepository(api.service(), TokenStore(appContext), HealthConnectManager(appContext))
        tokens = repo.tokens
        runBlocking { tokens.save(TokenPair("access", "refresh")) }
        val app = realApp(repo)
        context = object : ContextWrapper(appContext) {
            override fun getApplicationContext(): Context = app
        }
    }

    @After fun teardown() {
        session?.cancel()
        api.stop()
        runBlocking {
            tokens.clear()
            tokens.clearWidgetSnapshot()
        }
    }

    private fun store(water: String) = runBlocking {
        val now = System.currentTimeMillis()
        tokens.setWidgetSnapshot(
            WidgetSnapshot(
                familyId = FAMILY_ID, memberId = "mem-1", syncedAt = now, readingsSyncedAt = now,
                water = WaterSnap(loggedMl = 750, targetMl = 2000, display = water, unit = "2 L", quickAddMl = 200, quickAddLabel = "+200 ml"),
            ).toJson(),
        )
    }

    /** The system stamps the host category on every widget it binds. */
    private val homeWidget by lazy {
        val manager = android.appwidget.AppWidgetManager.getInstance(appContext)
        shadowOf(manager).addBoundWidget(7, android.appwidget.AppWidgetProviderInfo())
        manager.updateAppWidgetOptions(7, android.os.Bundle().apply {
            putInt(android.appwidget.AppWidgetManager.OPTION_APPWIDGET_HOST_CATEGORY,
                android.appwidget.AppWidgetProviderInfo.WIDGET_CATEGORY_HOME_SCREEN)
        })
        androidx.glance.appwidget.GlanceAppWidgetManager(appContext).getGlanceIdBy(7)
    }

    private fun compose(widget: androidx.glance.appwidget.GlanceAppWidget = WaterWidget(), size: DpSize = DpSize(140.dp, 140.dp)) {
        session = CoroutineScope(Dispatchers.Default).launch {
            widget.runComposition(context, homeWidget, sizes = listOf(size), state = emptyPreferences())
                .collect { latest.set(it) }
        }
    }

    private fun texts(view: View): List<String> = when (view) {
        is TextView -> listOf(view.text.toString())
        is ViewGroup -> (0 until view.childCount).flatMap { texts(view.getChildAt(it)) }
        else -> emptyList()
    }

    private fun find(view: View, text: String): View? = when (view) {
        is TextView -> view.takeIf { it.text.toString() == text }
        is ViewGroup -> (0 until view.childCount).firstNotNullOfOrNull { find(view.getChildAt(it), text) }
        else -> null
    }

    private fun shown(): String =
        latest.get()?.let { texts(it.apply(appContext, FrameLayout(appContext))).joinToString("|") }.orEmpty()

    private fun awaitShown(text: String) {
        val until = System.nanoTime() + 15_000_000_000L
        while (System.nanoTime() < until) {
            ShadowLooper.idleMainLooper()
            if (text in shown()) return
            Thread.sleep(25)
        }
        throw AssertionError("expected \"$text\", the widget shows \"${shown()}\"")
    }

    @Test fun aLiveWidgetShowsItsFiguresFollowsARefreshAndHidesThemWhenCleared() {
        store("750 ml")
        compose()
        // First thing shown: the figure, not "Unlock DossierMD", because no app lock is set.
        val until = System.nanoTime() + 15_000_000_000L
        while (latest.get() == null && System.nanoTime() < until) { ShadowLooper.idleMainLooper(); Thread.sleep(25) }
        assertTrue(shown(), "|750|" in shown())

        store("900 ml")
        runBlocking { updateAllWidgets(context) }
        awaitShown("|900|")

        // A sign-out or a duress PIN clears the snapshot: a widget still up must drop the figures too.
        runBlocking { clearWidgets(context) }
        awaitShown("Not synced today")
        assertFalse(shown(), "|900|" in shown())

        store("900 ml")
        runBlocking { updateAllWidgets(context) }
        awaitShown("|900|")

        val unlocked = latest.get()
        runBlocking {
            tokens.enablePinLock("sealed", "duress")
            tokens.setLockDueAtMs(System.currentTimeMillis())
            updateAllWidgets(context)
        }
        // The home screen keeps the last figures while the app lock is shut. Its button then opens
        // the app, which asks for the unlock, instead of logging.
        val redrawn = System.nanoTime() + 15_000_000_000L
        while (latest.get() === unlocked && System.nanoTime() < redrawn) { ShadowLooper.idleMainLooper(); Thread.sleep(25) }
        assertTrue(shown(), "|900|" in shown())
        assertFalse(shown(), "Unlock DossierMD" in shown())
        assertNull(shadowOf(appContext).nextStartedActivity)
        var button: View? = find(latest.get()!!.apply(appContext, FrameLayout(appContext)), "+200 ml")
        while (button != null && !button.hasOnClickListeners()) button = button.parent as? View
        requireNotNull(button) { "no +200 ml button" }.callOnClick()
        assertNotNull("the button must open the app", shadowOf(appContext).nextStartedActivity)
    }

    /** The system stores the new options, then sends them to the receiver. */
    @Test fun aLiveWidgetMovedToTheLockScreenHidesItsDetail() {
        runBlocking {
            tokens.setLockScreenDetail(false)
            tokens.setWidgetSnapshot(WidgetSnapshot(familyId = FAMILY_ID, syncedAt = System.currentTimeMillis(), eventsTotal = 1,
                events = listOf(com.dossiermd.widget.WidgetItem("Blood test", "", time = "08:00"))).toJson())
        }
        compose(com.dossiermd.widget.CalendarWidget())
        awaitShown("Blood test")

        val manager = android.appwidget.AppWidgetManager.getInstance(appContext)
        val options = android.os.Bundle().apply {
            putInt(android.appwidget.AppWidgetManager.OPTION_APPWIDGET_HOST_CATEGORY,
                android.appwidget.AppWidgetProviderInfo.WIDGET_CATEGORY_KEYGUARD)
        }
        manager.updateAppWidgetOptions(7, options)
        var drawnAgain = intArrayOf()
        object : com.dossiermd.widget.LiveWidgetReceiver() {
            override val glanceAppWidget = com.dossiermd.widget.CalendarWidget()
            override fun onUpdate(context: Context, appWidgetManager: android.appwidget.AppWidgetManager, appWidgetIds: IntArray) {
                drawnAgain = appWidgetIds
            }
        }.onAppWidgetOptionsChanged(context, manager, 7, options)

        // A widget whose session has ended gets a new one.
        org.junit.Assert.assertArrayEquals(intArrayOf(7), drawnAgain)
        awaitShown("1 appointment coming up")
        assertFalse(shown(), "Blood test" in shown())
    }

    /** The smallest size draws a time and a title but no date: Monday's test must not stand there on Wednesday. */
    @Test fun theSmallestCalendarWidgetWithholdsAnotherDaysItem() {
        fun store(syncedAt: Long) = runBlocking {
            tokens.setWidgetSnapshot(WidgetSnapshot(familyId = FAMILY_ID, syncedAt = syncedAt,
                events = listOf(com.dossiermd.widget.WidgetItem("Blood test", "", time = "08:00"))).toJson())
        }
        store(System.currentTimeMillis())
        compose(com.dossiermd.widget.CalendarWidget(), DpSize(140.dp, 60.dp))
        awaitShown("Blood test")

        store(System.currentTimeMillis() - 2 * 86_400_000L)
        runBlocking { updateAllWidgets(context) }
        awaitShown("Not synced today")
        assertFalse(shown(), "Blood test" in shown())
    }
}

package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Restaurant
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.key
import com.dossiermd.ui.design.FormDialog
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FoodCatalogCreate
import com.dossiermd.data.FoodCatalogItemOut
import com.dossiermd.data.FoodEntryCreate
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.FoodEstimateStatusOut
import com.dossiermd.data.MealPresetCreate
import com.dossiermd.data.MealPresetLog
import com.dossiermd.data.MealPresetOut
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Nutrients
import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.data.NutritionGoalUpdate
import com.dossiermd.data.offline.FoodHistoryRead
import com.dossiermd.data.offline.FoodProjection
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.mayBeIn
import com.dossiermd.ui.design.FullPageForm
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.theme.tabular
import com.dossiermd.ui.theme.waterFill
import com.dossiermd.ui.theme.waterTrack
import kotlin.math.roundToInt
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Grouped kcal figure ("2,008", not "2008") for every kcal value on the Nutrition day screen and
 * its Trends — some were thousands-grouped (the Trends chart's Y-axis ticks) and some weren't
 * (raw `Int` interpolation elsewhere), which reads as a formatting bug once a day passes 999 kcal.
 * Reuses `ChartAxis.kt`'s tick formatter (0 decimals) so a caption and an axis tick agree, without
 * editing that file — it is a web twin. `withUnit` appends " kcal"; pass false
 * for a value already labelled by its own cell/column header.
 */
fun formatKcal(value: Double, withUnit: Boolean = true): String =
    formatTick(value, 0) + if (withUnit) " kcal" else ""

/** TWIN: iOS NutritionScreen.swift `SAVED_MEAL_WAITING`. */
internal const val SAVED_MEAL_WAITING = "A saved meal is still syncing, so these totals may not include it yet."

/**
 * Diet diary — the Android mirror of the web Nutrition (MyFitnessPal-style) page.
 * Member selector + day navigation, a daily calorie/macro summary against the
 * goal, and meals (breakfast/lunch/dinner/snack) each with an add-food dialog and
 * tap-to-delete entries. Food names + nutrients are decrypted server-side.
 */
@Composable
fun NutritionScreen(
    vm: MainViewModel,
    session: com.dossiermd.data.Session,
    preselectMemberId: String? = null,
    currentDay: String = today(),
) {
    key(session.me.id, session.activeFamilyId, preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId) {
        NutritionContent(vm, session, preselectMemberId, currentDay)
    }
}

@Composable
private fun NutritionContent(vm: MainViewModel, session: com.dossiermd.data.Session, preselectMemberId: String?, currentDay: String) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    // First logged item (goal saved OR food logged) completes the nutrition setup step, synced —
    // matches the web page (empty diary → prompt; either action marks it done).
    fun completeNutritionSetup() {
        if (session.onboarding["nutrition"] == null) vm.markOnboarding("nutrition", "done")
    }

    val members by load(fid) { repo.api.members(fid) }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: memberList.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Nutrition", eyebrow = "Track · Nutrition") {
            ListState(members, empty = "Add a person first.") { CenteredLoader() }
        }
        return
    }

    var day by remember { mutableStateOf(currentDay) }
    // Inline receipts and the water Undo (an absolute delete) keep the inline state; every create
    // here is a retained keyed attempt with Retry of its frozen original. TWIN: web NutritionPage.
    val waterWrite = rememberNutritionInlineWrite("water/$memberId/$day")
    val presetWrite = rememberNutritionInlineWrite("preset/$memberId/$day")
    val waterCreate = rememberCreateFormWrite(repo, fid, "water/$memberId/$day")
    // One retained keyed attempt PER saved meal: each meal has its own endpoint, so an unresolved
    // attempt on one never swallows a tap on another (a shared state dropped that tap and cleared it).
    val presetLogMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, day, "preset-log"))
    fun presetLogFor(presetId: String) = presetLogMemory.write("preset-log/$presetId")
    val presetCreate = rememberCreateFormWrite(repo, fid, "preset-create/$memberId")
    val foodDeleteWrite = rememberFormWrite("food-delete/$memberId/$day")
    val presetDeleteWrite = rememberFormWrite("preset-delete/$memberId")
    val inlineBusy = waterWrite.pending || presetWrite.pending || waterCreate.editsLocked
    var refresh by remember { mutableStateOf(0) }
    // The goal each editor was opened on. TWIN: web NutritionGoalDialog/MealsDialog.
    var editTargets by remember(fid, memberId) { mutableStateOf<NutritionGoalOut?>(null) }
    var editMeals by remember(fid, memberId) { mutableStateOf<NutritionGoalOut?>(null) }
    var addMeal by remember { mutableStateOf<String?>(null) }
    // Where the last food went and what became of it — the in-place receipt for a meal captured
    // offline, said in the meal card it landed in rather than only as a system toast.
    var foodReceipt by remember(day) { mutableStateOf<Pair<String, String>?>(null) }
    // The bottom-bar "＋ → Log food" doesn't know which meal the food belongs to (unlike a meal
    // card's own "Add", which already knows) — it opens the dialog with the meal picker showing,
    // defaulting to a time-of-day guess, rather than silently filing everything under "Snack".
    var quickAddFood by remember { mutableStateOf(false) }
    ConsumeQuickAdd("food") { resolve ->
        if (editable) {
            quickAddFood = true
            resolve(QuickAddResolution.Opened)
        } else resolve(QuickAddResolution.Declined)
    }
    var deleteEntry by remember { mutableStateOf<FoodEntryOut?>(null) }
    var createPresetOpen by remember { mutableStateOf(false) }
    var deletePreset by remember { mutableStateOf<MealPresetOut?>(null) }
    // Bumped after creating/logging/deleting a preset so the list refetches.
    var presetRefresh by remember { mutableStateOf(0) }

    // Food units follow the family setting (Settings → Food & nutrition units).
    val usage by load(fid) { repo.api.usage(fid) }
    val nutritionUnits = usage?.getOrNull()?.nutrition_units ?: "metric"
    val imperial = nutritionUnits == "imperial"

    // Widen the fetch window past the viewed day — NOT for a trend chart (multi-day analysis
    // moved to /nutrition/trends), but so the first-run check below can tell "brand new
    // account" from "just hasn't logged today" without flashing PageSetup at an established
    // user who skipped a day. The day view / daily summary use only the viewed day.
    val lookbackDays = 14
    val lookbackStart = addDays(day, -(lookbackDays - 1L))
    val foodProjection = remember(fid, session.me.id, memberId, day) { FoodProjection() }
    val foodRead = loadRetained<FoodHistoryRead>(listOf(fid, session.me.id, memberId, day), refresh) {
        // Day totals: the whole window, or offline the saved copy's days up to the viewed one, or a
        // failed read. Never a prefix.
        repo.foodHistory(fid, memberId, start = lookbackStart, end = day).also(foodProjection::offer)
    }
    val entries = foodRead.result
    // Read-safe: a failed read is `foodBaseline == null` below.
    val foodAnswer = entries?.getOrNull()
    val goalRead = loadRetained<NutritionGoalOut>(listOf(fid, session.me.id, memberId), refresh) { repo.api.nutritionGoal(fid, memberId) }
    val goal = goalRead.result
    val presets by load(presetRefresh) { repo.api.mealPresets(fid) }
    // Read-safe: only asks whether a save is in progress.
    val inlinePending = inlineBusy || presets?.getOrNull().orEmpty().any { presetLogFor(it.id).editsLocked }
    // Energy expended (calorie-balance card) — synced calories_burned readings.
    val energyWindow = measurementFetchBounds(TimeRangeSel("custom", day, day))
    val measurements by load(listOf(fid, session.me.id, memberId, energyWindow, refresh, "energy")) {
        // Exact totals cannot use the sampled vault. Still honour the foreground offline latch.
        if (OfflineState.shortCircuit) throw java.io.IOException("Energy expenditure needs a connection")
        repo.rawApi.measurements(fid, memberId = memberId, start = energyWindow.start, end = energyWindow.end, tz = energyWindow.tz)
    }

    // The fetch spans the whole lookback window (for the first-run check below); the day view
    // uses only the viewed day.
    // A meal captured offline is one of this day's rows until it replays — merged in place with
    // its "Queued" tag, never parked in a tray of its own. It counts
    // towards the day's totals because it IS logged; only the server does not have it yet.
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val pendingWrites = captureRead.writes
    val unconfirmedFood = queuedFoodEntries(pendingWrites.filter { it.confirmedId == null && it.failureStatus == null && it.mayBeIn(foodAnswer) }, fid, memberId)
        .any { it.body.logged_on in lookbackStart..day }
    val foodBaseline = foodProjection.adopt(foodAnswer, !captureRead.ready || unconfirmedFood, entries?.isFailure == true)
    val windowEntries = foodBaseline?.rows.orEmpty()
    val list = windowEntries.filter { it.logged_on == day }
    OnCaptureConfirmed(pendingWrites, fid, setOf("food_entry", "meal_preset_log", "measurement")) { refresh++ }
    val projectedFood = foodProjection.waiting(pendingWrites)
    val queuedFood = remember(projectedFood, memberId, day) {
        queuedFoodEntries(projectedFood.filter { it.failureStatus == null }, fid, memberId).filter { it.body.logged_on == day }
    }
    val queuedRows = queuedFood.map { it to queuedFoodEntry(it) }
    val dayRows = list + queuedRows.map { it.second }
    // The phone does not hold a saved meal's nutrients, so a queued one cannot be counted yet.
    fun savedMealIn(writes: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>) = queuedMealPresetLogs(writes, fid, memberId).any { it.body.logged_on == day }
    val savedMealQueued = savedMealIn(projectedFood.filter { it.failureStatus == null })
    // One that will not send by itself is not syncing.
    val savedMealWaiting = savedMealIn(projectedFood.filter { it.willReplay || it.confirmedId != null })
    val g = goal?.getOrNull()
    // Saving replaces the whole record, so an editor opens only on the latest successful read: a
    // retained goal could write old values over newer ones. TWIN: web `editableGoal`.
    val editableGoal = goalRead.current?.getOrNull()
    // The person's configured slots (custom or default) plus any meal that already has entries
    // (so removing a slot never hides logged food) — hoisted above the day layout so the
    // quick-add food dialog (opened outside it, from the bottom-bar "+") can offer the same
    // slots as the meal-picker chip row.
    val dayMeals = (mealsFor(g) + dayRows.map { it.meal }).distinct()
    // Read-safe: the balance card hides itself without readings.
    val expendedOriginals = measurements?.getOrNull().orEmpty().filter {
        (it.metric_type == "calories_burned" || (it.metric_type == "other" && it.custom_metric == "calories_burned")) && measurementContains(it.measured_at, energyWindow)
    }
    val expendedDay = expendedDailyKcal(expendedOriginals)

    // A read that FAILED is not a person with no entries: `entries` is non-null for a failure
    // too, and `windowEntries` is then empty by default. Requiring a successful read keeps a
    // capture made offline — which marks the app known-offline, so the very next read of this
    // screen fails — from throwing the page back to its first-run panel and taking the
    // "Saved offline" receipt with it.
    val setupActive = foodBaseline != null && windowEntries.isEmpty() && queuedFood.isEmpty() && !savedMealQueued &&
        // A saved copy that starts inside the look-back cannot say the days before it are empty.
        foodBaseline.start <= lookbackStart &&
        onboardingActive(session, "nutrition")
    ScreenColumn("Nutrition", eyebrow = "Track · Nutrition") {
        // First-run setup takes over the page for a fresh, editable account whose food diary is
        // still empty (parity with the web page — keyed on entries, not the goal; the whole day
        // view is hidden during first-run). Also the fix for "goals unreachable until one exists":
        // the CTA opens the goal editor. Marks done on goal save OR first food logged.
        if (setupActive) {
            TargetsReadError(goalRead, defaultsShown = false) { refresh++ }
            PageSetup(
                session = session,
                pageKey = "nutrition",
                icon = Icons.Outlined.Restaurant,
                title = "Set your daily goals",
                description = "Set your calorie and macro targets, then log meals against them — your day fills in with rings and trends like the preview behind this.",
                primaryLabel = "Set your daily goals",
                onPrimary = { editTargets = editableGoal },
                primaryEnabled = editableGoal != null,
                onSkip = { vm.markOnboarding("nutrition", "skipped") },
                sample = SampleKind.RINGS,
            )
            return@ScreenColumn
        }
        // Day stepper — the first body element now: the header carries only
        // the Today/Trends hub pills. The date label between the chevrons IS the date picker
        // (tap it to jump to any day); no separate "Jump to date" field on its own line.
        val dateControl: @Composable () -> Unit = {
            if (inlinePending) Text(fmtDate(day), style = MaterialTheme.typography.titleMedium.tabular())
            else DatePickerButton(value = day, onChange = { picked -> if (picked.isNotBlank()) day = picked }) {
                Text(
                    if (day == currentDay) "Today · ${fmtDate(day)}" else fmtDate(day),
                    style = MaterialTheme.typography.titleMedium.tabular(),
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
        }
        val previous: @Composable () -> Unit = {
            TextButton(enabled = !inlinePending, onClick = { day = addDays(day, -1) }) { Text("‹ Prev") }
        }
        val next: @Composable () -> Unit = {
            TextButton(enabled = !inlinePending && day < currentDay, onClick = { day = addDays(day, 1) }) { Text("Next ›") }
        }
        if (LocalDensity.current.fontScale > 1.3f) {
            Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                dateControl()
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    previous()
                    next()
                }
            }
        } else {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween) {
                previous()
                dateControl()
                next()
            }
        }
        if (day != currentDay) {
            TextButton(enabled = !inlinePending, onClick = { day = currentDay }) { Text("Jump to today") }
        }
        // A failed food read is not an empty day. The comment
        // on `setupActive` above states the rule — "a read that FAILED is not a person with no
        // entries" — but it was applied only to that gate, so every card below still rendered the
        // failure as "0 / 2000 kcal" and "Nothing logged." under every meal slot. Offline this is
        // a day the saved copy does not hold (VaultSync.FOOD_LOOKBACK_DAYS), or a copy that
        // cannot be read.
        //
        // Worse than silence: the queued offline rows ARE merged in, so a meal captured offline
        // showed while two already saved on the server vanished — an actively wrong total whose
        // obvious next move (re-log breakfast and lunch) creates duplicates on replay. So the
        // TOTALS go when the read fails; the queued rows stay below, because they are the receipt
        // for a capture the user just made and are known to be true.
        if (foodRead.refreshError != null) MutedText("Showing food saved for ${fmtDate(foodBaseline?.start ?: lookbackStart)}–${fmtDate(day)}. Refresh unavailable; pending food is included.")
        TargetsReadError(goalRead) { refresh++ }
        CaptureRefusalNotice(pendingWrites, fid, setOf("food_entry", "meal_preset_log", "measurement"))
        val foodReadFailed = foodBaseline == null
        if (foodReadFailed) {
            SectionCard("Today") {
                SectionReadError(
                    "Couldn't load this day's food, so the totals below are missing rather than " +
                        "zero. Nothing has been lost — this only reads what is already saved.",
                    onRetry = { refresh++ },
                )
            }
        } else {
            // Daily summary.
            DailySummaryCard(dayRows, g, imperial)
            if (savedMealWaiting) MutedText(SAVED_MEAL_WAITING)
        }

        // Water quick-log (hydration measurements — same series the health importers use).
        // One day only — the history bars moved to /nutrition/trends. Full-resolution fetch:
        // the page-wide query LTTB-downsamples long series, which would silently undercount a
        // dense hydration history, but narrowing to one day makes that moot here anyway.
        val waterWindow = measurementFetchBounds(TimeRangeSel("custom", day, day))
        val waterRead = loadRetained<List<MeasurementOut>>(listOf(fid, session.me.id, memberId, day, "water", displayZone().id), refresh) {
            waterWindow.let { measurementBounds -> repo.api.measurements(
                fid,
                memberId = memberId,
                metricType = "other",
                start = measurementBounds.start,
                end = measurementBounds.end, tz = measurementBounds.tz,
) }
        }
        val waterReadings = waterRead.result
        if (waterRead.refreshError != null) MutedText("Showing water saved for ${fmtDate(day)}. Refresh unavailable.")

        val waterProjection = remember(fid, session.me.id, memberId, day) { com.dossiermd.data.offline.PendingProjection<MeasurementOut>() }
        val unconfirmedWater = com.dossiermd.data.offline.projectHydration(emptyList(), pendingWrites.filter { it.confirmedId == null }, fid, memberId, day, waterWindow).isNotEmpty()
        val waterBaseline = waterProjection.baseline(waterReadings?.getOrNull(), !captureRead.ready || unconfirmedWater, waterReadings?.isFailure == true)
        val savedWater = waterBaseline.orEmpty()
        if (waterBaseline == null) MutedText("Water history unknown; only captures saved on this device are shown.")
        val pendingWater = waterProjection.update(pendingWrites, savedWater.map { it.id }.toSet())
        val waterRows = com.dossiermd.data.offline.projectHydration(savedWater, pendingWater, fid, memberId, day, waterWindow)
        WaterCard(
            readings = waterRows,
            day = day,
            imperial = imperial,
            editable = editable,
            targetMl = (g?.water_target_ml ?: 2000).toDouble(),
            write = waterWrite,
            createWrite = waterCreate,
            onLog = { ml ->
                val captured = MeasurementCreate(
                    member_id = memberId, metric_type = "other", custom_metric = "hydration",
                    unit = "ml", value = ml, measured_at = hydrationMeasuredAt(day), source = "manual",
                )
                waterCreate.runKeyed(waterCreate.snapshotFor(repo, fid, memberId, "measurements", captured),
                    // This card shows the receipt itself, so the repository's headless toast
                    // would only repeat it in different words off-canvas.
                    write = { frozen ->
                        repo.logMeasurement(frozen.owner.familyId, frozen.decoded<MeasurementCreate>(),
                            confirmOffline = false, frozenBodyJson = frozen.bodyJson, idempotencyKey = frozen.key)
                    },
                    onSuccess = { outcome ->
                        // One receipt sentence for every capture on this screen (and every other):
                        // water, a saved meal and a food all say the same thing in place.
                        waterWrite.receipt = captureReceipt(outcome) ?: "Water saved."
                        refresh++
                    })
            },
            onDelete = { id ->
                waterWrite.submit("Couldn't undo this water entry.",
                    // Bounded here: the inline state has no deadline, and OkHttp's socket timers end
                    // neither DNS nor a trickling link. An abandoned delete may still have landed,
                    // so its line is the unknown-outcome copy, not "you're offline".
                    request = {
                        kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                            repo.api.deleteMeasurement(fid, id)
                        } ?: throw IllegalStateException(UNCONFIRMED_WRITE_MESSAGE)
                    },
                    onSuccess = { waterWrite.receipt = "Water entry removed."; refresh++ })
            },
        )

        // Meals.
        for (meal in dayMeals) {
            val mealEntries = list.filter { it.meal == meal }
            val mealQueued = queuedRows.filter { it.second.meal == meal }
            val mealKcal = dayRows.filter { it.meal == meal }.sumOf { it.nutrients.calories }
            SectionCard(
                "${mealLabel(meal)} · ${if (foodReadFailed) "Total unknown" else formatKcal(mealKcal)}",
                action = if (editable) ({
                    // The fuller phrase as the visible label, not just the TalkBack description —
                    // a bare "Add" repeated on every stacked meal card reads as unscannable once
                    // several are on screen. The explicit contentDescription is kept
                    // alongside so it stays the stable node this card's own tests key off. The
                    // header row gives the title and this action no weighted share of the width,
                    // so at large text scale the fuller phrase truncated to an illegible "Ad…" —
                    // worse than the short label it replaced — so it reverts to "Add" there,
                    // matching this screen's own large-text threshold elsewhere.
                    val bigType = LocalDensity.current.fontScale > 1.3f
                    TextButton(onClick = { addMeal = meal }, modifier = Modifier.semantics {
                        contentDescription = "Add to ${mealLabel(meal)}"
                    }) {
                        Text(
                            if (bigType) "Add" else "Add to ${mealLabel(meal)}",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }) else null,
            ) {
                foodReceipt?.takeIf { it.first == meal }?.let { MutedText(it.second) }
                if (mealEntries.isEmpty() && mealQueued.isEmpty()) {
                    // "Nothing logged." is an answer about the user's day; we do not have one.
                    MutedText(if (foodReadFailed) "Couldn't load this meal." else "Nothing logged.")
                } else {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        mealEntries.forEach { e ->
                            FoodEntryRow(e, imperial = imperial,
                                onClick = if (editable) ({ foodDeleteWrite.clear(); deleteEntry = e }) else null)
                        }
                        // Not yet on the server, so not deletable through it — the row states
                        // where it is instead of offering an action that cannot run.
                        mealQueued.forEach { (write, row) ->
                            FoodEntryRow(row, imperial = imperial, onClick = null,
                                status = write.statusLabel to write.tone)
                        }
                    }
                }
            }
        }

        // Synced expenditure supplements the meal diary; it never displaces the meals.
        if (!foodReadFailed) {
            if(expendedDay == null && expendedOriginals.isNotEmpty()) MutedText("Energy expenditure unavailable — no compatible saved kcal readings.")
            expendedEnergyExclusionNote(expendedOriginals)?.let { MutedText(it) }
            expendedDay?.let { CalorieBalanceCard(dayRows.sumOf { e -> e.nutrients.calories }, it) }
        }

        // Saved meals — reusable presets re-logged to the diary in one tap.
        if (editable) SavedMealsCard(
            presets = presets.readFact(),
            onRetry = { presetRefresh++ },
            onCreate = { createPresetOpen = true },
            write = presetWrite,
            logWriteFor = ::presetLogFor,
            onLog = { preset ->
                val captured = MealPresetLog(member_id = memberId, logged_on = day, meal = null)
                val presetLog = presetLogFor(preset.id)
                // The one-tap re-log is a quick-log: offline it is captured and replayed under
                // its idempotency key rather than lost between the tap and the receipt.
                presetLog.runKeyed(presetLog.snapshotFor(repo, fid, memberId, "meal-presets/${preset.id}/log", captured),
                    write = { frozen ->
                        repo.logMealPreset(frozen.owner.familyId, preset.id, frozen.decoded<MealPresetLog>(), idempotencyKey = frozen.key)
                    },
                    onSuccess = { outcome ->
                        presetWrite.receipt =
                            captureReceipt(outcome) ?: "Meal logged."
                        refresh++
                        completeNutritionSetup()
                    })
            },
            onDelete = { presetDeleteWrite.clear(); deletePreset = it },
            onMeals = editableGoal?.let { { editMeals = it } },
        )

        // Secondary macros + micronutrients (vitamins & minerals) vs reference intake for the
        // viewed day, including the contribution from supplements — a common micronutrient
        // source. Calories/protein/carbs/fat already have their own bars above.
        NutrientsCard(repo, fid, memberId, session.me.country, day, nutritionUnits, parentRefresh = refresh, editable = editable, zone = displayZone().id)

        // Foot row: the calorie target and water target, read-honest — only
        // a SUCCESSFUL goal read may state them.
        if (editable) {
            val targetsLabel = when {
                goal == null -> "Loading…"
                goal?.isFailure == true -> "Couldn't load targets"
                else -> "${formatKcal((g?.calorie_target ?: 2000).toDouble(), withUnit = false)} kcal · " +
                    "water ${formatWaterSummary((g?.water_target_ml ?: 2000).toDouble(), imperial)}"
            }
            SectionCard {
                RowItem("Targets", targetsLabel, onClick = editableGoal?.let { { editTargets = it } }, showDivider = false)
            }
        }
    }

    editTargets?.let { saved ->
        NutritionTargetsDialog(
            goal = saved,
            country = session.me.country,
            defaultTab = "macros",
            imperial = imperial,
            onDismiss = { editTargets = null },
            onSave = { update ->
                repo.api.setNutritionGoal(fid, memberId, update)
                editTargets = null
                refresh++
                completeNutritionSetup()
            },
        )
    }

    editMeals?.let { saved ->
        MealsEditorDialog(
            goal = saved,
            onDismiss = { editMeals = null },
            onSave = { slots ->
                repo.api.setNutritionGoal(
                            fid,
                            memberId,
                            NutritionGoalUpdate(
                                calorie_target = saved.calorie_target,
                                protein_g = saved.protein_g,
                                carbs_g = saved.carbs_g,
                                fat_g = saved.fat_g,
                                water_target_ml = saved.water_target_ml,
                                dri_preset = saved.dri_preset,
                                nutrient_targets = saved.nutrient_targets.orEmpty(),
                                meals = slots,
                            ),
                        )
                editMeals = null
                refresh++
            },
        )
    }

    addMeal?.let { meal ->
        AddFoodDialog(
            repo = repo,
            photoPolicyAllowed = session.featureFlagsLive && session.flag("food_estimate_photo"),
            familyId = fid,
            memberId = memberId,
            memberName = memberList.firstOrNull { it.id == memberId }?.display_name,
            day = day,
            initialMeal = meal,
            imperial = imperial,
            onDismiss = { addMeal = null },
            onLogged = { _, outcome ->
                addMeal = null
                // Closed because the meal was saved — on this device when there was no
                // connection, and the diary says so where the meal now sits.
                foodReceipt = captureReceipt(outcome)?.let { meal to it }
                refresh++
                completeNutritionSetup()
            },
        )
    }

    if (quickAddFood) {
        // Opened from the bottom-bar "+", not from a specific meal's own "Add" — nothing has
        // chosen a meal yet, so the dialog shows the picker rather than defaulting to
        // "Snack" with no way to change it.
        AddFoodDialog(
            repo = repo,
            photoPolicyAllowed = session.featureFlagsLive && session.flag("food_estimate_photo"),
            familyId = fid,
            memberId = memberId,
            memberName = memberList.firstOrNull { it.id == memberId }?.display_name,
            day = day,
            initialMeal = guessMealForHour(java.time.LocalTime.now(displayZone()).hour, dayMeals),
            lockMeal = false,
            availableMeals = dayMeals,
            imperial = imperial,
            onDismiss = { quickAddFood = false },
            onLogged = { loggedMeal, outcome ->
                quickAddFood = false
                foodReceipt = captureReceipt(outcome)?.let { loggedMeal to it }
                refresh++
                completeNutritionSetup()
            },
        )
    }

    deleteEntry?.let { e ->
        FormDialog(
            onDismissRequest = { if (!foodDeleteWrite.busy) { deleteEntry = null; foodDeleteWrite.clear() } },
            confirmButton = {
                TextButton(enabled = !foodDeleteWrite.busy, onClick = {
                    foodDeleteWrite.run("Couldn't remove this food.", write = { repo.api.deleteFood(fid, e.id) },
                        onSuccess = { foodProjection.remove(e.id); deleteEntry = null; refresh++ })
                }) { Text("Delete") }
            },
            dismissButton = { TextButton(enabled = !foodDeleteWrite.busy, onClick = { deleteEntry = null; foodDeleteWrite.clear() }) { Text("Cancel") } },
            title = { Text("Remove food") },
            text = { Column {
                foodDeleteWrite.error?.let { WriteError(it) }
                Text("Remove \"${e.name}\" from this day?") } },
        )
    }

    if (createPresetOpen) {
        CreateMealPresetDialog(
            createWrite = presetCreate,
            onDismiss = { if (!presetCreate.busy) createPresetOpen = false },
            onSave = { create ->
                // Online-only form receipt: frozen once, the full saved meal acknowledges it.
                presetCreate.runKeyed(repo, fid, memberId, "meal-presets", create.copy(member_id = memberId),
                    write = { frozen -> repo.api.createMealPreset(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = {
                        createPresetOpen = false
                        presetRefresh++
                    })
            },
        )
    }

    deletePreset?.let { p ->
        FormDialog(
            onDismissRequest = { if (!presetDeleteWrite.busy) { deletePreset = null; presetDeleteWrite.clear() } },
            confirmButton = {
                TextButton(enabled = !presetDeleteWrite.busy, onClick = {
                    presetDeleteWrite.run("Couldn't delete this saved meal.", write = { repo.api.deleteMealPreset(fid, p.id) },
                        onSuccess = { deletePreset = null; presetRefresh++ })
                }) { Text("Delete") }
            },
            dismissButton = { TextButton(enabled = !presetDeleteWrite.busy, onClick = { deletePreset = null; presetDeleteWrite.clear() }) { Text("Cancel") } },
            title = { Text("Delete saved meal") },
            text = { Column {
                presetDeleteWrite.error?.let { WriteError(it) }
                Text("Delete \"${p.name}\"? Diary entries already logged from it stay.") } },
        )
    }
}

/**
 * Saved meals (presets) — the list of reusable meals, each with a one-tap **Log**
 * (re-logs the preset to the current person + day in its own meal slot) and a
 * **Delete**, plus a "New saved meal" action. The macro summary mirrors the web
 * preset row ("420 kcal · 24P/30C/22F").
 */
@Composable
private fun SavedMealsCard(
    write: NutritionInlineWriteState,
    /** Each saved meal's own retained keyed re-log attempt. */
    logWriteFor: (presetId: String) -> FormWriteState,
    presets: ReadFact<List<MealPresetOut>>,
    onRetry: () -> Unit,
    onCreate: () -> Unit,
    onLog: (MealPresetOut) -> Unit,
    onDelete: (MealPresetOut) -> Unit,
    /** Null while the saved goal, which holds the slots, can't be edited. */
    onMeals: (() -> Unit)?,
) {
    // The meal-slot editor rides this card's header action — it moved out of the day header,
    // which now carries only the Today/Trends hub pills. Labelled "Meal
    // slots", not "Meals": this card is about saved PRESETS, and a bare "Meals" action beside it
    // read as if it opened them, when it actually opens the (unrelated) meal-SLOT customiser —
    // whose own dialog is titled "Meals".
    SectionCard("Saved meals", action = { TextButton(onClick = { onMeals?.invoke() }, enabled = onMeals != null) { Text("Meal slots") } }) {
        NutritionInlineWriteStatus(write)
        val logWrites = (presets as? ReadFact.Known)?.value.orEmpty().associate { it.id to logWriteFor(it.id) }
        val locked = write.pending || logWrites.values.any { it.busy }
        MutedText("Quick-log a meal you eat often.")
        ReadFactSection(presets, "your saved meals", onRetry) { saved ->
            if (saved.isEmpty()) MutedText("No saved meals yet.")
            saved.forEach { p ->
                // This meal's own attempt: its copy and Retry sit with it; an unresolved one locks
                // only this meal, never another meal's one-tap re-log.
                val logWrite = logWrites.getValue(p.id)
                val rowLocked = locked || logWrite.editsLocked
                FormActionMessage(logWrite.error, onRetry = logWrite.retryAction,
                    failureRevision = logWrite.failureRevision, onStartNewAfterReview = logWrite.startNewAction)
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(p.name, style = MaterialTheme.typography.bodyLarge)
                        MutedText(
                            buildString {
                                append(presetMacroSummary(p.nutrients))
                                append(" · ")
                                append(p.meal.replaceFirstChar { it.uppercase() })
                                p.items?.takeIf { it.isNotBlank() }?.let { append(" · $it") }
                            },
                        )
                    }
                    TextButton(enabled = !rowLocked, onClick = { onLog(p) }) { Text("Log") }
                    TextButton(enabled = !rowLocked, onClick = { onDelete(p) }) { Text("Delete") }
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
        OutlinedButton(enabled = !locked, onClick = onCreate, modifier = Modifier.fillMaxWidth()) {
            Text("New saved meal")
        }
    }
}

/** "420 kcal · 24P/30C/22F" — the compact macro summary for a saved meal. */
private fun presetMacroSummary(n: Nutrients): String =
    "${formatKcal(n.calories)} · ${n.protein_g.toInt()}P/${n.carbs_g.toInt()}C/${n.fat_g.toInt()}F"

// --- create-meal-preset dialog -------------------------------------------

@Composable
internal fun CreateMealPresetDialog(
    onDismiss: () -> Unit,
    onSave: (MealPresetCreate) -> Unit,
    createWrite: FormWriteState? = null,
) {
    // The host owns the retained keyed attempt; every control locks while it is in flight or
    // unresolved, and the dialog reopens on exactly what was sent.
    val frozen = createWrite?.snapshot?.decoded<MealPresetCreate>()
    val busy = createWrite?.busy == true
    val locked = createWrite?.editsLocked == true
    var name by remember { mutableStateOf(frozen?.name.orEmpty()) }
    var items by remember { mutableStateOf(frozen?.items.orEmpty()) }
    var meal by remember { mutableStateOf(frozen?.meal ?: "breakfast") }
    var calories by remember { mutableStateOf(frozen?.nutrients?.calories?.let { formatDecimalInput(it) }.orEmpty()) }
    var protein by remember { mutableStateOf(frozen?.nutrients?.protein_g?.let { formatDecimalInput(it) }.orEmpty()) }
    var carbs by remember { mutableStateOf(frozen?.nutrients?.carbs_g?.let { formatDecimalInput(it) }.orEmpty()) }
    var fat by remember { mutableStateOf(frozen?.nutrients?.fat_g?.let { formatDecimalInput(it) }.orEmpty()) }
    val close = leaveGuard(createWrite, busy = busy, onDismiss = onDismiss)

    val values = mapOf("calories" to calories, "protein_g" to protein, "carbs_g" to carbs, "fat_g" to fat)
    val validNumbers = values.values.none { nutritionNumberError(it) != null }
    FormDialog(
        onDismissRequest = close,
        confirmButton = {
            if (name.isNotBlank()) {
                TextButton(enabled = !locked && validNumbers, onClick = {
                    if (!validNumbers || locked) return@TextButton
                    val captured = MealPresetCreate(
                            name = name.trim(),
                            meal = meal,
                            items = items.trim().ifBlank { null },
                            nutrients = nutrientsFromMap(values),
                    )
                    onSave(captured)
                }) { Text(if (busy) "Saving…" else "Save") }
            }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text("New saved meal") },
        text = {
            Column(
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FormActionMessage(createWrite?.error, onRetry = createWrite.retryAction,
                    failureRevision = createWrite?.failureRevision ?: 0, onStartNewAfterReview = createWrite.startNewAction)
                OutlinedTextField(
                    enabled = !locked,
                    value = name,
                    onValueChange = { name = it },
                    label = { Text("Name") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    enabled = !locked,
                    value = items,
                    onValueChange = { items = it },
                    label = { Text("Items (optional)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                ChipRow(
                    options = listOf(
                        "breakfast" to "Breakfast",
                        "lunch" to "Lunch",
                        "dinner" to "Dinner",
                        "snack" to "Snack",
                    ),
                    selected = meal,
                    enabled = !locked,
                    onSelect = { if (!locked) meal = it },
                )
                MutedText("Macros:")
                NumberField("Calories (kcal)", calories, enabled = !locked) { calories = it }
                NumberField("Protein (g)", protein, enabled = !locked) { protein = it }
                NumberField("Carbs (g)", carbs, enabled = !locked) { carbs = it }
                NumberField("Fat (g)", fat, enabled = !locked) { fat = it }
            }
        },
    )
}

/** Calories in (food) vs out (synced energy expenditure) vs net, for the selected day. */
/** Volume of a hydration reading in millilitres — manual logs store ml, but synced
 *  readings can arrive in l or fl oz (Apple Health / Health Connect). Twin: web
 *  `web/src/lib/nutrition.ts` hydrationMl. */
internal fun hydrationMl(m: MeasurementOut): Double? =
    measurementForComputation(m)?.takeIf { it.metric_type == "other" && it.unit.orEmpty().trim().lowercase() == "ml" }?.value


/** Water quick-log — one-tap hydration inside Nutrition (NOT a tab). Logs ordinary
 *  measurements (metric "other", custom series "hydration"), so the series charts as
 *  daily totals on Measurements; this card just sums the viewed day. Twin: web
 *  NutritionPage WaterCard. */
/** A tapered tumbler that fills bottom-up to [fraction] (0–1): a gradient body, a wavy
 *  surface, rising bubbles, a rounded base and a glass shine. Twin: web GlassOfWater. */
@Composable
private fun GlassOfWater(fraction: Float) {
    val f = fraction.coerceIn(0f, 1f)
    // Water is steel, everywhere — the glass, the bar and the history all read from one tone.
    // Being under a hydration target is not a clinical warning, so it is categorical rather than a
    // severity. Was four hard-coded sky-blues that stayed bright on a dark card.
    val water = waterFill()
    val outline = water.copy(alpha = 0.7f)
    val bubble = androidx.compose.ui.graphics.Color.White.copy(alpha = 0.55f)
    val emptyTint = waterTrack()
    val shine = androidx.compose.ui.graphics.Color.White.copy(alpha = 0.2f)
    Canvas(Modifier.size(48.dp, 61.dp).semantics { contentDescription = "Glass of water ${(f * 100).roundToInt()}% full" }) {
        val w = size.width
        val h = size.height
        val topInset = w * 0.12f
        val botInset = w * 0.22f
        val rimTop = h * 0.04f
        val base = h * 0.98f
        val corner = w * 0.11f
        // tapered tumbler with a rounded base
        val glass = androidx.compose.ui.graphics.Path().apply {
            moveTo(topInset, rimTop)
            lineTo(w - topInset, rimTop)
            lineTo(w - botInset, base - corner)
            quadraticBezierTo(w - botInset, base, w - botInset - corner, base)
            lineTo(botInset + corner, base)
            quadraticBezierTo(botInset, base, botInset, base - corner)
            close()
        }
        clipPath(glass) {
            drawRect(color = emptyTint) // faint empty-glass tint
            if (f > 0.01f) {
                val wy = rimTop + (1f - f) * (base - rimTop)
                val waterPath = androidx.compose.ui.graphics.Path().apply {
                    moveTo(0f, wy)
                    quadraticBezierTo(w * 0.25f, wy - 3f, w * 0.5f, wy)
                    quadraticBezierTo(w * 0.75f, wy + 3f, w, wy)
                    lineTo(w, h)
                    lineTo(0f, h)
                    close()
                }
                drawPath(
                    waterPath,
                    brush = androidx.compose.ui.graphics.Brush.verticalGradient(
                        colors = listOf(water.copy(alpha = 0.75f), water),
                        startY = wy,
                        endY = h,
                    ),
                )
                val col = h - wy
                drawCircle(bubble, radius = w * 0.045f, center = androidx.compose.ui.geometry.Offset(w * 0.42f, wy + col * 0.35f))
                drawCircle(bubble, radius = w * 0.03f, center = androidx.compose.ui.geometry.Offset(w * 0.56f, wy + col * 0.6f))
                drawCircle(bubble, radius = w * 0.025f, center = androidx.compose.ui.geometry.Offset(w * 0.48f, wy + col * 0.8f))
            }
            // vertical glass shine
            drawRoundRect(
                color = shine,
                topLeft = androidx.compose.ui.geometry.Offset(topInset + 2f, rimTop + 6f),
                size = androidx.compose.ui.geometry.Size(w * 0.06f, h * 0.68f),
                cornerRadius = androidx.compose.ui.geometry.CornerRadius(3f, 3f),
            )
        }
        drawPath(glass, color = outline, style = androidx.compose.ui.graphics.drawscope.Stroke(width = 2.dp.toPx()))
    }
}

/** Water logging — a filling glass toward the daily target, plus quick / custom / undo
 *  logging. One day only — the history moved to /nutrition/trends. Amounts respect
 *  nutrition_units (ml / fl oz). Twin: web WaterCard. */
@Composable
internal fun WaterCard(
    write: NutritionInlineWriteState,
    readings: List<MeasurementOut>,
    day: String,
    imperial: Boolean,
    editable: Boolean,
    targetMl: Double,
    onLog: (Double) -> Unit,
    onDelete: (String) -> Unit,
    // The keyed create attempt behind every amount; null only in standalone previews.
    createWrite: FormWriteState? = null,
) {
    val locked = write.pending || createWrite?.editsLocked == true
    val hydration = readings.filter {
        it.metric_type == "other" && (it.custom_metric ?: "").trim().lowercase() == "hydration"
    }
    val dayWindow = measurementFetchBounds(TimeRangeSel("custom", day, day))
    val today = hydration.filter { measurementContains(it.measured_at, dayWindow) }
    val values = today.mapNotNull { hydrationMl(it) }
    val dayMl = hydrationDailyMl(today) ?: 0.0
    val pendingMl = today.filter { it.id.startsWith("pending:") && it.unit.orEmpty().lowercase() == "ml" }.sumOf { it.value }
    // With no target (0 = "no goal"), the glass still fills against a soft reference so it
    // stays a useful "how much today" gauge — the % / progress bar / target line stay hidden.
    val fillRef = if (targetMl > 0) targetMl else WATER_VISUAL_REFERENCE_ML
    val frac = (dayMl / fillRef).toFloat().coerceIn(0f, 1f)
    val pct = if (targetMl > 0) (dayMl / targetMl * 100).roundToInt() else null
    var custom by remember { mutableStateOf("") }
    var customOpen by remember { mutableStateOf(false) }

    LaunchedEffect(write.receivedCount) { if (write.receivedCount > 0) custom = "" }
    LaunchedEffect(createWrite?.phase) {
        if (createWrite?.phase == WritePhase.CONFIRMED || createWrite?.phase == WritePhase.QUEUED) custom = ""
    }
    val compactActions = LocalDensity.current.fontScale <= 1.3f
    val waterActions: @Composable () -> Unit = {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(enabled = !locked, onClick = { customOpen = !customOpen }) { Text("Custom") }
            if (today.isNotEmpty()) TextButton(enabled = !locked && today.none { it.id.startsWith("pending:") },
                onClick = { today.maxByOrNull { it.measured_at }?.let { onDelete(it.id) } }) { Text("Undo") }
        }
    }
    SectionCard("Water", action = if (editable && compactActions) waterActions else null) {
        if (pendingMl > 0) MutedText("${trim(pendingMl)} ml pending on this device")
        if (today.size > values.size) MutedText("${today.size - values.size} readings are outside the saved ml subtotal.")
        NutritionInlineWriteStatus(write)
        FormActionMessage(createWrite?.error, onRetry = createWrite.retryAction,
            failureRevision = createWrite?.failureRevision ?: 0, onStartNewAfterReview = createWrite.startNewAction)
        if (today.any { it.id.startsWith("pending:") }) MutedText("Includes water saved on this device · Pending sync")
        if(today.isNotEmpty() && values.isEmpty()) {
            MutedText("Water subtotal unavailable for ml — no compatible saved readings.")
            measurementExclusionNote(today.filterNot { it.id.startsWith("pending:") })?.let { MutedText(it) }
        } else Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            GlassOfWater(frac)
            Column(Modifier.weight(1f)) {
                Text(
                    buildString {
                        append(formatWaterSummary(dayMl, imperial))
                        if (targetMl > 0) append(" / ${formatWaterSummary(targetMl, imperial)}")
                    },
                    style = MaterialTheme.typography.titleLarge.tabular(),
                    fontWeight = FontWeight.SemiBold,
                )
                MutedText(
                    when {
                        pct != null -> "$pct% of your daily target"
                        dayMl > 0 -> "logged today · no target set"
                        else -> "No water logged this day"
                    },
                )
                if (targetMl > 0) {
                    Spacer(Modifier.height(6.dp))
                    LinearProgressIndicator(
                        progress = { frac }, modifier = Modifier.fillMaxWidth().height(6.dp),
                        color = waterFill(), trackColor = MaterialTheme.colorScheme.surfaceVariant,
                        gapSize = 0.dp, drawStopIndicator = {},
                    )
                }
            }
        }
        if (editable) {
            // The screen follows v3-49's four metric amounts. Shared widget/Wear quick
            // defaults remain in waterQuickAdds; unit conversion and logging are unchanged.
            val amounts = if (imperial) waterQuickAdds(true) else listOf(
                "250 ml" to 250.0, "500 ml" to 500.0, "750 ml" to 750.0, "1 L" to 1000.0,
            )
            val columns = if (LocalDensity.current.fontScale > 1.3f) 2 else amounts.size
            amounts.chunked(columns).forEach { row ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    row.forEach { (label, ml) ->
                        OutlinedButton(
                            enabled = !locked, onClick = { onLog(ml) },
                            modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp),
                            contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 8.dp, vertical = 6.dp),
                        ) { Text(label) }
                    }
                }
            }
            if (!compactActions) waterActions()
            if (customOpen) DecimalField(
                enabled = !locked, value = custom, label = waterUnit(imperial),
                onChange = { raw, _ -> custom = raw },
                error = nutritionNumberError(custom) ?: if (custom.isNotBlank() && (parseNumber(custom) ?: 0.0) <= 0)
                    "Enter a positive amount." else null,
                action = {
                    OutlinedButton(
                        onClick = {
                            val v = parseNumber(custom)
                            if (v != null && v > 0) {
                                onLog(waterFromDisplay(v, imperial))
                            }
                        },
                        enabled = !locked && (parseNumber(custom) ?: 0.0) > 0,
                        modifier = Modifier.heightIn(min = 48.dp).semantics { contentDescription = "Add custom water" },
                    ) { Text("Add") }
                },
            )
        }
    }
}

@Composable
private fun CalorieBalanceCard(intake: Double, expended: Double) {
    val inK = intake.toInt()
    val outK = expended.toInt()
    val net = inK - outK
    SectionCard {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
            // Intake is sage, expended is steel (categorical — it is not better or worse), and
            // a positive net is ochre because a surplus is the figure worth looking at.
            BalanceCell("Intake", formatKcal(inK.toDouble(), withUnit = false), Tone.SAGE)
            BalanceCell("Expended", formatKcal(outK.toDouble(), withUnit = false), Tone.STEEL)
            BalanceCell(
                "Net (kcal)",
                "${if (net > 0) "+" else ""}${formatKcal(net.toDouble(), withUnit = false)}",
                if (net > 0) Tone.OCHRE else Tone.SAGE,
            )
        }
    }
}

@Composable
private fun BalanceCell(label: String, value: String, tone: Tone) {
    Column(
        Modifier.background(toneTint(tone), RoundedCornerShape(10.dp)).padding(6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(value, style = MaterialTheme.typography.titleLarge.tabular(), fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.onSurface)
        Text(label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurface)
    }
}

/** Calories vs goal — a circular progress ring + per-macro progress lines. */
@Composable
private fun DailySummaryCard(entries: List<FoodEntryOut>, goal: NutritionGoalOut?, imperial: Boolean) {
    val kcal = entries.sumOf { it.nutrients.calories }
    val protein = entries.sumOf { it.nutrients.protein_g }
    val carbs = entries.sumOf { it.nutrients.carbs_g }
    val fat = entries.sumOf { it.nutrients.fat_g }

    val target = goal?.calorie_target ?: 2000
    val consumed = kcal.toInt()

    SectionCard("Today's summary") {
        val enlarged = LocalDensity.current.fontScale > 1.3f
        val macros: @Composable (Modifier) -> Unit = { modifier ->
            Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    MutedText("Consumed")
                    Text(
                        "${formatKcal(consumed.toDouble(), withUnit = false)} / ${formatKcal(target.toDouble())}",
                        style = MaterialTheme.typography.bodyMedium.tabular(),
                        fontWeight = FontWeight.SemiBold,
                    )
                }
                MacroLine("Protein", protein, (goal?.protein_g ?: 100).toDouble(), imperial)
                MacroLine("Carbs", carbs, (goal?.carbs_g ?: 250).toDouble(), imperial)
                MacroLine("Fat", fat, (goal?.fat_g ?: 67).toDouble(), imperial)
                // How much of this day was guessed rather than measured or looked up. Text,
                // not a bar: it has to be readable before the totals above are taken as
                // measurements.
                val share = estimatedShareLine(estimatedShare(entries))
                if (share.isNotEmpty()) MutedText(share)
            }
        }
        if (enlarged) {
            Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(16.dp)) {
                CalorieRing(consumed = consumed, target = target)
                macros(Modifier.fillMaxWidth())
            }
        } else {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(16.dp),
                verticalAlignment = Alignment.CenterVertically) {
                CalorieRing(consumed = consumed, target = target)
                macros(Modifier.weight(1f))
            }
        }
    }
}

/**
 * Circular calorie progress ring — fills clockwise to consumed/target (capped at a
 * full circle), turns red once over the goal, and shows the remaining (or over)
 * calories in the centre. Mirrors the web NutritionPage calorie ring.
 */
@Composable
private fun CalorieRing(consumed: Int, target: Int) {
    val remaining = target - consumed
    val over = remaining < 0
    val pct = if (target > 0) (consumed.toFloat() / target).coerceIn(0f, 1f) else 0f
    val trackColor = MaterialTheme.colorScheme.surfaceVariant
    val ringColor = if (over) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
    Box(contentAlignment = Alignment.Center) {
        val ringSize = (88f * LocalDensity.current.fontScale.coerceIn(1f, 2f)).dp
        Canvas(modifier = Modifier.size(ringSize).padding(5.dp).semantics {
            contentDescription = "$consumed of $target calories consumed"
        }) {
            val stroke = androidx.compose.ui.graphics.drawscope.Stroke(
                width = 8.dp.toPx(),
                cap = androidx.compose.ui.graphics.StrokeCap.Round,
            )
            // Full background track.
            drawArc(
                color = trackColor,
                startAngle = 0f,
                sweepAngle = 360f,
                useCenter = false,
                style = stroke,
            )
            // Progress arc starting at 12 o'clock, clockwise.
            drawArc(
                color = ringColor,
                startAngle = -90f,
                sweepAngle = 360f * pct,
                useCenter = false,
                style = stroke,
            )
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            val valStr = kotlin.math.abs(remaining).toString()
            Text(
                valStr,
                // Shrink the figure as it lengthens so it never spills past the ring (twin of web).
                fontSize = minOf(26, 100 / valStr.length.coerceAtLeast(1)).sp,
                fontWeight = FontWeight.Bold,
                style = MaterialTheme.typography.headlineLarge.tabular(),
                maxLines = 1,
            )
            MutedText(if (over) "over" else "left")
        }
    }
}

/**
 * Compact today's-nutrition summary for one member — calories vs goal, macro
 * lines, and a couple of recent days — for the person-screen Nutrition section.
 * Reuses [MacroLine] and the daily sums so it stays in lockstep with the full
 * Nutrition page. [onOpenNutrition] navigates to the full screen.
 */
@Composable
fun PersonNutritionCard(
    entries: List<FoodEntryOut>,
    goal: NutritionGoalOut?,
    onOpenNutrition: () -> Unit,
    imperial: Boolean = false,
) {
    SectionCard("Nutrition") {
        val todayList = entries.filter { it.logged_on == today() }
        if (entries.isEmpty()) {
            BlurredPreview(
                title = "Nothing logged yet",
                description = "Add a food to any meal — your calorie ring and macros fill in like the preview behind this.",
                sample = SampleKind.RINGS,
            )
        } else {
            val kcal = todayList.sumOf { it.nutrients.calories }
            val protein = todayList.sumOf { it.nutrients.protein_g }
            val carbs = todayList.sumOf { it.nutrients.carbs_g }
            val fat = todayList.sumOf { it.nutrients.fat_g }
            val target = goal?.calorie_target ?: 2000

            Text(
                "${formatKcal(kcal, withUnit = false)} / ${formatKcal(target.toDouble())} today",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            // Every person has a goal row on the server, so no goal here means it was not read.
            if (goal == null) MutedText("Your targets have not loaded, so these are the defaults.")
            MacroLine("Protein", protein, (goal?.protein_g ?: 100).toDouble(), imperial)
            MacroLine("Carbs", carbs, (goal?.carbs_g ?: 250).toDouble(), imperial)
            MacroLine("Fat", fat, (goal?.fat_g ?: 67).toDouble(), imperial)
            // The same caveat the diary carries: a summary card is exactly where a rough
            // number gets mistaken for a measured one.
            val todayShare = estimatedShareLine(estimatedShare(todayList))
            if (todayShare.isNotEmpty()) MutedText(todayShare)

            // Recent days (kcal per logged day), newest-first excluding today.
            val recent = entries
                .filter { it.logged_on != today() }
                .groupBy { it.logged_on }
                .map { (d, es) -> d to es.sumOf { it.nutrients.calories } }
                .sortedByDescending { it.first }
                .take(3)
            recent.forEach { (d, cal) ->
                RowItem(title = d, subtitle = formatKcal(cal))
            }
        }
        OutlinedButton(onClick = onOpenNutrition, modifier = Modifier.fillMaxWidth()) {
            Text("Open Nutrition")
        }
    }
}

@Composable
private fun MacroLine(label: String, consumed: Double, goal: Double, imperial: Boolean) {
    val frac = if (goal > 0) (consumed / goal).toFloat().coerceIn(0f, 1f) else 0f
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text(label, style = MaterialTheme.typography.bodyMedium)
            Text(
                "${trimNum(massToDisplay(consumed, imperial))} / " +
                    "${trimNum(massToDisplay(goal, imperial))} ${massUnit(imperial)}",
                style = MaterialTheme.typography.bodyMedium.tabular(),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        LinearProgressIndicator(
            progress = { frac },
            modifier = Modifier.fillMaxWidth().height(5.dp),
            color = MaterialTheme.colorScheme.primary,
            trackColor = MaterialTheme.colorScheme.surfaceVariant,
            gapSize = 0.dp, drawStopIndicator = {},
        )
    }
}

@Composable
private fun FoodEntryRow(
    entry: FoodEntryOut,
    imperial: Boolean,
    onClick: (() -> Unit)?,
    repo: DossierMDRepository? = null,
    familyId: String? = null,
    /** "Queued"/"Needs review" for a row that is still in the offline queue; null once synced. */
    status: Pair<String, Tone>? = null,
) {
    Row(
        Modifier.fillMaxWidth()
            .let {
                if (onClick != null) {
                    it.clickable(
                        role = Role.Button,
                        onClickLabel = "Edit ${entry.name}",
                        onClick = onClick,
                    )
                } else {
                    it
                }
            },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // The plate this row was estimated from, when there was one.
        if (entry.meal_photo_id != null && repo != null && familyId != null) {
            MealPhotoThumbnail(repo, familyId, entry.meal_photo_id)
        }
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(entry.name, modifier = Modifier.weight(1f, fill = false), style = MaterialTheme.typography.bodyLarge)
                if (isApprox(entry.source)) {
                    ApproxChip(entry.source, entry.meal_photo_id != null)
                }
                status?.let { (label, tone) -> StatusTag(label, tone) }
            }
            MutedText(
                buildString {
                    append(formatServing(entry.quantity, entry.serving_unit, imperial))
                    entry.brand?.takeIf { it.isNotBlank() }?.let { append(" · $it") }
                },
            )
        }
        Text(formatKcal(entry.nutrients.calories), style = MaterialTheme.typography.bodyMedium.tabular())
    }
}

// --- targets dialog (calories & macros | micronutrients) ------------------

// The DRI-tracked nutrients beyond the four primary macros — secondary macros
// (fibre/sugar/sodium/…) sit alongside the vitamins & minerals on the micronutrients tab,
// so any target a person doesn't align with can be overridden.
private val SECONDARY_MACROS = MACRO_KEYS.filter {
    it !in setOf("calories", "protein_g", "carbs_g", "fat_g")
}

/**
 * Edit a person's daily nutrition **targets** — calories + macros on one tab, and (for anyone
 * who doesn't align with general population guidance) a per-nutrient micronutrient override tab
 * that builds on a chosen DRI preset. One dialog, reused by the Nutrition screen and the
 * NutrientsCard. Twin: web `web/src/components/NutritionGoalDialog.tsx`.
 */
@Composable
fun NutritionTargetsDialog(
    goal: NutritionGoalOut,
    country: String?,
    defaultTab: String = "macros",
    imperial: Boolean = false,
    onDismiss: () -> Unit,
    onSave: suspend (NutritionGoalUpdate) -> Unit,
) {
    val write = rememberFormWrite("NutritionTargetsDialog")
    var tab by remember { mutableStateOf(if (defaultTab == "micros") 1 else 0) }
    var cal by remember { mutableStateOf(goal.calorie_target.toString()) }
    var protein by remember { mutableStateOf(goal.protein_g.toString()) }
    var carbs by remember { mutableStateOf(goal.carbs_g.toString()) }
    var fat by remember { mutableStateOf(goal.fat_g.toString()) }
    var water by remember {
        mutableStateOf(formatDecimalInput(waterToDisplay(goal.water_target_ml.toDouble(), imperial).toDouble()))
    }
    var preset by remember { mutableStateOf(resolvePreset(goal, country)) }
    val largeText = LocalDensity.current.fontScale > 1.6f
    // Per-nutrient overrides being edited (string inputs); blank = fall back to the preset.
    val edits = remember {
        mutableStateMapOf<String, String>().apply {
            goal.nutrient_targets.orEmpty().forEach { (k, v) -> put(k, formatDecimalInput(v)) }
        }
    }

    val validNumbers = listOf(cal, protein, carbs, fat).none { it.isNotBlank() && it.toIntOrNull() == null } &&
        nutritionNumberError(water) == null && edits.values.none { nutritionNumberError(it) != null }

    FormDialog(
        onDismissRequest = { if (!write.busy) onDismiss() },
        confirmButton = {
            TextButton(enabled = !write.busy && validNumbers, onClick = {
                if (!validNumbers) return@TextButton
                val targets = HashMap<String, Double>()
                for (k in SECONDARY_MACROS + MICRO_KEYS) {
                    val s = edits[k]
                    if (s != null && s.isNotBlank()) parseNumber(s)?.let { targets[k] = it }
                }
                val captured = NutritionGoalUpdate(
                        calorie_target = cal.toIntOrNull() ?: goal.calorie_target,
                        protein_g = protein.toIntOrNull() ?: goal.protein_g,
                        carbs_g = carbs.toIntOrNull() ?: goal.carbs_g,
                        fat_g = fat.toIntOrNull() ?: goal.fat_g,
                        water_target_ml = parseNumber(water)?.let { waterFromDisplay(it, imperial).roundToInt() }
                            ?: goal.water_target_ml,
                        dri_preset = preset,
                        nutrient_targets = targets,
                    )
                write.run("Couldn't save nutrition targets.", write = { onSave(captured) }, onSuccess = {})
            }) { Text(if (write.busy) "Saving…" else "Save targets") }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Daily nutrition targets") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                write.error?.let { WriteError(it) }
                TabRow(selectedTabIndex = tab) {
                    Tab(
                        enabled = !write.busy,
                        selected = tab == 0,
                        onClick = { tab = 0 },
                        text = { Text(if (largeText) "Calories &\nmacros" else "Calories & macros", textAlign = TextAlign.Center) },
                    )
                    Tab(
                        modifier = Modifier.semantics { contentDescription = "Micronutrients" },
                        enabled = !write.busy,
                        selected = tab == 1,
                        onClick = { tab = 1 },
                        text = { Text(if (largeText) "Micro-\nnutrients" else "Micronutrients", textAlign = TextAlign.Center) },
                    )
                }
                if (tab == 0) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        NumberField("Calorie target (kcal)", cal, enabled = !write.busy, integer = true) { cal = it }
                        NumberField("Protein (g)", protein, enabled = !write.busy, integer = true) { protein = it }
                        NumberField("Carbs (g)", carbs, enabled = !write.busy, integer = true) { carbs = it }
                        NumberField("Fat (g)", fat, enabled = !write.busy, integer = true) { fat = it }
                        NumberField("Water target (${waterUnit(imperial)})", water, enabled = !write.busy) { water = it }
                        MutedText("Your daily hydration goal — the Water card fills a glass toward it. 0 = no target.")
                    }
                } else {
                    Column(
                        Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        if (write.busy) MutedText(preset) else ChipRow(DRI_PRESETS.map { it.value to it.label }, preset) { preset = it }
                        MutedText(
                            "Start from the chosen standard — override any value for this person; " +
                                "leave a field blank to keep the standard.",
                        )
                        (SECONDARY_MACROS + MICRO_KEYS).forEach { k ->
                            DecimalField(
                                value = edits[k] ?: "", label = "${NUTRIENT_LABELS[k]} daily target",
                                onChange = { raw, _ -> edits[k] = raw }, enabled = !write.busy,
                                placeholder = presetValue(preset, k)?.let { formatDecimalInput(it) } ?: "",
                                error = nutritionNumberError(edits[k] ?: ""),
                            )
                            MutedText(NUTRIENT_UNITS[k] ?: "")
                        }
                    }
                }
            }
        },
    )
}

// --- meals editor ---------------------------------------------------------

/** Customise a person's meal slots — for people who don't do the default 3 meals + snack.
 *  Twin of the web NutritionPage MealsDialog. */
@Composable
private fun MealsEditorDialog(
    goal: NutritionGoalOut,
    onDismiss: () -> Unit,
    onSave: suspend (List<String>) -> Unit,
) {
    val write = rememberFormWrite("MealsEditorDialog")
    val slots = remember { mutableStateListOf<String>().apply { addAll(mealsFor(goal)) } }
    FormDialog(
        onDismissRequest = { if (!write.busy) onDismiss() },
        confirmButton = {
            TextButton(
                enabled = !write.busy && slots.any { it.isNotBlank() },
                onClick = {
                    val captured = slots.map { it.trim() }.filter { it.isNotBlank() }
                    write.run("Couldn't save meal slots.", write = { onSave(captured) }, onSuccess = {})
                },
            ) { Text(if (write.busy) "Saving…" else "Save") }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Meals") },
        text = {
            Column(
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                write.error?.let { WriteError(it) }
                MutedText(
                    "Customise your meal slots for how you actually eat — add, rename or remove " +
                        "them (e.g. a baby's feeds, or two meals a day).",
                )
                slots.forEachIndexed { i, s ->
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        OutlinedTextField(
                            enabled = !write.busy,
                            value = s,
                            onValueChange = { slots[i] = it },
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(
                            enabled = !write.busy && slots.size > 1,
                            onClick = { slots.removeAt(i) },
                        ) { Text("✕") }
                    }
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    OutlinedButton(enabled = !write.busy, onClick = { slots.add("") }) { Text("Add meal") }
                    TextButton(enabled = !write.busy, onClick = { slots.clear(); slots.addAll(DEFAULT_MEALS) }) { Text("Reset") }
                }
            }
        },
    )
}

// --- add-food page --------------------------------------------------------

/**
 * A reasonable default meal for the bottom-bar quick-add, guessed from the time of day and
 * narrowed to the person's actual meal slots (falls back to the first slot if the guess isn't
 * one of them, so a person who removed "Snack" is never handed a meal they don't have). Not a
 * declared twin: web's equivalent unlocked entry point (`NutritionPage.tsx`'s header
 * `AddFoodDialog`) defaults to a fixed "breakfast" rather than guessing from the clock — this is
 * an Android-only affordance. Called with `LocalTime.now(displayZone()).hour` — the
 * ACCOUNT timezone, not device-local (root `CLAUDE.md` "Dates & times render in the user's
 * account timezone" — this only seeds a picker the user can correct, but there is no reason to
 * get it wrong when `displayZone()` is already the established helper for exactly this). Internal
 * (not private) so `NutritionQuickAddMealPickerTest` can pin the hour boundaries directly.
 */
internal fun guessMealForHour(hour: Int, availableMeals: List<String>): String {
    val guess = when (hour) {
        in 4..10 -> "breakfast"
        in 11..15 -> "lunch"
        in 16..21 -> "dinner"
        else -> "snack"
    }
    return if (guess in availableMeals) guess else availableMeals.firstOrNull() ?: guess
}

/**
 * The food logger — the same full-page chrome as the manual reading page (Close / title /
 * person, a scrolling form, one pinned action), hosting catalogue search, barcode, recents,
 * a custom food and the photo estimate.
 *
 * Every save is a quick-log through [DossierMDRepository.logFood]: the page holds the write
 * state, so a rejection keeps the draft and says why, and it closes only once the meal has a
 * receipt — on the server, or captured on this device for replay.
 */
@Composable
internal fun AddFoodDialog(
    repo: DossierMDRepository,
    photoPolicyAllowed: Boolean,
    familyId: String,
    memberId: String,
    memberName: String?,
    day: String,
    initialMeal: String,
    imperial: Boolean,
    // When true (the default) the meal is fixed to initialMeal and no picker shows — the meal
    // section's own "Add" already chose it. False only from the bottom-bar quick-add, which
    // doesn't know the meal yet and shows a chip row over `availableMeals` instead.
    lockMeal: Boolean = true,
    availableMeals: List<String> = listOf(initialMeal),
    onDismiss: () -> Unit,
    onLogged: (String, com.dossiermd.data.QuickLogOutcome) -> Unit,
) {
    val scope = rememberCoroutineScope()
    // One retained keyed attempt for every pick path (catalogue/barcode, custom, recent): fields
    // lock once sent and Retry resends the frozen original. TWIN: web AddFoodDialog `log`.
    val write = rememberCreateFormWrite(repo, familyId, "food/$memberId/$day/$initialMeal")
    // "Save to my foods": the catalogue parent is its own keyed create, frozen with the attempt;
    // once confirmed it is never recreated when only the diary entry's answer was lost.
    var catalogParent by remember { mutableStateOf<FoodCatalogParent?>(null) }
    val close = leaveGuard(write, busy = write.busy, onDismiss = onDismiss)
    var mode by remember { mutableStateOf("search") }
    var meal by remember { mutableStateOf(initialMeal) } // fixed when lockMeal; picked otherwise
    var query by remember { mutableStateOf("") }
    var selected by remember { mutableStateOf<FoodCatalogItemOut?>(null) }
    var servings by remember { mutableStateOf("1") }
    // "serving" = count of servings; "measure" = an amount in the food's own unit
    // (g/ml/oz…) so you can log e.g. 150 g instead of 1.5 servings.
    var amountUnit by remember { mutableStateOf("serving") }
    // The barcode lookup is a READ, not the save — its own spinner, never the save's. It locks
    // the Add button while it runs, but never the way out: only a save holds the page open.
    var lookingUp by remember { mutableStateOf(false) }
    // Locked while a save is in flight or unresolved, and while a barcode lookup runs.
    val busy = write.editsLocked || lookingUp
    // The Amount field is disabled while a save is on the wire, which drops its focus; a rejection that
    // leaves the form correctable puts the cursor back where the person was working.
    val amountFocus = remember { FocusRequester() }
    LaunchedEffect(write.failureRevision) {
        if (write.failureRevision > 0 && write.error != null && !write.editsLocked) runCatching { amountFocus.requestFocus() }
    }
    // Barcode scanning: open the scanner, and surface a "not found" message.
    var scanning by remember { mutableStateOf(false) }
    var scanMessage by remember { mutableStateOf<String?>(null) }
    // Whether `selected` arrived from the catalog list or a barcode scan. They share the same
    // state, so without this every scan is mislabelled "catalog".
    var pickedVia by remember { mutableStateOf("catalog") }
    // The estimate tab: what this deployment can do, and the plate awaiting confirmation.
    // The probe is read once per dialog session; `photo` is false on any install without a
    // vision model, so the camera is hidden rather than offered and then failing.
    var estimatePhotoId by remember { mutableStateOf<String?>(null) }
    val estimateStatus by produceState<FoodEstimateStatusOut?>(initialValue = null, familyId) {
        value = runCatching { repo.api.foodEstimateStatus(familyId) }.getOrNull()
    }
    val photoAllowed = photoEstimateAvailable(photoPolicyAllowed, estimateStatus)

    // Custom-food fields. Default the serving unit to the system base (g / oz).
    var customName by remember { mutableStateOf("") }
    var customUnit by remember { mutableStateOf(baseServingUnit(imperial)) }
    // Per-nutrient inputs keyed by nutrient key (macros + micros), like web's `vals`.
    val customVals = remember { mutableStateMapOf<String, String>() }
    var customServings by remember { mutableStateOf("1") }
    var saveToMyFoods by remember { mutableStateOf(false) }

    // Recently-logged foods for this member — deduped to the most recent per food (name +
    // brand), newest first — for one-tap re-logging. Twin of web AddFoodDialog RecentsTab.
    // Kept as a Result (not `getOrDefault(emptyList())`) so a failed read renders as a failed
    // read — loading/failed/empty are three different states, the same way `catalogueSearch`
    // keeps them apart for the sibling search tab; collapsing a failure into "Nothing logged
    // recently" looked identical to a brand-new account with no way to retry.
    var recentsResult by remember { mutableStateOf<Result<List<FoodEntryOut>>?>(null) }
    var recentsRefresh by remember { mutableStateOf(0) }
    LaunchedEffect(memberId, recentsRefresh) {
        recentsResult = null
        val end = today()
        val start = addDays(end, -60L)
        recentsResult = runCatching { repo.foodHistory(familyId, memberId, start = start, end = end, partial = true).rows }
            .map<List<FoodEntryOut>, List<FoodEntryOut>> { logged ->
                val seen = HashSet<String>()
                val out = ArrayList<FoodEntryOut>()
                for (e in logged.sortedByDescending { it.logged_on }) {
                    val key = e.name.trim().lowercase() + "|" + (e.brand ?: "").trim().lowercase()
                    if (seen.add(key)) out.add(e)
                }
                out
            }
    }
    // Read-safe: an optional shortcut that hides itself.
    val recents = recentsResult?.getOrNull().orEmpty()

    // A failed or still-running search is said as such, never as "No matches." ([CatalogueSearch]).
    val catalogueSearch = rememberCatalogueSearch<FoodCatalogItemOut>(query, familyId) { q ->
        repo.api.foodCatalog(familyId, q).catalogueAnswer()
    }
    val results = catalogueSearch.items

    // One save for all three pick paths: catalogue/barcode, a custom food, a recent re-log.
    // Nothing else in this page writes, so nothing else can drop a meal.
    // Each pick path (catalogue/barcode, custom, recent) sends through the ONE retained keyed
    // attempt above, inline at its own launcher: the body is frozen once, the key and capture time
    // survive Retry, and only an acknowledgement closes the page.

    val addLabel = "Add to ${mealLabel(meal)}"
    FullPageForm(
        onDismissRequest = close,
        busy = write.busy,
        // The meal is fixed by which "Add to …" you tapped — the action names it, so the title
        // stays the one thing this page does.
        title = { Text("Log food") },
        person = memberName?.let { full ->
            {
                Text(
                    full.substringBefore(' ').ifBlank { "Person" },
                    modifier = Modifier.padding(horizontal = 12.dp),
                    style = MaterialTheme.typography.labelLarge,
                )
            }
        },
        confirmButton = {
            val sel = selected
            when {
                mode == "search" && sel != null -> {
                    val amount = if (servings.isBlank()) 1.0 else parseNumber(servings)
                    val measure = convertServing(sel.serving_qty, sel.serving_unit, imperial)
                    val hasMeasure = measure.second != "serving" && measure.first > 0
                    // "measure" mode: amount is in the food's unit; convert to a
                    // per-serving multiplier. "serving" mode: amount IS servings.
                    val mult =
                        if (amount == null) null else if (amountUnit == "measure" && hasMeasure) amount / measure.first
                        else amount
                    val unit = if (amountUnit == "measure") measure.second else "serving"
                    Button(
                        modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                        shape = RoundedCornerShape(12.dp),
                        enabled = !busy && amount != null && mult != null,
                        onClick = {
                            if (busy || amount == null || mult == null) return@Button
                            val entry = FoodEntryCreate(
                                member_id = memberId,
                                logged_on = day,
                                meal = meal,
                                name = sel.name,
                                brand = sel.brand,
                                quantity = amount,
                                serving_unit = unit,
                                nutrients = scaleNutrients(sel, mult),
                                source = pickedVia,
                            )
                            catalogParent = null
                            write.runKeyed(write.snapshotFor(repo, familyId, memberId, "food-entries", entry),
                                write = { frozen -> repo.logFood(frozen.owner.familyId, frozen.decoded<FoodEntryCreate>(), idempotencyKey = frozen.key) },
                                onSuccess = { outcome -> onLogged(meal, outcome) })
                        },
                    ) { Text(if (write.busy) "Saving…" else addLabel) }
                }
                mode == "custom" && customName.isNotBlank() -> {
                    val name = customName.trim()
                    val unit = customUnit.takeIf { it.isNotBlank() } ?: "serving"
                    val qty = if (customServings.isBlank()) 1.0 else parseNumber(customServings)
                    val perServing = if (customVals.values.any { nutritionNumberError(it) != null }) null else nutrientsFromMap(customVals)
                    // The catalogue row is part of THIS save: a diary row whose "my food" never
                    // existed is worse than a draft you still hold.
                    val catalogue = if (!saveToMyFoods || perServing == null) null else catalogCreateFrom(name, unit, perServing)
                    Button(
                        modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                        shape = RoundedCornerShape(12.dp),
                        enabled = !busy && qty != null && perServing != null,
                        onClick = {
                            if (busy || qty == null || perServing == null) return@Button
                            val entry = FoodEntryCreate(
                                member_id = memberId,
                                logged_on = day,
                                meal = meal,
                                name = name,
                                brand = null,
                                quantity = qty,
                                serving_unit = unit,
                                nutrients = scaleN(perServing, qty),
                                source = "manual",
                            )
                            // Refused → new key; confirmed → kept for this entry attempt only; an
                            // unconfirmed one keeps its key only for an IDENTICAL body (nextCatalogParentKey).
                            val prior = catalogParent
                            catalogParent = catalogue?.let { body ->
                                val key = nextCatalogParentKey(prior?.key, prior?.body, prior?.refused == true,
                                    prior?.confirmedId != null, prior?.entryKey, body, write.snapshot?.key)
                                if (prior != null && key == prior.key) prior else FoodCatalogParent(key, body)
                            }
                            write.runKeyed(write.snapshotFor(repo, familyId, memberId, "food-entries", entry),
                                write = { frozen ->
                                    // The catalogue row needs the server, so the food is not logged
                                    // without it. It runs first, bounded to leave the quick-log its
                                    // own whole attempt and capture inside the form deadline.
                                    catalogParent?.takeIf { it.confirmedId == null }?.let { parent ->
                                        val created = try {
                                            withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2 * OfflinePolicy.WRITE_DEADLINE_MS) {
                                                repo.api.createFood(frozen.owner.familyId, parent.body, parent.key)
                                            } ?: throw java.io.InterruptedIOException("Save to my foods did not answer in time")
                                        } catch (refusal: retrofit2.HttpException) {
                                            // Only a definitive refusal frees the next Save to mint a new parent
                                            // (TWIN: supplements, web, iOS).
                                            if (refusal.code() in 400..499 && !OfflinePolicy.isUnreachable(refusal)) catalogParent = parent.copy(refused = true)
                                            throw refusal
                                        }
                                        validateFormReceipt(created)
                                        catalogParent = parent.copy(confirmedId = created.id, entryKey = frozen.key)
                                    }
                                    repo.logFood(frozen.owner.familyId, frozen.decoded<FoodEntryCreate>(), idempotencyKey = frozen.key)
                                },
                                onSuccess = { outcome -> catalogParent = null; onLogged(meal, outcome) })
                        },
                    ) { Text(if (write.busy) "Saving…" else addLabel) }
                }
                mode == "recents" -> MutedText("Tap a food to add it to ${mealLabel(meal)}.")
                mode == "search" -> MutedText("Search or scan a barcode, then choose an amount.")
            }
        },
        text = {
            Column(
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                // Whatever the server refused, said in the form rather than swallowed.
                FormActionMessage(write.error, onRetry = write.retryAction,
                    failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
                if (!lockMeal) {
                    // Quick-add doesn't know the meal yet — pick it here instead of silently
                    // filing it under whatever `initialMeal` guessed.
                    MutedText("Meal")
                    ChipRow(
                        options = availableMeals.map { it to mealLabel(it) },
                        selected = meal,
                        enabled = !busy,
                        onSelect = { if (!busy) meal = it },
                    )
                }
                ChipRow(
                    options = listOf(
                        "search" to "Search",
                        "recents" to "Recents",
                        "custom" to "Custom",
                        "estimate" to "Estimate",
                    ),
                    selected = mode,
                    enabled = !busy,
                    onSelect = { if (!busy) mode = it },
                )

                when (mode) {
                "search" -> {
                    val sel = selected
                    if (sel == null) {
                        OutlinedTextField(
                            enabled = !busy,
                            value = query,
                            onValueChange = { query = it },
                            label = { Text("Search foods") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedButton(
                            enabled = !busy,
                            onClick = { scanMessage = null; scanning = true },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("Scan barcode") }
                        scanMessage?.let { MutedText(it) }
                        Column(
                            modifier = Modifier.heightIn(max = 280.dp).verticalScroll(rememberScrollState()),
                        ) {
                            CatalogueSearchNotice(catalogueSearch)
                            // A suggestions-only answer has not searched the whole catalogue.
                            if (catalogueSearch.answeredNothingFor(query) && !catalogueSearch.suggestionsOnlyFor(query)) {
                                MutedText("No matches.")
                            }
                            results.forEach { item ->
                                RowItem(
                                    title = item.name,
                                    subtitle = buildString {
                                        append(formatServing(item.serving_qty, item.serving_unit, imperial))
                                        item.brand?.takeIf { it.isNotBlank() }?.let { append(" · $it") }
                                        if (item.is_custom) append(" · yours")
                                        append(" · ${formatKcal(item.calories)}")
                                    },
                                    onClick = if (busy) null else ({
                                        selected = item
                                        pickedVia = "catalog"
                                        servings = "1"
                                        amountUnit = "serving"
                                    }),
                                )
                            }
                        }
                        CatalogueScopeNote(catalogueSearch, query)
                        if (showsOffAttribution(results.map { it.source })) OffAttribution()
                    } else {
                        Text(sel.name, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                        MutedText(
                            buildString {
                                append(formatServing(sel.serving_qty, sel.serving_unit, imperial))
                                sel.brand?.takeIf { it.isNotBlank() }?.let { append(" · $it") }
                            },
                        )
                        NumberField("Amount", servings, enabled = !busy, fieldModifier = Modifier.focusRequester(amountFocus)) { servings = it }
                        val measure = convertServing(sel.serving_qty, sel.serving_unit, imperial)
                        val hasMeasure = measure.second != "serving" && measure.first > 0
                        if (hasMeasure) {
                            ChipRow(
                                options = listOf("serving" to "servings", "measure" to measure.second),
                                selected = amountUnit,
                                enabled = !busy,
                                onSelect = { if (!busy) amountUnit = it },
                            )
                        }
                        val amount = if (servings.isBlank()) 1.0 else parseNumber(servings)
                        val mult =
                            if (amount == null) null else if (amountUnit == "measure" && hasMeasure) amount / measure.first
                            else amount
                        if (mult != null) MutedText("${formatKcal(sel.calories * mult)} total")
                        if (showsOffAttribution(listOf(sel.source))) OffAttribution()
                        TextButton(enabled = !busy, onClick = { selected = null }) { Text("‹ Back to search") }
                    }
                }
                "recents" -> {
                    Column(
                        modifier = Modifier.heightIn(max = 320.dp).verticalScroll(rememberScrollState()),
                    ) {
                        when {
                            recentsResult == null -> MutedText("Loading your recent foods…")
                            recentsResult?.isFailure == true -> {
                                MutedText("Couldn't load your recent foods.")
                                TextButton(onClick = { recentsRefresh++ }) { Text("Try again") }
                            }
                            recents.isEmpty() ->
                                MutedText("Nothing logged recently. Foods you log show up here for quick re-adding.")
                        }
                        recents.forEach { e ->
                            RowItem(
                                title = e.name,
                                subtitle = buildString {
                                    e.brand?.takeIf { it.isNotBlank() }?.let { append("$it · ") }
                                    append(formatServing(e.quantity, e.serving_unit, imperial))
                                    append(" · ${formatKcal(e.nutrients.calories)}")
                                },
                                onClick = if (busy) null else ({
                                    if (!busy) {
                                        catalogParent = null
                                        write.runKeyed(write.snapshotFor(repo, familyId, memberId, "food-entries",
                                            FoodEntryCreate(
                                                member_id = memberId,
                                                logged_on = day,
                                                meal = meal,
                                                name = e.name,
                                                brand = e.brand,
                                                quantity = e.quantity,
                                                serving_unit = e.serving_unit,
                                                nutrients = e.nutrients,
                                                // A re-log inherits the original's
                                                // provenance, but never its photo — that
                                                // was a different plate.
                                                source = e.source,
                                                confidence = e.confidence,
                                            )),
                                            write = { frozen -> repo.logFood(frozen.owner.familyId, frozen.decoded<FoodEntryCreate>(), idempotencyKey = frozen.key) },
                                            onSuccess = { outcome -> onLogged(meal, outcome) })
                                    }
                                }),
                            )
                        }
                    }
                }
                "estimate" -> {
                    EstimateTab(
                        repo = repo,
                        familyId = familyId,
                        memberId = memberId,
                        day = day,
                        meal = meal,
                        status = estimateStatus,
                        photoAllowed = photoAllowed,
                        photoId = estimatePhotoId,
                        onPhotoUploaded = { estimatePhotoId = it },
                        onDiscardPhoto = { estimatePhotoId = null },
                        // The photo batch stays online by decision, so a
                        // saved estimate is always a server receipt.
                        onSaved = { onLogged(meal, com.dossiermd.data.QuickLogOutcome.SYNCED) },
                    )
                }
                else -> {
                    OutlinedTextField(
                        enabled = !busy,
                        value = customName,
                        onValueChange = { customName = it },
                        label = { Text("Food name") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        enabled = !busy,
                        value = customUnit,
                        onValueChange = { customUnit = it },
                        label = { Text("Serving unit") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    MutedText("Per serving:")
                    for (k in MACRO_KEYS) {
                        NumberField(
                            "${NUTRIENT_LABELS[k]} (${NUTRIENT_UNITS[k]})",
                            customVals[k] ?: "",
                            enabled = !busy,
                        ) { customVals[k] = it }
                    }
                    var showMicros by remember { mutableStateOf(false) }
                    TextButton(onClick = { showMicros = !showMicros }) {
                        Text(if (showMicros) "Hide micronutrients" else "Micronutrients (optional)")
                    }
                    if (showMicros) {
                        for (k in MICRO_KEYS) {
                            NumberField(
                                "${NUTRIENT_LABELS[k]} (${NUTRIENT_UNITS[k]})",
                                customVals[k] ?: "",
                                enabled = !busy,
                            ) { customVals[k] = it }
                        }
                    }
                    NumberField("Number of servings", customServings, enabled = !busy) { customServings = it }
                    val qty = if (customServings.isBlank()) 1.0 else parseNumber(customServings)
                    val calories = customVals["calories"].orEmpty()
                    val cal = if (calories.isBlank()) 0.0 else parseNumber(calories)
                    if (cal != null && qty != null && customVals.values.none { nutritionNumberError(it) != null })
                        MutedText("${formatKcal(cal * qty)} total")
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Checkbox(checked = saveToMyFoods, enabled = !busy, onCheckedChange = { saveToMyFoods = it })
                        Text(
                            "Save to my foods for next time",
                            style = MaterialTheme.typography.bodyMedium,
                        )
                    }
                }
                }
            }
        },
    )

    if (scanning) {
        BarcodeScannerDialog(
            onDismiss = { scanning = false },
            onDetected = { code ->
                scanning = false
                scope.launch {
                    lookingUp = true
                    val item = try {
                        lookUpBarcode(repo, familyId, code)
                    } finally {
                        lookingUp = false
                    }
                    item.fold(
                        onSuccess = {
                            // Prefill exactly like picking a catalog item.
                            mode = "search"
                            selected = it
                            pickedVia = "barcode"
                            servings = "1"
                            scanMessage = null
                        },
                        onFailure = { e ->
                            scanMessage = if ((e as? retrofit2.HttpException)?.code() == 404) {
                                "Barcode $code not found — search or add a custom food."
                            } else {
                                "Couldn't look up that barcode — try again."
                            }
                        },
                    )
                }
            },
        )
    }
}

// --- small shared helpers (private to this screen) ------------------------

/** A barcode lookup, bounded like every other read: the main client has no call timeout, so on a
 *  link that trickles bytes it would otherwise spin with no upper bound. The deadline arrives as an
 *  InterruptedIOException, which the dialog reports as "Couldn't look up that barcode". */
internal suspend fun lookUpBarcode(
    repo: DossierMDRepository,
    familyId: String,
    code: String,
): Result<FoodCatalogItemOut> = boundedRead { repo.api.foodBarcode(familyId, code) }

/** "Save to my foods": the catalogue row frozen with the diary attempt, under its own key.
 *  [confirmedId] is set once the server acknowledged it. TWIN: iOS NutritionDialogs.swift. */
internal data class FoodCatalogParent(
    val key: String,
    val body: FoodCatalogCreate,
    val confirmedId: String? = null,
    /** The server definitively refused this parent (nothing filed): the next Save mints a new key. */
    val refused: Boolean = false,
    /** The entry attempt (its key) the confirmation belongs to: only that entry keeps the parent. */
    val entryKey: String? = null,
)

/** A queued food entry as the diary row it will become. The meal photo is deliberately dropped:
 *  the photo estimate stays online by decision, so a captured row never carries one. */
internal fun queuedFoodEntry(queued: QueuedWrite<FoodEntryCreate>): FoodEntryOut = FoodEntryOut(
    id = queued.id,
    member_id = queued.body.member_id,
    logged_on = queued.body.logged_on,
    meal = queued.body.meal,
    name = queued.body.name,
    brand = queued.body.brand,
    quantity = queued.body.quantity,
    serving_unit = queued.body.serving_unit,
    nutrients = queued.body.nutrients,
    source = queued.body.source,
    confidence = queued.body.confidence,
)

private fun addDays(day: String, n: Long): String =
    java.time.LocalDate.parse(day).plusDays(n).toString()

// --- food units (metric / imperial) ---------------------------------------
// Display-only conversion of serving sizes. Calories stay kcal and macros stay
// grams in BOTH systems — only the *serving unit of measure* is converted.

private const val G_PER_OZ = 28.3495
private const val ML_PER_FLOZ = 29.5735

private fun round1(n: Double): Double = Math.round(n * 10.0) / 10.0

/** The base serving unit a custom food defaults to in each system. */
fun baseServingUnit(imperial: Boolean): String = if (imperial) "oz" else "g"

/**
 * Convert a serving size to the chosen unit system for display/entry only.
 * g<->oz and ml<->fl oz are converted; every other unit (cup, slice, medium,
 * capsule, tablet, IU, mg, mcg, serving…) passes through unchanged. Rounds 1dp.
 */
fun convertServing(value: Double, unit: String?, imperial: Boolean): Pair<Double, String> {
    val u = unit.orEmpty().trim().lowercase()
    if (imperial) {
        if (u == "g") return round1(value / G_PER_OZ) to "oz"
        if (u == "ml") return round1(value / ML_PER_FLOZ) to "fl oz"
    } else {
        if (u == "oz") return round1(value * G_PER_OZ) to "g"
        if (u == "fl oz" || u == "floz") return round1(value * ML_PER_FLOZ) to "ml"
    }
    return round1(value) to unit.orEmpty()
}

/** "120 g" / "4.2 oz" — a serving size shown in the chosen system. */
private fun formatServing(value: Double, unit: String?, imperial: Boolean): String {
    val (v, u) = convertServing(value, unit, imperial)
    return "${trimNum(v)} $u".trimEnd()
}

// --- water / hydration (ml / fl oz) --- TWIN: web lib/nutrition.ts water helpers ---
// Water is stored in ml everywhere (readings + the goal target); convert for display/entry.

/** A soft daily reference (ml) used ONLY to fill the water glass when there's no target
 *  (target 0 = "no goal") — never shown as a goal (no %, no progress bar, no target line),
 *  it just keeps the glass a useful "how much today" gauge. TWIN: web WATER_VISUAL_REFERENCE_ML. */
internal const val WATER_VISUAL_REFERENCE_ML = 2000.0

/** The hydration unit label for the chosen system. */
internal fun waterUnit(imperial: Boolean): String = if (imperial) "fl oz" else "ml"

/** ml → the whole number shown in the chosen system's unit. */
internal fun waterToDisplay(ml: Double, imperial: Boolean): Int =
    if (imperial) (ml / ML_PER_FLOZ).roundToInt() else ml.roundToInt()

/** A value entered in the chosen system's unit → ml. */
internal fun waterFromDisplay(value: Double, imperial: Boolean): Double =
    if (imperial) (value * ML_PER_FLOZ).roundToInt().toDouble() else value.roundToInt().toDouble()

/** "1250 ml" / "42 fl oz" — a hydration amount in the chosen system. */
internal fun formatWater(ml: Double, imperial: Boolean): String =
    "${waterToDisplay(ml, imperial)} ${waterUnit(imperial)}"

internal fun formatWaterSummary(ml: Double, imperial: Boolean): String =
    if (!imperial && ml >= 1000) "${trimNum(kotlin.math.round(ml / 10) / 100)} L" else formatWater(ml, imperial)

// --- macro / mass amounts (g / oz) --- TWIN: web lib/nutrition.ts massUnit/massToDisplay ---
// Nutrients are stored in grams; convert the DISPLAYED amount so nutrition_units is respected
// in the diary summary too (sodium etc. stay mg — no imperial small-mass unit).

/** The macro/mass unit label for the chosen system. */
internal fun massUnit(imperial: Boolean): String = if (imperial) "oz" else "g"

/** grams → the number shown in the chosen system (g whole, oz to 1 dp). */
internal fun massToDisplay(grams: Double, imperial: Boolean): Double =
    if (imperial) round1(grams / G_PER_OZ) else grams.roundToInt().toDouble()

/** "84 g" / "3 oz" — a macro/mass amount in the chosen system. */
internal fun formatMass(grams: Double, imperial: Boolean): String =
    "${trimNum(massToDisplay(grams, imperial))} ${massUnit(imperial)}"

/** measured_at (ISO-8601 UTC) for a manual hydration log on [day] (YYYY-MM-DD): midday UTC,
 *  clamped to now so a morning log is never "in the future" (the server rejects future
 *  readings — the "water could not be logged" bug). TWIN: web hydrationMeasuredAt. */
fun hydrationMeasuredAt(day: String): String {
    val noonUtc = java.time.Instant.parse("${day}T12:00:00Z")
    val now = java.time.Instant.now()
    return (if (noonUtc.isAfter(now)) now else noonUtc).toString()
}

/** Quick-add chips for one-tap logging, per system (label + ml). */
internal fun waterQuickAdds(imperial: Boolean): List<Pair<String, Double>> =
    if (imperial) {
        listOf("+8 fl oz" to (8 * ML_PER_FLOZ), "+12 fl oz" to (12 * ML_PER_FLOZ), "+16 fl oz" to (16 * ML_PER_FLOZ))
    } else {
        listOf("+200 ml" to 200.0, "+330 ml" to 330.0, "+500 ml" to 500.0)
    }

/** Scale every nutrient on a catalog item by the eaten servings. */
/** The ODbL credit for Open Food Facts products ([OFF_ATTRIBUTION]); tapping opens OFF. */
@Composable
private fun OffAttribution() {
    val uriHandler = androidx.compose.ui.platform.LocalUriHandler.current
    Text(
        OFF_ATTRIBUTION,
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier
            .heightIn(min = 32.dp)
            .clickable(onClickLabel = "Open Open Food Facts") { uriHandler.openUri(OFF_URL) }
            .padding(vertical = 8.dp),
    )
}

private fun scaleNutrients(item: FoodCatalogItemOut, qty: Double): Nutrients = Nutrients(
    calories = item.calories * qty,
    protein_g = item.protein_g * qty,
    carbs_g = item.carbs_g * qty,
    fat_g = item.fat_g * qty,
    saturated_fat_g = item.saturated_fat_g * qty,
    fiber_g = item.fiber_g * qty,
    sugar_g = item.sugar_g * qty,
    sodium_mg = item.sodium_mg * qty,
    cholesterol_mg = item.cholesterol_mg * qty,
    potassium_mg = item.potassium_mg * qty,
    // micronutrients — carry them through so the catalog food contributes to micro totals.
    vitamin_a_ug = item.vitamin_a_ug * qty,
    vitamin_c_mg = item.vitamin_c_mg * qty,
    vitamin_d_iu = item.vitamin_d_iu * qty,
    vitamin_b12_ug = item.vitamin_b12_ug * qty,
    folate_ug = item.folate_ug * qty,
    iron_mg = item.iron_mg * qty,
    calcium_mg = item.calcium_mg * qty,
    magnesium_mg = item.magnesium_mg * qty,
    zinc_mg = item.zinc_mg * qty,
)

/** Scale a typed-in per-serving Nutrients by the eaten servings (custom-food path). */
private fun scaleN(n: Nutrients, qty: Double): Nutrients = Nutrients(
    calories = n.calories * qty,
    protein_g = n.protein_g * qty,
    carbs_g = n.carbs_g * qty,
    fat_g = n.fat_g * qty,
    saturated_fat_g = n.saturated_fat_g * qty,
    fiber_g = n.fiber_g * qty,
    sugar_g = n.sugar_g * qty,
    sodium_mg = n.sodium_mg * qty,
    cholesterol_mg = n.cholesterol_mg * qty,
    potassium_mg = n.potassium_mg * qty,
    vitamin_a_ug = n.vitamin_a_ug * qty,
    vitamin_c_mg = n.vitamin_c_mg * qty,
    vitamin_d_iu = n.vitamin_d_iu * qty,
    vitamin_b12_ug = n.vitamin_b12_ug * qty,
    folate_ug = n.folate_ug * qty,
    iron_mg = n.iron_mg * qty,
    calcium_mg = n.calcium_mg * qty,
    magnesium_mg = n.magnesium_mg * qty,
    zinc_mg = n.zinc_mg * qty,
)

/** Drop a trailing ".0" so "1.0 cup" reads "1 cup" but "1.5 cup" stays. */
private fun trimNum(d: Double): String =
    if (d == d.toLong().toDouble()) d.toLong().toString() else d.toString()

// Twin: iOS Screens/NutritionDialogs.swift NumberField; integer feedback also mirrors web NutritionGoalDialog.tsx.
@Composable
private fun NumberField(label: String, value: String, enabled: Boolean = true, integer: Boolean = false, fieldModifier: Modifier = Modifier, onChange: (String) -> Unit) {
    if (!integer) {
        DecimalField(value = value, label = label, enabled = enabled, fieldModifier = fieldModifier,
            error = nutritionNumberError(value), onChange = { raw, _ -> onChange(raw) })
        return
    }
    val invalid = value.isNotBlank() && value.toIntOrNull() == null
    OutlinedTextField(
        enabled = enabled, value = value, onValueChange = onChange,
        label = { Text(label) }, singleLine = true, isError = invalid,
        supportingText = if (invalid) {{ Text("Enter a whole number.") }} else null,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth(),
    )
}

/** One day's readings → its total, from one automatic source (ADR-0076); null without a usable one. */
private fun dayTotal(rows: List<MeasurementOut>, amount: (MeasurementOut) -> Double?): Double? =
    countedInDayTotal(rows.filter { amount(it) != null }) { "" }.mapNotNull(amount).takeIf { it.isNotEmpty() }?.sum()

/** One day's water in the ml custom scale; absent/incompatible days stay unavailable. TWIN: web nutrition.ts ↔ iOS. */
internal fun hydrationDailyMl(rows: List<MeasurementOut>): Double? = dayTotal(rows, ::hydrationMl)

/** Whether [today]'s water is still to come rather than zero, for a [today] with no [water] row: the
 *  phone can't send its total yet (`dayTotalStamp`, by the [phoneZone]'s noon), and the last day with
 *  water, at most 13 days ago, had one. TWIN: iOS `phoneWaterAwaited`. */
internal fun phoneWaterAwaited(
    water: List<MeasurementOut>, today: java.time.LocalDate, zone: java.time.ZoneId,
    now: java.time.Instant = java.time.Instant.now(), phoneZone: java.time.ZoneId = java.time.ZoneId.systemDefault(),
): Boolean {
    if (com.dossiermd.health.dayTotalStamp(today, phoneZone, now) != null) return false
    val (day, rows) = water.groupBy { localDayOf(it.measured_at, zone) }.maxByOrNull { it.key } ?: return false
    return day >= today.minusDays(13) && rows.any { it.source == "health_app" && it.source_app == null }
}

/** One day's kcal burned. TWIN: web nutrition.ts ↔ iOS. */
internal fun expendedDailyKcal(rows: List<MeasurementOut>): Double? = dayTotal(rows, ::expendedEnergyKcal)

/** Canonical known energy and the selected custom kcal scale. TWIN: web nutrition.ts ↔ iOS. */
internal fun expendedEnergyKcal(m: MeasurementOut): Double? {
    val checked=measurementForComputation(m) ?: return null
    return checked.takeIf { it.unit == "kcal" && (it.metric_type == "calories_burned" || (it.metric_type == "other" && it.custom_metric == "calories_burned")) }?.value
}

/** Includes partial exclusions beside a usable kcal subtotal. TWIN: web NutritionPage / iOS. */
internal fun expendedEnergyExclusionNote(rows: List<MeasurementOut>): String? {
    val excluded = rows.count { expendedEnergyKcal(it) == null }
    return if (excluded > 0) "$excluded excluded from kcal calculations — other units or readings need review." else null
}

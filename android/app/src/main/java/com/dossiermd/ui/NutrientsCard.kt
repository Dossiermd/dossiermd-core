package com.dossiermd.ui

import android.content.Context
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Restaurant
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton

private const val PREFS_NAME = "dossiermd_ui"
private const val VIEW_PREF_KEY = "nutrient_view"

/**
 * One person's selected [day]: food, supplement doses actually recorded that day, and the
 * regimen's PLANNED doses — three separate quantities. Recorded supplement amounts are
 * estimated from acknowledged intakes and the current label ([nutrientIntake]); planned doses
 * come only from the dose schedule ([plannedDoses]) and are never added to what was recorded.
 * Reference upper limits are owned by [NutrientAssessment], independent of the goal targets.
 * Calories, protein, carbs and fat are NOT shown here. Twins: web `components/NutrientsCard.tsx`,
 * iOS `Screens/NutrientsCard.swift`.
 */
@Composable
fun NutrientsCard(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    country: String?,
    day: String,
    units: String,
    // "cards" | "list"; null = follow the stored device preference. PersonScreen pins "list"
    // because a 15-tile grid is too dense in the profile layout.
    view: String? = null,
    // The parent screen's reload counter — folded into the food/goal/supplement fetches so a
    // food log / meal-preset / goal edit on the parent (which bumps it) refreshes this card.
    parentRefresh: Int = 0,
    // Read-only viewers get no write affordance — mirrors web's `WriteGate` around the
    // equivalent Targets button. Callers already compute this (`canEdit(session)`).
    editable: Boolean = true,
    // The account time zone (IANA): a timestamped dose belongs to its day in this zone.
    zone: String = displayZone().id,
) {
    val context = LocalContext.current
    var refresh by remember { mutableStateOf(0) }
    // The goal the editor was opened on.
    var editTargets by remember(repo, familyId, memberId) { mutableStateOf<NutritionGoalOut?>(null) }
    // Show food only, supplement intake only, or both (default combined).
    var source by remember { mutableStateOf("combined") }
    var storedView by remember {
        mutableStateOf(
            view ?: context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .getString(VIEW_PREF_KEY, "cards") ?: "cards",
        )
    }
    var showPlanned by remember(repo, familyId, memberId) { mutableStateOf(false) }

    val foods by load(listOf(repo, familyId, memberId, day, refresh, parentRefresh)) {
        repo.foodHistory(familyId, memberId, start = day, end = day)
    }
    // Stopped items too: a dose recorded on a stopped regimen still counts as recorded.
    val supplements by load(listOf(repo, familyId, memberId, refresh, parentRefresh)) {
        repo.api.supplements(familyId, memberId, includeInactive = true)
    }
    val intakes by load(listOf(repo, familyId, memberId, day, zone, refresh, parentRefresh)) {
        repo.supplementIntakesCovered(familyId, memberId = memberId, start = day, end = day, dayTimezone = zone)
    }
    val person by load(listOf(repo, familyId, memberId)) { repo.api.member(familyId, memberId) }
    val goalRead = loadRetained<NutritionGoalOut>(listOf(repo, familyId, memberId), refresh to parentRefresh) {
        repo.api.nutritionGoal(familyId, memberId)
    }

    val captures = rememberPendingCaptures(repo, familyId, repo.offlineScope()?.first.orEmpty()).writes
    OnCaptureConfirmed(captures, familyId, setOf("food_entry", "meal_preset_log")) { refresh++ }
    // Read-safe: with no answer, every capture is still to be added.
    val waiting = foodWaiting(captures, familyId, memberId, day..day, foods?.getOrNull())

    // Matches the web card: hide the whole thing rather than flash an empty/untracked state
    // while the day's reads are still in flight.
    if (foods == null || supplements == null || intakes == null) return

    val goal = goalRead.result?.getOrNull()
    // Saving replaces the whole record, so the editor opens only on the latest successful read.
    val editableGoal = goalRead.current?.getOrNull()
    val member = person?.getOrNull()
    val read = intakes?.getOrNull()
    // Complete only when every read succeeded AND the intake answer itself certifies this
    // account day — cached bounds or the global banner never do (the account-day coverage contract).
    val complete = foods?.isSuccess == true && supplements?.isSuccess == true &&
        read != null && read.coverage?.contains(day, zone) == true
    val readFailed = foods?.isFailure == true || supplements?.isFailure == true || intakes?.isFailure == true ||
        (read != null && read.coverage?.contains(day, zone) != true)

    // A private item and its doses are dropped BEFORE the reducer unless the person shown is the
    // signed-in user (the regimen overlay's rule), so neither amounts, unquantified counts nor
    // completeness reveal it. An unknown person is treated as not-self. Only rows for a KNOWN
    // visible item reach the reducer: without a successful regimen read no row is passed, and a
    // row for an item the regimen read does not know (a stale list, a new private item) makes the
    // day incomplete instead of counting as "could not be quantified". Twin: web NutrientsCard.
    val evidence = remember(foods, supplements, intakes, member, day, zone) {
        // Read-safe: a failed read marks the card incomplete.
        val all = supplements?.getOrNull().orEmpty()
        val visible = all.filter { member?.is_self == true || !it.exclude_from_processing }
        val visibleIds = visible.map { it.id }.toSet()
        val knownIds = all.map { it.id }.toSet()
        var dayComplete = complete
        val rows = if (supplements?.isSuccess == true) {
            read?.rows.orEmpty().filter {
                if (it.supplement_id !in knownIds) dayComplete = false
                it.supplement_id in visibleIds
            }
        } else {
            emptyList()
        }
        nutrientIntake(
            day, zone,
            // Read-safe: a failed read marks the card incomplete.
            foods?.getOrNull()?.rows.orEmpty().map { FoodEvidence(it.member_id, it.logged_on, it.nutrients.byKey()) },
            visible,
            rows.map { IntakeEvidenceRow(it.id, it.supplement_id, it.member_id, it.taken_on, it.taken_at, it.dose, it.status) },
            dayComplete,
        )
    }
    val referenceContext = ReferenceContext(as_of = day, birth_date = member?.birth_date, birth_year = member?.birth_year)
    val targets = effectiveTargets(goal, country)
    val preset = resolvePreset(goal, country)

    // The amounts shown for the active source toggle; the toggle never changes the caution map.
    fun sourceVal(k: String): Double {
        val food = evidence.food[k] ?: 0.0
        val supp = evidence.recorded_supplements[k] ?: 0.0
        return when (source) {
            "food" -> food
            "supplements" -> supp
            else -> food + supp
        }
    }
    // "Declared" = the displayed scope reported a non-zero amount — what tells `nutrientStatus`
    // apart "0 logged" from "no data known for this nutrient". Twin: web NutrientsCard.
    fun declared(k: String) = (source != "supplements" && (evidence.food[k] ?: 0.0) > 0.0) ||
        (source != "food" && (evidence.recorded_supplements[k] ?: 0.0) > 0.0)

    val plannedKeys = MICRO_KEYS.filter { (evidence.planned_supplements[it] ?: 0.0) > 0.0 }
    val hasRecorded = evidence.recorded_supplements.isNotEmpty()
    val isEmpty = foods?.getOrNull()?.rows.isNullOrEmpty() && !hasRecorded && plannedKeys.isEmpty() &&
        evidence.unquantified_doses == 0
    val sourceTotals = TRACKED_NUTRIENT_KEYS.associateWith { sourceVal(it) }

    SectionCard(
        "Nutrients",
        action = if (editable) {
            { TextButton(onClick = { editTargets = editableGoal }, enabled = editableGoal != null) { Text("Targets") } }
        } else {
            null
        },
    ) {
        // Cards / List — hidden entirely when the caller pins a view (PersonPage pins
        // "list" so a 15-tile grid never shows up in the profile layout). Matches web
        // `NutrientsCard.tsx`, which hides its `Segmented` the same way when `viewProp` is set.
        if (view == null) {
            ChipRow(listOf("cards" to "Cards", "list" to "List"), storedView) {
                storedView = it
                context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .edit().putString(VIEW_PREF_KEY, it).apply()
            }
        }
        Text(
            NUTRIENT_COPY.recorded,
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { heading() },
        )
        // Food / Supplements / Combined — combined by default.
        ChipRow(NUTRITION_SOURCES, source) { source = it }
        TargetsReadError(goalRead) { refresh++ }
        if (readFailed) MutedText(NUTRIENT_COPY.incompleteRead)

        if (waiting) MutedText(FOOD_WAITING)

        if (isEmpty && (foods?.isFailure == true || waiting)) {
            // Unread or waiting food is not an empty day; the lines above say which it is.
        } else if (isEmpty) {
            EmptyState(
                icon = Icons.Outlined.Restaurant,
                title = "Nothing logged for this day",
                description = "Log food or add nutrient amounts to a supplement — your daily " +
                    "nutrient breakdown fills in here.",
            )
        } else {
            key(repo, familyId, memberId) {
                NutrientAssessment(evidence, referenceContext, scope = "recorded") { upperLimits, planned, _ ->
                    val sourceLabel = when (source) {
                        "food" -> "Food only"
                        "supplements" -> "Recorded supplement doses only"
                        else -> "Food + recorded supplement doses"
                    }
                    MutedText(
                        "$sourceLabel vs your daily target. Reference: " +
                            (DRI_PRESETS.firstOrNull { it.value == preset }?.label ?: preset) + ".",
                    )
                    if (hasRecorded) MutedText(NUTRIENT_COPY.recordedEstimate)
                    if (evidence.unquantified_doses > 0) MutedText(NUTRIENT_COPY.incompleteDoses)
                    Column(
                        Modifier.fillMaxWidth()
                            .semantics { contentDescription = "Nutrient breakdown for ${fmtDate(day)}" },
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        NutrientGroup("Secondary macros", SECONDARY_MACRO_KEYS, storedView, sourceTotals, targets, ::declared, upperLimits)
                        NutrientGroup("Vitamins & minerals", MICRO_KEYS, storedView, sourceTotals, targets, ::declared, upperLimits)
                    }
                    NutrientSources(repo, familyId, sourceTotals, targets, ::declared, upperLimits)
                    if (plannedKeys.isNotEmpty() || !evidence.planned_complete) {
                        HorizontalDivider()
                        TextButton(onClick = { showPlanned = !showPlanned }) { Text(NUTRIENT_COPY.planned) }
                        if (showPlanned) {
                            plannedKeys.forEach { k ->
                                Column {
                                    Text(
                                        "${NUTRIENT_LABELS[k] ?: k}: ${fmtNutrient(evidence.planned_supplements[k] ?: 0.0)} " +
                                            (NUTRIENT_UNITS[k] ?: ""),
                                        style = MaterialTheme.typography.bodySmall,
                                    )
                                    if (planned[k]?.status == "above") {
                                        LimitNote(planned[k])
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        MedicalDisclaimer(
            "Reference intakes are general population guidance, not personalised " +
                "nutrition or medical advice. Ask a clinician or dietitian about your own targets.",
        )
    }

    editTargets?.let { saved ->
        // One shared editor — opens on the micronutrients tab. Reused from the Nutrition screen.
        NutritionTargetsDialog(
            goal = saved,
            country = country,
            defaultTab = "micros",
            imperial = units == "imperial",
            onDismiss = { editTargets = null },
            onSave = { update ->
                repo.api.setNutritionGoal(familyId, memberId, update)
                editTargets = null
                refresh++
            },
        )
    }
}

/** Says why the target and meal editors are shut after a failed goal read, with a retry.
 *  TWIN: web `TargetsReadError` (components/NutritionGoalDialog.tsx). */
@Composable
internal fun TargetsReadError(read: RetainedRead<NutritionGoalOut>, defaultsShown: Boolean = true, onRetry: () -> Unit) {
    val message = when {
        read.refreshError != null -> "Using your last saved targets."
        read.result?.isFailure == true -> "Couldn't load your targets." + if (defaultsShown) " The defaults are shown." else ""
        else -> return
    }
    SectionReadError(message, onRetry = onRetry, checking = read.loading)
}

/**
 * The one owner of the reference upper-limit comparison: the transient population
 * choice — "Not assessed for this person" by default, or an explicit general-adult comparison
 * when the age is unambiguously adult — and the assessment maps handed to [content], so nutrient
 * rows and "Where to find it" read the SAME map. Callers wrap it in `key(identity)` so an
 * account, family or person change resets the choice; it is never stored or sent. Twins: web
 * `components/NutrientAssessment.tsx`, iOS `NutrientAssessment` (Screens/NutrientsCard.swift).
 */
@Composable
fun NutrientAssessment(
    evidence: IntakeEvidence,
    context: ReferenceContext,
    scope: String,
    references: List<NutrientUpperLimitReference> = NUTRIENT_UPPER_LIMITS,
    // Food-only outputs: each ORIGINAL day total, assessed as of its own day with the SAME
    // population choice — never a window mean.
    days: List<Pair<String, IntakeEvidence>> = emptyList(),
    content: @Composable (
        Map<String, UpperLimitAssessment>,
        Map<String, UpperLimitAssessment>,
        List<Pair<String, Map<String, UpperLimitAssessment>>>,
    ) -> Unit,
) {
    var adult by remember { mutableStateOf(false) }
    var open by remember { mutableStateOf(false) }
    val adultAllowed = ageBand(context) != null
    val compared = adult && adultAllowed
    val effective = context.copy(population = if (compared) "general_adult" else context.population)
    val upperLimits = upperLimitAssessments(effective, evidence, if (scope == "recorded") "recorded" else "food_only", references)
    val planned = if (scope == "recorded") upperLimitAssessments(effective, evidence, "planned", references) else emptyMap()
    val dayLimits = days.map { (day, dayEvidence) ->
        day to upperLimitAssessments(effective.copy(as_of = day), dayEvidence, if (scope == "recorded") "recorded" else "food_only", references)
    }

    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Column(
            Modifier.fillMaxWidth()
                .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
                .padding(10.dp),
        ) {
            TextButton(onClick = { open = !open }) { Text(NUTRIENT_COPY.referenceTitle) }
            MutedText(if (compared) NUTRIENT_COPY.adultCompared else NUTRIENT_COPY.personUnknown)
            if (open) {
                Column(Modifier.selectableGroup()) {
                    PopulationOption(NUTRIENT_COPY.notAssessedChoice, selected = !compared, enabled = true) { adult = false }
                    PopulationOption(NUTRIENT_COPY.adultChoice, selected = compared, enabled = adultAllowed) { adult = true }
                }
                if (!adultAllowed) MutedText(NUTRIENT_COPY.adultUnavailable)
                MutedText("NIH/FNB · ${references.firstOrNull()?.version ?: UPPER_LIMIT_VERSION}")
                references.forEach { r ->
                    val band = if (r.max_age == null) "${r.min_age}+" else "${r.min_age}–${r.max_age}"
                    val amount = r.amount?.let { "${fmtNutrient(it)} ${r.unit}" } ?: "no number"
                    val scopeText = r.form ?: if (r.scope == "supplements") "supplements only" else "all sources"
                    MutedText("${NUTRIENT_LABELS[r.key] ?: r.key}: $amount, ages $band, $scopeText — ${r.source_url}")
                }
                MutedText(NUTRIENT_COPY.unlinked)
            }
        }
        content(upperLimits, planned, dayLimits)
    }
}

/**
 * The food-only scope of report and hub nutrition: recorded FOOD only,
 * never supplement intake, and it says so. With the server's metadata, the canonical
 * [NutrientAssessment] lets the reader make the explicit local general-adult comparison of each
 * ORIGINAL day total, with the payload's own reference rows. An old payload shows only the scope
 * sentences — no verdict is invented. Twins: web `components/FoodNutrientReference.tsx`, iOS
 * `FoodNutrientReference` (Screens/NutrientsCard.swift).
 */
@Composable
fun FoodNutrientReference(
    identity: String,
    meta: com.dossiermd.data.FoodNutrientInterpretationOut?,
    birthDate: String? = null,
    birthYear: Int? = null,
) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(NUTRIENT_COPY.foodOnlyScope, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold)
        MutedText(NUTRIENT_COPY.supplementsExcluded)
    }
    val metaDays = meta?.days.orEmpty()
    if (meta == null || metaDays.isEmpty()) return
    val complete = meta.complete
    val days = metaDays.map { d ->
        d.day to IntakeEvidence(food = d.nutrients.orEmpty(), complete = complete, planned_complete = complete)
    }
    val references = meta.references.orEmpty().map { r ->
        NutrientUpperLimitReference(
            key = r.key, amount = r.amount, unit = r.unit, source_url = r.source_url, min_age = r.min_age,
            max_age = r.max_age, population = r.population, source = r.source, scope = r.scope,
            form = r.form, availability = r.availability, version = r.version,
        )
    }
    val newest = days.last()
    val context = ReferenceContext(as_of = newest.first, birth_date = birthDate, birth_year = birthYear)
    key(identity) {
        NutrientAssessment(newest.second, context, scope = "food_only", references = references, days = days) { _, _, dayLimits ->
            dayLimits.forEach { (day, limits) ->
                limits.filterValues { it.status == "above" }.forEach { (k, a) ->
                    Text(
                        "${fmtDate(day)} · ${NUTRIENT_LABELS[k] ?: k} ${fmtNutrient(a.amount ?: 0.0)} ${NUTRIENT_UNITS[k] ?: ""} — " +
                            (upperLimitMessage(a) ?: ""),
                        style = MaterialTheme.typography.bodySmall,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.tertiary,
                    )
                }
            }
            // Form / no-reference / supplement-scope notes are per nutrient, once each.
            val notes = LinkedHashMap<String, String>()
            dayLimits.forEach { (_, limits) ->
                limits.forEach { (k, a) ->
                    val text = if (a.status != "above" && a.status != "within") upperLimitMessage(a) else null
                    if (text != null && k !in notes && metaDays.any { (it.nutrients.orEmpty()[k] ?: 0.0) > 0.0 }) notes[k] = text
                }
            }
            notes.forEach { (k, text) -> MutedText("${NUTRIENT_LABELS[k] ?: k}: $text") }
        }
    }
}

@Composable
private fun PopulationOption(label: String, selected: Boolean, enabled: Boolean, onSelect: () -> Unit) {
    Row(
        Modifier.fillMaxWidth()
            .selectable(selected = selected, enabled = enabled, role = Role.RadioButton, onClick = onSelect)
            .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RadioButton(selected = selected, onClick = null, enabled = enabled)
        Text(label, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(start = 8.dp))
    }
}

/** An assessment's per-nutrient line ([upperLimitMessage]); a caution reads in the error-free
 *  tertiary tone and in words, never colour alone. */
@Composable
private fun LimitNote(assessment: UpperLimitAssessment?) {
    val note = upperLimitMessage(assessment) ?: return
    val above = assessment?.status == "above"
    Text(
        note,
        style = MaterialTheme.typography.bodySmall,
        fontWeight = if (above) FontWeight.SemiBold else FontWeight.Normal,
        color = if (above) MaterialTheme.colorScheme.tertiary else MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(top = 4.dp),
    )
}

/** "Where to find it": which tracked nutrients are short, and (when the catalog has USDA data)
 *  which foods are commonly high in them. A nutrient already above its reference upper limit in
 *  the combined recorded map is never offered, whatever the goal says, and its expanded foods
 *  retire in the same composition. Deliberately NOT called "what should I eat" —
 *  This product's framing stays informational. Twin: web `NutrientSources`. */
@Composable
private fun NutrientSources(
    repo: DossierMDRepository,
    familyId: String,
    values: Map<String, Double>,
    targets: Map<String, Double?>,
    declared: (String) -> Boolean,
    upperLimits: Map<String, UpperLimitAssessment>,
) {
    var focus by remember { mutableStateOf<String?>(null) }
    val low = lowNutrients(values, targets, declared).filter { upperLimits[it]?.status != "above" }
    if (low.isEmpty()) return
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        HorizontalDivider()
        SectionLabel("Where to find it")
        Text(
            "You're low on ${low.size} ${if (low.size == 1) "nutrient" else "nutrients"}",
            style = MaterialTheme.typography.bodyMedium,
        )
        LowNutrientChips(low, values, targets, focus) { k -> focus = if (focus == k) null else k }
        focus?.takeIf { it in low }?.let { FoodSources(repo, familyId, it) }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun LowNutrientChips(
    low: List<String>,
    values: Map<String, Double>,
    targets: Map<String, Double?>,
    focus: String?,
    onToggle: (String) -> Unit,
) {
    FlowRow(
        Modifier.fillMaxWidth().padding(top = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        low.forEach { k ->
            val gap = nutrientGap(k, values[k] ?: 0.0, targets[k])
            TextButton(onClick = { onToggle(k) }) {
                Text(
                    "${NUTRIENT_LABELS[k] ?: k} · ${fmtNutrient(gap)} ${NUTRIENT_UNITS[k] ?: ""} to go",
                    fontWeight = if (focus == k) FontWeight.Bold else FontWeight.Normal,
                )
            }
        }
    }
}

/** Foods commonly high in one nutrient. Renders NOTHING when the catalog has no USDA data —
 *  an empty list here is the normal state until an operator runs `import-usda`, and an empty
 *  promise would be worse than no section at all. */
@Composable
private fun FoodSources(repo: DossierMDRepository, familyId: String, nutrient: String) {
    val rows by load(nutrient) { repo.api.nutrientSources(familyId, nutrient) }
    // Read-safe: an optional list that hides itself.
    val list = rows?.getOrNull().orEmpty()
    if (list.isEmpty()) return
    Column(Modifier.fillMaxWidth().padding(top = 8.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        MutedText("Foods commonly high in ${(NUTRIENT_LABELS[nutrient] ?: nutrient).lowercase()}")
        list.forEach { r ->
            Row(
                Modifier.fillMaxWidth().padding(vertical = 2.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    r.name,
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f).padding(end = 8.dp),
                )
                MutedText("${fmtNutrient(r.per_100g)} ${NUTRIENT_UNITS[nutrient] ?: ""} / 100 g")
            }
        }
    }
}

@Composable
private fun NutrientGroup(
    title: String,
    keys: List<String>,
    view: String,
    values: Map<String, Double>,
    targets: Map<String, Double?>,
    declared: (String) -> Boolean,
    upperLimits: Map<String, UpperLimitAssessment>,
) {
    // Cards is the default view, and a card's "Not tracked" tile carries no explanation on its
    // own (only the list view's row subtitle does) — so when EVERY key in the group is
    // untracked, say once why: the catalog, not a gap in what was logged. Twin: web
    // `NutrientGrid.tsx` `NutrientGroup`.
    val allUntracked = keys.all { nutrientStatus(it, values[it] ?: 0.0, targets[it], declared(it)) == "untracked" }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        SectionLabel(title)
        if (allUntracked) {
            MutedText("No food you've logged carries this data yet.")
        }
        if (view == "list") {
            Column {
                keys.forEachIndexed { i, k ->
                    NutrientListRow(k, values[k] ?: 0.0, targets[k], nutrientStatus(k, values[k] ?: 0.0, targets[k], declared(k)), upperLimits[k])
                    if (i < keys.lastIndex) HorizontalDivider()
                }
            }
        } else {
            keys.chunked(2).forEach { row ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    row.forEach { k ->
                        NutrientTile(
                            k, values[k] ?: 0.0, targets[k],
                            nutrientStatus(k, values[k] ?: 0.0, targets[k], declared(k)),
                            upperLimits[k],
                            Modifier.weight(1f),
                        )
                    }
                    if (row.size == 1) Box(Modifier.weight(1f))
                }
            }
        }
    }
}

/** Status → tint. "Not tracked" is deliberately not a failure colour: it means the foods
 *  logged carry no data for this nutrient, not that the user under-consumed it. */
@Composable
private fun statusTint(status: NutrientStatus): Color = when (status) {
    "over" -> MaterialTheme.colorScheme.tertiary
    "low" -> MaterialTheme.colorScheme.primary.copy(alpha = 0.6f)
    "untracked" -> MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.25f)
    else -> MaterialTheme.colorScheme.primary
}

private val STATUS_LABELS = mapOf(
    "over" to "Over", "met" to "On target", "partial" to "Partial",
    "low" to "Low", "untracked" to "Not tracked",
)

/** The status label: micronutrient goal achievement is neutral ("Reference intake reached",
 *  never "On target"), and a reference upper-limit caution outranks goal styling. Twin: web
 *  `NutrientGrid.tsx` `metaFor`. */
private fun statusLabel(k: String, status: NutrientStatus, limit: UpperLimitAssessment?): String = when {
    limit?.status == "above" -> "Above upper limit"
    k in MICRO_KEYS && status == "met" -> NUTRIENT_COPY.microMet
    else -> STATUS_LABELS[status] ?: status
}

@Composable
private fun NutrientTile(
    k: String,
    value: Double,
    target: Double?,
    status: NutrientStatus,
    limit: UpperLimitAssessment?,
    modifier: Modifier = Modifier,
) {
    val unit = NUTRIENT_UNITS[k] ?: ""
    val above = limit?.status == "above"
    Column(
        modifier
            .clip(RoundedCornerShape(12.dp))
            .border(
                1.dp,
                if (above) MaterialTheme.colorScheme.tertiary else MaterialTheme.colorScheme.outlineVariant,
                RoundedCornerShape(12.dp),
            )
            .padding(12.dp),
    ) {
        Text(
            NUTRIENT_LABELS[k] ?: k,
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        if (status == "untracked") {
            Text(
                "Not tracked",
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 8.dp),
            )
        } else {
            val pct = if (target != null && target > 0) Math.round(value / target * 100).toInt() else null
            Text(
                pct?.let { "$it%" } ?: fmtNutrient(value),
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.padding(top = 4.dp),
            )
            // Decorative and capped at 100%: the text below carries the numbers.
            Box(
                Modifier.fillMaxWidth().padding(top = 6.dp).height(6.dp)
                    .clip(RoundedCornerShape(3.dp)).background(MaterialTheme.colorScheme.surfaceVariant),
            ) {
                Box(
                    Modifier.fillMaxWidth(((pct ?: 0).coerceIn(0, 100) / 100f)).height(6.dp)
                        .clip(RoundedCornerShape(3.dp))
                        .background(if (above) MaterialTheme.colorScheme.tertiary else statusTint(status)),
                )
            }
            MutedText("${fmtNutrient(value)}${target?.let { " / ${fmtNutrient(it)}" } ?: ""} $unit")
            if (!above && k in MICRO_KEYS && status == "met") MutedText(NUTRIENT_COPY.microMet)
        }
        LimitNote(limit)
    }
}

@Composable
private fun NutrientListRow(k: String, value: Double, target: Double?, status: NutrientStatus, limit: UpperLimitAssessment?) {
    val unit = NUTRIENT_UNITS[k] ?: ""
    Row(
        Modifier.fillMaxWidth().padding(vertical = 10.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(NUTRIENT_LABELS[k] ?: k, style = MaterialTheme.typography.bodyMedium)
            MutedText(
                if (status == "untracked") {
                    "No logged food carries this nutrient"
                } else {
                    "${fmtNutrient(value)}${target?.let { " / ${fmtNutrient(it)}" } ?: ""} $unit"
                },
            )
            LimitNote(limit)
        }
        Text(
            statusLabel(k, status, limit),
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold,
            color = if (limit?.status == "above") MaterialTheme.colorScheme.tertiary else statusTint(status),
        )
    }
}

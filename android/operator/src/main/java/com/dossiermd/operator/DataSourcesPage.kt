package com.dossiermd.operator

import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import java.io.IOException
import java.util.Locale
import kotlinx.coroutines.delay

/** TWIN: admin/src/pages/DataSourcesPage.tsx `FOOD_LABELS`, `CODE_LABELS` and `SUPPLEMENT_LABELS`. */
internal val FOOD_LABELS = mapOf("off" to "Open Food Facts", "usda" to "USDA FoodData Central")
internal val CODE_LABELS = mapOf("icd10" to "ICD-10-CM", "snomed" to "SNOMED CT", "loinc" to "LOINC")
internal val SUPPLEMENT_LABELS = mapOf("dsld" to "NIH DSLD (Dietary Supplement Label Database)")

internal const val CMS_CODES = "https://www.cms.gov/medicare/coding-billing/icd-10-codes"

/** The worker marks an import as running a moment after it is asked for. */
private const val UNTIL_RUNNING_MS = 1500L

@Composable
internal fun DataSourcesPage(page: PageScope) = PageBody(
    "Bulk-import the food and medical-code catalogs. Imports run in the background; searched locally, never an external " +
        "call at request time.",
) {
    val food = rememberLoad { page.api.foodSources() }
    val codes = rememberLoad { page.api.codeSources() }
    val supplements = rememberLoad { page.api.supplementSources() }
    Loaded(food, "Couldn't load food sources.") { all ->
        all.forEach {
            SourceCard(page, FOOD_LABELS.name(it.source), it, food, page.api::importFood, canSync = it.source == "off")
        }
    }
    Loaded(codes, "Couldn't load code sources.") { all ->
        all.forEach { SourceCard(page, CODE_LABELS.name(it.source), it, codes, page.api::importCode) }
    }
    Loaded(supplements, "Couldn't load supplement sources.") { all ->
        all.forEach { SourceCard(page, SUPPLEMENT_LABELS.name(it.source), it, supplements, page.api::importSupplement) }
    }
    AssistantCard(page)
    LocalExtension.current.dataSourceCards.forEach { it(page) }
}

@Composable
private fun SourceCard(
    page: PageScope,
    label: String,
    status: FoodSourceStatusOut,
    load: Load<*>,
    import: suspend (source: String, body: FoodImportRequest, receipt: String) -> Unit,
    canSync: Boolean = false,
) = SectionCard(label) {
    var ref by remember { mutableStateOf("") }
    val canWrite = page.atLeast("admin")
    fun start(from: String) = page.act("Import failed.") {
        // It changes what every patient picks from.
        page.stepUp.confirm("destructive", "instance", "import this catalog") {
            import(status.source, FoodImportRequest(from.ifEmpty { null }), it)
        } ?: return@act
        page.say("Import enqueued for $label")
        delay(UNTIL_RUNNING_MS)
        load.reload()
    }
    val progress = status.running_progress.takeIf { status.status == "running" && it > 0 }
    Tags(listOf(listOfNotNull(status.status, progress).joinToString(" · ") to sourceTone(status.status)))
    MutedText(
        listOfNotNull(
            String.format(Locale.US, "%,d items in catalog", status.total_items),
            status.last_import_at?.let { "last import ${formatDateTime(it)}" },
        ).joinToString(" · "),
    )
    WriteError(status.last_error)
    releaseNote(status)?.let { MutedText(it) }
    if (!canWrite) return@SectionCard
    val url = status.latest_release_url
    if (status.update_available && url != null) {
        Button(onClick = { start(url) }, enabled = !page.busy) { Text("Import ${status.latest_release}") }
    } else if (status.update_available) {
        UpdateHint(status.source)
    }
    DossierTextField(ref, "Download URL for $label (optional)", { ref = it }, keyboardType = KeyboardType.Uri)
    if (status.source in setOf("icd10", "off", "usda")) MutedText("Leave it empty for the default.")
    Choices {
        Button(
            onClick = { start(ref.trim()) },
            enabled = !page.busy,
            modifier = Modifier.semantics { contentDescription = "Import $label" },
        ) { Text("Import") }
        if (canSync) {
            OutlinedButton(
                onClick = {
                    page.act("Sync failed.") {
                        page.api.syncFood(status.source)
                        page.say("Delta sync enqueued for $label")
                    }
                },
                enabled = !page.busy,
            ) { Text("Sync delta") }
        }
    }
}

/** What to do when a newer release has no link of its own. TWIN: `NO_URL_HINT`. */
@Composable
private fun UpdateHint(source: String) {
    val links = LocalUriHandler.current
    when (source) {
        "off" -> MutedText("Tap Import with the box empty to load the latest export.")
        "icd10" -> {
            MutedText("Copy the code-descriptions zip URL from CMS into the box below and tap Import.")
            TextButton(onClick = { links.openUri(CMS_CODES) }) { Text("Open the CMS page") }
        }
    }
}

private fun sourceTone(status: String) = when (status) {
    "ok" -> Tone.SAGE
    "error" -> Tone.CLAY
    "running" -> Tone.TEAL
    else -> Tone.MUTED
}

/** Whether a newer release is out; the server decides that. TWIN: `ReleaseNote`. */
internal fun releaseNote(status: FoodSourceStatusOut): String? = with(status) {
    val checked = release_checked_at?.let { " · checked ${formatDateTime(it)}" }.orEmpty()
    when {
        update_available -> "Newer release available: $latest_release (this server has $imported_release)."
        release_check_error != null -> "Couldn't check for a newer release: $release_check_error$checked"
        latest_release == null -> imported_release?.let { "Release $it" }
        imported_release != null -> "Up to date · release $imported_release$checked"
        else -> "Latest release $latest_release. This import predates release tracking. Import again to record which " +
            "release you have.$checked"
    }
}

private val PROVIDERS = listOf("extractive" to "extractive (offline excerpts)", "openai" to "openai-compatible (LLM)")

/** Which model answers patients' questions, and so where their data goes. TWIN: `AISettingsCard`. */
@Composable
private fun AssistantCard(page: PageScope) {
    val load = rememberLoad { page.api.aiSettings() }
    // Null until typed, so a Refresh changes only what the operator has not touched.
    var provider by remember { mutableStateOf<String?>(null) }
    var baseUrl by remember { mutableStateOf<String?>(null) }
    var model by remember { mutableStateOf<String?>(null) }
    var tested by remember { mutableStateOf<Pair<AISettingsUpdate, AITestResult>?>(null) }
    Loaded(load, "Couldn't load AI settings.") { saved ->
        val canWrite = page.atLeast("super_admin")
        val chosen = provider ?: saved.provider
        val shown = AISettingsUpdate(chosen, if (chosen == "extractive") "" else baseUrl ?: saved.base_url, model ?: saved.model)
        fun send(failure: String, action: String, change: suspend (receipt: String) -> Unit) {
            tested = null
            page.act(failure) { page.stepUp.confirm("destructive", "instance", action, change) }
        }
        SectionCard("AI assistant: chat provider") {
            Tags(
                listOfNotNull(
                    when {
                        !saved.configured -> "service not wired" to Tone.MUTED
                        saved.reachable -> "service online" to Tone.SAGE
                        else -> "service offline" to Tone.CLAY
                    },
                    saved.embed_model?.takeIf { it.isNotEmpty() }?.let { "embed: $it" to Tone.MUTED },
                ),
            )
            MutedText("extractive = grounded excerpts, no LLM (fully offline, default).")
            MutedText(
                "openai = an OpenAI-compatible endpoint (e.g. a local Ollama). The API key stays in the AI service's env, " +
                    "never stored here.",
            )
            if (!canWrite) MutedText("Only a super admin can change where patient data is sent.")
            Choice("Provider", PROVIDERS, chosen, canWrite && !page.busy) { provider = it }
            if (chosen == "openai") {
                DossierTextField(
                    shown.base_url, "Base URL", { baseUrl = it }, enabled = canWrite && !page.busy,
                    placeholder = "http://host.docker.internal:11434/v1", keyboardType = KeyboardType.Uri,
                )
                DossierTextField(shown.model, "Model", { model = it }, enabled = canWrite && !page.busy, placeholder = "llama3.1")
            }
            if (canWrite) {
                Choices {
                    Button(
                        onClick = {
                            send("Could not save.", "change where the assistant sends data") {
                                load.data = page.api.setAiSettings(shown, it)
                                page.say("AI settings saved")
                                provider = null
                                baseUrl = null
                                model = null
                            }
                        },
                        enabled = !page.busy,
                    ) { Text("Save") }
                    // Tries what the form says now, saved or not.
                    OutlinedButton(
                        onClick = {
                            send("The test failed.", "test where the assistant sends data") {
                                // It changes nothing, so a lost answer is only a failed test.
                                tested = shown to try {
                                    page.api.testAiSettings(shown, it)
                                } catch (e: IOException) {
                                    AITestResult(ok = false, error = errorMessage(e))
                                }
                            }
                        },
                        enabled = !page.busy && saved.configured,
                    ) { Text("Test connection") }
                }
            }
            // Only while the form still says what was tested.
            tested?.takeIf { it.first == shown }?.second?.let {
                val took = if (it.latency_ms > 0) " · ${it.latency_ms} ms" else ""
                Tags(listOf(if (it.ok) "Connected$took" to Tone.SAGE else "Failed$took" to Tone.CLAY))
                Text(if (it.ok) it.answer else it.error)
            }
        }
    }
}

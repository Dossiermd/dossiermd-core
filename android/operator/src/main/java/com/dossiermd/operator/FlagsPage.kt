package com.dossiermd.operator

import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.theme.Tone
import java.util.Locale

/** TWIN: `INTEGRATION_FLAG_PREFIX` in admin/src/lib/integrations.ts. */
private const val INTEGRATION_PREFIX = "integration_"

/** TWIN: `CATEGORY_LABEL` in admin/src/lib/integrations.ts. */
internal val INTEGRATION_CATEGORY = mapOf("wearable" to "Wearable", "cgm" to "CGM", "platform" to "Platform", "import" to "Import")

/** TWIN: `PLATFORM_LABEL` in admin/src/pages/IntegrationsPage.tsx. */
internal val PLATFORM_LABEL = mapOf("web" to "Web", "android" to "Android", "ios" to "iOS")

private val SEPARATORS = Regex("""[\s,]+""")

/** TWIN: `parseList` in admin/src/components/TargetsEditor.tsx. */
internal fun parseList(text: String): List<String> = text.split(SEPARATORS).filter { it.isNotEmpty() }

private fun count(targets: FlagTargets) = targets.users.size + targets.families.size + targets.countries.size

/** TWIN: `summarizeTargeting` in admin/src/components/TargetsEditor.tsx. */
internal fun summarizeTargeting(rules: FeatureFlagRules, defaultEnabled: Boolean): String {
    val allow = count(rules.allow)
    val deny = count(rules.deny)
    if (allow == 0 && deny == 0) return if (defaultEnabled) "On for everyone" else "Off for everyone"
    val base = if (allow > 0) "Allowlisted" else if (defaultEnabled) "On" else "Off"
    return "$base · " + listOfNotNull("allow $allow".takeIf { allow > 0 }, "deny $deny".takeIf { deny > 0 }).joinToString()
}

/** Who gets a feature, as typed: the lists are read only when the form is sent. */
@Stable
private class Targeting(defaultEnabled: Boolean, rules: FeatureFlagRules) {
    var defaultEnabled by mutableStateOf(defaultEnabled)
    val allow = TypedTargets(rules.allow)
    val deny = TypedTargets(rules.deny)
    val rules get() = FeatureFlagRules(allow.targets, deny.targets)

    fun changedDefault(from: Boolean) = defaultEnabled.takeIf { it != from }
}

/** The server replaces the rules as a whole. So each list that was edited here goes over [now], what the
 *  server has at this moment, and another operator's change to the other lists stays. */
internal fun editedRules(opened: FeatureFlagRules, typed: FeatureFlagRules, now: FeatureFlagRules): FeatureFlagRules {
    fun pick(opened: List<String>, typed: List<String>, now: List<String>) = if (typed == opened) now else typed
    fun pick(opened: FlagTargets, typed: FlagTargets, now: FlagTargets) = FlagTargets(
        pick(opened.users, typed.users, now.users),
        pick(opened.families, typed.families, now.families),
        pick(opened.countries, typed.countries, now.countries),
    )
    return FeatureFlagRules(pick(opened.allow, typed.allow, now.allow), pick(opened.deny, typed.deny, now.deny))
}

@Stable
private class TypedTargets(targets: FlagTargets) {
    var users by mutableStateOf(targets.users.joinToString())
    var families by mutableStateOf(targets.families.joinToString())
    var countries by mutableStateOf(targets.countries.joinToString())
    val targets get() = FlagTargets(parseList(users), parseList(families), parseList(countries.uppercase(Locale.ROOT)))
}

@Composable
private fun TargetingFields(targeting: Targeting, on: String) {
    CheckRow("Default (all users)", targeting.defaultEnabled) { targeting.defaultEnabled = it }
    MutedText("The baseline when no targeting rule matches.")
    MutedText("Targeting: a deny match always wins. If allow has any target, $on. Otherwise the default applies.")
    TargetFields("Allow", targeting.allow)
    TargetFields("Deny", targeting.deny)
}

@Composable
private fun TargetFields(title: String, typed: TypedTargets) {
    Text(title, style = MaterialTheme.typography.titleSmall)
    DossierTextField(typed.users, "$title: user IDs", { typed.users = it })
    DossierTextField(typed.families, "$title: family IDs", { typed.families = it })
    DossierTextField(typed.countries, "$title: countries, such as DE, FR", { typed.countries = it })
}

@Composable
private fun DefaultButton(page: PageScope, on: Boolean, name: String, onClick: () -> Unit) = OutlinedButton(
    onClick = onClick,
    enabled = !page.busy,
    modifier = Modifier.semantics { contentDescription = "Turn the default ${if (on) "off" else "on"} for $name" },
) { Text(if (on) "Turn default off" else "Turn default on") }

/** TWIN: admin/src/pages/FeatureFlagsPage.tsx. */
@Composable
internal fun FlagsPage(page: PageScope) = PageBody(
    "Switch features on/off across web, Android and iOS, for everyone, a subset, or by country. " +
        "Turning this off pauses new and existing work. Revocation and data downloads stay available.",
) {
    val canWrite = page.atLeast("admin")
    val load = rememberLoad { page.api.flags() }
    var editing by remember { mutableStateOf<FeatureFlagOut?>(null) }
    var creating by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf<FeatureFlagOut?>(null) }

    if (canWrite) Button(onClick = { creating = true }, enabled = !page.busy) { Text("New flag") }
    Loaded(load, "Couldn't load flags.") { all ->
        // Integrations have their own page, with their friendly names.
        ListCard(null, all.filterNot { it.key.startsWith(INTEGRATION_PREFIX) }, "No flags yet") { flag ->
            Item(
                flag.key,
                listOf(summarizeTargeting(flag.rules, flag.default_enabled) to if (flag.default_enabled) Tone.SAGE else Tone.MUTED),
                listOf(flag.description.ifEmpty { null }),
            ) {
                if (canWrite) {
                    DefaultButton(page, flag.default_enabled, flag.key) {
                        page.act("Update failed.") {
                            page.stepUp.confirm("destructive", flag.id, "change who gets ${flag.key}") {
                                page.api.updateFlag(flag.id, FeatureFlagUpdate(default_enabled = !flag.default_enabled), it)
                            } ?: return@act
                            page.say("Updated ${flag.key}")
                            load.reload()
                        }
                    }
                    OutlinedButton(
                        onClick = { editing = flag },
                        enabled = !page.busy,
                        modifier = Modifier.semantics { contentDescription = "Edit ${flag.key}" },
                    ) { Text("Edit") }
                    OutlinedButton(
                        onClick = { deleting = flag },
                        enabled = !page.busy,
                        modifier = Modifier.semantics { contentDescription = "Delete ${flag.key}" },
                    ) { Text("Delete") }
                }
            }
        }
    }
    if (creating || editing != null) FlagDialog(page, editing, { creating = false; editing = null }) { load.reload() }
    deleting?.let { flag ->
        ConfirmDialog(
            "Delete ${flag.key}?",
            "This restores the registered default; other targeting rules still apply.",
            "Delete",
            destructive = true,
            onDismiss = { deleting = null },
            onConfirm = {
                deleting = null
                page.act("Delete failed.") {
                    page.stepUp.confirm("destructive", flag.id, "delete the flag ${flag.key}") {
                        page.api.deleteFlag(flag.id, it)
                    } ?: return@act
                    page.say("Deleted ${flag.key}")
                    load.reload()
                }
            },
        )
    }
}

private val NOT_IN_A_KEY = Regex("[^a-z0-9_]")

@Composable
private fun FlagDialog(page: PageScope, flag: FeatureFlagOut?, onDismiss: () -> Unit, onDone: () -> Unit) {
    var key by remember { mutableStateOf("") }
    var description by remember { mutableStateOf(flag?.description.orEmpty()) }
    val targeting = remember { Targeting(flag?.default_enabled ?: false, flag?.rules ?: FeatureFlagRules()) }
    var error by remember { mutableStateOf<String?>(null) }
    ActionDialog(
        page, if (flag == null) "New feature flag" else "Edit ${flag.key}", "Save", onDismiss, error = error,
        enabled = flag != null || key.isNotEmpty(),
        onConfirm = {
            error = null
            val send: suspend () -> Any? = if (flag == null) {
                val body = FeatureFlagCreate(key, description, targeting.defaultEnabled, targeting.rules)
                ({ page.stepUp.confirm("destructive", "instance", "create the flag ${body.key}") { page.api.createFlag(body, it) } })
            } else {
                // Only what was changed here, so another operator's change since is not undone.
                val typed = targeting.rules
                val body = FeatureFlagUpdate(
                    description.takeIf { it != flag.description },
                    targeting.changedDefault(flag.default_enabled),
                    typed.takeIf { it != flag.rules },
                )
                // Who gets the flag changes access for everyone; its description does not.
                if (body.default_enabled == null && body.rules == null) {
                    ({ page.api.updateFlag(flag.id, body, null) })
                } else {
                    ({
                        val now = if (body.rules == null) null else page.api.flags().firstOrNull { it.id == flag.id }?.rules
                        val merged = body.copy(rules = body.rules?.let { editedRules(flag.rules, it, now ?: flag.rules) })
                        page.stepUp.confirm("destructive", flag.id, "change who gets ${flag.key}") { page.api.updateFlag(flag.id, merged, it) }
                    })
                }
            }
            page.act("Save failed.", { error = it }) {
                send() ?: return@act
                page.say(if (flag == null) "Created $key" else "Updated ${flag.key}")
                onDone()
                onDismiss()
            }
        },
    ) {
        if (flag == null) {
            DossierTextField(key, "Key", { key = it.lowercase(Locale.ROOT).replace(NOT_IN_A_KEY, "_") })
            MutedText("Lowercase slug the apps gate on, e.g. exercise.")
        }
        DossierTextField(description, "Description", { description = it })
        TargetingFields(targeting, "the flag is on only for matches (allowlist)")
    }
}

/** TWIN: admin/src/pages/IntegrationsPage.tsx. */
@Composable
internal fun IntegrationsPage(page: PageScope) = PageBody(
    "Enable or disable each health integration for everyone, a subset of users, or by country. " +
        "Turning this off pauses new and existing work. Removing connections and downloading data stay available.",
) {
    val load = rememberLoad { page.api.integrations() }
    var editing by remember { mutableStateOf<IntegrationAdminOut?>(null) }
    Loaded(load, "Couldn't load integrations.") { all ->
        ListCard(null, all, "No integrations registered") { integration ->
            Item(
                integration.label,
                integrationTags(integration),
                listOf(
                    integration.description,
                    "This connector is switched off in code and cannot be enabled here.".takeIf { integration.switched_off },
                    integration.platforms.joinToString { PLATFORM_LABEL.name(it) },
                ),
            ) {
                if (page.atLeast("admin") && !integration.switched_off) {
                    DefaultButton(page, integration.default_enabled, integration.label) {
                        page.act("Update failed.") {
                            val body = IntegrationAdminUpdate(default_enabled = !integration.default_enabled)
                            page.stepUp.confirm("destructive", "instance", "change who gets ${integration.label}") {
                                page.api.updateIntegration(integration.key, body, it)
                            } ?: return@act
                            page.say("Saved ${integration.label}")
                            load.reload()
                        }
                    }
                    OutlinedButton(
                        onClick = { editing = integration },
                        enabled = !page.busy,
                        modifier = Modifier.semantics { contentDescription = "Edit targeting for ${integration.label}" },
                    ) { Text("Edit") }
                }
            }
        }
    }
    editing?.let { IntegrationDialog(page, it, { editing = null }) { load.reload() } }
}

internal fun integrationTags(integration: IntegrationAdminOut) = with(integration) {
    listOfNotNull(
        INTEGRATION_CATEGORY.name(category) to Tone.MUTED,
        ("Beta" to Tone.MUTED).takeIf { beta && !switched_off },
        when {
            switched_off -> "Switched off" to Tone.OCHRE
            else -> summarizeTargeting(rules, default_enabled) to if (default_enabled) Tone.SAGE else Tone.MUTED
        },
        ("Planned — no connector yet" to Tone.OCHRE).takeIf { !available && !switched_off },
        ("Available on phone" to Tone.SAGE).takeIf { available && !switched_off && provider == null && "web" !in platforms },
        ("Needs server config" to Tone.OCHRE).takeIf { available && !configured },
    )
}

@Composable
private fun IntegrationDialog(page: PageScope, integration: IntegrationAdminOut, onDismiss: () -> Unit, onDone: () -> Unit) {
    val targeting = remember { Targeting(integration.default_enabled, integration.rules) }
    // Only what was changed here, so another operator's change since is not undone.
    val body = IntegrationAdminUpdate(
        targeting.changedDefault(integration.default_enabled),
        targeting.rules.takeIf { it != integration.rules },
    )
    var error by remember { mutableStateOf<String?>(null) }
    ActionDialog(
        page, "Who gets ${integration.label}", "Save", onDismiss, error = error, enabled = body != IntegrationAdminUpdate(),
        onConfirm = {
            error = null
            page.act("Save failed.", { error = it }) {
                val now = if (body.rules == null) null else page.api.integrations().firstOrNull { it.key == integration.key }?.rules
                val merged = body.copy(rules = body.rules?.let { editedRules(integration.rules, it, now ?: integration.rules) })
                page.stepUp.confirm("destructive", "instance", "change who gets ${integration.label}") {
                    page.api.updateIntegration(integration.key, merged, it)
                } ?: return@act
                page.say("Saved ${integration.label}")
                onDone()
                onDismiss()
            }
        },
    ) {
        MutedText(integration.description)
        TargetingFields(targeting, "the integration is offered only to those users/families/countries (allowlist)")
    }
}

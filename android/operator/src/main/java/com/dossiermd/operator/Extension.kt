package com.dossiermd.operator

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import java.io.IOException
import kotlin.coroutines.cancellation.CancellationException

/**
 * What an extension of the console adds to this app (ADR-0063). The build compiles exactly one
 * `EXTENSION`: the empty one in src/stub, or the one in the folder that `-Pdm.operatorExtension`
 * names. TWIN: `EeAdmin` in admin/src/lib/eeRegistry.ts.
 */
class OperatorExtension(
    val pages: List<ExtraPage> = emptyList(),
    val securityTabs: List<ExtraSecurityTab> = emptyList(),
    /** Cards at the end of Data sources. */
    val dataSourceCards: List<@Composable (PageScope) -> Unit> = emptyList(),
    /** What the extension's own refusal codes mean. */
    val refusals: Map<String, String> = emptyMap(),
)

/** [page] follows the page whose route is [after], so the full console keeps its order. */
class ExtraPage(val page: ConsolePage, val after: String)

/** One more tab after Response. [content] brings its own [PageBody], and calls its second argument
 *  when a change makes [count], the number on the tab, out of date. */
class ExtraSecurityTab(
    val label: String,
    val count: (suspend (PageScope) -> Int)? = null,
    val content: @Composable (PageScope, onChanged: () -> Unit) -> Unit,
)

/**
 * An action that something suggests for an alert. Its form opens with the alert, and [approve] runs
 * only after the operator's own action went through. TWIN: `SuggestedAction` in
 * admin/src/pages/security/EntityPanel.tsx.
 */
class SuggestedAction(
    val id: String,
    /** `block`, `secure` or `revoke`. */
    val kind: String,
    /** Block only: where the duration starts. */
    val duration: String?,
    val approve: suspend () -> Unit,
    /** Heads the card that shows [notice]. */
    val label: String,
    val notice: @Composable () -> Unit,
    /** Shown when the alert's account or network isn't the suggestion's target. */
    val mismatch: String,
    /** Said after "The action went through, but" when [approve] is refused. */
    val notApproved: String,
    /** Added to the note that the suggestion can't be taken from this alert. */
    val unavailable: String,
    /** Called once the decision was sent, or refused, and the operator has read what the action did. */
    val onDecided: () -> Unit,
)

/** A suggestion on screen. [outcome] is set once its action ran: it is never offered again, as that would act twice. */
internal class Suggestion(val action: SuggestedAction) {
    var outcome by mutableStateOf<String?>(null)
        private set

    /** The action stands whatever the approval answers, so a refusal is said and never tried again. */
    suspend fun approve() {
        outcome = try {
            action.approve()
            "Approved."
        } catch (e: CancellationException) {
            throw e
        } catch (e: IOException) {
            "The action went through, but the console's answer to the approval was lost, so it may not be recorded."
        } catch (e: Exception) {
            "The action went through, but ${action.notApproved} ${errorMessage(e, "The console gave no reason.")}"
        }
    }
}

/** The build's own extension, or a test's. */
internal val LocalExtension = staticCompositionLocalOf { EXTENSION }

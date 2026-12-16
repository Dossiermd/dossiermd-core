package com.dossiermd.ui.design

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.readFailure

/**
 * What we may honestly SAY about a read, kept as a type so a derivation cannot lose it.
 *
 * THE RULE: a negative clinical claim ("no current medications", "0 workouts", "none recorded")
 * may only be rendered from [Known]. [Pending] and [Unavailable] say "we can't tell you yet".
 *
 * `load()` (`ui/Screens.kt:227`) already returns `Result<T>?` with exactly this information, and it
 * is already correct — `null` is pending, `Result.failure` is failed, and [com.dossiermd.ui.boundedRead]
 * gives it a real deadline so a read that never answers becomes a failure rather than an eternal
 * skeleton. The defect is entirely at the call sites: `getOrNull().orEmpty()` is the one-line way
 * to throw two of the three states away, and 203 sites in `ui/` take it in one shape or another
 * (`ReadHonestyRatchetTest`).
 *
 * Use this wherever the EMPTY branch states something about the PERSON rather than about the
 * screen. Sections whose empty copy is an invitation ("Add your first reading") are already served
 * by [com.dossiermd.ui.ListState] and [ListReadEmpty] — this is for the ones where empty is an
 * ASSERTION. The failure branch is rendered by [SectionReadError] (`ListReadStates.kt`), so this
 * adds a way to REACH the existing vocabulary, not a new one.
 *
 * The point of a sealed type rather than a nullable value is that `ReadFact<List<X>>` has no
 * `.orEmpty()` and no `?: emptyList()`: the flattening that caused the bug does not compile.
 * That guarantee is only as strong as the raw `Result` being out of scope, which is why [zipKnown]
 * — which hands the values to a lambda — is the combinator to prefer, and why the N-read gate
 * [allKnown] is documented to unwrap through [orThrow] rather than through `!!`.
 */
internal sealed interface ReadFact<out T> {
    /** The read has not answered yet. */
    data object Pending : ReadFact<Nothing>

    /** The read failed, timed out, or was never issued. We know nothing about this list. */
    data class Unavailable(val error: Throwable?) : ReadFact<Nothing>

    /** The read succeeded. [value] is the whole truth as the server holds it — empty included. */
    data class Known<out T>(val value: T) : ReadFact<T>
}

/** `load()`'s `Result<T>?` in the vocabulary above. The ONE conversion; never re-derive it. */
internal fun <T> Result<T>?.readFact(): ReadFact<T> = when {
    this == null -> ReadFact.Pending
    isFailure -> ReadFact.Unavailable(exceptionOrNull())
    else -> ReadFact.Known(getOrThrow())
}

/** Derive from a known value. Pending/Unavailable pass through untouched — which is the point. */
internal inline fun <T, R> ReadFact<T>.map(transform: (T) -> R): ReadFact<R> = when (this) {
    is ReadFact.Known -> ReadFact.Known(transform(value))
    is ReadFact.Unavailable -> this
    ReadFact.Pending -> ReadFact.Pending
}

/**
 * Derive ONE claim from TWO reads, with the values handed to you.
 *
 * **This is the combinator to reach for.** It is the only one that gets the guarantee entirely
 * into the type system: the raw `Result`s never enter [transform], so there is nothing there to
 * unwrap unsafely, and there is no way to derive a claim from a read you did not combine.
 *
 * Reach for it when ONE claim genuinely needs BOTH reads. It is not the shape for a card that
 * renders several lists side by side: the Emergency (ICE) card was written that way first and
 * the whole card then went dark when one of its two reads failed, hiding an allergy that had
 * been read successfully. Giving each section its own [ReadFact] is the honest shape there —
 * see `ui/PersonScreen.kt` `EmergencySummary`.
 *
 * A failure OUTRANKS a pending read (see [allKnown]).
 */
internal inline fun <A, B, R> zipKnown(
    a: ReadFact<A>,
    b: ReadFact<B>,
    transform: (A, B) -> R,
): ReadFact<R> = when {
    a is ReadFact.Unavailable -> a
    b is ReadFact.Unavailable -> b
    a is ReadFact.Known && b is ReadFact.Known -> ReadFact.Known(transform(a.value, b.value))
    else -> ReadFact.Pending
}

/**
 * Are ALL of these reads known? The GATE for a page that reads more than two lists and renders
 * them separately — Year in review reads six and draws six tiles.
 *
 * It answers `ReadFact<Unit>`: a gate, deliberately NOT a carrier. Kotlin has no arity-free typed
 * combinator over heterogeneous inputs, so an N-read version that handed back its values would
 * have to erase them to `Any?` and make every call site cast — which is worse than what it
 * replaces. Two reads are typed properly by [zipKnown]; **use that whenever it fits.**
 *
 * Below this gate, unwrap with [orThrow] on the SAME fact you gated on. Never `!!` your way back
 * to the raw `Result`: that is safe only because the author happened to pass the same reads to
 * both places, and adding a read to one and not the other turns into a crash.
 *
 * A failure OUTRANKS a pending read: if one input has already failed, the combination can never
 * become [ReadFact.Known], so presenting it as "still loading" would promise an answer that is
 * not coming. The failure that is reported is the one that happened, wherever in the list it sits.
 *
 * It takes [ReadFact]s, not the raw `Result<T>?`s, because the compiler forbids the latter
 * outright — `Result` is a value class and `vararg states: Result<*>?` is a
 * "Prohibited vararg parameter type".
 *
 * With no reads at all the answer is vacuously [ReadFact.Known]: a caller gating on a
 * conditionally-empty set of reads gets "go ahead", never a section stuck on "Checking".
 */
internal fun allKnown(vararg states: ReadFact<*>): ReadFact<Unit> {
    var pending = false
    for (state in states) {
        when (state) {
            is ReadFact.Unavailable -> return state
            ReadFact.Pending -> pending = true
            is ReadFact.Known -> Unit
        }
    }
    return if (pending) ReadFact.Pending else ReadFact.Known(Unit)
}

/**
 * The value of a fact you have ALREADY gated on with [allKnown] or [ReadFactSection].
 *
 * This is a runtime check, and it is the one place in this file that is not proved by the type
 * system — stated plainly rather than dressed up. It exists because the N-read gate above cannot
 * hand its values back, and it is still strictly better than the `records!!.getOrThrow()` it
 * replaces: you unwrap the very fact you gated on rather than reaching around it to a raw
 * `Result` that is still in scope, and the failure names the rule and carries the original cause.
 *
 * The trade is deliberate: an ungated unwrap crashes loudly in development, whereas the idiom this
 * whole file exists to kill tells a paramedic a child takes no medication and looks fine doing it.
 */
internal fun <T> ReadFact<T>.orThrow(): T = when (this) {
    is ReadFact.Known -> value
    ReadFact.Pending -> error("ReadFact.orThrow() on a read that has not answered — gate on allKnown() first")
    is ReadFact.Unavailable -> throw IllegalStateException(
        "ReadFact.orThrow() on a failed read — gate on allKnown() first",
        error,
    )
}

/**
 * Render one section from a [ReadFact], so the three answers read the same everywhere.
 *
 * [subject] completes the sentence "We can't tell you about <subject> yet" and must name the LIST,
 * not the screen — "this person's medications", not "the profile" — because what the reader needs
 * to know is which claim is missing. If you find yourself wanting a bespoke error string here,
 * that is the smell: fix the subject, not the component.
 */
@Composable
internal fun <T> ReadFactSection(
    fact: ReadFact<T>,
    subject: String,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
    known: @Composable (T) -> Unit,
) {
    when (fact) {
        ReadFact.Pending -> MutedText("Checking $subject…")
        is ReadFact.Unavailable -> SectionReadError(
            sectionReadError(subject),
            onRetry = onRetry,
            modifier = modifier,
            failure = fact.error?.let(::readFailure),
            includeReason = true,
            retryLabel = "Try again",
        )
        is ReadFact.Known -> known(fact.value)
    }
}

// Twins: web/src/lib/readState.ts sectionReadError ↔ iOS emergencySectionError.
internal fun sectionReadError(subject: String): String =
    "We can't tell you about $subject yet — this didn't load. Nothing has been lost."

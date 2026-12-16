package com.dossiermd.ui

import com.dossiermd.data.peekErrorDetail
import com.google.gson.JsonElement

// Intake admission copy. THREE-WAY TWIN: web `web/src/lib/intakeMessages.ts` ↔ Android
// `ui/IntakeMessages.kt` ↔ iOS `UI/IntakeMessages.swift` — the same strings and rules, pinned on the
// same vectors by `intakeMessages.test.ts` ↔ `IntakeAdmissionTest.kt` ↔ `IntakeAdmissionTests.swift`.
// The mapper reads ONLY fixed codes and allowlisted validation locations; it never echoes a
// validation `input`/`ctx`, arbitrary server text or a legacy value.

const val INTAKE_PENDING_LIMIT_MESSAGE =
    "This questionnaire cannot be submitted yet. Ask the sender to review pending questionnaires, then try again."
const val INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE =
    "This saved questionnaire cannot be applied. Review it and add its details manually."
const val INTAKE_MAX_USES_INVALID_MESSAGE = "Choose a use limit from 1 to 100."
const val INTAKE_CODE_SYSTEM_INVALID_MESSAGE = "Choose a listed code system or leave the item uncoded."
const val INTAKE_INVALID_SUBMISSION_MESSAGE = "We couldn't accept these answers. Check the form and try again."
const val INTAKE_ALREADY_REVIEWED_MESSAGE = "This questionnaire has already been reviewed. Refresh the list."
const val INTAKE_LINK_UNAVAILABLE_MESSAGE =
    "This intake link is unavailable. It may have expired, been revoked or reached its submission limit. Ask the sender for a new link."
const val INTAKE_LINK_EXHAUSTED_MESSAGE =
    "This link has reached its submission limit. Create a new link to accept more questionnaires."
const val INTAKE_DETAIL_UNAVAILABLE_MESSAGE = "We couldn't load these answers. Try again."

/** The server's `max_uses` bounds (`IntakeLinkCreate`: strict int, 1..100, default 10). */
const val INTAKE_MAX_USES_DEFAULT = 10
const val INTAKE_MAX_USES_MIN = 1
const val INTAKE_MAX_USES_MAX = 100

/** The fixed sentence for an intake refusal, or null when [detail] is not one of the fixed shapes
 *  (the caller then falls back to its own generic copy). */
fun intakeErrorMessage(status: Int, detail: JsonElement?): String? {
    if (detail == null || detail.isJsonNull) return null
    if (detail.isJsonObject) {
        val code = detail.asJsonObject.get("code")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
        return when {
            status == 409 && code == "intake_pending_limit" -> INTAKE_PENDING_LIMIT_MESSAGE
            status == 422 && code == "intake_answers_unprocessable" -> INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE
            else -> null
        }
    }
    if (detail.isJsonArray) {
        if (status != 422) return null
        val fields = detail.asJsonArray.mapNotNull { item ->
            item.takeIf { it.isJsonObject }?.asJsonObject?.get("loc")?.takeIf { it.isJsonArray }?.asJsonArray
                ?.lastOrNull()?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
        }
        return when {
            "max_uses" in fields -> INTAKE_MAX_USES_INVALID_MESSAGE
            "code_system" in fields -> INTAKE_CODE_SYSTEM_INVALID_MESSAGE
            else -> null
        }
    }
    if (detail.isJsonPrimitive && detail.asJsonPrimitive.isString) {
        val text = detail.asString
        return when {
            status == 400 && text == "invalid submission" -> INTAKE_INVALID_SUBMISSION_MESSAGE
            status == 409 && text == "submission already processed" -> INTAKE_ALREADY_REVIEWED_MESSAGE
            else -> null
        }
    }
    return null
}

/** [intakeErrorMessage] for a thrown failure: DossierMD's HTTP answer, read from a body PEEK so the
 *  generic mapper can still read it after. Anything that is not an HTTP answer maps to null. */
fun intakeErrorMessage(error: Throwable): String? {
    val http = error as? retrofit2.HttpException ?: return null
    return intakeErrorMessage(http.code(), peekErrorDetail(http))
}

/** A link with no submissions left (the server then answers its public form 404). */
fun intakeLinkExhausted(useCount: Int, maxUses: Int): Boolean = useCount >= maxUses

fun maxUsesHint(n: Int): String = "This link can accept up to $n ${if (n == 1) "submission" else "submissions"}."

/** Shows a grandfathered limit above 100 as it is. */
fun usageLine(useCount: Int, maxUses: Int): String = "Used $useCount of $maxUses"

/** Shown ONLY while older pages remain — a loaded prefix is never a total. */
fun loadedCountLabel(n: Int): String = "Loaded $n ${if (n == 1) "questionnaire" else "questionnaires"}"

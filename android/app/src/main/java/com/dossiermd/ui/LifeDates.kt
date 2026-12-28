package com.dossiermd.ui

import com.dossiermd.data.MemberDto

internal data class LifeDatesProblem(val field: String, val message: String)

private const val MAX_LIVING_AGE_YEARS = 120

/** The person forms' life-date check before Save: the first problem, in the server's order. The
 *  server is the guard (a 422). Dates are `YYYY-MM-DD` compared as strings; "" means not entered.
 *  Twins: web/src/lib/lifeDates.ts `lifeDatesProblem` and iOS UI/LifeDates.swift (same rules, same
 *  messages); server app/services/life_dates.py `life_date_errors`. */
internal fun lifeDatesProblem(
    birthDate: String,
    birthYear: String,
    deceased: Boolean,
    deceasedOn: String,
    deceasedApproximate: Boolean,
    today: String,
): LifeDatesProblem? {
    val year = birthYear.toIntOrNull()
    val thisYear = today.take(4).toInt()
    if (year != null && year > thisYear) return LifeDatesProblem("birth_year", "Birth year can't be in the future.")
    if (birthDate > today) return LifeDatesProblem("birth_date", "Date of birth can't be in the future.")
    // Only a whole year: "19" on the way to "1990" is not one yet.
    val born = if (birthDate.isNotEmpty()) birthDate.take(4) else birthYear
    if (!deceased && Regex("[1-9][0-9]{3}").matches(born) && born.toInt() < thisYear - MAX_LIVING_AGE_YEARS) {
        return LifeDatesProblem(
            if (birthDate.isNotEmpty()) "birth_date" else "birth_year",
            "This person would be over $MAX_LIVING_AGE_YEARS years old. Mark them as deceased or correct when they were born.",
        )
    }
    // Only for someone marked deceased: a date left on a person marked alive again never blocks an edit.
    if (!deceased || deceasedOn.isEmpty()) return null
    if (deceasedOn > today) return LifeDatesProblem("deceased_on", "Date of passing can't be in the future.")
    // An approximate date of passing is only its year, so it may fall earlier in the birth year.
    val deathYear = deceasedOn.take(4).toInt()
    val beforeBirth = (year != null && deathYear < year) ||
        (birthDate.isNotEmpty() && if (deceasedApproximate) deathYear < birthDate.take(4).toInt() else deceasedOn < birthDate)
    return if (beforeBirth) LifeDatesProblem("deceased_on", "Date of passing can't be before the date of birth.") else null
}

/** True while the form still holds the life dates [member] was stored with. The server accepts those
 *  unchanged, so an impossible date from before it refused them never blocks a rename. Twins: web
 *  EditDetailsDialog.tsx `leaveDates`, iOS UI/LifeDates.swift `lifeDatesUnchanged`. */
internal fun lifeDatesUnchanged(
    member: MemberDto,
    birthDate: String,
    birthYear: String,
    deceased: Boolean,
    deceasedOn: String,
    deceasedApproximate: Boolean,
): Boolean = birthDate == member.birth_date.orEmpty() &&
    birthYear == member.birth_year?.toString().orEmpty() &&
    deceased == member.is_deceased &&
    (!deceased || (deceasedOn == member.deceased_on.orEmpty() && deceasedApproximate == member.deceased_on_approximate))

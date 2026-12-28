package com.dossiermd.ui

import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue

// Twins: web/src/lib/utils.ts ↔ iOS UI/DateFormat.swift.
// Exact display contract: tests/fixtures/account_format_v1.json.
data class AccountFormatPreferences(val country: String? = null, val date_style: String? = null,
    val time_style: String? = null, val timezone: String? = null)
data class DisplayRuntime(val locale: String, val timezone: String)
data class FormatContext(val country: String?, val dateStyle: String, val timeStyle: String,
    val dateOrder: String, val hourCycle: String, val timezone: String)

fun deviceDisplayRuntime() = DisplayRuntime(Locale.getDefault().toLanguageTag(), ZoneId.systemDefault().id)
private fun validZone(value: String?): String? = value?.takeIf { runCatching { ZoneId.of(it) }.isSuccess }
fun resolveFormatContext(prefs: AccountFormatPreferences, runtime: DisplayRuntime): FormatContext {
    val country = prefs.country?.takeIf { it.isNotEmpty() }
    val policy = if (country != null) COUNTRY_FORMATS[country] ?: COUNTRY_FORMATS.getValue("GB") else {
        val locale = runCatching { Locale.Builder().setLanguageTag(runtime.locale).build() }
            .getOrNull()?.takeIf { it.language.isNotBlank() && it.language in Locale.getAvailableLocales().map { l -> l.language } } ?: Locale.UK
        val pattern = java.time.format.DateTimeFormatterBuilder.getLocalizedDateTimePattern(
            FormatStyle.SHORT, null, java.time.chrono.IsoChronology.INSTANCE, locale)
        val order = listOf('d' to pattern.indexOf('d'), 'm' to pattern.indexOf('M'), 'y' to pattern.indexOf('y'))
            .sortedBy { it.second }.map { it.first }.joinToString("").takeIf { it in listOf("dmy", "mdy", "ymd") } ?: "dmy"
        val time = java.time.format.DateTimeFormatterBuilder.getLocalizedDateTimePattern(
            null, FormatStyle.SHORT, java.time.chrono.IsoChronology.INSTANCE, locale)
        order to if (time.contains('h') || time.contains('K')) "h12" else "h24"
    }
    val date = prefs.date_style?.takeIf { it in listOf("dmy", "mdy", "ymd", "long") } ?: "auto"
    val time = prefs.time_style?.takeIf { it in listOf("h12", "h24") } ?: "auto"
    return FormatContext(country, date, time, if (date == "long") "dmy" else if (date == "auto") policy.first else date,
        if (time == "auto") policy.second else time, validZone(prefs.timezone) ?: validZone(runtime.timezone) ?: "UTC")
}

/** Observable, confirmed account state. No unowned device-style persistence. */
object DateFormatPrefs {
    private var preferences = AccountFormatPreferences()
    private var runtime = deviceDisplayRuntime()
    var context by androidx.compose.runtime.mutableStateOf(resolveFormatContext(preferences, runtime))
        private set
    fun apply(prefs: AccountFormatPreferences, displayRuntime: DisplayRuntime = deviceDisplayRuntime()) {
        preferences = prefs; runtime = displayRuntime; context = resolveFormatContext(prefs, displayRuntime)
    }
    fun clear() = apply(AccountFormatPreferences())
    var dateStyle: String
        get() = context.dateStyle
        set(value) { apply(preferences.copy(date_style = value), runtime) }
    var timeStyle: String
        get() = context.timeStyle
        set(value) { apply(preferences.copy(time_style = value), runtime) }
    // Raw account zone remains distinct from the validated display fallback.
    var timeZone: String?
        get() = validZone(preferences.timezone)
        set(value) { apply(preferences.copy(timezone = value), runtime) }
}

/**
 * User temperature-unit preference (account default from /me; mirrors the web
 * `setUserTempUnit`/`tempUnitLabel` in web/src/lib/utils.ts). Cached so the pure helpers
 * read it synchronously during composition.
 */
object TempUnitPrefs {
    // "c" | "f"; anything else normalises to "c".
    var unit: String = "c"
    fun set(raw: String?) {
        unit = if (raw == "f") "f" else "c"
    }
}

/** The user's synced measurement unit system ("metric" | "imperial"). Applied app-wide from
 *  the account's `me.unit_system` on session load — the twin of the web `Me.unit_system`. */
object UnitSystemPrefs {
    var system: String = "metric"
    fun set(raw: String?) {
        system = if (raw == "imperial") "imperial" else "metric"
    }
}

/** The user's temperature unit, "c" | "f". */
fun tempUnit(): String = TempUnitPrefs.unit

/** "°C" | "°F" — the label/unit string used for temperature fields, charts and conversions. */
fun tempUnitLabel(): String = if (TempUnitPrefs.unit == "f") "°F" else "°C"

/** The user's preferred zone for rendering instants (account default), else device-local. */
fun displayZone(context: FormatContext = DateFormatPrefs.context): ZoneId = ZoneId.of(context.timezone)

/** Noon on a civil day in the display zone: the instant of a chart point that stands for a whole
 *  day, so every date formatter names that day. Twins: web `civilNoonIso` (utils.ts) ↔ iOS. */
fun civilNoonIso(day: String, context: FormatContext = DateFormatPrefs.context): String =
    LocalDate.parse(day).atTime(12, 0).atZone(displayZone(context)).toInstant().toString()

/** The instant recorded for a picked date without a time: now when it is the account's today, else
 *  noon of that day in the display zone. Twin: iOS `measuredAtIso`. */
fun measuredAtIso(date: String, nowMs: Long = System.currentTimeMillis()): String =
    if (date == todayAt(nowMs, DateFormatPrefs.context)) Instant.ofEpochMilli(nowMs).toString() else civilNoonIso(date)

/** The day an instant falls on in the zone its time is shown in. Twins: web `isoDateInZone` ↔ iOS `measuredDay`. */
fun accountDay(epochMs: Long): LocalDate = Instant.ofEpochMilli(epochMs).atZone(displayZone()).toLocalDate()

fun todayAt(nowMs: Long, context: FormatContext): String = Instant.ofEpochMilli(nowMs).atZone(displayZone(context)).toLocalDate().toString()

/**
 * "Today" in the ACCOUNT's zone — the twin of web's `today()` in `web/src/lib/utils.ts`.
 *
 * This used to live in `ui/WriteDialogs.kt` as `LocalDate.now().toString()`, i.e. the DEVICE's
 * zone, while `displayZone()` drove every rendered date. Two screens could therefore disagree
 * about what day it is, and — the reason this is a correctness bug rather than a cosmetic one —
 * several sites write the result into a medical record as a calendar day: `night_of` on a sleep
 * entry, `collected_on` on a lab result, `logged_on` on a daily check-in, `started_at` on an
 * episode. A patient in Auckland logging at 09:00 stamped the previous UTC day onto their own
 * record; a traveller's records disagreed with the dates the app then displayed back to them.
 *
 * Deliberately NOT renamed: `today()` is the name the web twin carries, and a second name for one
 * concept is the duplication the canonical-component rule forbids.
 *
 * `Instant.now()` is untouched anywhere — an instant has no zone and needs none. What moves is
 * only the derivation of a CIVIL day or wall-clock time.
 */
fun today(): String = todayAt(System.currentTimeMillis(), DateFormatPrefs.context)

/** [today] as a `LocalDate`, for the call sites that do date arithmetic rather than build a body. */
fun todayDate(): LocalDate = LocalDate.now(displayZone())

/** "HH:MM" now, in the account's zone — the default for a "what time did you take it?" field. A
 *  wire value, so ASCII digits in every locale: formatted in the default one it read "۰۹:۳۰"
 *  (fa-IR), which [isoAtLocal]'s LocalTime.parse rejects — the quick-dose sheet's "Log dose"
 *  crashed on it. Twin: iOS `nowLocalClock`. */
fun nowClock(): String =
    LocalTime.now(displayZone()).let { String.format(Locale.ROOT, "%02d:%02d", it.hour, it.minute) }

/**
 * The instant at which a given local date + "HH:MM" wall-clock time occurred, in the ACCOUNT's
 * zone, as an ISO-8601 instant.
 *
 * This replaces two private copies. The `NotificationsScreen` one was outright wrong: it read
 * `.toInstant(ZoneOffset.UTC)`, so a dose typed as 14:30 in BST was stored as 14:30Z and then
 * rendered back through `fmtInstant`/`displayZone()` as 15:30 — the app changed the time the
 * patient had just entered. The `SupplementsScreen` copy used the device zone, which is right for
 * a user at home and wrong for the same user abroad.
 */
fun isoAtLocal(date: String, time: String): String =
    java.time.LocalDateTime.of(LocalDate.parse(date), LocalTime.parse(time))
        .atZone(displayZone())
        .toInstant()
        .let { DateTimeFormatter.ISO_INSTANT.format(it) }

/** Field order and hour cycle are independent, including Automatic. */
fun dayFirst(context: FormatContext = DateFormatPrefs.context): Boolean = context.dateOrder == "dmy"
private fun dateFormatter(context: FormatContext): DateTimeFormatter = DateTimeFormatter.ofPattern(
    if (context.dateStyle == "long") "d MMM uuuu" else when (context.dateOrder) {
        "mdy" -> "MM/dd/uuuu"
        "ymd" -> "uuuu-MM-dd"
        else -> "dd/MM/uuuu"
    }, Locale.ENGLISH)
private fun timeFormatter(context: FormatContext): DateTimeFormatter =
    DateTimeFormatter.ofPattern(if (context.hourCycle == "h12") "h:mm a" else "HH:mm", Locale.ENGLISH)
internal fun instantMillis(value: String): Long? {
    if (!Regex("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}(?::\\d{2}(?:\\.\\d{1,9})?)?(?:Z|[+-]\\d{2}:\\d{2})").matches(value)) return null
    if (value.take(4).toIntOrNull()?.let { it > 0 } != true) return null
    return runCatching { java.time.OffsetDateTime.parse(value).toInstant().toEpochMilli() }.getOrNull()
}
private fun displayDay(value: String, context: FormatContext): LocalDate? =
    if (Regex("\\d{4}-\\d{2}-\\d{2}").matches(value)) runCatching { LocalDate.parse(value) }.getOrNull()?.takeIf { it.year > 0 }
    else instantMillis(value)?.let { Instant.ofEpochMilli(it).atZone(displayZone(context)).toLocalDate() }

fun fmtDate(dateStr: String?, context: FormatContext = DateFormatPrefs.context): String {
    if (dateStr.isNullOrEmpty()) return ""
    return displayDay(dateStr, context)?.format(dateFormatter(context)) ?: "Date unavailable"
}
private fun shortDate(day: LocalDate, year: Boolean, context: FormatContext): String {
    val pattern = when (context.dateOrder) {
        "mdy" -> if (year) "MMM d, uuuu" else "MMM d"
        "ymd" -> if (year) "uuuu MMM d" else "MMM d"
        else -> if (year) "d MMM uuuu" else "d MMM"
    }
    return day.format(DateTimeFormatter.ofPattern(pattern, Locale.ENGLISH))
}
fun fmtShortDate(dateStr: String?, context: FormatContext = DateFormatPrefs.context): String {
    if (dateStr.isNullOrEmpty()) return ""
    return displayDay(dateStr, context)?.let { shortDate(it, false, context) } ?: "Date unavailable"
}
fun fmtShortDate(millis: Long, context: FormatContext = DateFormatPrefs.context): String =
    shortDate(Instant.ofEpochMilli(millis).atZone(displayZone(context)).toLocalDate(), false, context)
fun fmtInstant(millis: Long, context: FormatContext = DateFormatPrefs.context): String {
    val date = Instant.ofEpochMilli(millis).atZone(displayZone(context))
    return "${date.toLocalDate().format(dateFormatter(context))} ${fmtTime(date.toLocalTime(), context)}"
}
fun fmtDay(millis: Long, context: FormatContext = DateFormatPrefs.context): String =
    Instant.ofEpochMilli(millis).atZone(displayZone(context)).toLocalDate().format(dateFormatter(context))
fun fmtShortDay(millis: Long, nowMs: Long = System.currentTimeMillis(), context: FormatContext = DateFormatPrefs.context): String {
    val zone = displayZone(context)
    val day = Instant.ofEpochMilli(millis).atZone(zone).toLocalDate()
    return shortDate(day, day.year != Instant.ofEpochMilli(nowMs).atZone(zone).year, context)
}
/** [fmtShortDay] for a wire value, as web `formatShortDay(value: string, now)`: a civil
 *  "YYYY-MM-DD" stays that day (never shifted through a zone), an instant is read in the account
 *  zone; anything else is "Date unavailable". */
fun fmtShortDay(value: String, nowMs: Long = System.currentTimeMillis(), context: FormatContext = DateFormatPrefs.context): String {
    val day = displayDay(value, context) ?: return "Date unavailable"
    return shortDate(day, day.year != Instant.ofEpochMilli(nowMs).atZone(displayZone(context)).year, context)
}
fun fmtTime(t: LocalTime, context: FormatContext = DateFormatPrefs.context): String = t.format(timeFormatter(context))
fun fmtTime(hhmm: String, context: FormatContext = DateFormatPrefs.context): String {
    if (hhmm.isEmpty()) return ""
    if (!Regex("\\d{2}:\\d{2}").matches(hhmm)) return "Time unavailable"
    return runCatching { fmtTime(LocalTime.parse(hhmm), context) }.getOrDefault("Time unavailable")
}
fun fmtDateTime(iso: String?, context: FormatContext = DateFormatPrefs.context): String {
    if (iso.isNullOrEmpty()) return ""
    return instantMillis(iso)?.let { fmtInstant(it, context) } ?: "Date unavailable"
}
fun fmtMonthName(month: Int, short: Boolean = true): String =
    java.time.Month.of(month).getDisplayName(if (short) java.time.format.TextStyle.SHORT else java.time.format.TextStyle.FULL, Locale.ENGLISH)
// ISO weekday numbering (Monday = 1). Twin: iOS fmtWeekdayName.
fun fmtWeekdayName(weekday: Int, short: Boolean = true): String =
    if (weekday in 1..7) java.time.DayOfWeek.of(weekday).getDisplayName(if (short) java.time.format.TextStyle.SHORT else java.time.format.TextStyle.FULL, Locale.ENGLISH)
    else "Date unavailable"
fun fmtCalendarHeading(day: String, context: FormatContext = DateFormatPrefs.context): String {
    val date = displayDay(day, context) ?: return "Date unavailable"
    val month = fmtMonthName(date.monthValue, false)
    return if (context.dateOrder == "ymd") "${date.year} $month" else "$month ${date.year}"
}


// Twins: web utils.formatDate({weekday: "long", day: "numeric", month: "long", year?}) ↔ iOS fmtDayHeading.
fun fmtDayHeading(day: String, context: FormatContext = DateFormatPrefs.context, includeYear: Boolean = false): String {
    val date = displayDay(day, context) ?: return "Date unavailable"
    val weekday = fmtWeekdayName(date.dayOfWeek.value, false)
    val month = fmtMonthName(date.monthValue, false)
    val fields = when (context.dateOrder) {
        "dmy" -> "${date.dayOfMonth} $month" + if (includeYear) " ${date.year}" else ""
        "ymd" -> (if (includeYear) "${date.year} " else "") + "$month ${date.dayOfMonth}"
        else -> "$month ${date.dayOfMonth}" + if (includeYear) ", ${date.year}" else ""
    }
    return "$weekday, $fields"
}

// Import-only candidates. Twins: web legacyFormatPreferences.ts ↔ iOS TokenStore.swift.
data class LegacyFormatPreferences(val dateStyle: String, val timeStyle: String)
fun legacyFormatPreferences(date: String?, time: String?): LegacyFormatPreferences? {
    val d = date?.takeIf { it in listOf("dmy", "mdy", "ymd", "long") } ?: "auto"
    val t = time?.takeIf { it in listOf("h12", "h24") } ?: "auto"
    return if (d == "auto" && t == "auto") null else LegacyFormatPreferences(d, t)
}
fun accountFormatPreferences(me: com.dossiermd.data.Me) =
    AccountFormatPreferences(me.country, me.date_style, me.time_style, me.timezone)

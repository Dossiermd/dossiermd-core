package com.dossiermd.ui.design

/**
 * The one place a counted noun agrees with its count — "1 document", "3 documents", never the
 * unpluralised "1 documents" that crept into a handful of hand-built sentences (the
 * same class of bug fixed in `CalendarScreen.kt`'s event count and `SharingScreen.kt`'s
 * revocation-failure count, both inline `if (n == 1) "" else "s"` ternaries).
 *
 * [plural] covers the irregular case ("people", "children", …); regular nouns just take an `s`.
 */
fun plural(n: Int, singular: String, plural: String = "${singular}s"): String =
    "$n " + if (n == 1) singular else plural

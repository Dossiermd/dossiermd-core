package com.dossiermd.ui

import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.ui.design.AddTarget

/** Resolve the same writable person for the sheet label and every member-scoped destination. Only
 *  the chosen one while the login's own person isn't known ([Session.selfUnknown]). */
internal fun quickAddPerson(members: List<MemberDto>, activeId: String?, selfId: String?, selfUnknown: Boolean): MemberDto? {
    val local = members.filter { it.linked_unit_name == null }
    return local.firstOrNull { it.id == activeId } ?: local.firstOrNull { it.id == selfId }
        ?: local.firstOrNull().takeUnless { selfUnknown }
}

/**
 * Everything the "＋" sheet can start, in the drawn order.
 *
 * Frame 42's seven are Reading, Supplement, Food, Workout, Event, Document and **Person**; this
 * build adds Medication and Dose (the regimen pair the owner could not find), Log sleep, Cycle day
 * and Intimacy behind their own flags. A read-only session gets nothing at all — the shell then
 * shows no "＋" rather than a sheet whose every card fails on save.
 *
 * **Every key here must have a consumer** (`ConsumeQuickAdd`, or the Calendar's own
 * `PendingAdd.target` read, or — for intimacy — `QuickAddSheet`'s direct interception). A target
 * whose key nobody reads is a button that navigates and then does nothing, and leaves the key
 * set for the next screen to pick up. `QuickAddTargetRedesignTest` scans for that.
 */
internal fun quickAddTargets(
    session: Session,
    memberId: String?,
    /**
     * Whether the member roster has actually arrived.
     *
     * The two reasons [memberId] can be null are opposites and must not be treated alike. A
     * roster that has not LOADED yet (cold start, or an offline vault with nothing in it) used
     * to give a titled sheet with an empty grid; that case falls back to the signed-in user's
     * own person — `/me` already told us it is a local member of this unit — and then to the
     * un-scoped hub route, each of which carries its own person switcher.
     *
     * A roster that HAS loaded and holds no writable local person is a deliberate "offer
     * nothing": a unit whose whole roster belongs to another account must never be written
     * into, so there is no fallback there and the sheet says it is still resolving people.
     */
    rosterResolved: Boolean = true,
): List<AddTarget> {
    if (!canEdit(session)) return emptyList()
    if (memberId == null && rosterResolved) return emptyList()
    val person = memberId ?: session.selfMemberId
    fun route(scoped: (String) -> String, hub: String) = person?.let(scoped) ?: hub
    val medications = session.flag("medications")
    val supplements = session.flag("supplements")
    return buildList {
        add(
            AddTarget(
                "Reading", "BP, weight, glucose",
                route({ "person/$it/reading" }, Dest.Measurements.route), "measurement",
            ),
        )
        // The Medications screen consumes this the way Supplements consumes "supplement":
        // it opens the add form for the selected person rather than asking who it is for.
        if (medications) add(
            AddTarget(
                "Medication", "Prescribed or over the counter",
                route({ "medications/$it" }, Dest.Medications.route), "medication",
            ),
        )
        // The one the owner reported missing: recording that something already tracked WAS TAKEN,
        // which is a different act from adding it to the regimen. It lands on a regimen screen —
        // medications while that domain is on, supplements otherwise, so it can never open a
        // feature-off page — whose consumer opens the tracked-dose sheet (QuickDoseSheet: both
        // kinds, the person's own items, through that screen's one dose state).
        if (medications || supplements) {
            val kind = if (medications) "medications" else "supplements"
            val hub = if (medications) Dest.Medications.route else Dest.Supplements.route
            add(AddTarget("Dose", "Medication or supplement taken", route({ "$kind/$it" }, hub), "dose"))
        }
        if (supplements) add(
            AddTarget(
                "Supplement", "Vitamins, minerals and other supplements",
                route({ "supplements/$it" }, Dest.Supplements.route), "supplement",
            ),
        )
        if (session.flag("nutrition")) add(
            AddTarget("Food", "Today's diary", route({ "nutrition/$it" }, Dest.Nutrition.route), "food"),
        )
        if (session.flag("exercise")) add(
            AddTarget(
                "Workout", "Strength or cardio",
                route({ "exercise/$it" }, Dest.Exercise.route), "workout",
            ),
        )
        add(AddTarget("Event", "Appointment or reminder", Dest.Calendar.route, "event"))
        if (session.flag("documents")) add(
            AddTarget("Document", "Scan, photo or file", Dest.Documents.route, "document"),
        )
        // The drawings' seventh target, and the only first-level "add a person" a populated
        // household has. Meaningless in a one-seat unit, where People is "My profile" and the
        // tree is not a destination at all — so it is offered only where relating someone to
        // someone else is a thing that can happen.
        if (!soloMembers(session.usage)) {
            add(AddTarget("Person", "By relation to someone", "family-tree", "person"))
        }
        if (session.flag("sleep")) add(
            AddTarget("Log sleep", "Last night's rest", route({ "sleep/$it" }, Dest.Sleep.route), "sleep"),
        )
        // The selected person's day editor (the Cycle screen consumes "cycle"). Unlike Intimacy
        // below it follows the sheet's person, so it is also how another adult's day — intimacy
        // included — is logged. Offered for everyone, as the Cycle screen itself is (2026-10-09).
        if (session.flag("cycle")) add(
            AddTarget("Cycle day", "Period, symptoms, intimacy", route({ "cycle/$it" }, Dest.Cycle.route), "cycle"),
        )
        // Intimacy is always the CALLER'S OWN log, whoever the sheet is currently "for": the
        // baseline passed `selfId` and the web twin mounts LogIntimacyDialog against `self`.
        // With a child selected the sheet reads "For Theo", so a card that wrote sexual
        // activity against that child would be a data-integrity bug, not a convenience. A unit
        // with no personal record to write into is offered nothing.
        val selfId = session.selfMemberId
        if (selfId != null && session.flag("intimacy_log")) {
            add(AddTarget("Intimacy", "Protected or not", "person/$selfId", "intimacy"))
        }
    }
}

/** Keys the add sheet offers that are not a LOG: they file something or relate someone. */
private val NOT_QUICK_LOGS = setOf("person", "document", "event", "intimacy")

/**
 * What Today's Quick log may offer: one reading tile per pinned metric (it opens the reading page on that
 * metric), then the add sheet's own logs. One concept: a tile IS an [AddTarget] and taps like one.
 */
internal fun quickLogCandidates(
    targets: List<AddTarget>,
    pinnedMetricKeys: List<String>,
    memberId: String?,
): List<AddTarget> {
    val readings = if (memberId == null) emptyList() else pinnedMetricKeys.distinct().map { key ->
        AddTarget(seriesLabel(key), "Log a reading", "person/$memberId/reading?metric=${android.net.Uri.encode(key)}", "reading:$key")
    }
    return readings + targets.filterNot { it.key in NOT_QUICK_LOGS }
}

/**
 * The [PendingAdd] key a pick should leave behind, or null. The reading page IS the form, so it needs no key —
 * and a `reading:{metric}` key has no consumer at all; leaving either set would open a form on whichever screen
 * next consumes it.
 */
internal fun pendingAddKeyFor(route: String, key: String): String? = when {
    key.startsWith("reading:") -> null
    key == "measurement" && route.substringBefore('?').endsWith("/reading") -> null
    else -> key
}

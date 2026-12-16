package com.dossiermd.ui

import com.dossiermd.data.EventOut

// Twin: ios/DossierMD/UI/CalendarOrdering.swift. Untimed events follow timed events;
// the id makes equal times deterministic. Month's same-day occurrences use just this order.
internal val eventTimeOrder = compareBy<EventOut>(
    { it.scheduled_time?.takeIf(String::isNotBlank) ?: "99:99" }, { it.id },
)

// Agenda spans different dates, unlike Month's Today panel: compare dates before the same clocks.
internal val eventChronologicalOrder = compareBy<EventOut> { it.scheduled_for }.then(eventTimeOrder)

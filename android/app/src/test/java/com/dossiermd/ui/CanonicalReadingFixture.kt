package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut

/** Truthful server-read metadata for existing consumer fixtures. Not used for old-vault cases. */
internal fun canonicalReadingFixture(m: MeasurementOut): MeasurementOut {
    val d=metricDefinition(m.metric_type)
    val value=metricValueOrNull(m.metric_type,m.value,m.unit,d?.canonical_unit ?: m.unit)
    val value2=m.value2?.let { metricValueOrNull(m.metric_type,it,m.unit,d?.canonical_unit ?: m.unit) }
    return m.copy(canonical_value=if(d == null) null else value,canonical_value2=if(d == null) null else value2,
        canonical_unit=d?.canonical_unit,canonical_status=if(m.metric_type == "other") "custom" else if(value == null || (m.value2 != null && value2 == null)) "unconvertible" else "ready",canonical_version=1)
}

/** Opt-in GET fixture hydration, mirroring the server's checked read boundary.
 * Never used globally by FakeApi: old-vault, receipt and explicit invalid-metadata tests keep
 * their original payloads. Any explicit canonical field (including null) preserves the row.
 * The existing UI assertions remain the independent numerical oracle. */
internal fun canonicalReadingsJson(json: String): String {
    val gson = com.google.gson.GsonBuilder().serializeNulls().create()
    fun hydrate(element: com.google.gson.JsonElement): com.google.gson.JsonElement {
        if (!element.isJsonObject) return element
        val row = element.asJsonObject
        if (!row.has("metric_type") || !row.has("value") ||
            listOf("canonical_value", "canonical_value2", "canonical_unit", "canonical_status", "canonical_version").any(row::has)) return element
        if (!row.has("source")) row.addProperty("source", "manual")
        return gson.toJsonTree(canonicalReadingFixture(gson.fromJson(row, MeasurementOut::class.java)))
    }
    val parsed = com.google.gson.JsonParser.parseString(json)
    return if (parsed.isJsonArray) com.google.gson.JsonArray().apply {
        parsed.asJsonArray.forEach { add(hydrate(it)) }
    }.toString() else hydrate(parsed).toString()
}

package com.dossiermd.data

import com.google.gson.*
import com.google.gson.stream.JsonReader
import com.google.gson.stream.JsonToken
import java.io.StringReader

/** Twins: web/src/lib/recordComparison.ts, app/services/record_explanations/comparison.py,
 * iOS Data/RecordComparison.swift. Compare selected literal evidence, never inferred meaning. */
internal fun strictExplanationJson(text: String): JsonElement {
    val reader = JsonReader(StringReader(text)).apply { strictness = Strictness.STRICT }
    val value = JsonParser.parseReader(reader)
    require(reader.peek() == JsonToken.END_DOCUMENT) { "Trailing evidence JSON" }
    return value
}
internal fun explanationJsonValue(value: JsonElement): Any? = when {
    value.isJsonNull -> null
    value.isJsonArray -> value.asJsonArray.map(::explanationJsonValue)
    value.isJsonObject -> value.asJsonObject.entrySet().associate { it.key to explanationJsonValue(it.value) }
    value.asJsonPrimitive.isBoolean -> value.asBoolean
    value.asJsonPrimitive.isNumber -> value.asDouble
    else -> value.asString
}
internal fun typedExplanationEqual(a: Any?, b: Any?): Boolean = when {
    a is Number || b is Number -> a is Number && b is Number && a.toDouble().isFinite() && b.toDouble().isFinite() && a.toDouble() == b.toDouble()
    a == null || b == null -> a == null && b == null
    a is List<*> || b is List<*> -> a is List<*> && b is List<*> && a.size == b.size && a.indices.all { typedExplanationEqual(a[it], b[it]) }
    a is Map<*, *> || b is Map<*, *> -> a is Map<*, *> && b is Map<*, *> && a.keys == b.keys && a.keys.all { typedExplanationEqual(a[it], b[it]) }
    else -> a == b
}
private fun truthy(value: Any?): Boolean = when (value) {
    null, false, "" -> false
    is Number -> value.toDouble() != 0.0
    is List<*> -> value.isNotEmpty()
    is Map<*, *> -> value.isNotEmpty()
    else -> true
}
private fun unsafePrecision(value: Any?): Boolean = when (value) {
    is Number -> kotlin.math.abs(value.toDouble()) > 9007199254740991.0
    is List<*> -> value.any(::unsafePrecision)
    is Map<*, *> -> value.values.any(::unsafePrecision)
    else -> false
}
private fun fields(source: SourceSnapshot) = source.blocks.groupBy { it.field_path.orEmpty() }
private fun canonicalValue(source: SourceSnapshot, path: String): Any? {
    val parts = path.trim('/').split('/')
    val value = source.canonical[parts[0]]
    return if (parts.size == 2 && value is List<*> && parts[1].matches(Regex("[0-9]+"))) value.getOrNull(parts[1].toIntOrNull() ?: -1) else value
}
private fun selectedValue(source: SourceSnapshot, path: String, blocks: List<EvidenceBlock>): Any? {
    val value = canonicalValue(source, path)
    val text = blocks.joinToString("") { it.text }
    val prefix = "${path.trim('/').split('/')[0]}: "
    if (!text.startsWith(prefix)) return null
    val literal = text.removePrefix(prefix)
    if (value is String) return value.takeIf { it == literal }
    return runCatching { value.takeIf { typedExplanationEqual(explanationJsonValue(strictExplanationJson(literal)), value) } }.getOrNull()
}
private fun identity(source: SourceSnapshot): List<Any?>? {
    val fields = fields(source)
    fun value(key: String) = selectedValue(source, "/$key", fields["/$key"].orEmpty())
    if (source.source.kind == SourceKind.record) {
        val code = value("code"); val system = value("code_system")
        if (truthy(code) || truthy(system)) return if (truthy(code) && truthy(system)) listOf(system, code) else null
        val title = value("title")
        return if (title is String && title.isNotBlank()) listOf(title) else null
    }
    val name = value("name"); val kind = value("kind")
    return if (name is String && name.isNotBlank() && truthy(kind)) listOf(kind, name, value("unii_code"), value("form"), value("route")) else null
}
private val codePointOrder = Comparator<String> { a, b ->
    val aa = a.codePoints().toArray(); val bb = b.codePoints().toArray()
    val different = (0 until minOf(aa.size, bb.size)).firstOrNull { aa[it] != bb[it] }
    if (different == null) aa.size.compareTo(bb.size) else aa[different].compareTo(bb[different])
}
private val omittedComparisonFields = setOf("id", "member_id", "created_at", "updated_at", "document_id", "collection_id", "exclude_from_processing", "excluded_from_processing", "content_version", "occurred_on", "occurred_on_approximate", "collected_on", "started_on", "record_type", "code_system", "code", "kind", "date_precision", "occurred_year")

fun buildRecordComparison(sources: List<SourceSnapshot>): RecordComparison {
    require(sources.size == 2 && sources.all { it.blocks.isNotEmpty() })
    val right = sources[0]; val left = sources[1]
    require(right.family_id == left.family_id && right.member_id == left.member_id && right.source != left.source)
    val typeField = when (right.source.kind) { SourceKind.document -> "document_type"; SourceKind.lab_panel -> "panel_type"; else -> null }
    val limitation = when {
        right.source.kind != left.source.kind || right.record_type != left.record_type || (typeField != null && !typedExplanationEqual(right.canonical[typeField], left.canonical[typeField])) -> ComparisonReason.incompatible_sources
        left.occurred_on.isNullOrEmpty() || right.occurred_on.isNullOrEmpty() || sources.any { truthy(it.canonical["occurred_on_approximate"]) } -> ComparisonReason.chronology_unknown
        left.occurred_on == right.occurred_on -> ComparisonReason.chronology_equal
        left.occurred_on > right.occurred_on -> ComparisonReason.chronology_reversed
        sources.any { it.coverage.completeness != SourceCoverageCompleteness.complete || it.coverage.text_truncated || it.coverage.scope == SourceCoverageScope.selected_passages } -> ComparisonReason.partial_coverage
        sources.any { source -> fields(source).keys.any { unsafePrecision(canonicalValue(source, it)) } } -> ComparisonReason.unsupported_numeric_precision
        right.source.kind in listOf(SourceKind.record, SourceKind.supplement) && (identity(right) == null || !typedExplanationEqual(identity(right), identity(left))) -> ComparisonReason.identity_not_established
        else -> null
    }
    fun item(label: String, l: List<EvidenceBlock>, r: List<EvidenceBlock>, lv: Any? = null, rv: Any? = null, supplied: ComparisonReason? = null, text: Boolean = false): ComparisonItem {
        val reason = limitation ?: supplied ?: if (l.isEmpty() || r.isEmpty() || lv == null || rv == null) ComparisonReason.not_recorded_in_selection else null
        val shortened = String(label.codePoints().limit(200).toArray(), 0, minOf(200, label.codePointCount(0, label.length))).ifEmpty { "Recorded field" }
        return ComparisonItem(shortened, if (reason != null) ComparisonItemStatus.cannot_compare else if (typedExplanationEqual(lv, rv)) ComparisonItemStatus.same else ComparisonItemStatus.changed, reason ?: if (text) ComparisonReason.text_only else null, l.map { it.id }, r.map { it.id })
    }
    fun result(items: List<ComparisonItem>) = RecordComparison(items = items)
    if (limitation != null) return result(listOf(item("Selected records", left.blocks, right.blocks)))
    if (right.source.kind == SourceKind.document) return result(listOf(item("Selected text", left.blocks, right.blocks, left.blocks.joinToString("") { it.text }, right.blocks.joinToString("") { it.text }, text = true)))
    if (right.source.kind == SourceKind.lab_panel) {
        fun labs(source: SourceSnapshot): Map<String, List<Pair<Any?, List<EvidenceBlock>>>> = fields(source).filterKeys { it.startsWith("/results/") }.map { (path, blocks) -> selectedValue(source, path, blocks) to blocks }.groupBy { (value, _) -> ((value as? Map<*, *>)?.get("analyte") as? String)?.takeIf { it.isNotEmpty() } ?: "Recorded test" }
        val ll = labs(left); val rr = labs(right)
        val items = (ll.keys + rr.keys).sortedWith(codePointOrder).map { name ->
            val lm = ll[name].orEmpty(); val rm = rr[name].orEmpty()
            val lv = lm.firstOrNull()?.first as? Map<*, *>; val rv = rm.firstOrNull()?.first as? Map<*, *>
            val reason = when {
                lm.size > 1 || rm.size > 1 -> ComparisonReason.ambiguous_match
                lv == null || rv == null -> ComparisonReason.not_recorded_in_selection
                !typedExplanationEqual(lv["unit"], rv["unit"]) -> ComparisonReason.incompatible_units
                listOf(lv, rv).any { it["value"] == null && it["value_text"] == null } -> ComparisonReason.not_recorded_in_selection
                !typedExplanationEqual(lv["analyte"], rv["analyte"]) -> ComparisonReason.identity_not_established
                else -> null
            }
            item(name, lm.flatMap { it.second }, rm.flatMap { it.second }, lv?.filterKeys { it != "id" }, rv?.filterKeys { it != "id" }, reason)
        }
        return result(items.ifEmpty { listOf(item("Selected tests", left.blocks, right.blocks)) })
    }
    val lf = fields(left); val rf = fields(right)
    val items = (lf.keys + rf.keys).sortedWith(codePointOrder).mapNotNull { path ->
        val name = path.trimStart('/').split('/')[0]
        if (name in omittedComparisonFields) return@mapNotNull null
        val lb = lf[path].orEmpty(); val rb = rf[path].orEmpty()
        val lv = selectedValue(left, path, lb); val rv = selectedValue(right, path, rb)
        val reason = when {
            name == "dose" && !typedExplanationEqual(left.canonical["dose_unit"], right.canonical["dose_unit"]) -> ComparisonReason.incompatible_units
            name == "details" && lv is Map<*, *> && rv is Map<*, *> && (lv.keys + rv.keys).any { it is String && it.endsWith("unit") && !typedExplanationEqual(lv[it], rv[it]) } -> ComparisonReason.incompatible_units
            else -> null
        }
        val words = name.replace('_', ' ').lowercase(java.util.Locale.ROOT).replaceFirstChar { it.uppercase() }
        item(words, lb, rb, lv, rv, reason, name in listOf("body", "notes"))
    }
    return result(items.ifEmpty { listOf(item("Selected fields", left.blocks, right.blocks)) })
}

fun recordComparisonMatches(sources: List<SourceSnapshot>, comparison: RecordComparison): Boolean = runCatching { buildRecordComparison(sources) == comparison }.getOrDefault(false)

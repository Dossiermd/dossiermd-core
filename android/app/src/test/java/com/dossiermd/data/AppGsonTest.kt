package com.dossiermd.data

import com.google.gson.Gson
import com.google.gson.JsonParseException
import com.google.gson.TypeAdapter
import com.google.gson.TypeAdapterFactory
import com.google.gson.annotations.JsonAdapter
import com.google.gson.annotations.SerializedName
import com.google.gson.reflect.TypeToken
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test

class AppGsonTest {
    private data class Row(
        val id: String,
        val name: String? = "unnamed",
        val inherited_private: Boolean = true,
        val tags: List<String> = listOf("a"),
        @SerializedName("wire_name") val renamed: Int = 7,
        @Transient val local: String = "local",
    )

    private data class NoDefaults(val id: String, val note: String?)

    private data class Refusing(val value: String) {
        init { require(value.isNotEmpty()) }
    }

    // More than 32 parameters take a second mask.
    private data class Wide(
        val a0: Int = 0, val a1: Int = 1, val a2: Int = 2, val a3: Int = 3, val a4: Int = 4, val a5: Int = 5,
        val a6: Int = 6, val a7: Int = 7, val a8: Int = 8, val a9: Int = 9, val a10: Int = 10, val a11: Int = 11,
        val a12: Int = 12, val a13: Int = 13, val a14: Int = 14, val a15: Int = 15, val a16: Int = 16,
        val a17: Int = 17, val a18: Int = 18, val a19: Int = 19, val a20: Int = 20, val a21: Int = 21,
        val a22: Int = 22, val a23: Int = 23, val a24: Int = 24, val a25: Int = 25, val a26: Int = 26,
        val a27: Int = 27, val a28: Int = 28, val a29: Int = 29, val a30: Int = 30, val a31: Int = 31,
        val a32: String = "x", val a33: Long = 33L,
    )

    // Reads through Gson's own reflection, as the API models with an adapter of their own do.
    @JsonAdapter(OwnReader::class)
    private data class Own(val id: String)

    private class OwnReader : TypeAdapterFactory {
        override fun <T> create(gson: Gson, type: TypeToken<T>): TypeAdapter<T> = gson.getDelegateAdapter(this, type)
    }

    private inline fun <reified T> read(json: String): T = AppGson.fromJson(json, T::class.java)

    @Test
    fun a_field_the_answer_leaves_out_takes_its_declared_default() {
        assertEquals(Row("1"), read<Row>("""{"id":"1"}"""))
    }

    @Test
    fun a_null_where_kotlin_allows_none_takes_the_default_too() {
        assertEquals(Row("1"), read<Row>("""{"id":"1","tags":null,"inherited_private":null,"wire_name":null}"""))
    }

    @Test
    fun a_null_the_property_allows_stays_null() {
        assertNull(read<Row>("""{"id":"1","name":null}""").name)
        assertNull(read<NoDefaults>("""{"id":"1"}""").note)
    }

    @Test
    fun a_required_field_that_is_missing_is_refused_by_name() {
        for (json in listOf("""{"note":"x"}""", """{"id":null}""")) {
            val refused = assertThrows(JsonParseException::class.java) { read<NoDefaults>(json) }
            assertEquals("NoDefaults.id is missing", refused.message)
        }
        assertThrows(JsonParseException::class.java) { read<Array<Row>>("""[{"id":"1"},{}]""") }
    }

    @Test
    fun values_wire_names_and_unknown_fields_are_read() {
        val row = read<Row>("""{"id":"1","name":"n","inherited_private":false,"tags":[],"wire_name":3,"local":"x","new":{"a":[1]}}""")
        assertEquals(Row("1", "n", false, emptyList(), 3), row)
        assertEquals(row, read<Row>(AppGson.toJson(row)))
    }

    @Test
    fun a_class_with_more_than_32_fields_is_read() {
        assertEquals(Wide(), read<Wide>("{}"))
        assertEquals(Wide(a0 = 5, a31 = 6, a32 = "y"), read<Wide>("""{"a0":5,"a31":6,"a32":"y"}"""))
    }

    @Test
    fun a_class_with_its_own_reader_is_checked_as_well() {
        assertEquals(Own("1"), read<Own>("""{"id":"1"}"""))
        assertThrows(JsonParseException::class.java) { read<Own>("{}") }
    }

    @Test
    fun bad_json_is_a_parse_failure() {
        for (json in listOf("[]", """{"id":{}}""", "\"x\"")) {
            assertThrows(JsonParseException::class.java) { read<Row>(json) }
        }
        assertThrows(JsonParseException::class.java) { read<Refusing>("""{"value":""}""") }
        assertNull(read<Row?>("null"))
    }

    @Test
    fun an_api_model_keeps_the_defaults_it_declares() {
        val refused = assertThrows(JsonParseException::class.java) { read<MemberDto>("{}") }
        assertEquals("MemberDto.id is missing", refused.message)
    }

    @Test
    fun a_profile_without_its_families_is_refused_not_read_as_having_none() {
        val me = """{"id":"u","email":"a@example.com","display_name":"A"}"""
        assertEquals("Me.units is missing", assertThrows(JsonParseException::class.java) { read<Me>(me) }.message)
    }

    @Test
    fun a_class_with_its_own_reader_still_gets_its_defaults() {
        assertEquals("bearer", read<TokenPair>("""{"access_token":"a","refresh_token":"r"}""").token_type)
        assertEquals("bearer", read<LoginResult>("""{"totp_required":true,"token_type":null}""").token_type)
    }

    @Test
    fun a_missing_lab_flag_or_reading_source_is_unknown_never_a_reassuring_value() {
        assertEquals("indeterminate", read<LabResultOut>("""{"id":"r","analyte":"potassium","value":6.9}""").flag)
        assertEquals("", read<MeasurementOut>(
            """{"id":"m","member_id":"p","metric_type":"heart_rate","measured_at":"2026-12-01T08:00:00Z","value":60}""").source)
        assertThrows(JsonParseException::class.java) {
            read<LatestReadingOut>("""{"id":"m","measured_at":"2026-12-01T08:00:00Z"}""")
        }
    }
}

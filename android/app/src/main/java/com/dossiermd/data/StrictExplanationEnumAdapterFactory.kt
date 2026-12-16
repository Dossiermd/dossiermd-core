package com.dossiermd.data

import com.google.gson.*
import com.google.gson.reflect.TypeToken
import com.google.gson.stream.JsonReader
import com.google.gson.stream.JsonWriter

/** Closed explanation vocabularies must reject an unknown value, never silently decode null. */
class StrictExplanationEnumAdapterFactory : TypeAdapterFactory {
    override fun <T> create(gson: Gson, type: TypeToken<T>): TypeAdapter<T> {
        val values = requireNotNull(type.rawType.enumConstants)
        return object : TypeAdapter<T>() {
            override fun write(out: JsonWriter, value: T) { out.value((value as Enum<*>).name) }
            @Suppress("UNCHECKED_CAST")
            override fun read(input: JsonReader): T {
                val value = input.nextString()
                return (values.firstOrNull { (it as Enum<*>).name == value }
                    ?: throw JsonSyntaxException("Unknown explanation enum")) as T
            }
        }
    }
}

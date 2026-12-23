package com.dossiermd.data

import com.google.gson.Gson
import com.google.gson.GsonBuilder
import com.google.gson.JsonParseException
import com.google.gson.JsonSyntaxException
import com.google.gson.TypeAdapter
import com.google.gson.TypeAdapterFactory
import com.google.gson.annotations.JsonAdapter
import com.google.gson.annotations.SerializedName
import com.google.gson.reflect.TypeToken
import com.google.gson.stream.JsonReader
import com.google.gson.stream.JsonToken
import com.google.gson.stream.JsonWriter
import java.lang.reflect.Field
import java.lang.reflect.InvocationTargetException
import java.lang.reflect.Modifier
import kotlin.metadata.KmClass
import kotlin.metadata.declaresDefaultValue
import kotlin.metadata.isData
import kotlin.metadata.isNullable
import kotlin.metadata.isSecondary
import kotlin.metadata.jvm.KotlinClassMetadata

/**
 * The one [Gson] of the app; `scripts/check_kotlin_sources.py` refuses a bare one. Gson knows
 * nothing of Kotlin: it builds an object without its constructor, so a field the JSON left out
 * was null in a non-null property, or false where the class declares `= true`.
 */
val AppGson: Gson = GsonBuilder().registerTypeAdapterFactory(KotlinDataAdapterFactory()).create()

/**
 * Reads our data classes through their primary constructor. A property that is missing, or null
 * where Kotlin allows no null, takes its declared default; without one the JSON is refused with a
 * [JsonParseException] here, never by a crash in a screen. Writing stays Gson's own.
 */
internal class KotlinDataAdapterFactory : TypeAdapterFactory {
    override fun <T> create(gson: Gson, type: TypeToken<T>): TypeAdapter<T>? {
        val raw = type.rawType
        if (!raw.name.startsWith("com.dossiermd.")) return null
        val metadata = raw.getAnnotation(Metadata::class.java) ?: return null
        val kotlinClass = (KotlinClassMetadata.readLenient(metadata) as? KotlinClassMetadata.Class)?.kmClass
        if (kotlinClass?.isData != true || kotlinClass.typeParameters.isNotEmpty()) return null
        val delegate = gson.getDelegateAdapter(this, type)
        val properties = properties(raw, kotlinClass)
        val builder = Builder(raw, properties)
        // A class with an adapter of its own is read by it; only its answer is checked.
        if (raw.isAnnotationPresent(JsonAdapter::class.java)) return Checked(properties, builder, delegate)
        return Constructed(gson, properties, builder, delegate)
    }

    private class Property(val field: Field, val nullable: Boolean, val hasDefault: Boolean)

    private fun properties(raw: Class<*>, kotlinClass: KmClass): List<Property> =
        kotlinClass.constructors.first { !it.isSecondary }.valueParameters.map {
            val field = raw.getDeclaredField(it.name).apply { isAccessible = true }
            Property(field, it.type.isNullable, it.declaresDefaultValue)
        }

    /** Calls the primary constructor, with the declared default for each value that needs one. */
    private class Builder(private val raw: Class<*>, private val properties: List<Property>) {
        // With any default, Kotlin compiles a second constructor that also takes one bit per
        // parameter ("use its default"), 32 to an Int, and a marker that is always null.
        private val masks = if (properties.any { it.hasDefault }) (properties.size + 31) / 32 else 0
        private val constructor = raw.getDeclaredConstructor(
            *properties.map { it.field.type }.toTypedArray(),
            *(if (masks == 0) emptyArray() else Array<Class<*>>(masks) { Int::class.java } + DEFAULT_MARKER),
        ).apply { isAccessible = true }

        /** [present] tells a null that was sent from a field that was left out. */
        fun build(values: Array<Any?>, present: (Int) -> Boolean): Any {
            val mask = IntArray(masks)
            properties.forEachIndexed { i, property ->
                if (values[i] != null || (property.nullable && (present(i) || !property.hasDefault))) return@forEachIndexed
                if (!property.hasDefault) java.io.File("build/reports/gsonmiss.txt").apply { parentFile.mkdirs() }.appendText("GSONMISS ${raw.simpleName}.${property.field.name}\n") // TEMP
                if (!property.hasDefault) throw JsonParseException("${raw.simpleName}.${property.field.name} is missing")
                mask[i / 32] = mask[i / 32] or (1 shl (i % 32))
                // Ignored by the constructor, but a primitive parameter takes no null.
                values[i] = java.lang.reflect.Array.get(java.lang.reflect.Array.newInstance(property.field.type, 1), 0)
            }
            return try {
                if (masks == 0) constructor.newInstance(*values)
                else constructor.newInstance(*values, *mask.toTypedArray(), null)
            } catch (e: InvocationTargetException) {
                throw JsonParseException("${raw.simpleName} could not be built", e.targetException)
            }
        }
    }

    private class Checked<T>(
        private val properties: List<Property>,
        private val builder: Builder,
        private val delegate: TypeAdapter<T>,
    ) : TypeAdapter<T>() {
        override fun write(out: JsonWriter, value: T) = delegate.write(out, value)

        @Suppress("UNCHECKED_CAST")
        override fun read(input: JsonReader): T {
            val value = delegate.read(input) ?: return null as T
            val values = Array(properties.size) { properties[it].field.get(value) }
            if (properties.indices.none { values[it] == null && !properties[it].nullable }) return value
            return builder.build(values) { true } as T
        }
    }

    private class Constructed<T>(
        gson: Gson,
        private val properties: List<Property>,
        private val builder: Builder,
        private val delegate: TypeAdapter<T>,
    ) : TypeAdapter<T>() {
        private val indexes = properties.withIndex()
            .filter { !Modifier.isTransient(it.value.field.modifiers) }
            .associate { (i, p) -> (p.field.getAnnotation(SerializedName::class.java)?.value ?: p.field.name) to i }
        private val adapters = properties.map { gson.getAdapter(TypeToken.get(it.field.genericType)) }

        override fun write(out: JsonWriter, value: T) = delegate.write(out, value)

        @Suppress("UNCHECKED_CAST")
        override fun read(input: JsonReader): T {
            if (input.peek() == JsonToken.NULL) {
                input.nextNull()
                return null as T
            }
            val values = arrayOfNulls<Any?>(properties.size)
            val present = BooleanArray(properties.size)
            try {
                input.beginObject()
                while (input.hasNext()) {
                    val i = indexes[input.nextName()]
                    if (i == null) {
                        input.skipValue()
                    } else {
                        values[i] = adapters[i].read(input)
                        present[i] = true
                    }
                }
                input.endObject()
            } catch (e: IllegalStateException) {
                throw JsonSyntaxException(e)
            }
            return builder.build(values) { present[it] } as T
        }
    }

    private companion object {
        val DEFAULT_MARKER: Class<*> = Class.forName("kotlin.jvm.internal.DefaultConstructorMarker")
    }
}

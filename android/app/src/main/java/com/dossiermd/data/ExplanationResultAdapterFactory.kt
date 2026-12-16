package com.dossiermd.data

import com.google.gson.*
import com.google.gson.reflect.TypeToken
import com.google.gson.stream.JsonReader
import com.google.gson.stream.JsonWriter

/** Gson bypasses Kotlin constructor defaults when decoding existing encrypted artifacts. */
class ExplanationResultAdapterFactory : TypeAdapterFactory {
    override fun <T> create(gson: Gson, type: TypeToken<T>): TypeAdapter<T> {
        val delegate = gson.getDelegateAdapter(this, type)
        val treeAdapter = gson.getAdapter(JsonElement::class.java)
        return object : TypeAdapter<T>() {
            override fun write(out: JsonWriter, value: T) = delegate.write(out, value)
            override fun read(input: JsonReader): T {
                val tree = treeAdapter.read(input)
                if (!tree.isJsonObject) throw JsonSyntaxException("Invalid explanation result")
                val result = tree.asJsonObject
                if (!result.has("saved_question_indices")) result.add("saved_question_indices", JsonArray())
                if (!result.get("saved_question_indices").isJsonArray) throw JsonSyntaxException("Invalid saved question indices")
                val indices = result.getAsJsonArray("saved_question_indices")
                if (indices.any { !it.isJsonPrimitive || !it.asJsonPrimitive.isNumber || !it.toString().matches(Regex("0|[1-9][0-9]*")) }) throw JsonSyntaxException("Invalid saved question indices")
                val decoded = delegate.fromJsonTree(result)
                if (!com.dossiermd.data.offline.validExplanationResult(decoded as ExplanationResult)) throw JsonSyntaxException("Invalid explanation result")
                return decoded
            }
        }
    }
}

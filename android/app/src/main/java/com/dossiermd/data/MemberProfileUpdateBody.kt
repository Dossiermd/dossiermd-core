package com.dossiermd.data

import com.google.gson.Gson
import com.google.gson.JsonNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody

/** Edit-profile precision change only; never globally serialize unrelated optional nulls.
 * Twin: iOS Data/MemberProfileUpdateBody.swift; web EditDetailsDialog sends explicit null.
 */
internal fun FamilyMemberCreate.toMemberProfileUpdateBody(previousBirthDate: String?): RequestBody {
    val json = Gson().toJsonTree(this).asJsonObject
    if (!previousBirthDate.isNullOrBlank() && birth_date == null) {
        json.add("birth_date", JsonNull.INSTANCE)
    }
    // Bypass Retrofit's Gson reserialization, which otherwise drops explicit JsonNull values.
    return json.toString().toRequestBody("application/json; charset=utf-8".toMediaType())
}

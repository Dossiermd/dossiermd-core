package com.dossiermd.ui

import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.RecordOut
import com.google.gson.Gson

internal fun hubFixture(record: RecordOut): HubSummaryOut = HubSummaryOut(
    id = record.id, member_id = record.member_id, record_id = record.id, title = record.title, inherited_private = record.exclude_from_processing,
)

internal fun FakeApi.onHubRecordsJson(json: String, bodyDelayMs: Long = 0): FakeApi {
    val records = Gson().fromJson(json, Array<RecordOut>::class.java).toList()
    on("families/$FAMILY_ID/records", json, bodyDelayMs = bodyDelayMs)
    on("families/$FAMILY_ID/members", "[{\"id\":\"mem-1\",\"display_name\":\"Maya Ellison\",\"is_self\":true}]")
    on("families/$FAMILY_ID/members/mem-1/hubs", Gson().toJson(records.map(::hubFixture)), bodyDelayMs = bodyDelayMs)
    return this
}

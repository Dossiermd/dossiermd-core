package com.dossiermd.ui

import java.time.LocalDate

/** Same exact roster/history contract as RegimenRedesignScreenshotTest, now in the real shell. */
internal fun FakeApi.withMedicationIntegrationFixture(day: LocalDate): FakeApi = apply {
        on("families/$FAMILY_ID/members", """[
          {"id":"mem-1","display_name":"Maya Ellison","is_self":true},
          {"id":"mem-2","display_name":"Robert Ellison"},
          {"id":"linked","display_name":"Linked person","linked_unit_name":"Other account"}]""")
        onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "medication"), """[
          {"id":"lisinopril","member_id":"mem-2","kind":"medication","active":true,"name":"Lisinopril","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","intake_timing":"with_food","reminder_times":["08:00"]},
          {"id":"metformin","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","dose":500,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-08-01","timing":"evening","reminder_times":["08:00","18:00"]},
          {"id":"private","member_id":"mem-2","kind":"medication","active":true,"name":"Private regimen","frequency":"daily","target_per_day":1,"exclude_from_processing":true},
          {"id":"linkedmed","member_id":"linked","kind":"medication","active":true,"name":"Linked regimen","frequency":"daily","target_per_day":1},
          {"id":"stopped","member_id":"mem-1","kind":"medication","active":false,"name":"Finished antibiotic","frequency":"daily","ended_on":"2026-08-31"}]""")
        onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "supplement"), """[
          {"id":"vitd","member_id":"mem-1","kind":"supplement","active":true,"name":"Vitamin D3","dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","intake_timing":"with_food","reminder_times":["08:30"]},
          {"id":"magnesium","member_id":"mem-1","kind":"supplement","active":true,"name":"Magnesium glycinate","dose":200,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"bedtime","reminder_times":["22:00"]},
          {"id":"prn","member_id":"mem-1","kind":"supplement","active":true,"name":"Creatine","dose":5,"dose_unit":"g","frequency":"as_needed","target_per_day":null}]""")
        val historical = (0 until 49).flatMap { n -> listOf("lisinopril","metformin","vitd").map { id ->
            """{"id":"$id-$n","supplement_id":"$id","member_id":"mem-1","taken_on":"${day.minusDays(n.toLong())}","taken_at":"${day.minusDays(n.toLong())}T08:30:00Z"}"""
        } }
        on("families/$FAMILY_ID/supplement-intakes", "[${historical.joinToString(",")}]")
        onQuery("families/$FAMILY_ID/supplement-intakes", mapOf("start" to day.toString(), "end" to day.toString()),
            "[${historical.take(3).joinToString(",")}]")
        on("families/$FAMILY_ID/supplements/metformin/log",
            """{"id":"new","supplement_id":"metformin","member_id":"mem-1","taken_on":"2026-09-07"}""")
        // The All-regimens view renders the titration tracker for the scoped person, and in the
        // Everyone scope for the signed-in person (mem-1) — so a strict fixture needs both.
        on("families/$FAMILY_ID/members/mem-1/trigger-analysis", """{"status":"locked","findings":[]}""")
        on("families/$FAMILY_ID/members/mem-2/trigger-analysis", """{"status":"locked","findings":[]}""")
}

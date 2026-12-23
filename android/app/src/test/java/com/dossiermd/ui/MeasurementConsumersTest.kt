package com.dossiermd.ui

import com.dossiermd.data.*
import com.dossiermd.widget.widgetApiVitals
import org.junit.Assert.*
import org.junit.Test
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/** Actual fetched-input helpers used by the native screens. TWIN: MeasurementConsumersTests.swift.
 * */
class MeasurementConsumersTest {
    private fun row(metric: String, value: Double, canonical: Double? = value, unit: String? = metricDefinition(metric)?.canonical_unit,
        i: Int = 0, custom: String? = null, value2: Double? = null, canonical2: Double? = value2) =
        MeasurementOut(id="r$i",member_id="p",metric_type=metric,measured_at="2026-10-16T08:${15+i}:00Z",value=value,value2=value2,unit=unit,
            custom_metric=custom,canonical_value=canonical,canonical_value2=canonical2,canonical_unit=metricDefinition(metric)?.canonical_unit,
            canonical_status=if(metric == "other") "custom" else if(canonical == null) "unconvertible" else "ready",canonical_version=1)
    private fun glucose(): List<MeasurementOut> = listOf(3.9,5.0,7.0,10.0,12.0).mapIndexed { i,v ->
        row("blood_glucose",if(i%2 == 0) v else v*18.0182,v,if(i%2 == 0) "mmol/L" else "mg/dL",i)
    } + row("blood_glucose",999.0,null,"cups",5)

    @Test fun canonical_energy_uses_the_half_open_account_day() {
        val window = measurementFetchBounds(TimeRangeSel("custom", "2026-10-16", "2026-10-16"), ZoneId.of("Asia/Kathmandu"))
        val known = row("calories_burned", 418.4, 100.0, "kJ").copy(measured_at = window.start)
        val custom = row("other", 50.0, unit = "kcal", custom = "calories_burned").copy(measured_at = "2026-10-15T20:00:00Z")
        val incompatible = custom.copy(id = "incompatible", unit = "kJ", value = 999.0)
        val nextDay = known.copy(id = "next-day", measured_at = window.end, canonical_value = 999.0)
        val selected = listOf(known, custom, incompatible, nextDay).filter { measurementContains(it.measured_at, window) }
        assertEquals(3, selected.size)
        assertEquals(150.0, selected.mapNotNull { expendedEnergyKcal(it) }.sum(), 0.0)
        assertEquals("1 excluded from kcal calculations — other units or readings need review.", expendedEnergyExclusionNote(selected))
        assertEquals(418.4, known.value, 0.0)
    }

    @Test fun measurement_chart_uses_canonical_axis_and_preserves_originals() {
        val originals=glucose()
        val points=manualReadingHistory(originals,"p","blood_glucose","mmol/L",null)
        assertEquals(listOf(3.9,5.0,7.0,10.0,12.0),points.map { it.value })
        assertTrue(points.all { it.unit == "mmol/L" })
        assertEquals(6,originals.size); assertEquals(90.091,originals[1].value,1e-10)
        assertEquals("1 excluded from calculations — Unit needs review.",measurementExclusionNote(originals))
        assertNull(latestMeasurementForComputation(originals))
    }
    @Test fun measurement_status_and_value_sort_use_checked_values() {
        val pair=listOf(row("blood_glucose",5.0,i=0),row("blood_glucose",90.091,5.0,"mg/dL",1))
        val checked=normaliseGlucoseRows(pair)
        // Each row judged on its OWN canonical values against the delivered policy.
        assertEquals(sparkStatus("blood_glucose",null,"mmol/L",checked[0].value,null,pair[0],testPolicyFor(testDelivered("mmol/L", 3.9, 7.8),pair[0])),
            sparkStatus("blood_glucose",null,"mmol/L",checked[1].value,null,pair[1],testPolicyFor(testDelivered("mmol/L", 3.9, 7.8),pair[1])))
        assertEquals("Within your range · 3.9–7.8" to "good",
            sparkStatus("blood_glucose",null,"mmol/L",checked[1].value,null,pair[1],testPolicyFor(testDelivered("mmol/L", 3.9, 7.8),pair[1])))
        assertEquals(listOf(5.0,5.0),checked.sortedBy { it.value }.map { it.value })
        assertTrue(normaliseGlucoseRows(listOf(glucose().last())).isEmpty())
    }
    @Test fun home_signals_and_daily_totals_ignore_excluded_values() {
        val bp=listOf(row("blood_pressure",120.0,i=0,value2=75.0),
            row("blood_pressure",16.0,120.0,"kPa",1,value2=10.0,canonical2=75.0),
            row("blood_pressure",120.0,i=2,value2=75.0))
        val mine=DrawableBand(low=100.0,high=130.0,value2Low=60.0,value2High=85.0)
        assertEquals(listOf(120.0,120.0,120.0),homeBloodPressureSignal(bp,mine)!!.points)
        assertNull(homeBloodPressureSignal(bp + row("blood_pressure",999.0,null,"cups",3,value2=999.0,canonical2=null),mine))
        val me=meVitals(listOf(row("weight",70.0,i=0),row("weight",154.3235835294143,70.0,"lb",1)),emptyList(),LocalDate.parse("2026-10-16"))
        assertEquals(listOf(70.0,70.0),me.first().points)
        assertEquals("—",meVitals(listOf(row("weight",70.0),row("weight",99999.0,null,"kg",1)),emptyList(),LocalDate.parse("2026-10-16")).first().value)
    }
    @Test fun readiness_baseline_uses_only_canonical_samples() {
        val on=LocalDate.parse("2026-10-16")
        fun baseline(metric: String, values: List<Double>) = values.mapIndexed { i,v -> row(metric,v,i=i).copy(measured_at="${on.minusDays((values.size-i).toLong())}T06:00:00Z") }
        val hrv=baseline("hrv",listOf(48.0,52.0,49.0,51.0,50.0,52.0,48.0,51.0,49.0,50.0)) + row("hrv",50.0)
        val hr=baseline("resting_heart_rate",listOf(55.0,57.0,54.0,56.0,55.0,57.0,54.0,56.0,55.0,56.0)).map { it.copy(unit="beats/min") } + row("resting_heart_rate",55.5)
        // A reported total: an unqualified duration is not known time asleep.
        val sleep=listOf(SleepEntryOut(id="night",member_id="p",night_of=on.toString(),duration_min=480.0,duration_basis="reported"))
        val input=ReadinessInput(hrv=hrv,restingHr=hr,sleep=sleep,subjective=15.0,on=on.toString())
        assertEquals(82,computeReadiness(input)!!.score)
        val excluded=hr.dropLast(1).map { it.copy(id="bad-${it.id}",value=99999.0,canonical_value=null,canonical_status="unconvertible") }
        assertEquals(computeReadiness(input),computeReadiness(input.copy(restingHr=hr+excluded)))
        assertNull(computeReadiness(ReadinessInput(restingHr=excluded,on=on.toString())))
    }
    @Test fun body_growth_and_weight_goal_use_canonical_inputs() {
        val metric=listOf(row("weight",70.0),row("weight",154.3235835294143,70.0,"lb",1))
        // Existing web schedule.ts / native Metrics twins round the derived index, not its inputs.
        assertEquals(22.9,computeBmi(latestMeasurementForComputation(metric)!!.value,175.0)!!,0.0)
        assertEquals(0.46,computeWhtr(80.0,175.0)!!,0.0)
        assertEquals(0.8,computeWhr(80.0,100.0)!!,1e-10)
        assertEquals(computeBri(80.0,175.0),computeBri(measurementForDisplay(row("waist",80.0/2.54,80.0,"in"),"cm")!!.value,175.0))
        assertNull(latestMeasurementForComputation(metric+row("weight",99999.0,null,"kg",2)))
        assertNull(measurementForDisplay(row("waist",99999.0,null,"cm"),"cm"))
    }
    @Test fun wearable_totals_and_hr_zones_use_checked_subseries() {
        val rows=listOf(row("heart_rate",60.0),row("heart_rate",80.0,80.0,"beats/min",1),row("heart_rate",999.0,null,"Hz",2),
            row("steps",100.0,i=3),row("steps",200.0,i=4),row("steps",999.0,null,"cups",5),
            row("other",10.0,unit="kcal",i=6,custom="calories_burned"),row("other",200.0,unit="kJ",i=7,custom="calories_burned"))
        val totals=wearableMeasurementTotals(rows)
        assertEquals(70.0,totals.averageHr!!,0.0); assertEquals(listOf(60.0,80.0),totals.hrSamples)
        assertEquals(300.0,totals.steps!!,0.0); assertEquals(10.0,totals.calories!!,0.0)
        assertEquals(2,checkedHeartRateRows(rows).size)
        assertNull(wearableMeasurementTotals(listOf(rows[2])).averageHr)
        assertNull(wearableMeasurementTotals(listOf(rows[5])).steps)
    }
    @Test fun overnight_samples_and_resp_average_are_canonical() {
        val start=Instant.parse("2026-10-16T08:00:00Z").toEpochMilli()
        val win=NightWindow(start,start+60*60*1000)
        val resp=listOf(row("respiratory_rate",12.0,unit="/min"),row("respiratory_rate",18.0,unit=null,i=1),row("respiratory_rate",999.0,null,"cups",2))
        val samples=samplesInWindow(resp,win)
        assertEquals(listOf(12.0,18.0),samples.map { it.value }); assertEquals(15.0,samples.map { it.value }.average(),0.0)
        assertTrue(samplesInWindow(listOf(resp.last()),win).isEmpty())
        assertEquals(999.0,resp.last().value,0.0)
    }
    @Test fun hydration_and_expended_energy_keep_custom_scales_separate() {
        val rows=listOf(row("other",500.0,unit="ml",custom="hydration"),row("other",0.5,unit="l",i=1,custom="hydration"),row("other",999.0,unit="cups",i=2,custom="hydration"))
        assertEquals(500.0,rows.mapNotNull { hydrationMl(it) }.sum(),0.0)
        assertNull(hydrationMl(rows[1])); assertNull(hydrationMl(rows[2]))
        assertEquals(3,rows.groupBy { measurementComputationKey(it) }.size)
        assertNull(hydrationMl(rows[0].copy(id="pending:x",canonical_version=null,canonical_status=null)))
    }
    @Test fun episode_factors_partition_units_and_exclude_review_rows() {
        val rows=listOf(row("blood_glucose",5.0),row("blood_glucose",90.091,5.0,"mg/dL",1),row("blood_glucose",999.0,null,"cups",2))
        assertEquals(5.0,measurementDailyFactors(rows).single().second.values.single(),0.0)
        val custom=listOf(row("other",5.0,unit="A",custom="factor"),row("other",20.0,unit="B",i=1,custom="factor"))
        assertEquals(2,measurementDailyFactors(custom).size)
    }
    @Test fun widget_api_snapshot_uses_canonical_values_and_preserves_local_cgm() {
        val rows=glucose().dropLast(1)
        val policy=testPolicyFor(testDelivered("mmol/L",3.9,10.0,label="Condition-based target"),rows.last())
        val vital=widgetApiVitals(listOf(rows.last()),mapOf("blood_glucose" to rows),mapOf(rows.last().id to policy)).single()
        assertEquals(12.0,vital.latest!!,0.0); assertEquals(listOf(3.9,5.0,7.0,10.0,12.0),vital.series)
        // Latest 12 is HIGH against the delivered 3.9–10 target, banded by it.
        assertEquals("HIGH",vital.status); assertEquals(3.9,vital.bandLow!!,0.0); assertEquals(10.0,vital.bandHigh!!,0.0)
        // No delivered policy: the facts stay, the status goes — never a local band, never a sampled delta.
        val bare=widgetApiVitals(listOf(rows.last()),mapOf("blood_glucose" to rows),emptyMap()).single()
        assertEquals("",bare.status); assertNull(bare.bandLow); assertEquals("",bare.delta); assertEquals("muted",bare.deltaTone)
        val excluded=glucose().last()
        val unavailable=widgetApiVitals(listOf(excluded),mapOf("blood_glucose" to glucose()),emptyMap()).single()
        assertNull(unavailable.latest); assertEquals("unavailable",unavailable.status)
        // Direct CGM MeasurementCreate drafts deliberately retain the entered conversion path.
        val draft=MeasurementCreate(member_id="p",metric_type="blood_glucose",value=90.091,unit="mg/dL")
        assertEquals(5.0,metricValueOrNull(draft.metric_type,draft.value,draft.unit,"mmol/L")!!,1e-10)
    }
    @Test fun glucose_hub_and_report_keep_exclusions_visible() {
        val checked=normaliseGlucoseRows(glucose())
        assertEquals(5,checked.size); assertEquals(5,agpProfile(checked,48,ZoneId.of("UTC")).sumOf { it.n })
        val original=glucose()[1]
        val report=ReportMeasurementItem(metric_type=original.metric_type,measured_at=original.measured_at,value=original.value,unit=original.unit,
            canonical_value=original.canonical_value,canonical_unit=original.canonical_unit,canonical_status=original.canonical_status,canonical_version=1)
        assertEquals(5.0,reportMeasurementForDisplay(report)!!.value!!,0.0)
        assertEquals(90.091,report.value!!,1e-10)
        assertNull(reportMeasurementForDisplay(report.copy(canonical_status="unconvertible")))
        assertEquals("Measurement summary unavailable — report samples are for drawing only.",REPORT_MEASUREMENT_SUMMARY_UNAVAILABLE)
    }
    @Test fun previous_excluded_reading_cannot_drive_jump_warning() {
        val good=row("weight",70.0,i=0)
        val bad=row("weight",99999.0,null,"kg",1)
        val selected=previousReading(listOf(good,bad),"weight")
        val at=Instant.parse("2026-10-17T08:00:00Z").toEpochMilli()
        assertNull(measurementSoftPrompt("weight",88.0,null,"kg",selected,at))
        assertNotNull(measurementSoftPrompt("weight",88.0,null,"kg",good,at))
        assertEquals(99999.0,bad.value,0.0)
    }
    @Test fun all_excluded_sensors_with_valid_stages_withhold_sleep_corroboration() {
        // A device-recorded asleep total: efficiency is scored only for a recorded basis.
        val night=SleepEntryOut(id="night",member_id="p",night_of="2026-10-16",source="device",sleep_start="2026-10-16T08:00:00Z",sleep_end="2026-10-16T09:00:00Z",
            duration_min=60.0,duration_basis="device",stages=listOf(SleepStage("deep","2026-10-16T08:00:00Z","2026-10-16T09:00:00Z")))
        val rejected=listOf(row("heart_rate",999.0,null,"Hz"))
        assertNotNull(holisticSleepQuality(night,emptyList(),emptyList()))
        assertNull(holisticSleepQualityFromReadings(night,rejected,emptyList()))
        assertEquals(999.0,rejected.single().value,0.0)
    }
    @Test fun water_and_calories_burned_count_one_source_per_day() {
        val burned=row("calories_burned",2400.0,unit="kcal").copy(source="health_app",source_app=null)
        assertEquals(2500.0,expendedDailyKcal(listOf(burned,burned.copy(source="device",source_app="Fitbit",value=2500.0,canonical_value=2500.0)))!!,0.0)
        val water=row("other",900.0,unit="ml",custom="hydration").copy(source="health_app",source_app=null)
        val typed=row("other",250.0,unit="ml",custom="hydration").copy(source="manual",source_app=null)
        assertEquals(1150.0,hydrationDailyMl(listOf(water,typed))!!,0.0)
        assertEquals(250.0,hydrationDailyMl(listOf(water.copy(source="device",source_app="Fitbit",unit="l"),typed))!!,0.0)
    }
    @Test fun hydration_history_preserves_unavailable_days_and_average_denominator() {
        val ml=row("other",500.0,unit="ml",custom="hydration")
        val cups=row("other",999.0,unit="cups",custom="hydration")
        val litres=row("other",0.5,unit="l",custom="hydration")
        val days=listOf(hydrationDailyMl(listOf(ml)),hydrationDailyMl(listOf(cups)),hydrationDailyMl(listOf(litres)))
        assertEquals(listOf(500.0,null,null),days)
        assertEquals(500.0,days.filterNotNull().average(),0.0)
        assertNull(hydrationDailyMl(listOf(ml.copy(canonical_version=null,canonical_status=null))))
    }

    @Test fun custom_unit_picker_includes_older_bucket_scales() {
        val recent=row("other",20.0,unit="B",custom="factor")
        val old=MeasurementDailyOut(member_id="p",metric_type="other",custom_metric="factor",day="2025-01-01",count=1,unit="A")
        assertEquals(listOf("A","B"),measurementCustomUnits(listOf(recent),listOf(old),"other:factor"))
        assertEquals(listOf("B"),measurementCustomUnits(listOf(recent),listOf(old.copy(custom_metric="unrelated")),"other:factor"))
        // An older server's mixed-scale row is no "Unitless" scale.
        val mixed=old.copy(day="2025-01-02",unit=null,mixed_units=true,unavailable_reason="mixed_custom_units")
        assertEquals(listOf("A","B"),measurementCustomUnits(listOf(recent),listOf(old,mixed),"other:factor"))
    }

    // Checked values are SHOWN in the account's unit, converted once.
    @Test fun display_unit_converts_readings_buckets_and_widget_vitals_once() {
        val weight=row("weight",154.3235835294143,70.0,"lb")
        assertEquals(154.3235835294143,measurementForDisplay(weight,measurementDisplayUnit("weight","imperial",null,null))!!.value,1e-9)
        assertEquals(70.0,measurementForDisplay(weight,measurementDisplayUnit("weight",null,"US","f"))!!.value,0.0)
        assertEquals(154.3235835294143,weight.value,0.0)
        val day=MeasurementDailyOut(member_id="p",metric_type="temperature",day="2026-10-16",count=2,n_total=3,excluded_unconvertible=1,
            mean=37.5,min=37.0,max=38.0,first=37.0,last=38.0,total=75.0,sd=0.5,unit="°C")
        val f=measurementDailyForDisplay(day,"°F")!!
        assertEquals("°F",f.unit); assertEquals(99.5,f.mean!!,1e-9); assertEquals(100.4,f.max!!,1e-9)
        assertEquals(1.8*75+32*2,f.total!!,1e-9); assertEquals(0.9,f.sd!!,1e-9)
        assertEquals(listOf(2,3,1),listOf(f.count,f.n_total,f.excluded_unconvertible))
        assertNull(measurementDailyForDisplay(day,"cups"))
        val mixed=day.copy(unit=null,mixed_units=true); assertSame(mixed,measurementDailyForDisplay(mixed,"°F"))
        // A decoded bucket that omits the optional `grain`/`sources` (Gson leaves them null) still
        // converts instead of throwing in copy() — it crashed the Measurements screen's bucket path.
        val decoded=com.google.gson.Gson().fromJson("""{"member_id":"p","metric_type":"temperature","day":"2026-10-16","count":1,"mean":37.0,"unit":"°C"}""",MeasurementDailyOut::class.java)
        val shown=measurementDailyForDisplay(decoded,"°F")!!
        assertEquals(98.6,shown.mean!!,1e-9); assertEquals("day",shown.grain); assertEquals(emptyList<String>(),shown.sources)
        val rows=glucose().dropLast(1)
        val us=Me(id="u",email="a@example.com",display_name="A",country="US", units = emptyList())
        val vital=widgetApiVitals(listOf(rows.last()),mapOf("blood_glucose" to rows),emptyMap(),us).single()
        assertEquals("mg/dL",vital.unit); assertEquals(12.0*18.0182,vital.latest!!,1e-6)
        assertEquals(5,vital.series.size); assertEquals(3.9*18.0182,vital.series.first(),1e-6)
        assertEquals("lb",measurementForAccount(weight,us.copy(unit_system="imperial"))!!.unit)
        assertEquals("kg",measurementForAccount(weight,us)!!.unit)
    }

    // The person-page card, person vital stories, Trends rows and Me vitals
    // show checked values in the account's display unit — the same `measurementForAccount` the
    // Measurements screen uses — and judge them against a band resolved in that SAME unit (a
    // US glucose of 99 mg/dL is "Normal", never "High" against the canonical 3.9–7.8 mmol/L).
    @Test fun person_card_stories_trends_and_me_show_the_account_display_unit() {
        val us=Me(id="u",email="a@example.com",display_name="A",country="US",unit_system="imperial", units = emptyList())
        val today=LocalDate.parse("2026-10-16")
        val weights=listOf(row("weight",70.0,i=0),row("weight",72.0,i=1))
        val lb={ kg: Double -> kg/0.45359237 }

        val (points,unit)=personCardSeries(weights,"weight",false,us)
        assertEquals("lb",unit)
        assertEquals(lb(70.0),points[0].value,1e-9); assertEquals(lb(72.0),points[1].value,1e-9)
        assertEquals("lb",personCardSeries(emptyList(),"weight",false,us).second)
        assertEquals("kg",personCardSeries(weights,"weight",false,null).second)
        assertEquals(70.0,weights[0].value,0.0)

        val glucose=listOf(row("blood_glucose",5.0,i=0),row("blood_glucose",5.5,i=1))
        val story=personVitalStories(glucose,emptyList(),emptyList(),us) { testPolicyFor(testDelivered("mmol/L", 3.9, 7.8),it) }.single()
        assertEquals("mg/dL",story.unit); assertEquals("99.1",story.value) // web formatReading text
        assertEquals(2,story.points.size); assertEquals(5.0*18.0182,story.points[0],1e-6); assertEquals(5.5*18.0182,story.points[1],1e-6)
        assertEquals(3.9*18.0182,story.range.first!!,1e-6); assertEquals("Within your range",story.status)

        val bucket=MeasurementDailyOut(member_id="p",metric_type="blood_glucose",day="2026-10-16",count=1,n_total=1,
            mean=5.5,min=5.5,max=5.5,first=5.5,last=5.5,total=5.5,unit="mmol/L")
        val bucketRow=trendMetricRowsFromBuckets(listOf(bucket),emptyList(),today,us) { _,_,_ -> testPolicyFor(testDelivered("mmol/L", 3.9, 7.8),glucose[1]) }.single()
        assertEquals("mg/dL",bucketRow.unit); assertEquals(fmtFigure(5.5*18.0182),bucketRow.value)
        assertEquals(3.9*18.0182,bucketRow.band!!.first!!,1e-6); assertEquals("Within your range",bucketRow.tag)
        val readingRow=trendMetricRowsFromReadings(weights,emptyList(),today,ZoneId.of("UTC"),us).single()
        assertEquals("lb",readingRow.unit); assertEquals(fmtFigure(lb(72.0)),readingRow.value)
        assertEquals(lb(70.0),readingRow.points.first(),1e-9)

        val vital=meVitals(weights,emptyList(),today,us).first()
        assertEquals("lb",vital.unit); assertEquals("158.7",vital.value); assertEquals(lb(72.0),vital.points.last(),1e-9)
        assertEquals("lb",meVitals(emptyList(),emptyList(),today,us).first().unit)
        assertEquals("kg",meVitals(weights,emptyList(),today).first().unit)
    }

    @Test fun expended_energy_accepts_known_canonical_kj_and_only_custom_kcal() {
        val known=row("calories_burned",418.4,100.0,"kJ")
        val custom=row("other",50.0,unit="kcal",i=1,custom="calories_burned")
        val incompatible=custom.copy(id="kj",unit="kJ",value=500.0)
        assertEquals(100.0,expendedEnergyKcal(known)!!,0.0)
        assertEquals(50.0,expendedEnergyKcal(custom)!!,0.0)
        assertNull(expendedEnergyKcal(incompatible))
        assertEquals(150.0,listOf(known,custom,incompatible).mapNotNull { expendedEnergyKcal(it) }.sum(),0.0)
        assertNull(listOf(incompatible,known.copy(canonical_status="unconvertible",canonical_value=null)).mapNotNull { expendedEnergyKcal(it) }.takeIf { it.isNotEmpty() }?.sum())
        assertEquals(418.4,known.value,0.0); assertEquals("kJ",known.unit)
    }

    @Test fun mixed_energy_reports_exclusions_beside_the_eligible_subtotal() {
        val valid = row("calories_burned",100.0)
        val custom = row("other",400.0,unit="kJ",i=1,custom="calories_burned")
        assertEquals(100.0,listOf(valid,custom).mapNotNull { expendedEnergyKcal(it) }.sum(),0.0)
        assertEquals("1 excluded from kcal calculations — other units or readings need review.",expendedEnergyExclusionNote(listOf(valid,custom)))
        assertEquals("1 excluded from kcal calculations — other units or readings need review.",expendedEnergyExclusionNote(listOf(custom)))
        assertNull(expendedEnergyExclusionNote(listOf(valid)))
        assertNull(expendedEnergyExclusionNote(emptyList()))
        assertEquals(400.0,custom.value,0.0)
    }

    @Test fun wearable_total_calories_do_not_add_active_calories() {
        val total=row("calories_burned",2000.0)
        val active=row("active_calories",500.0,i=1)
        assertEquals(2000.0,wearableMeasurementTotals(listOf(total,active)).calories!!,0.0)
        assertNull(wearableMeasurementTotals(listOf(active)).calories)
        assertEquals(500.0,active.value,0.0)
    }

    @Test fun logged_bmi_latest_is_checked_independently_of_newer_height() {
        val bmi=row("bmi",18.0,i=0)
        val rejected=row("bmi",999.0,null,"cups",1)
        val height=row("height",120.0,i=2)
        val weight=row("weight",26.0,i=3)
        assertFalse(growthLatestUsable("bmi","bmi",listOf(bmi,rejected,height,weight)))
        assertTrue(growthLatestUsable("bmi","bmi",listOf(bmi,height,weight)))
        assertTrue(growthLatestUsable("bmi","bmi",listOf(height,weight)))
        assertFalse(growthLatestUsable("bmi","bmi",listOf(height,weight.copy(canonical_status="unconvertible",canonical_value=null))))
    }

    @Test fun bucket_latest_is_withheld_when_exclusions_hide_the_original_identity() {
        val good=MeasurementDailyOut(member_id="p",metric_type="blood_pressure",day="2026-10-16",count=1,
            last=120.0,value2_last=75.0,unit="mmHg")
        assertTrue(measurementBucketLatestAvailable(good))
        assertFalse(measurementBucketLatestAvailable(good.copy(n_total=2,excluded_unconvertible=1)))
        assertFalse(measurementBucketLatestAvailable(good.copy(unavailable_reason="no_convertible_values")))
    }

}

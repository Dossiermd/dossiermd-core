import XCTest
@testable import DossierMD

/// Actual native fetched-input helpers. TWIN: Android ui/MeasurementConsumersTest.kt.
final class MeasurementConsumersTests: XCTestCase {
    private func row(_ metric:String,_ value:Double,_ canonical:Double? = nil,_ unit:String? = nil,_ i:Int = 0,_ custom:String? = nil) throws -> MeasurementOut {
        let known=metricDefinition(metric)
        var object:[String:Any] = ["id":"r\(i)","member_id":"p","metric_type":metric,"value":value,"measured_at":"2026-10-16T08:\(15+i):00Z","canonical_status":metric == "other" ? "custom" : "ready","canonical_version":1]
        object["unit"]=unit ?? known?.canonical_unit ?? ""
        object["custom_metric"]=custom
        object["canonical_value"]=canonical ?? value
        object["canonical_unit"]=known?.canonical_unit
        return try JSONDecoder().decode(MeasurementOut.self,from:JSONSerialization.data(withJSONObject:object))
    }
    private func excluded(_ metric:String,_ i:Int = 5) throws -> MeasurementOut { var m=try row(metric,999,nil,"cups",i); m.canonical_status="unconvertible"; m.canonical_value=nil; m.canonical_unit=nil; return m }
    private func glucose() throws -> [MeasurementOut] {
        try [3.9,5,7,10,12].enumerated().map { i,v in try row("blood_glucose",i%2 == 0 ? v : v*18.0182,v,i%2 == 0 ? "mmol/L" : "mg/dL",i) } + [excluded("blood_glucose")]
    }
    func test_canonical_energy_uses_the_half_open_account_day() throws {
        let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-16", end: "2026-10-16"), zone: TimeZone(identifier: "Asia/Kathmandu")!)
        var known = try row("calories_burned", 418.4, 100, "kJ"); known.measured_at = window.start
        var custom = try row("other", 50, nil, "kcal", 1, "calories_burned"); custom.measured_at = "2026-10-15T20:00:00Z"
        var incompatible = custom; incompatible.id = "incompatible"; incompatible.unit = "kJ"; incompatible.value = 999
        var nextDay = known; nextDay.id = "next-day"; nextDay.measured_at = window.end; nextDay.canonical_value = 999
        let selected = [known, custom, incompatible, nextDay].filter { measurementContains($0.measured_at, window) }
        XCTAssertEqual(3, selected.count)
        XCTAssertEqual(150, selected.compactMap { expendedEnergyKcal($0) }.reduce(0, +))
        XCTAssertEqual("1 excluded from kcal calculations — other units or readings need review.", expendedEnergyExclusionNote(selected))
        XCTAssertEqual(418.4, known.value)
    }
    func test_measurement_chart_uses_canonical_axis_and_preserves_originals() throws {
        let originals=try glucose(),points=normaliseGlucoseRows(originals)
        XCTAssertEqual(points.map { $0.value },[3.9,5,7,10,12]); XCTAssertTrue(points.allSatisfy { $0.unit == "mmol/L" })
        XCTAssertEqual(originals.count,6); XCTAssertEqual(originals[1].value,90.091,accuracy:1e-10)
        XCTAssertEqual(measurementExclusionNote(originals),"1 excluded from calculations — Unit needs review.")
        XCTAssertNil(latestMeasurementForComputation(originals))
    }
    func test_measurement_status_and_value_sort_use_checked_values() throws {
        let checked=normaliseGlucoseRows(try [row("blood_glucose",5),row("blood_glucose",90.091,5,"mg/dL",1)])
        XCTAssertEqual(checked.map { $0.value }.sorted(),[5,5])
        // Each row judged on its OWN canonical values against the delivered policy.
        let pair=try [row("blood_glucose",5),row("blood_glucose",90.091,5,"mg/dL",1)]
        let general=testDelivered("mmol/L",3.9,7.8)
        XCTAssertEqual(sparkStatus("blood_glucose",nil,"mmol/L",checked[0].value,nil,pair[0],try testPolicyFor(general,pair[0])).0,
                       sparkStatus("blood_glucose",nil,"mmol/L",checked[1].value,nil,pair[1],try testPolicyFor(general,pair[1])).0)
        XCTAssertTrue(normaliseGlucoseRows(try [excluded("blood_glucose")]).isEmpty)
    }
    func test_home_signals_and_daily_totals_ignore_excluded_values() throws {
        let rows=try [row("blood_pressure",120),row("blood_pressure",16,120,"kPa",1)].enumerated().map { i,original in var m=original; m.value2=i == 0 ? 75 : 10; m.canonical_value2=75; return m }
        XCTAssertEqual(rows.compactMap { measurementForComputation($0)?.value },[120,120])
        XCTAssertNil(latestMeasurementForComputation(try rows+[excluded("blood_pressure")]))
        let custom=try [row("other",100,nil,"A",0,"daily"),row("other",200,nil,"B",1,"daily")]
        XCTAssertEqual(Set(custom.map { measurementComputationKey($0) }).count,2)
    }
    func test_readiness_baseline_uses_only_canonical_samples() throws {
        let on=LocalDate.parse("2026-10-16")!
        func baseline(_ metric:String,_ values:[Double]) throws -> [MeasurementOut] {
            try values.enumerated().map { i,v in var m=try row(metric,v); m.measured_at="\(on.minusDays(values.count-i))T06:00:00Z"; return m }
        }
        let hrv=try baseline("hrv",[48,52,49,51,50,52,48,51,49,50])+[row("hrv",50)]
        let hr=try baseline("resting_heart_rate",[55,57,54,56,55,57,54,56,55,56])+[row("resting_heart_rate",55.5,55.5,"beats/min")]
        // A reported total: an unqualified duration is not known time asleep.
        let night=SleepEntryOut(id:"night",member_id:"p",night_of:"2026-10-16",duration_min:480,duration_basis:"reported")
        let input=ReadinessInput(hrv:hrv,restingHr:hr,sleep:[night],subjective:15,on:"2026-10-16")
        XCTAssertEqual(computeReadiness(input)?.score,82)
        let bad=hr.dropLast().map { original in var m=original; m.canonical_status="unconvertible"; m.canonical_value=nil; m.value=99999; return m }
        var added=input; added.restingHr=hr+bad
        XCTAssertEqual(computeReadiness(added)?.score,82)
        XCTAssertNil(computeReadiness(ReadinessInput(restingHr:bad,on:"2026-10-16")))
    }
    func test_body_growth_and_weight_goal_use_canonical_inputs() throws {
        let rows=try [row("weight",70),row("weight",154.3235835294143,70,"lb",1)]
        // Existing web schedule.ts / native Metrics twins round the derived index, not its inputs.
        XCTAssertEqual(try XCTUnwrap(computeBmi(try XCTUnwrap(latestMeasurementForComputation(rows)).value,175)),22.9)
        XCTAssertEqual(try XCTUnwrap(computeWhtr(80,175)),0.46)
        XCTAssertEqual(try XCTUnwrap(computeWhr(80,100)),0.8,accuracy:1e-10)
        XCTAssertEqual(computeBri(80,175),computeBri(try XCTUnwrap(measurementForDisplay(try row("waist",80/2.54,80,"in"),"cm")).value,175))
        XCTAssertNil(latestMeasurementForComputation(try rows+[excluded("weight")]))
        XCTAssertNil(measurementForDisplay(try excluded("waist"),"cm"))
    }
    func test_wearable_totals_and_hr_zones_use_checked_subseries() throws {
        let rows=try [row("heart_rate",60),row("heart_rate",80,80,"beats/min",1),excluded("heart_rate",2),row("steps",100,nil,nil,3),row("steps",200,nil,nil,4),excluded("steps",5),row("other",10,nil,"kcal",6,"calories_burned"),row("other",200,nil,"kJ",7,"calories_burned")]
        let totals=wearableMeasurementTotals(rows)
        XCTAssertEqual(totals.averageHr,70); XCTAssertEqual(totals.hrSamples,[60,80]); XCTAssertEqual(totals.steps,300); XCTAssertEqual(totals.calories,10)
        XCTAssertEqual(checkedHeartRateRows(rows).count,2)
        XCTAssertNil(wearableMeasurementTotals([rows[2]]).averageHr); XCTAssertNil(wearableMeasurementTotals([rows[5]]).steps)
    }
    func test_overnight_samples_and_resp_average_are_canonical() throws {
        let win=NightWindow(start:measuredMillis("2026-10-16T08:00:00Z"),end:measuredMillis("2026-10-16T09:00:00Z"))
        var blank=try row("respiratory_rate",18,18,nil,1); blank.unit=nil
        let rows=try [row("respiratory_rate",12),blank,excluded("respiratory_rate",2)]
        let samples=samplesInWindow(rows,win)
        XCTAssertEqual(samples.map { $0.value },[12,18]); XCTAssertEqual(samples.reduce(0) { $0+$1.value }/Double(samples.count),15)
        XCTAssertTrue(samplesInWindow([rows[2]],win).isEmpty); XCTAssertEqual(rows[2].value,999)
    }
    func test_hydration_and_expended_energy_keep_custom_scales_separate() throws {
        let rows=try [row("other",500,nil,"ml",0,"hydration"),row("other",0.5,nil,"l",1,"hydration"),row("other",999,nil,"cups",2,"hydration")]
        XCTAssertEqual(rows.compactMap { hydrationMl($0) }.reduce(0,+),500)
        XCTAssertNil(hydrationMl(rows[1])); XCTAssertNil(hydrationMl(rows[2]))
        XCTAssertEqual(Set(rows.map { measurementComputationKey($0) }).count,3)
        var pending=rows[0]; pending.id="pending:x"; pending.canonical_status=nil; pending.canonical_version=nil; XCTAssertNil(hydrationMl(pending))
    }
    func test_episode_factors_partition_units_and_exclude_review_rows() throws {
        let rows=try [row("blood_glucose",5),row("blood_glucose",90.091,5,"mg/dL",1),excluded("blood_glucose",2)]
        XCTAssertEqual(measurementDailyFactors(rows).first?.1.values.first,5)
        XCTAssertEqual(measurementDailyFactors(try [row("other",5,nil,"A",0,"factor"),row("other",20,nil,"B",1,"factor")]).count,2)
    }
    func test_widget_api_snapshot_uses_canonical_values_and_preserves_local_cgm() throws {
        let rows=Array(try glucose().dropLast())
        let policy=try testPolicyFor(testDelivered("mmol/L",3.9,10),rows.last!)
        let vital=try XCTUnwrap(WidgetRefresh.vitalsFrom([rows.last!],bySeries:["blood_glucose":rows],policies:[rows.last!.id:policy]).first)
        XCTAssertEqual(vital.latest,12); XCTAssertEqual(vital.series,[3.9,5,7,10,12])
        // Latest 12 is HIGH against the delivered 3.9–10 target, banded by it.
        XCTAssertEqual(vital.status,"HIGH"); XCTAssertEqual(vital.bandLow,3.9); XCTAssertEqual(vital.bandHigh,10)
        // No delivered policy: facts stay, status goes — never a local band, never a sampled delta.
        let bare=try XCTUnwrap(WidgetRefresh.vitalsFrom([rows.last!],bySeries:["blood_glucose":rows],policies:[:]).first)
        XCTAssertEqual(bare.status,""); XCTAssertNil(bare.bandLow); XCTAssertEqual(bare.delta,""); XCTAssertEqual(bare.deltaTone,"muted")
        let bad=try excluded("blood_glucose")
        let unavailable=try XCTUnwrap(WidgetRefresh.vitalsFrom([bad],bySeries:["blood_glucose":try glucose()],policies:[:]).first)
        XCTAssertNil(unavailable.latest); XCTAssertEqual(unavailable.status,"unavailable")
        // Direct CGM drafts keep the capture conversion path; no server canonical fields required.
        let draft=MeasurementCreate(member_id:"p",metric_type:"blood_glucose",value:90.091,unit:"mg/dL")
        XCTAssertEqual(try XCTUnwrap(metricValueOrNull(draft.metric_type,draft.value,draft.unit,"mmol/L")),5,accuracy:1e-10)
    }
    func test_glucose_hub_and_report_keep_exclusions_visible() throws {
        let originals=try glucose(); XCTAssertEqual(normaliseGlucoseRows(originals).count,5)
        let original=originals[1]
        let report=try JSONDecoder().decode(ReportMeasurementItem.self,from:JSONEncoder().encode(original))
        XCTAssertEqual(reportMeasurementForDisplay(report)?.value,5); XCTAssertEqual(report.value!,90.091,accuracy:1e-10)
        var bad=report; bad.canonical_status="unconvertible"; XCTAssertNil(reportMeasurementForDisplay(bad))
        XCTAssertEqual(REPORT_MEASUREMENT_SUMMARY_UNAVAILABLE,"Measurement summary unavailable — report samples are for drawing only.")
    }
    func test_previous_excluded_reading_cannot_drive_jump_warning() throws {
        let good=try row("weight",70),bad=try excluded("weight",1)
        let selected=previousReading([good,bad],"weight")
        let at=measuredMillis("2026-10-17T08:00:00Z")
        XCTAssertNil(measurementSoftPrompt("weight",88,nil,"kg",selected,at))
        XCTAssertNotNil(measurementSoftPrompt("weight",88,nil,"kg",good,at))
        XCTAssertEqual(bad.value,999)
    }
    func test_all_excluded_sensors_with_valid_stages_withhold_sleep_corroboration() throws {
        // A device-recorded asleep total: efficiency is scored only for a recorded basis.
        let night=SleepEntryOut(id:"night",member_id:"p",night_of:"2026-10-16",source:"device",sleep_start:"2026-10-16T08:00:00Z",sleep_end:"2026-10-16T09:00:00Z",duration_min:60,duration_basis:"device",stages:[SleepStage(stage:"deep",start:"2026-10-16T08:00:00Z",end:"2026-10-16T09:00:00Z")])
        let rejected=try [excluded("heart_rate")]
        XCTAssertNotNil(holisticSleepQuality(night,[],[]))
        XCTAssertNil(holisticSleepQualityFromReadings(night,rejected,[]))
        XCTAssertEqual(rejected[0].value,999)
    }
    func test_water_and_calories_burned_count_one_source_per_day() throws {
        var burned=try row("calories_burned",2400,nil,"kcal",0,nil); burned.source="health_app"; burned.source_app=nil
        var cloud=try row("calories_burned",2500,nil,"kcal",1,nil); cloud.source="device"; cloud.source_app="Fitbit"
        XCTAssertEqual(expendedDailyKcal([burned,cloud]),2500)
        var water=try row("other",900,nil,"ml",2,"hydration"); water.source="health_app"; water.source_app=nil
        var typed=try row("other",250,nil,"ml",3,"hydration"); typed.source="manual"; typed.source_app=nil
        XCTAssertEqual(hydrationDailyMl([water,typed]),1150)
    }
    func test_hydration_history_preserves_unavailable_days_and_average_denominator() throws {
        let ml=try row("other",500,nil,"ml",0,"hydration"),cups=try row("other",999,nil,"cups",1,"hydration"),litres=try row("other",0.5,nil,"l",2,"hydration")
        let days=[hydrationDailyMl([ml]),hydrationDailyMl([cups]),hydrationDailyMl([litres])]
        XCTAssertEqual(days,[500,nil,nil])
        let eligible=days.compactMap { $0 }; XCTAssertEqual(eligible.reduce(0,+)/Double(eligible.count),500)
        var old=ml; old.canonical_status=nil; old.canonical_version=nil; XCTAssertNil(hydrationDailyMl([old]))
    }

    func test_custom_unit_picker_includes_older_bucket_scales() throws {
        let recent=try row("other",20,nil,"B",0,"factor")
        let old=MeasurementDailyOut(member_id:"p",metric_type:"other",custom_metric:"factor",day:"2025-01-01",count:1,unit:"A")
        XCTAssertEqual(measurementCustomUnits([recent],[old],"other:factor"),["A","B"])
        var unrelated=old; unrelated.custom_metric="unrelated"
        XCTAssertEqual(measurementCustomUnits([recent],[unrelated],"other:factor"),["B"])
        // An older server's mixed-scale row is no "Unitless" scale.
        var mixed=old; mixed.day="2025-01-02"; mixed.unit=nil; mixed.mixed_units=true; mixed.unavailable_reason="mixed_custom_units"
        XCTAssertEqual(measurementCustomUnits([recent],[old,mixed],"other:factor"),["A","B"])
    }
    // Checked values are SHOWN in the account's unit, converted once.
    // TWIN: Android MeasurementConsumersTest.display_unit_converts_readings_buckets_and_widget_vitals_once.
    func test_display_unit_converts_readings_buckets_and_widget_vitals_once() throws {
        let weight=try row("weight",154.3235835294143,70,"lb")
        XCTAssertEqual(try XCTUnwrap(measurementForDisplay(weight,measurementDisplayUnit("weight","imperial",nil,nil))).value,154.3235835294143,accuracy:1e-9)
        XCTAssertEqual(try XCTUnwrap(measurementForDisplay(weight,measurementDisplayUnit("weight",nil,"US","f"))).value,70)
        XCTAssertEqual(weight.value,154.3235835294143)
        let day=MeasurementDailyOut(member_id:"p",metric_type:"temperature",custom_metric:nil,day:"2026-10-16",count:2,n_total:3,excluded_unconvertible:1,
            mean:37.5,min:37,max:38,first:37,last:38,total:75,sd:0.5,unit:"°C")
        let f=try XCTUnwrap(measurementDailyForDisplay(day,"°F"))
        XCTAssertEqual(f.unit,"°F"); XCTAssertEqual(try XCTUnwrap(f.mean),99.5,accuracy:1e-9); XCTAssertEqual(try XCTUnwrap(f.max),100.4,accuracy:1e-9)
        XCTAssertEqual(try XCTUnwrap(f.total),1.8*75+32*2,accuracy:1e-9); XCTAssertEqual(try XCTUnwrap(f.sd),0.9,accuracy:1e-9)
        XCTAssertEqual([f.count,f.n_total,f.excluded_unconvertible],[2,3,1])
        XCTAssertNil(measurementDailyForDisplay(day,"cups"))
        var mixed=day; mixed.unit=nil; mixed.mixed_units=true
        XCTAssertEqual(measurementDailyForDisplay(mixed,"°F"),mixed)
        let us=try JSONDecoder().decode(Me.self,from:Data(#"{"id":"u","email":"a@example.com","display_name":"A","country":"US"}"#.utf8))
        let rows=Array(try glucose().dropLast())
        let vital=try XCTUnwrap(WidgetRefresh.vitalsFrom([rows.last!],bySeries:["blood_glucose":rows],policies:[:],me:us).first)
        XCTAssertEqual(vital.unit,"mg/dL"); XCTAssertEqual(try XCTUnwrap(vital.latest),12*18.0182,accuracy:1e-6)
        XCTAssertEqual(vital.series.count,5); XCTAssertEqual(try XCTUnwrap(vital.series.first),3.9*18.0182,accuracy:1e-6)
        var imperial=us; imperial.unit_system="imperial"
        XCTAssertEqual(measurementForAccount(weight,imperial)?.unit,"lb")
        XCTAssertEqual(measurementForAccount(weight,us)?.unit,"kg")
    }

    // The person-page card charts checked values in the account's display
    // unit (`measurementForAccount`) and reads its range in that SAME unit. iOS has no person
    // vital stories, Trends library or Me vitals rows (their Android sites are covered by
    // MeasurementConsumersTest.person_card_stories_trends_and_me_show_the_account_display_unit).
    func test_person_card_shows_the_account_display_unit() throws {
        var us=try JSONDecoder().decode(Me.self,from:Data(#"{"id":"u","email":"a@example.com","display_name":"A","country":"US"}"#.utf8))
        us.unit_system="imperial"
        let weights=try [row("weight",70,nil,nil,0),row("weight",72,nil,nil,1)]
        let card=personCardSeries(weights,"weight",us)
        XCTAssertEqual(card.unit,"lb")
        XCTAssertEqual(card.points.count,2)
        XCTAssertEqual(card.points[0].value,70/0.45359237,accuracy:1e-9); XCTAssertEqual(card.points[1].value,72/0.45359237,accuracy:1e-9)
        XCTAssertEqual(personCardSeries([],"weight",us).unit,"lb")
        XCTAssertEqual(personCardSeries(weights,"weight",nil).unit,"kg")
        XCTAssertEqual(weights[0].value,70)
        let glucose=try [row("blood_glucose",5.5)]
        let shown=personCardSeries(glucose,"blood_glucose",us)
        XCTAssertEqual(shown.unit,"mg/dL")
        // The delivered canonical band projected into the shown unit.
        let eff=drawableBand(effectiveRange(testDelivered("mmol/L",3.9,7.8),"blood_glucose",shown.unit))
        XCTAssertEqual(try XCTUnwrap(eff.low),3.9*18.0182,accuracy:1e-6)
        XCTAssertEqual(try XCTUnwrap(shown.points.first).value,5.5*18.0182,accuracy:1e-6)
    }

    func test_expended_energy_accepts_known_canonical_kj_and_only_custom_kcal() throws {
        let known=try row("calories_burned",418.4,100,"kJ"),custom=try row("other",50,nil,"kcal",1,"calories_burned")
        var incompatible=custom; incompatible.unit="kJ"; incompatible.value=500
        XCTAssertEqual(expendedEnergyKcal(known),100); XCTAssertEqual(expendedEnergyKcal(custom),50)
        XCTAssertNil(expendedEnergyKcal(incompatible))
        XCTAssertEqual([known,custom,incompatible].compactMap { expendedEnergyKcal($0) }.reduce(0,+),150)
        var excluded=known; excluded.canonical_status="unconvertible"; excluded.canonical_value=nil
        XCTAssertTrue([incompatible,excluded].compactMap { expendedEnergyKcal($0) }.isEmpty)
        XCTAssertEqual(known.value,418.4); XCTAssertEqual(known.unit,"kJ")
    }

    func test_mixed_energy_reports_exclusions_beside_the_eligible_subtotal() throws {
        let valid=try row("calories_burned",100),custom=try row("other",400,nil,"kJ",1,"calories_burned")
        XCTAssertEqual([valid,custom].compactMap { expendedEnergyKcal($0) }.reduce(0,+),100)
        XCTAssertEqual(expendedEnergyExclusionNote([valid,custom]),"1 excluded from kcal calculations — other units or readings need review.")
        XCTAssertEqual(expendedEnergyExclusionNote([custom]),"1 excluded from kcal calculations — other units or readings need review.")
        XCTAssertNil(expendedEnergyExclusionNote([valid]))
        XCTAssertNil(expendedEnergyExclusionNote([]))
        XCTAssertEqual(custom.value,400)
    }

    func test_pending_water_originals_span_the_visible_history_outside_saved_totals() throws {
        let saved=try row("other",500,nil,"ml",0,"hydration")
        var pending=try row("other",250,nil,"ml",1,"hydration")
        pending.id="pending:older"; pending.measured_at="2026-10-10T12:00:00Z"
        pending.canonical_status=nil; pending.canonical_version=nil
        var today=pending; today.id="pending:today"; today.measured_at="2026-10-16T12:00:00Z"
        var outside=pending; outside.id="pending:outside"; outside.measured_at="2026-10-09T12:00:00Z"
        var future=pending; future.id="pending:future"; future.measured_at="2026-10-17T12:00:00Z"
        var other=pending; other.id="pending:other"; other.custom_metric="calories_burned"
        let rows=[outside,pending,saved,today,future,other]
        let visible=pendingHydrationHistory(rows,"2026-10-16",zone:TimeZone(identifier:"UTC")!)
        XCTAssertEqual(visible.map { $0.id },["pending:older","pending:today"])
        XCTAssertEqual(visible.map { String($0.measured_at.prefix(10)) },["2026-10-10","2026-10-16"])
        XCTAssertEqual(visible.map { $0.display() },["250 ml","250 ml"])
        XCTAssertEqual(hydrationDailyMl([saved,today]),500)
        XCTAssertNil(hydrationDailyMl([pending]))
        let values=[hydrationDailyMl([pending]),hydrationDailyMl([saved,today])].compactMap { $0 }
        XCTAssertEqual(values.reduce(0,+)/Double(values.count),500)
    }

    func test_pending_water_history_uses_the_captured_account_window() throws {
        let zone = TimeZone(identifier: "Asia/Kathmandu")!
        let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-10", end: "2026-10-16"), zone: zone)
        var start = try row("other", 250, nil, "ml", 0, "hydration")
        start.id = "pending:start"; start.measured_at = window.start
        start.canonical_status = nil; start.canonical_version = nil
        var finalDay = start; finalDay.id = "pending:final"; finalDay.measured_at = "2026-10-15T20:00:00Z"
        var end = start; end.id = "pending:end"; end.measured_at = window.end
        let selected = pendingHydrationHistory([start, finalDay, end], "2026-10-16", zone: zone)
        XCTAssertEqual(["pending:start", "pending:final"], selected.map { $0.id })
        XCTAssertNil(hydrationDailyMl(selected))
    }

    func test_wearable_total_calories_do_not_add_active_calories() throws {
        let total=try row("calories_burned",2000),active=try row("active_calories",500,nil,nil,1)
        XCTAssertEqual(wearableMeasurementTotals([total,active]).calories,2000)
        XCTAssertNil(wearableMeasurementTotals([active]).calories)
        XCTAssertEqual(active.value,500)
    }

    func test_logged_bmi_latest_is_checked_independently_of_newer_height() throws {
        let bmi=try row("bmi",18),rejected=try excluded("bmi",1)
        let height=try row("height",120,nil,nil,2),weight=try row("weight",26,nil,nil,3)
        XCTAssertFalse(growthLatestUsable("bmi","bmi",[bmi,rejected,height,weight]))
        XCTAssertTrue(growthLatestUsable("bmi","bmi",[bmi,height,weight]))
        XCTAssertTrue(growthLatestUsable("bmi","bmi",[height,weight]))
        var badWeight=weight; badWeight.canonical_status="unconvertible"; badWeight.canonical_value=nil
        XCTAssertFalse(growthLatestUsable("bmi","bmi",[height,badWeight]))
    }

    func test_bucket_latest_is_withheld_when_exclusions_hide_the_original_identity() {
        let good=MeasurementDailyOut(member_id:"p",metric_type:"blood_pressure",day:"2026-10-16",count:1,last:120,unit:"mmHg",value2_last:75)
        XCTAssertTrue(measurementBucketLatestAvailable(good))
        var excluded=good; excluded.n_total=2; excluded.excluded_unconvertible=1
        XCTAssertFalse(measurementBucketLatestAvailable(excluded))
        var unavailable=good; unavailable.unavailable_reason="no_convertible_values"
        XCTAssertFalse(measurementBucketLatestAvailable(unavailable))
    }

}

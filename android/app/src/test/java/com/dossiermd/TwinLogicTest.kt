package com.dossiermd

import androidx.compose.ui.test.*
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runCurrent
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.ui.canonicalReadingFixture
import com.dossiermd.ui.NightWindow
import com.dossiermd.ui.metricValueOrNull
import com.dossiermd.ui.measurementEntryRefusal
import com.dossiermd.ui.measurementRefusalMessage
import com.dossiermd.ui.unusualNote
import com.dossiermd.ui.sessionDurationSecondsK
import com.dossiermd.ui.sleepSourceLabel
import com.dossiermd.ui.removeDoseLabel
import com.dossiermd.ui.doseChipLabel
import com.dossiermd.ui.awaitText
import com.dossiermd.ui.clearSessionStore
import com.dossiermd.ui.renderScreen
import com.dossiermd.ui.openSettingsSection
import com.dossiermd.data.CaregiverMemberRow
import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.CyclePreferenceOut
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.HereditaryRiskItem
import com.dossiermd.data.ReportOut
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.InsurancePolicyOut
import com.dossiermd.data.Me
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.data.PairedSummary
import com.dossiermd.data.DailyTotalsSummaryOut
import com.dossiermd.ui.bucketPlan
import com.dossiermd.ui.BucketEdge
import com.dossiermd.ui.bucketWithin
import com.dossiermd.ui.edgeBucket
import com.dossiermd.ui.windowBuckets
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MedicalExpenseOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.QuestionnaireBandOut
import com.dossiermd.data.QuestionnaireDefOut
import com.dossiermd.data.QuestionnaireItemFlagOut
import com.dossiermd.data.QuestionnaireOptionOut
import com.dossiermd.data.QuestionnaireQuestionOut
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.MetricRangeUpsert
import com.dossiermd.data.Nutrients
import com.dossiermd.data.PregnancyLogOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.RecordOut
import com.dossiermd.data.RollupCoverage
import com.dossiermd.data.Session
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.SleepStage
import com.dossiermd.data.UsageOut
import com.dossiermd.data.WorkoutExerciseDto
import com.dossiermd.data.WorkoutSessionOut
import com.dossiermd.data.WorkoutSetDto
import com.dossiermd.ui.BASELINE_MIN_DAYS
import com.dossiermd.ui.BETA_INTEGRATIONS
import com.dossiermd.ui.BUCKET_MAX_DAYS
import com.dossiermd.ui.CATEGORY_LABELS
import com.dossiermd.ui.ChartBand
import com.dossiermd.ui.CycleOptions
import com.dossiermd.ui.cycleOptionsFor
import com.dossiermd.ui.DEFAULT_OFF_REPORT_SECTIONS
import com.dossiermd.ui.OPTIONAL_REPORT_SECTIONS
import com.dossiermd.ui.REPORT_SECTIONS
import com.dossiermd.ui.REPORT_SECTION_FEATURES
import com.dossiermd.ui.availableReportSections
import com.dossiermd.ui.sendableReportSections
import com.dossiermd.ui.SAFE_REPORT_SECTIONS
import com.dossiermd.ui.SENSITIVE_REPORT_SECTIONS
import com.dossiermd.ui.initialReportSections
import com.dossiermd.ui.reportNeedsHereditaryAcknowledgment
import com.dossiermd.ui.measurementValueAllowed
import com.dossiermd.ui.DateFormatPrefs
import com.dossiermd.ui.displayZone
import com.dossiermd.ui.isoAtLocal
import com.dossiermd.ui.today
import com.dossiermd.ui.todayDate
import com.dossiermd.ui.DayMark
import com.dossiermd.ui.EPISODE_KINDS
import com.dossiermd.ui.ESTIMATED_SHARE_FLOOR
import com.dossiermd.ui.GESTATION_DAYS
import com.dossiermd.ui.GLUCOSE_DISPLAY_UNIT
import com.dossiermd.ui.GROWTH_CHARTS
import com.dossiermd.ui.POLL_FAILURE_BACKOFF_MS
import com.dossiermd.ui.canPrepareExport
import com.dossiermd.ui.prepareExportFailure
import com.dossiermd.ui.settledPollDelayMs
import com.dossiermd.ui.Grain
import com.dossiermd.ui.healthSyncFigure
import com.dossiermd.ui.glucoseConsensusBands
import com.dossiermd.ui.glucoseBandIndex
import com.dossiermd.ui.glucoseBandCounts
import com.dossiermd.ui.timeWeightedTir
import com.dossiermd.ui.normaliseGlucoseRows
import com.dossiermd.ui.DECIMAL_HINT
import com.dossiermd.ui.parseAmount
import com.dossiermd.ui.parseNumber
import com.dossiermd.ui.formatDecimalInput
import com.dossiermd.ui.bandAt
import com.dossiermd.ui.estimatePercentile
import com.dossiermd.ui.monthsBetween
import com.dossiermd.ui.SEVERITY_RANK
import com.dossiermd.ui.categoryLabel
import com.dossiermd.ui.filterQuestionnaires
import com.dossiermd.ui.firedFlags
import com.dossiermd.ui.groupByCategory
import com.dossiermd.ui.needsCrisisResources
import com.dossiermd.ui.severityWithFlags
import com.dossiermd.ui.HIDEABLE_FEATURES
import com.dossiermd.ui.HOUR_MAX_DAYS
import com.dossiermd.ui.IMPORT_FORMATS
import com.dossiermd.ui.KG_PER_LB
import com.dossiermd.ui.MUSCLE_LANDMARKS
import com.dossiermd.ui.OFF_ATTRIBUTION
import com.dossiermd.ui.ProgPoint
import com.dossiermd.ui.RAW_MAX_DAYS
import com.dossiermd.ui.REMINDER_EVENT_TYPES
import com.dossiermd.ui.ReadinessInput
import com.dossiermd.ui.SUBJECTIVE_MAX
import com.dossiermd.ui.TRIMESTER_LABEL
import com.dossiermd.ui.measurementFetchBounds
import com.dossiermd.ui.measurementRequestBounds
import com.dossiermd.ui.clampMeasurementWindow
import com.dossiermd.ui.measurementBucketBounds
import com.dossiermd.ui.TimeRangeSel
import com.dossiermd.ui.WEEKS
import com.dossiermd.ui.acwr
import com.dossiermd.ui.AnalyticsTier
import com.dossiermd.ui.RAW_PROMOTE_MAX_READINGS
import com.dossiermd.ui.SPARSE_READINGS
import com.dossiermd.ui.analyticsTier
import com.dossiermd.ui.analyticsTierCount
import com.dossiermd.ui.analyzeSeries
import com.dossiermd.ui.autoFitPreset
import com.dossiermd.ui.bucketReadingCount
import com.dossiermd.ui.shouldPromoteToRaw
import com.dossiermd.ui.showWindowLabel
import com.dossiermd.ui.sparseNudge
import com.dossiermd.ui.sparseStatsHint
import com.dossiermd.ui.windowPhrase
import com.dossiermd.ui.acwrLabel
import com.dossiermd.ui.autoFlag
import com.dossiermd.ui.LAB_DIALOG_INTRO
import com.dossiermd.ui.LAB_DISCLAIMER
import com.dossiermd.ui.REPORT_FLAG_LABEL
import com.dossiermd.ui.RANGE_UNREAD_NOTE
import com.dossiermd.ui.REPORT_FLAG_NOT_MARKED
import com.dossiermd.ui.REPORT_FLAG_OPTIONS
import com.dossiermd.ui.SUGGESTED_SUFFIX
import com.dossiermd.ui.refSourceSuffix
import com.dossiermd.ui.rowFlag
import com.dossiermd.ui.flagLabel
import com.dossiermd.ui.seedRefSource
import com.dossiermd.ui.SeedRange
import com.dossiermd.ui.seedRange
import com.dossiermd.ui.suggestedRangeIn
import com.dossiermd.ui.LabPointRange
import com.dossiermd.ui.LabTrendRanges
import com.dossiermd.ui.LabTrendSeries
import com.dossiermd.ui.PER_POINT_RANGES_SPOKEN
import com.dossiermd.ui.RANGES_DIFFER_NOTE
import com.dossiermd.ui.REFERENCE_BAND_LABEL
import com.dossiermd.ui.SOME_SUGGESTED_NOTE
import com.dossiermd.ui.SUGGESTED_BAND_LABEL
import com.dossiermd.ui.labTrendChart
import com.dossiermd.ui.labTrendPointRanges
import com.dossiermd.ui.labTrendRanges
import com.dossiermd.ui.formatLabValue
import com.dossiermd.ui.normaliseLabUnit
import com.dossiermd.data.LabTrendPoint
import com.dossiermd.ui.labTrendSeries
import com.dossiermd.ui.canonicalUnit
import com.dossiermd.ui.computeQualitativeFlag
import com.dossiermd.ui.convertLabValue
import com.dossiermd.ui.humanizeAnalyte
import com.dossiermd.ui.unitNote
import com.dossiermd.ui.addDaysIso
import com.dossiermd.ui.agpProfile
import com.dossiermd.ui.agpQuantile
import com.dossiermd.ui.agpRunPoints
import com.dossiermd.ui.agpRuns
import com.dossiermd.ui.analyzeCycles
import com.dossiermd.ui.avatarHue
import com.dossiermd.ui.initials
import com.dossiermd.ui.avgSessionRpe
import com.dossiermd.ui.axisLeftPadDp
import com.dossiermd.ui.bandRuns
import com.dossiermd.ui.chartGapThreshold
import com.dossiermd.ui.bedtimeSdMinutes
import com.dossiermd.ui.bucketToBand
import com.dossiermd.ui.bucketToPoint
import com.dossiermd.ui.bucketWeightedMean
import com.dossiermd.ui.byKey
import com.dossiermd.ui.canReadJournal
import com.dossiermd.ui.canRenderBuckets
import com.dossiermd.ui.canSetJournalVisibility
import com.dossiermd.ui.claimStatusLabel
import com.dossiermd.ui.claimStatusTone
import com.dossiermd.ui.clampWindowStart
import com.dossiermd.ui.classifyDay
import com.dossiermd.ui.MEDICATION_CLASS_LABELS
import com.dossiermd.ui.regimenClassLabel
import com.dossiermd.ui.regimenVocabulary
import com.dossiermd.ui.classifySupplement
import com.dossiermd.ui.computeBmi
import com.dossiermd.ui.computeBri
import com.dossiermd.ui.computeReadiness
import com.dossiermd.ui.computeResilience
import com.dossiermd.ui.computeWhr
import com.dossiermd.ui.computeWhtr
import com.dossiermd.ui.consistency
import com.dossiermd.ui.contractionStats
import com.dossiermd.ui.coverageTypeLabel
import com.dossiermd.ui.customMetricLabel
import com.dossiermd.ui.dailyTotals
import com.dossiermd.ui.defaultUnit
import com.dossiermd.ui.detectPeriodStarts
import com.dossiermd.ui.displayWeightToKg
import com.dossiermd.ui.distinctNights
import com.dossiermd.ui.dueDate
import com.dossiermd.ui.DrawableBand
import com.dossiermd.ui.drawableBand
import com.dossiermd.ui.SummaryState
import com.dossiermd.ui.accountDayWindow
import com.dossiermd.data.ResolvedRangeOut
import com.dossiermd.data.RangeStatesOut
import com.dossiermd.ui.altUnitHint
import com.dossiermd.ui.bigJump
import com.dossiermd.ui.bpBandStatus
import com.dossiermd.ui.effectiveRange
import com.dossiermd.ui.looksSwapped
import com.dossiermd.ui.bigJumpNote
import com.dossiermd.ui.hasJumpRule
import com.dossiermd.ui.measurementSoftPrompt
import com.dossiermd.ui.previousReading
import com.dossiermd.ui.rangeBandError
import com.dossiermd.ui.rangeFieldError
import com.dossiermd.ui.measurementDraftError
import com.dossiermd.ui.RangeCopy
import com.dossiermd.ui.rangeFieldPrefill
import com.dossiermd.ui.rangeVerdictWord
import com.dossiermd.ui.SuggestedEdges
import com.dossiermd.ui.suggestedEdges
import com.dossiermd.ui.suggestedRangeUpsert
import com.dossiermd.ui.clearedRangeUpsert
import com.dossiermd.ui.removeRangeDeletesRow
import com.dossiermd.ui.hasRangeSuggestion
import com.dossiermd.ui.hasStoredRange
import com.dossiermd.ui.offersRangeChoice
import com.dossiermd.ui.suggestionBandText
import com.dossiermd.ui.rangeUpsert
import com.dossiermd.ui.softSaveLabel
import com.dossiermd.ui.sparkStatus
import com.dossiermd.ui.analyticsCountLine
import com.dossiermd.widget.statusOf
import com.dossiermd.widget.vitalStatus
import com.dossiermd.ui.RangeDist
import com.dossiermd.ui.bpBelowStage1Pct
import com.dossiermd.ui.bpFigures
import com.dossiermd.ui.bpKeyFigureTiles
import com.dossiermd.ui.bpRangeCaption
import com.dossiermd.ui.bpMeanSufficient
import com.dossiermd.ui.bpRangeDistribution
import com.dossiermd.ui.dayOfWeekAverages
import com.dossiermd.ui.diastolicSeries
import com.dossiermd.ui.metricInsightTiles
import com.dossiermd.ui.ADULT_BMI_MIN_AGE
import com.dossiermd.ui.BMI_CHILD_NOTE
import com.dossiermd.ui.SHAPE_CHILD_NOTE
import com.dossiermd.ui.briCategory
import com.dossiermd.ui.whrCategory
import com.dossiermd.ui.whtrCategory
import com.dossiermd.ui.bmiCategory
import com.dossiermd.ui.partOfDayAverages
import com.dossiermd.ui.rangeDistribution
import com.dossiermd.ui.EXTREME_IQR_K
import com.dossiermd.ui.EXTREME_SPREAD_FLOOR
import com.dossiermd.ui.extremeAverageNote
import com.dossiermd.ui.extremeReadings
import com.dossiermd.ui.fencesFromQuartiles
import com.dossiermd.ui.offAxisCaption
import com.dossiermd.ui.usualReadingsFit
import com.dossiermd.ui.bandCaptions
import com.dossiermd.ui.chartBand2
import com.dossiermd.ui.episodeDay
import com.dossiermd.ui.episodeTriggerCorrelations
import com.dossiermd.ui.estimatedShare
import com.dossiermd.ui.estimatedShareLine
import com.dossiermd.ui.expenseCategoryLabel
import com.dossiermd.ui.filterDurationInput
import com.dossiermd.ui.flagByRoute
import com.dossiermd.ui.fmtClock
import com.dossiermd.ui.fmtDuration
import com.dossiermd.ui.foodSourceLabel
import com.dossiermd.ui.showsOffAttribution
import com.dossiermd.ui.formatMmSsW
import com.dossiermd.ui.sessionDurationInputW
import com.dossiermd.ui.formatPaceForSystem
import com.dossiermd.ui.gestationalAge
import com.dossiermd.ui.glucoseDefaultUnit
import com.dossiermd.ui.grainAdjective
import com.dossiermd.ui.grainForRange
import com.dossiermd.ui.grainForSpan
import com.dossiermd.ui.grainLabel
import com.dossiermd.ui.grainNoun
import com.dossiermd.ui.help.Block
import com.dossiermd.ui.help.HELP_ARTICLES
import com.dossiermd.ui.help.HelpRoutes
import com.dossiermd.ui.help.Support
import com.dossiermd.ui.help.helpArticleVisible
import com.dossiermd.ui.holisticSleepQuality
import com.dossiermd.ui.hypnogramLaneTotals
import com.dossiermd.ui.isApprox
import com.dossiermd.ui.isCumulativeMetric
import com.dossiermd.ui.isJournalAuthor
import com.dossiermd.ui.kickStats
import com.dossiermd.ui.lmpDate
import com.dossiermd.ui.looksIntegral
import com.dossiermd.ui.lowNutrients
import com.dossiermd.ui.medianOf
import com.dossiermd.ui.metricDefaultUnit
import com.dossiermd.ui.metricGoodDirection
import com.dossiermd.ui.metricLabel
import com.dossiermd.ui.metricNormalRange
import com.dossiermd.ui.metricNormalRange2
import com.dossiermd.ui.muscleSetStatus
import com.dossiermd.ui.niceTicks
import com.dossiermd.ui.nightWindow
import com.dossiermd.ui.nutrientGap
import com.dossiermd.ui.nutrientStatus
import com.dossiermd.ui.nutritionChartData
import com.dossiermd.ui.parseDurationToSecondsW
import com.dossiermd.ui.parseNumW
import com.dossiermd.ui.pearson
import com.dossiermd.ui.plateBreakdown
import com.dossiermd.ui.policyProgress
import com.dossiermd.ui.progressTrendBaseline
import com.dossiermd.ui.progressionHint
import com.dossiermd.ui.promotedMetricFor
import com.dossiermd.ui.reimbursableOwed
import com.dossiermd.ui.samplesInWindow
import com.dossiermd.ui.seriesKeyOf
import com.dossiermd.ui.seriesLabel
import com.dossiermd.ui.seriesAxisTitle
import com.dossiermd.ui.movingTimeLabel
import com.dossiermd.ui.sessionDistanceM
import com.dossiermd.ui.sessionDurationMinutesK
import com.dossiermd.ui.sessionLoad
import com.dossiermd.ui.sessionMinutes
import com.dossiermd.ui.sessionPrCount
import com.dossiermd.ui.sessionPrCounts
import com.dossiermd.ui.shortNightThreshold
import com.dossiermd.ui.sleepDurationLabel
import com.dossiermd.ui.sleepDurationText
import com.dossiermd.ui.eligibleAsleepMinutes
import com.dossiermd.ui.inBedMinutes
import com.dossiermd.ui.summarise
import com.dossiermd.ui.sleepDurationMetric
import com.dossiermd.ui.deviceStageMinutes
import com.dossiermd.ui.sleepDebt
import com.dossiermd.ui.sleepDurationScore
import com.dossiermd.ui.sleepSchedule
import com.dossiermd.ui.sleepWindow
import com.dossiermd.ui.caregiverAdherenceValue
import com.dossiermd.ui.caregiverCanAddPerson
import com.dossiermd.ui.caregiverScreens
import com.dossiermd.ui.caregiverCoverageLine
import com.dossiermd.ui.caregiverPercentCaption
import com.dossiermd.ui.caregiverStatus
import com.dossiermd.ui.caregiverStatusLabel
import com.dossiermd.ui.caregiverWindowLabel
import com.dossiermd.ui.soloMembers
import com.dossiermd.ui.soloUsers
import com.dossiermd.ui.supportCategoryLabel
import com.dossiermd.ui.supportStatusLabel
import com.dossiermd.ui.supportStatusTone
import com.dossiermd.ui.tickDecimals
import com.dossiermd.ui.timedEfficiency
import com.dossiermd.ui.warmupLadder
import com.dossiermd.ui.weekInfo
import com.dossiermd.ui.weeklyGoalStreak
import com.dossiermd.ui.ytdOutOfPocket
import com.dossiermd.ui.zToScore
import java.io.File
import java.time.LocalDate
import com.dossiermd.data.DoseLogOut
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplementSpanOut
import com.dossiermd.ui.BuildOptions
import com.dossiermd.ui.CYCLE_REMINDER_CAP
import com.dossiermd.ui.LaneDetail
import com.dossiermd.ui.LaneKind
import com.dossiermd.ui.LaneLevel
import com.dossiermd.ui.MAX_SLOTS
import com.dossiermd.ui.PATTERN_OPTIONS
import com.dossiermd.ui.RegimenInput
import com.dossiermd.ui.RegimenWindow
import com.dossiermd.ui.SCHEDULE_PRESETS
import com.dossiermd.ui.SLOT_LABELS
import com.dossiermd.ui.addSlot
import com.dossiermd.ui.applyPreset
import com.dossiermd.ui.buildRegimenLanes
import com.dossiermd.ui.dayCell
import com.dossiermd.ui.defaultSchedule
import com.dossiermd.ui.derivedFrequency
import com.dossiermd.ui.describeSchedule
import com.dossiermd.ui.evenlySpacedTimes
import com.dossiermd.ui.expectedDoses
import com.dossiermd.ui.isDoseDay
import com.dossiermd.ui.isDueToday
import com.dossiermd.ui.isoDay
import com.dossiermd.ui.legacySchedule
import com.dossiermd.ui.normalizeForSave
import com.dossiermd.ui.removeSlot
import com.dossiermd.ui.scheduleOf
import com.dossiermd.ui.scheduleProblem
import com.dossiermd.ui.scheduleZone
import com.dossiermd.ui.scheduleZoneLine
import com.dossiermd.ui.setPattern
import com.dossiermd.ui.setRemind
import com.dossiermd.ui.setSlotLabel
import com.dossiermd.ui.ScheduleTimingRefusal
import com.dossiermd.ui.TIMING_KEEP_LABEL_TIME
import com.dossiermd.ui.TIMING_USE_TIME_ONLY
import com.dossiermd.ui.TimingConflict
import com.dossiermd.ui.labelTimeAnnouncement
import com.dossiermd.ui.pendingRefusal
import com.dossiermd.ui.ADHERENCE_BUILDING
import com.dossiermd.ui.ADHERENCE_NO_HISTORY
import com.dossiermd.ui.AVAILABILITY_MIN_ACTIVE_DAYS
import com.dossiermd.ui.AVAILABILITY_MIN_EXPECTED_DOSES
import com.dossiermd.ui.HistoryWindow
import com.dossiermd.ui.adherenceAvailability
import com.dossiermd.ui.historyWindow
import com.dossiermd.data.AdherenceAvailabilityOut
import com.dossiermd.ui.refusalSlotIndex
import com.dossiermd.ui.scheduleTimingRefusalFromBody
import com.dossiermd.ui.timingConflicts
import com.dossiermd.ui.timingKeepTimeChoice
import com.dossiermd.ui.timingUseDefaultChoice
import com.dossiermd.ui.timingUseLabelTime
import com.dossiermd.ui.timingUseTimeOnly
import com.dossiermd.ui.setSlotTime
import com.dossiermd.ui.slotLabelText
import com.dossiermd.ui.todayIn
import com.dossiermd.ui.toggleWeekday
import com.dossiermd.widget.DosesSnap
import com.dossiermd.widget.medsSlices
import com.dossiermd.ui.laneAriaLabel
import com.dossiermd.ui.laneDetailFor
import com.dossiermd.ui.CODE_INVALID_COPY
import com.dossiermd.ui.CODE_LENGTH
import com.dossiermd.ui.PENDING_COPY
import com.dossiermd.ui.RESEND_COPY
import com.dossiermd.ui.UNVERIFIED_COPY
import com.dossiermd.ui.VERIFIED_COPY
import com.dossiermd.ui.canVerify
import com.dossiermd.ui.changeCodeSentCopy
import com.dossiermd.ui.codeErrorMessage
import com.dossiermd.ui.codeSentCopy
import com.dossiermd.ui.emailBadge
import com.dossiermd.ui.isCompleteCode
import com.dossiermd.ui.isVerificationSent
import com.dossiermd.ui.normalizeCode
import com.google.gson.Gson
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import retrofit2.HttpException
import retrofit2.Response
import com.dossiermd.data.InboxCountsOut
import com.dossiermd.data.operatorFlagValue
import com.dossiermd.ui.DOCUMENT_TYPE_FILTERS
import com.dossiermd.ui.SECTION_ORDER
import com.dossiermd.ui.EMAIL_FILE_LABEL
import com.dossiermd.ui.LINKED_FILE_LABEL
import com.dossiermd.ui.NO_FILE
import com.dossiermd.ui.NO_FILE_LABEL
import com.dossiermd.ui.PRIVATE_RECORDS_NOTE
import com.dossiermd.ui.RECORDS_ADD
import com.dossiermd.ui.RECORDS_HEADING
import com.dossiermd.ui.RECORDS_HINT
import com.dossiermd.ui.RecordKind
import com.dossiermd.ui.RecordOp
import com.dossiermd.ui.defaultLinkedFile
import com.dossiermd.ui.draftEditLabel
import com.dossiermd.ui.draftRemoveLabel
import com.dossiermd.ui.effectiveLinkedFile
import com.dossiermd.ui.KEEP_FILE_LABEL
import com.dossiermd.ui.RECORD_OTHER_PERSON
import com.dossiermd.ui.noFileLabel
import com.dossiermd.ui.pickerEmpty
import com.dossiermd.ui.pickerNoun
import com.dossiermd.ui.pickerTitle
import com.dossiermd.ui.recordDraftTitle
import com.dossiermd.ui.recordMenuItems
import com.dossiermd.ui.updateTargetFits
import com.dossiermd.ui.defaultProposalAction
import com.dossiermd.ui.deletesInDays
import com.dossiermd.ui.deletesInLabel
import com.dossiermd.ui.dropReasonLabel
import com.dossiermd.ui.PRIVATE_PROPOSALS_NOTE
import com.dossiermd.ui.ATTACHMENTS_UNSCANNED_NOTE
import com.dossiermd.ui.emailPreviewText
import com.dossiermd.ui.homeInboxLine
import com.dossiermd.ui.inboxAttentionCount
import com.dossiermd.ui.inboxItemTitle
import com.dossiermd.ui.inboxNotificationTitle
import com.dossiermd.ui.inboxSection
import com.dossiermd.ui.labHintLabel
import com.dossiermd.ui.parseEmail
import com.dossiermd.ui.proposalActionLabel
import com.dossiermd.ui.proposalActions
import com.dossiermd.ui.proposalKindLabel
import com.dossiermd.ui.proposalZoneNote
import com.dossiermd.ui.sectionLabel
import com.dossiermd.ui.trustNote
import com.dossiermd.ui.trustedSenderChip
import com.dossiermd.ui.waitingLabel
import com.dossiermd.data.CorrelationData
import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.SeriesData
import com.dossiermd.data.SeriesPayload
import com.dossiermd.data.SeriesRef
import com.dossiermd.data.StatData
import com.dossiermd.data.TileDetail
import com.dossiermd.data.TileResult
import com.dossiermd.ui.ANALYSIS_KINDS
import com.dossiermd.ui.CORRELATION_CAPTION
import com.dossiermd.ui.HubColumns
import com.dossiermd.ui.HubCopy
import com.dossiermd.ui.TILE_KIND_GROUPS
import com.dossiermd.ui.TILE_KIND_LABELS
import com.dossiermd.ui.TileKindGroup
import com.dossiermd.ui.correlationStrengthLabel
import com.dossiermd.ui.hubBreakpoint
import com.dossiermd.ui.hubCanBuild
import com.dossiermd.ui.hubEmptyListMessage
import com.dossiermd.ui.tilePresentationState
import com.dossiermd.ui.hubUsesConfiguredHeight
import com.dossiermd.ui.hubColumns
import com.dossiermd.ui.hubFixed
import com.dossiermd.ui.hubNumber
import com.dossiermd.ui.tileDescription
import com.dossiermd.ui.tileStatusMessage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * JVM unit tests for the pure client-side "twin" logic — the math that CLAUDE.md requires
 * to stay byte-identical between the web SPA (web/src/lib) and this Compose app. These
 * assert the shared contract (the same values the web vitest twins assert), so a divergence
 * on either side is caught in CI. First batch: unit conversion, body composition, reference
 * ranges, and the analytics primitives. See web twins:
 *   convertMetricValue  ↔ web/src/lib/units.ts
 *   computeBmi/Whtr/Whr/Bri, metricNormalRange ↔ web/src/lib/schedule.ts
 *   medianOf ↔ web/src/lib/percentiles.ts ;  pearson ↔ web/src/lib/analytics.ts
 */
class TwinLogicTest {


    // ---- Delivered server policies (the server resolves; the client only classifies) --

    private fun available(v: Double?) = if (v == null) "absent" else "available"

    private fun delivered(unit: String, low: Double?, high: Double?, low2: Double? = null, high2: Double? = null,
        label: String = "General reference") = ResolvedRangeOut(
        low = low, high = high, value2_low = low2, value2_high = high2, unit = unit, label = label,
        lo_inclusive = true, hi_inclusive = true, lo2_inclusive = true, hi2_inclusive = true,
        states = RangeStatesOut(low = available(low), high = available(high), target = "absent",
            value2_low = available(low2), value2_high = available(high2)),
    )

    private fun canonicalReading(metric: String, unit: String, value: Double, value2: Double? = null,
        at: String = "2026-10-16T08:00:00Z") = MeasurementOut(
        id = "r-$metric-$value-$value2", member_id = "m1", metric_type = metric, unit = unit, measured_at = at,
        value = value, value2 = value2, canonical_value = value, canonical_value2 = value2, canonical_unit = unit,
        canonical_status = "ready", canonical_version = 1,
    )

    /** A complete summary covering [reading]'s UTC day, carrying [range] as its resolved policy. */
    private fun policyFor(range: ResolvedRangeOut, reading: MeasurementOut): SummaryState {
        val w = accountDayWindow(reading.measured_at, java.time.ZoneOffset.UTC)!!
        return SummaryState.Ready(SeriesSummaryOut(metric_type = reading.metric_type, member_id = reading.member_id,
            unit = range.unit, window_start = w.start, window_end_exclusive = w.end, tz = "UTC", complete = true,
            policy_version = 1, canonical_version = 1, resolved_range = range))
    }

    @Test fun measurementMidnightGapsAndRepeatsUseTheFirstLegalInstant() {
        val vectors = listOf(
            listOf("2012-09-21", "Asia/Gaza", "2012-09-20T21:00:00Z", "2012-09-21T22:00:00Z"),
            listOf("2018-11-03", "America/Sao_Paulo", "2018-11-03T03:00:00Z", "2018-11-04T03:00:00Z"),
            listOf("2018-11-04", "America/Sao_Paulo", "2018-11-04T03:00:00Z", "2018-11-05T02:00:00Z")
        )
        for (v in vectors) {
            val w = measurementFetchBounds(TimeRangeSel("custom", v[0], v[0]), java.time.ZoneId.of(v[1]))
            assertEquals(java.time.Instant.parse(v[2]), w.startInstant)
            assertEquals(java.time.Instant.parse(v[3]), w.endExclusiveInstant)
        }
    }
    // TWIN: web timeRange.test.ts ↔ iOS TwinLogicTests.swift.
    @Test fun measurementWindowsUseTheSharedCivilDayVectors() {
        val vectors = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_windows_v1.json").readText()
        ).asJsonArray
        for (v in vectors.map { it.asJsonObject }) {
            val date = v["date"].asString
            val w = measurementFetchBounds(TimeRangeSel("custom", date, date), java.time.ZoneId.of(v["tz"].asString))
            assertEquals(java.time.Instant.parse(v["start"].asString), w.startInstant)
            assertEquals(java.time.Instant.parse(v["end"].asString), w.endExclusiveInstant)
            assertEquals(v["hours"].asLong * 3600, java.time.Duration.between(w.startInstant, w.endExclusiveInstant).seconds)
            assertEquals(1, w.calendarDays)
            assertFalse(w.contains(w.startInstant.minusNanos(1000)))
            assertTrue(w.contains(w.startInstant))
            assertTrue(w.contains(w.endExclusiveInstant.minusNanos(1000)))
            assertFalse(w.contains(w.endExclusiveInstant))
        }
    }
    // TWIN: web rollup.test.ts ↔ iOS TwinLogicTests.swift: interior UTC
    // buckets plus exact edge slices, on the shared literal vectors.
    @Test fun bucketPlansUseTheSharedVectors() {
        val vectors = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_bucket_plans_v1.json").readText()
        ).asJsonArray
        for (v in vectors.map { it.asJsonObject }) {
            val sel = v["sel"].asJsonObject
            val win = clampMeasurementWindow(measurementFetchBounds(
                TimeRangeSel(sel["preset"].asString, sel["start"]?.asString, sel["end"]?.asString),
                java.time.ZoneId.of(v["tz"].asString), java.time.Instant.parse(v["now"].asString),
            ), BUCKET_MAX_DAYS.toInt())
            val name = v["name"].asString
            val w = v["window"].asJsonObject
            assertEquals(name, w["start"].asString, win.start)
            assertEquals(name, java.time.Instant.parse(w["end"].asString), win.endExclusiveInstant)
            val grain = grainForSpan((win.calendarDays ?: (BUCKET_MAX_DAYS.toInt() + 1)).toLong())
            assertEquals(name, v["grain"].asString, grain.param)
            val plan = bucketPlan(win, grain)
            val expected = v["plan"].asJsonObject
            assertEquals(name, expected["start"].asString, plan.start)
            assertEquals(name, expected["end"].asString, plan.end)
            assertEquals(name, expected["edges"].asJsonArray.map { e -> e.asJsonObject.let {
                BucketEdge(it["day"].asString, it["hour"].asInt,
                    java.time.Instant.parse(it["start"].asString).toEpochMilli(), java.time.Instant.parse(it["end"].asString).toEpochMilli())
            } }, plan.edges)
            // Every bucket the bucket plan's dates can return: only the ones the window holds whole stay.
            val step = if (grain == Grain.HOUR) 3_600_000L else 86_400_000L
            var t = java.time.LocalDate.parse(plan.start).atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toEpochMilli()
            val stop = java.time.LocalDate.parse(plan.end).plusDays(1).atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toEpochMilli()
            val interior = mutableListOf<Long>()
            while (t < stop) {
                val at = java.time.Instant.ofEpochMilli(t).atOffset(java.time.ZoneOffset.UTC)
                val bucket = MeasurementDailyOut(member_id = "m", metric_type = "heart_rate", day = at.toLocalDate().toString(),
                    grain = grain.param, hour = if (grain == Grain.HOUR) at.hour else -1, count = 1)
                if (bucketWithin(bucket, win)) interior.add(t)
                t += step
            }
            val inner = expected["interior"].asJsonObject
            assertEquals(name, inner["count"].asInt, interior.size)
            assertEquals(name, java.time.Instant.parse(inner["first"].asString).toEpochMilli(), interior.first())
            assertEquals(name, java.time.Instant.parse(inner["last"].asString).toEpochMilli(), interior.last())
            assertEquals(name, win.endExclusiveInstant.toEpochMilli() - win.startInstant.toEpochMilli(),
                interior.size * step + plan.edges.sumOf { it.endMs - it.startMs })
        }
    }
    @Test fun edgeBucketsComeFromTheirSliceAndStampInsideTheWindow() {
        val win = measurementFetchBounds(TimeRangeSel("1y"), java.time.ZoneId.of("Asia/Kathmandu"), java.time.Instant.parse("2026-10-16T12:00:00Z"))
        val plan = bucketPlan(win, Grain.DAY)
        val summary = SeriesSummaryOut(member_id = "m", metric_type = "blood_pressure", unit = "mmHg", n = 4, n_total = 5,
            excluded_unconvertible = 1, mean = 120.0, min = 110.0, max = 130.0, first = 112.0, last = 128.0,
            value2 = PairedSummary(n = 4, mean = 80.0, min = 70.0, max = 90.0, first = 72.0, last = 88.0))
        val first = edgeBucket(summary, plan.edges.first(), Grain.DAY)
        assertEquals(listOf("2025-10-16", 4, 5, 1, 480.0, 80.0), listOf(first.day, first.count, first.n_total, first.excluded_unconvertible, first.total, first.value2_mean))
        val steps = edgeBucket(summary.copy(metric_type = "steps", daily_totals = DailyTotalsSummaryOut(total = 1000.0, mean = 1000.0, min = 1000.0, max = 1000.0, first = 1000.0, last = 1000.0)), plan.edges.first(), Grain.DAY)
        assertEquals(1000.0, steps.total)
        // Midday of the first UTC day precedes Kathmandu's 18:15Z midnight: the stamp moves inside.
        assertEquals(java.time.Instant.parse("2025-10-16T18:15:00Z"), java.time.Instant.parse(bucketToPoint(first, within = win)!!.measured_at))
        val whole = first.copy(day = "2026-01-10")
        assertEquals("2026-01-10T12:00:00Z", bucketToPoint(whole, within = win)!!.measured_at)
        val days = windowBuckets(listOf(first.copy(day = "2026-10-16", count = 9), whole, first.copy(day = "2025-10-16", count = 9)), win, listOf(first))
        assertEquals(listOf("2025-10-16" to 4, "2026-01-10" to 4), days.map { it.day to it.count })
    }
    // TWIN: web measurementRead.test.ts ↔ iOS TwinLogicTests.swift ↔ viewer series.test.ts
    // (one account display unit on every client).
    @Test fun measurementDisplayUnitUsesTheSharedVectors() {
        val vectors = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_display_unit_v1.json").readText()
        ).asJsonArray
        assertTrue(vectors.size() > 10)
        fun str(o: com.google.gson.JsonObject, k: String) = o[k]?.takeUnless { it.isJsonNull }?.asString
        for (v in vectors.map { it.asJsonObject }) {
            assertEquals(v.toString(), str(v, "unit"),
                com.dossiermd.ui.measurementDisplayUnit(v["metric"].asString, str(v, "system"), str(v, "country"), str(v, "temperature_unit")))
        }
    }
    @Test fun measurementPresetsCountAccountDaysAcrossBothDstChanges() {
        val vectors = listOf(
            listOf("7d", "2026-03-23", "2026-03-23T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", "7"),
            listOf("14d", "2026-03-16", "2026-03-16T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", "14"),
            listOf("30d", "2026-02-28", "2026-02-28T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", "30"),
            listOf("7d", "2026-10-19", "2026-10-18T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", "7"),
            listOf("14d", "2026-10-12", "2026-10-11T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", "14"),
            listOf("30d", "2026-09-26", "2026-09-25T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", "30")
        )
        for (v in vectors) {
            val w = measurementFetchBounds(TimeRangeSel(v[0]), java.time.ZoneId.of("Europe/London"), java.time.Instant.parse(v[4]))
            assertEquals(v[1], w.startDate)
            assertEquals(java.time.Instant.parse(v[2]), w.startInstant)
            assertEquals(java.time.Instant.parse(v[3]), w.endExclusiveInstant)
            assertEquals(v[5].toInt(), w.calendarDays)
        }
        val auckland = measurementFetchBounds(TimeRangeSel("14d"), java.time.ZoneId.of("Pacific/Auckland"), java.time.Instant.parse("2026-10-15T12:00:00Z"))
        assertEquals("2026-10-03", auckland.startDate)
        assertEquals("2026-10-16", auckland.endDate)
        assertEquals(java.time.Instant.parse("2026-10-02T11:00:00Z"), auckland.startInstant)
        assertEquals(java.time.Instant.parse("2026-10-16T11:00:00Z"), auckland.endExclusiveInstant)
        assertNull(measurementBucketBounds(auckland))
    }
    @Test fun measurementClampAllTransportAndDeviceFallback() {
        val london = java.time.ZoneId.of("Europe/London")
        val w = measurementFetchBounds(TimeRangeSel("custom", "2026-10-25", "2026-10-01"), london, java.time.Instant.parse("2026-09-26T12:00:00Z"))
        assertEquals(25, w.calendarDays)
        assertEquals("2026-10-01", w.startDate)
        val c = clampMeasurementWindow(w, 7)
        assertEquals(java.time.Instant.parse("2026-10-18T23:00:00Z"), c.startInstant)
        assertEquals(java.time.Instant.parse("2026-10-26T00:00:00Z"), c.endExclusiveInstant)
        assertEquals(7, c.calendarDays)
        assertEquals(c, clampMeasurementWindow(c, 30))
        assertTrue(c.contains(java.time.Instant.parse("2026-10-25T00:30:00Z")))
        assertTrue(c.contains(java.time.Instant.parse("2026-10-25T01:30:00Z")))
        assertNull(measurementBucketBounds(c))
        val all = measurementFetchBounds(TimeRangeSel("all"), java.time.ZoneId.of("UTC"), java.time.Instant.parse("2026-10-16T12:00:00Z"))
        assertEquals(java.time.Instant.parse("1900-01-01T00:00:00Z"), all.startInstant)
        assertEquals(java.time.Instant.parse("2026-10-17T00:00:00Z"), all.endExclusiveInstant)
        assertNull(all.calendarDays)
        assertEquals(Pair("1900-01-01", "2026-10-16"), measurementBucketBounds(all))
        val original = java.util.TimeZone.getDefault()
        val previous = DateFormatPrefs.context
        val account = DateFormatPrefs.timeZone
        try {
            java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Asia/Kathmandu"))
            // No account zone: the device display runtime supplies it (the account format context
            // captures the runtime when applied, so changing the JVM default alone is not seen).
            DateFormatPrefs.apply(
                com.dossiermd.ui.AccountFormatPreferences(),
                com.dossiermd.ui.DisplayRuntime("en-US", "Asia/Kathmandu"),
            )
            val device = measurementFetchBounds(TimeRangeSel("custom", "2026-10-16", "2026-10-16"))
            assertEquals(java.time.Instant.parse("2026-10-15T18:15:00Z"), device.startInstant)
            assertEquals(java.time.Instant.parse("2026-10-16T18:15:00Z"), device.endExclusiveInstant)
            val empty = measurementRequestBounds()
            assertNull(empty.start); assertNull(empty.end)
            assertEquals("Asia/Kathmandu", empty.tz)
            val dates = measurementRequestBounds("2026-10-16", "2026-10-16")
            assertEquals(device.startInstant, java.time.Instant.parse(dates.start))
            assertEquals(device.endExclusiveInstant, java.time.Instant.parse(dates.end))
            val span = measurementRequestBounds("2026-10-16T01:00:00+05:45", "2026-10-16T02:00:00.123456+05:45")
            assertEquals("2026-10-16T01:00:00+05:45", span.start)
            assertEquals("2026-10-16T02:00:00.123456+05:45", span.end)
        } finally {
            java.util.TimeZone.setDefault(original)
            DateFormatPrefs.apply(com.dossiermd.ui.AccountFormatPreferences(
                previous.country, previous.dateStyle, previous.timeStyle, account,
            ))
        }
    }
    // Twins: web settingsSections.test.ts / nav.test.ts ↔ iOS TwinLogicTests.swift.
    private fun settingsNavigationFixture(): com.google.gson.JsonObject {
        val stream = requireNotNull(javaClass.getResourceAsStream("/settings_navigation_v1.json"))
        return stream.bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
    }

    @Test fun settingsSectionsMatchAllTenLabelsAndBoundedArguments() {
        val sections = settingsNavigationFixture()["sections"].asJsonArray.map {
            it.asJsonObject["id"].asString to it.asJsonObject["label"].asString
        }
        assertEquals(10, sections.size)
        assertEquals(sections, com.dossiermd.ui.SETTINGS_SECTIONS.map { it.id to it.label })
        sections.forEach { (id, label) ->
            assertEquals(label, com.dossiermd.ui.settingsSectionForArg(id)?.label)
        }
        assertEquals("notifications", com.dossiermd.ui.settingsSectionForArg("email-in")?.id)
        for (arg in listOf(null, "", "../../security", "#profile", "Profile", " profile", "future-section")) {
            assertNull(com.dossiermd.ui.settingsSectionForArg(arg))
        }
    }

    @Test fun hideableKeysAreUnchangedAcrossClients() {
        val expected = settingsNavigationFixture()["hideable_keys"].asJsonArray.map { it.asString }
        assertEquals(expected.toSet(), com.dossiermd.ui.HIDEABLE_FEATURES.map { it.key }.toSet())
        assertEquals(expected.size, com.dossiermd.ui.HIDEABLE_FEATURES.size)
    }

    @Test fun settingsNavigationUsageCasesMatchTheCapabilityTwins() {
        for (element in settingsNavigationFixture()["usage_cases"].asJsonArray) {
            val row = element.asJsonObject
            val usage = Gson().fromJson(row, UsageOut::class.java)
            assertEquals(row["id"].asString, row["soloMembers"].asBoolean, soloMembers(usage))
            assertEquals(row["id"].asString, row["soloUsers"].asBoolean, soloUsers(usage))
        }
        assertFalse(soloMembers(null))
        assertFalse(soloUsers(null))
    }

    // Renderer twins: web countryFormats.test.ts ↔ iOS TwinLogicTests.swift.
    @Test(timeout = 10_000) fun accountFormatRendererVectors() {
        val stream = requireNotNull(javaClass.getResourceAsStream("/account_format_v1.json"))
        val rows = stream.bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject["rows"].asJsonArray }
        for (element in rows) {
            val row = element.asJsonObject
            assertEquals(row["id"].asString, row["expected"].asString, runFormatVector(row))
        }
    }

    private fun runFormatVector(row: com.google.gson.JsonObject): String {
        val prefs = row["preferences"].asJsonObject
        fun pref(key: String) = prefs[key]?.takeUnless { it.isJsonNull }?.asString
        val runtime = row["runtime"].asJsonObject
        val context = com.dossiermd.ui.resolveFormatContext(
            com.dossiermd.ui.AccountFormatPreferences(pref("country"), pref("date_style"), pref("time_style"), pref("timezone")),
            com.dossiermd.ui.DisplayRuntime(runtime["locale"].asString, runtime["timezone"].asString),
        )
        assertEquals(row["id"].asString, row["date_order"].asString, context.dateOrder)
        assertEquals(row["id"].asString, row["hour_cycle"].asString, context.hourCycle)
        val value = row["value"].takeUnless { it.isJsonNull }?.asString ?: ""
        val now = java.time.Instant.parse(row["now"].asString).toEpochMilli()
        return when (row["kind"].asString) {
            "date" -> com.dossiermd.ui.fmtDate(value, context)
            "dateTime" -> com.dossiermd.ui.fmtDateTime(value, context)
            "clock" -> com.dossiermd.ui.fmtTime(value, context)
            "shortDay" -> com.dossiermd.ui.fmtShortDay(java.time.Instant.parse(value).toEpochMilli(), now, context)
            "today" -> com.dossiermd.ui.todayAt(now, context)
            else -> error("Unknown format vector kind")
        }
    }

    // Shared with web/src/lib/countryFormats.test.ts ↔ iOS TwinLogicTests.swift.
    // Static policy only; the same rows are also renderer vectors.
    @Test fun accountFormatPolicyResourceMatchesAllCountries() {
        val stream = requireNotNull(javaClass.getResourceAsStream("/account_format_v1.json"))
        val fixture = stream.bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        assertEquals(1, fixture["version"].asInt)
        val rows = fixture["rows"].asJsonArray.map { it.asJsonObject }
        assertTrue(rows.size > 498)
        val ids = rows.map { it["id"].asString }
        assertEquals(ids.size, ids.toSet().size)
        val policies = com.dossiermd.ui.COUNTRY_FORMATS
        assertEquals(249, policies.size)
        assertEquals(com.dossiermd.ui.COUNTRIES.map { it.first }.toSet(), policies.keys)
        assertEquals("dmy" to "h24", policies["GB"])
        assertEquals("mdy" to "h12", policies["US"])
        for ((country, expected) in mapOf(
            "CN" to ("ymd" to "h24"), "BR" to ("dmy" to "h24"),
            "RU" to ("dmy" to "h24"), "MX" to ("dmy" to "h12"),
            "KR" to ("ymd" to "h12"), "TW" to ("ymd" to "h12"),
            "IR" to ("ymd" to "h24"), "SA" to ("dmy" to "h12"),
        )) assertEquals(country, expected, policies[country])
        for (country in listOf("KG", "PY")) assertEquals(country, "dmy", policies[country]?.first)
        for (kind in listOf("date", "clock")) {
            val countryRows = rows.filter { it["id"].asString.startsWith("country-$kind-") }
            assertEquals(249, countryRows.size)
            assertEquals(policies.keys, countryRows.map { it["preferences"].asJsonObject["country"].asString }.toSet())
        }
        for (row in rows) {
            val id = row["id"].asString
            val prefs = row["preferences"].asJsonObject
            fun pref(key: String): String? = prefs[key].takeUnless { it.isJsonNull }?.asString
            val runtimeCountry = if (row["runtime"].asJsonObject["locale"].asString == "en-US") "US" else "GB"
            val policy = policies[pref("country") ?: runtimeCountry] ?: policies.getValue("GB")
            val order = if (pref("date_style") == "long") "dmy"
                else pref("date_style")?.takeIf { it in listOf("dmy", "mdy", "ymd") } ?: policy.first
            val cycle = pref("time_style")?.takeIf { it in listOf("h12", "h24") } ?: policy.second
            assertEquals(id, order to cycle, row["date_order"].asString to row["hour_cycle"].asString)
            assertTrue(id, Regex("2026-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z").matches(row["now"].asString))
        }
        assertEquals("Date unavailable", rows.single { it["id"].asString == "invalid-nonleap" }["expected"].asString)
        assertEquals("Time unavailable", rows.single { it["id"].asString == "invalid-clock-suffix" }["expected"].asString)
    }

    @Test fun measurementEntryRefusalsUseSelectedUnits() {
        assertEquals("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.", measurementRefusalMessage(measurementEntryRefusal("blood_glucose",6.0,null,"zzz")!!))
        assertEquals("Enter Blood glucose between 5.40546 and 1081.092 mg/dL.",measurementRefusalMessage(measurementEntryRefusal("blood_glucose",1081.0920001,null,"mg/dL")!!))
        assertEquals("999 mg/dL is outside the usual entry range of 54.0546–360.364 mg/dL. Check the value and unit before saving.", unusualNote("blood_glucose",999.0,"mg/dL"))
        assertNull(measurementEntryRefusal("blood_glucose",1081.092,null,"mg/dL"))
        assertNull(measurementEntryRefusal("blood_glucose",5.40546,null,"mg/dL"))
        assertEquals("value2",measurementEntryRefusal("blood_pressure",16.0,40.0,"kPa")!!.field)
    }
    // MEASUREMENT_UNIT_VECTORS_V1_BEGIN
    private val MEASUREMENT_UNIT_VECTORS_V1 = """
    [
      ["U01","blood_glucose",90.091,"mg/dL","mmol/L","value",null,5],
      ["U02","blood_glucose",180.182,"MG/DL","mmol/L","value",null,10],
      ["U03","blood_glucose",5,"mmol/L","mg/dL","value",null,90.091],
      ["U04","blood_glucose",5.40546,"mg/dL","mmol/L","value",null,0.3],
      ["U05","blood_glucose",1081.092,"mg/dL","mmol/L","value",null,60],
      ["U06","blood_glucose",6.2,"","mmol/L","value",null,6.2],
      ["U07","blood_glucose",6.2,null,"mmol/L","value",null,6.2],
      ["U08","blood_glucose",90.091," mg / dl ","mmol/L","value",null,5],
      ["U09","weight",1000,"g","kg","value",null,1],
      ["U10","weight",10,"lbs","kg","value",null,4.5359237],
      ["U11","weight",2,"Kilogrammes","kg","value",null,2],
      ["U12","height",1750,"mm","cm","value",null,175],
      ["U13","blood_pressure",16,"kPa","mmHg","value",null,120.00992],
      ["U14","screen_time",2,"hours","min","value",null,120],
      ["U15","active_calories",418.4,"kJ","kcal","value",null,100],
      ["U16","temperature",98.6,"deg F","°C","value",null,37],
      ["U17","temperature",25,"°C","°F","value",null,77],
      ["U18","temperature",5,"°C","°F","spread",null,9],
      ["U19","temperature",50,"°C","°F","total",2,154],
      ["U20","temperature",154,"°F","°C","total",2,50],
      ["U21","temperature",0,"°C","°F","total",0,0],
      ["U22","temperature",50,"°C","°F","total",null,null],
      ["U23","inr",1.2,"  ","","value",null,1.2],
      ["U24","cigarettes",4,"/day","/day","value",null,4],
      ["U25","alcohol_units",2,"drinks","units","value",null,null],
      ["U26","heart_rate",60,"/min","bpm","value",null,null],
      ["U27","respiratory_rate",12,"bpm","/min","value",null,null],
      ["U28","weight",5,"constructor","kg","value",null,null],
      ["U29","weight",5,"kg","cm","value",null,null],
      ["U30","weight",0,"zzz","kg","value",null,null],
      ["U31","other",-2,"cups","cups","value",null,-2],
      ["U32","other",2,"kg","lb","value",null,null]
    ]
    """.trimIndent()
    // MEASUREMENT_UNIT_VECTORS_V1_END
    @org.junit.Test fun measurementRegistryVectors() {
        val rows = com.google.gson.JsonParser.parseString(MEASUREMENT_UNIT_VECTORS_V1).asJsonArray
        for (raw in rows) {
            val r = raw.asJsonArray
            val result = com.dossiermd.ui.convertMetricValueChecked(r[1].asString,r[2].asDouble,
                r[3].takeUnless { it.isJsonNull }?.asString,r[4].takeUnless { it.isJsonNull }?.asString,
                r[5].asString,r[6].takeUnless { it.isJsonNull }?.asDouble)
            if (r[7].isJsonNull) org.junit.Assert.assertTrue(r[0].asString, result is com.dossiermd.ui.ConversionResult.Unsupported)
            else {
                org.junit.Assert.assertTrue(r[0].asString, result is com.dossiermd.ui.ConversionResult.Ok)
                org.junit.Assert.assertEquals(r[0].asString,r[7].asDouble,(result as com.dossiermd.ui.ConversionResult.Ok).value,1e-12*kotlin.math.max(1.0,kotlin.math.abs(r[7].asDouble)))
            }
        }
    }

    // Byte-identical NEXT_DUE_VECTORS in tests/test_dose_schedule.py, doseSchedule.test.ts, TwinLogicTests.swift.
    @Test fun nextDueSharedVectors() {
        val vectors = com.google.gson.JsonParser.parseString("""[
{"id":"N1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N1-end","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-13","at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-07"},
{"id":"N2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0,2,4],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-09","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"N3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":null},"handled_on":"2026-09-07"},
{"id":"N3-handled","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":null},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"20:00"},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N5","schedule":{"pattern":"interval","every":366,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2027-09-08","at":"2026-09-08T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2027-09-08","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"01:30"},"due_at":"2026-03-29T01:30:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-second","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-26","time":"01:30"},"due_at":"2026-10-26T01:30:00Z","handled_on":"2026-10-25"},
{"id":"Z2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Asia/Kathmandu"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T02:15:00Z","handled_on":"2026-09-07"},
{"id":"Z2-unknown","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Unknown/Zone"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:15:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T08:00:00Z","handled_on":"2026-09-07"},
{"id":"equality","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"legacy-zone","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":null},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"future-start","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-15","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-21","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"ended","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-07","at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-08"},
{"id":"PRN","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"as_needed"},"handled_on":"2026-09-08"},
{"id":"future-course","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2028-01-03","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring-instant-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-spring-capacity-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-equality","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-after-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:45:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"02:00"},"due_at":"2026-10-25T02:00:00Z","handled_on":"2026-10-25"},
{"id":"legacy-server-next-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}},
{"id":"legacy-unknown-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":null,"expected":{"state":"none"}},
{"id":"legacy-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-wrong-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}}
]""").asJsonArray
        val gson = com.google.gson.Gson()
        vectors.forEach { element ->
            val v = element.asJsonObject
            fun value(key: String): String? = v[key]?.takeUnless { it.isJsonNull }?.asString
            val schedule = gson.fromJson(v["schedule"], com.dossiermd.data.DoseScheduleDto::class.java)
            val result = com.dossiermd.ui.nextDue(schedule, value("started_on"), value("ended_on"),
                java.time.Instant.parse(value("at")), v["handled_today"].asInt, value("legacy_zone")!!,
                value("handled_on"))
            val expectedResult = v["expected"].asJsonObject
            assertEquals(value("id"), expectedResult["state"].asString, result.state)
            if (result.state == "scheduled") {
                assertEquals(value("id"), expectedResult["on"].asString, result.on)
                assertEquals(value("id"), expectedResult["time"].takeUnless { it.isJsonNull }?.asString, result.time)
            }
            value("due_at")?.let { expected ->
                assertEquals(java.time.Instant.parse(expected), com.dossiermd.ui.doseDueAt(result.on!!, result.time!!, schedule.tz ?: value("legacy_zone")!!))
            }
        }
    }

    // ↔ web SharePasswordEmail.test.tsx ↔ iOS TwinLogicTests.swift
    @org.junit.Test
    fun share_passwords_leave_email() {
        org.junit.Assert.assertEquals("The email does not include the password. Copy it now — it is shown only once. Give it to the recipient another way, such as a text or a call.", com.dossiermd.ui.SHARE_PASSWORD_EMAIL_NOTE)
        org.junit.Assert.assertEquals("Copy this password now — it is shown only once. Each future link from this schedule uses it. Emails do not include it; give it to the recipient another way, such as a text or a call. Already-sent links keep their previous password until they expire or you revoke them.", com.dossiermd.ui.SCHEDULE_PASSWORD_NOTE)
    }

    @Test fun `regimen class errors retain every existing 422 detail shape`() {
        val gson = com.google.gson.Gson()
        listOf("""{"detail":{"code":"regimen_class_invalid"}}""",
            """{"detail":{"code":"regimen_dose_invalid","message":"Enter an amount and unit, or choose Dose not known."}}""",
            """{"detail":"a schedule warning"}""",
            """{"detail":[{"loc":["body","name"],"msg":"Field required","type":"missing"}]}""").forEach { wire ->
            val decoded = gson.fromJson(wire, com.dossiermd.data.RegimenClassInvalidResponse::class.java)
            assertEquals(com.google.gson.JsonParser.parseString(wire), gson.toJsonTree(decoded))
        }
    }

    // ↔ iOS TwinLogicTests.swift; backend test_regimen_creation_safety.py.
    @Test fun `regimen dose contracts keep unknown legacy reads and precise positive writes`() {
        val gson = com.google.gson.Gson()
        listOf("", """, "dose":null,"dose_unit":null""", """, "dose":0,"dose_unit":"mg"""").forEach { pair ->
            val row = gson.fromJson(
                """{"id":"regimen","member_id":"person","name":"Ramipril"$pair}""",
                com.dossiermd.data.SupplementOut::class.java,
            )
            if (pair.contains("\"mg\"")) assertEquals(0.0, row.dose)
            else {
                assertNull(row.dose)
                assertNull(row.dose_unit)
            }
        }
        val create = com.dossiermd.data.SupplementCreate("person", name = "Ramipril", dose = 0.0001, dose_unit = "mg")
        val wire = gson.toJsonTree(create).asJsonObject
        assertEquals(0.0001, wire.get("dose").asDouble, 0.0)
        assertEquals("mg", wire.get("dose_unit").asString)
        val detail = gson.fromJson(
            """{"code":"regimen_dose_invalid","message":"Enter an amount and unit, or choose Dose not known."}""",
            com.dossiermd.data.RegimenDoseInvalidDetail::class.java,
        )
        assertEquals("regimen_dose_invalid", detail.code)
        assertEquals("Enter an amount and unit, or choose Dose not known.", detail.message)
    }

    // ↔ iOS TwinLogicTests.swift; backend duplicate/replay contract.
    @Test fun `regimen duplicate contracts retain candidate context and request preconditions`() {
        val gson = com.google.gson.Gson()
        val wire = """{"code":"regimen_duplicate_review_changed","message":"Review again","member_id":"person","kind":"medication","candidates":[{"id":"item","member_id":"person","kind":"medication","name":"Ramipril","dose":null,"dose_unit":null,"is_course":true,"started_on":"2026-09-07","ended_on":"2026-09-08"}],"review_version":"opaque"}"""
        val detail = gson.fromJson(wire, com.dossiermd.data.RegimenDuplicateReviewDetail::class.java)
        assertEquals("person", detail.member_id)
        assertEquals("item", detail.candidates.single().id)
        assertNull(detail.candidates.single().dose)
        assertEquals("opaque", detail.review_version)
        val request = com.dossiermd.data.SupplementCreate("person", name = "Ramipril", confirm_duplicate = true, review_version = "opaque")
        assertEquals(true, gson.toJsonTree(request).asJsonObject.get("confirm_duplicate").asBoolean)
        val patch = com.dossiermd.data.SupplementUpdate(active = true, confirm_duplicate = true, review_version = "opaque")
        assertEquals("opaque", gson.toJsonTree(patch).asJsonObject.get("review_version").asString)
        // An untouched draft carries NO confirmation (not `false`): it leaked into every Inbox medication
        // draft, so "Change a medication" with nothing edited was never {} ("Nothing to change").
        assertEquals(false, gson.toJsonTree(com.dossiermd.data.SupplementCreate("person", name = "Ramipril")).asJsonObject.has("confirm_duplicate"))
        assertEquals(false, gson.toJsonTree(com.dossiermd.data.SupplementUpdate(active = true)).asJsonObject.has("confirm_duplicate"))
        val automated = gson.fromJson("""{"code":"regimen_duplicate_review_required","message":"Review","member_id":"person","kind":"medication","candidates":[],"review_version":null}""", com.dossiermd.data.RegimenDuplicateReviewDetail::class.java)
        assertEquals(emptyList<Any>(), automated.candidates)
        assertNull(automated.review_version)
    }

    // ↔ web supplements.test.ts ↔ iOS TwinLogicTests.swift
    @Test fun `remove dose label identifies the logged time or falls back to earlier`() {
        assertEquals("Remove dose logged 08:10", removeDoseLabel("08:10"))
        assertEquals("Remove dose logged 09:45", removeDoseLabel("09:45"))
        assertEquals("Remove dose logged earlier", removeDoseLabel("logged"))
    }

    private val eps = 1e-9

    // ↔ web supplements.test.ts ↔ iOS TwinLogicTests.swift
    @Test fun `dose chip appends recorded dose`() {
        assertEquals("08:10 · 1000 IU (half dose)", doseChipLabel("08:10", "1000 IU (half dose)"))
    }
    @Test fun `dose chip leaves usual dose alone`() {
        assertEquals("08:10", doseChipLabel("08:10", null))
        assertEquals("logged", doseChipLabel("logged", "  "))
    }
    @Test fun `dose chip trims recorded dose`() {
        assertEquals("08:10 · 500 mg", doseChipLabel("08:10", " 500 mg "))
    }



    // TWIN: web schedule/glucoseSummary tests, iOS TwinLogicTests, Python measurement_policy.py.
    @Test fun summary_policy_reference_and_consensus_vectors() {
        val fixture = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_summary_policy_v1.json").readText()
        ).asJsonObject
        for (entry in fixture.getAsJsonArray("general_references")) {
            val v = entry.asJsonObject
            val unit = v["unit"].takeUnless { it.isJsonNull }?.asString
            val actual = metricNormalRange(v["metric"].asString, unit)
            if (v["range"].isJsonNull) assertNull(actual) else {
                assertEquals(v["range"].asJsonArray[0].asDouble, actual!!.first, 1e-8)
                assertEquals(v["range"].asJsonArray[1].asDouble, actual.second, 1e-8)
            }
        }
        for (entry in fixture.getAsJsonArray("custom_cumulative")) {
            val v = entry.asJsonObject
            assertEquals(v["expected"].asBoolean, isCumulativeMetric("other", v["name"].takeUnless { it.isJsonNull }?.asString))
        }
        for (entry in fixture.getAsJsonArray("consensus")) {
            val v = entry.asJsonObject
            val bands = glucoseConsensusBands(v["unit"].asString)!!
            assertEquals(v["edges"].asJsonArray.map { it.asDouble }, bands.dropLast(1).map { it.hi })
            assertEquals(v["keys"].asJsonArray.map { it.asString }, bands.map { it.key })
            assertEquals(v["lo_inclusive"].asJsonArray.map { it.asBoolean }, bands.map { it.lo_inclusive })
            assertEquals(v["hi_inclusive"].asJsonArray.map { it.asBoolean }, bands.map { it.hi_inclusive })
            assertTrue(bands.all { it.unit == v["unit"].asString })
            for ((i, value) in v["values"].asJsonArray.withIndex()) {
                val n = value.asDouble
                val index = bands.indexOfFirst { b ->
                    (b.lo == null || n > b.lo || (b.lo_inclusive && n == b.lo)) &&
                        (b.hi == null || n < b.hi || (b.hi_inclusive && n == b.hi))
                }
                assertEquals(v["indices"].asJsonArray[i].asInt, index)
            }
        }
        assertEquals(glucoseConsensusBands("mg/dL"), glucoseConsensusBands("mg / dl"))
        assertNull(glucoseConsensusBands("cups"))
    }

    @Test fun effective_range_projects_the_delivered_range_and_never_resolves_locally() {
        // (twin: web schedule.test.ts "effectiveRange (display projection …)").
        val glucose = delivered("mmol/L", 3.9, 10.0, label = "Condition-based target")
        assertNull(effectiveRange(null, "blood_glucose", "mg/dL"))
        assertTrue(effectiveRange(glucose, "blood_glucose", "mmol/L") === glucose)
        assertTrue(effectiveRange(glucose, "blood_glucose", null) === glucose)
        val shown = effectiveRange(glucose, "blood_glucose", "mg/dL")!!
        assertEquals("mg/dL", shown.unit)
        assertEquals(70.27098, shown.low!!, 1e-5)
        assertEquals(180.182, shown.high!!, 1e-5)
        assertEquals(glucose.states, shown.states)
        assertEquals("Condition-based target", shown.label)
        assertNull(effectiveRange(glucose, "blood_glucose", "cups"))
        val broken = glucose.copy(states = glucose.states.copy(high = "unavailable"))
        assertEquals(DrawableBand(low = 3.9), drawableBand(broken))
        assertEquals(DrawableBand(), drawableBand(null))
    }

    // --- metricNormalRange (web twin: schedule.ts) ---------------------------------------

    // Twin vectors: web schedule.test.ts "reads a null/blank glucose unit as the mmol/L
    // canonical…" ↔ iOS `testNullUnitGlucoseIsTheMmolCanonical`.
    @Test
    fun null_unit_glucose_is_the_mmol_canonical() {
        assertEquals(3.9 to 7.8, metricNormalRange("blood_glucose", null))
        assertEquals(3.9 to 7.8, metricNormalRange("blood_glucose", "  "))
        assertEquals(3.9 to 7.8, metricNormalRange("blood_glucose", "MMOL/L"))
        assertEquals(70.27098 to 140.54196, metricNormalRange("blood_glucose", "mg/dl"))
        assertNull(metricNormalRange("blood_glucose", "furlongs"))
    }

    @Test
    fun reference_ranges_are_unit_aware() {
        assertEquals(90.0 to 120.0, metricNormalRange("blood_pressure", null))
        assertEquals(60.0 to 100.0, metricNormalRange("heart_rate", "bpm"))
        assertEquals(3.9 to 7.8, metricNormalRange("blood_glucose", "mmol/L"))
        assertEquals(70.27098 to 140.54196, metricNormalRange("blood_glucose", "mg/dL"))
        assertEquals(96.98, metricNormalRange("temperature", "°F")!!.first,1e-12)
        assertEquals(98.96,metricNormalRange("temperature","°F")!!.second,1e-12)
        assertEquals(36.1 to 37.2, metricNormalRange("temperature", "°C"))
        assertNull(metricNormalRange("something_custom", null))
    }

    // --- promoted wearable metrics (web twin: schedule.ts) -------------------------------
    // HRV/resting HR/VO2max/calories were promoted from custom `other:<name>` series to
    // first-class metric types. These MUST match web/src/lib/schedule.test.ts exactly.

    @Test
    fun promoted_metrics_have_no_population_band_except_resting_hr() {
        assertNull(metricNormalRange("hrv", "ms"))
        assertNull(metricNormalRange("hrv_sdnn", "ms"))
        assertNull(metricNormalRange("vo2max", null))
        assertEquals(50.0 to 90.0, metricNormalRange("resting_heart_rate", "bpm"))
    }

    @Test
    fun promoted_metrics_have_semantic_trend_direction() {
        assertEquals("higher", metricGoodDirection("hrv", null))
        assertEquals("higher", metricGoodDirection("hrv_sdnn", null))
        assertEquals("higher", metricGoodDirection("vo2max", null))
        assertEquals("higher", metricGoodDirection("calories_burned", null))
        assertEquals("lower", metricGoodDirection("resting_heart_rate", null))
    }

    @Test
    fun calorie_tallies_are_cumulative_like_steps() {
        assertTrue(isCumulativeMetric("calories_burned", null))
        assertTrue(isCumulativeMetric("active_calories", null))
        assertTrue(!isCumulativeMetric("hrv", null))
    }

    // TWIN: web schedule.test.ts / iOS TwinLogicTests.swift pin the same names.
    @Test
    fun a_self_rated_energy_level_is_a_score_not_a_daily_tally() {
        // Regression: bare "energy" matched, so a 0–10 energy rating was summed into daily bars.
        for (name in listOf("energy", "Energy level", "morning energy", "Mood score")) {
            assertFalse(name, isCumulativeMetric("other", name))
        }
        // Qualified energy names are still kilocalorie tallies, and the other tallies stay.
        for (
            name in listOf(
                "Active energy", "active_energy", "total-energy", "Basal energy", "Resting energy",
                "Energy burned", "energy_expended", "Calories burned", "Active minutes",
            )
        ) {
            assertTrue(name, isCumulativeMetric("other", name))
        }
    }

    @Test
    fun promoted_metrics_all_have_labels_and_units() {
        // Android splits label (METRIC_LABELS) from unit (METRIC_OPTIONS); web keeps both in
        // one METRICS list. Adding a metric to only one of the two Kotlin maps is the easy
        // mistake — it silently yields a blank unit where web shows "ms".
        val expectedUnits = mapOf(
            "hrv" to "ms",
            "hrv_sdnn" to "ms",
            "resting_heart_rate" to "bpm",
            "vo2max" to "mL/kg/min",
            "calories_burned" to "kcal",
            "active_calories" to "kcal",
        )
        for ((m, unit) in expectedUnits) {
            assertTrue("missing label for $m", metricLabel(m) != m)
            assertEquals("wrong unit for $m", unit, defaultUnit(m))
        }
    }

    @Test
    fun promoted_metric_for_folds_legacy_custom_names() {
        assertEquals("hrv", promotedMetricFor("hrv"))
        assertEquals("hrv", promotedMetricFor("hrv_rmssd"))
        assertEquals("hrv_sdnn", promotedMetricFor("hrv_sdnn"))
        assertEquals("resting_heart_rate", promotedMetricFor("resting_heart_rate"))
        assertEquals("vo2max", promotedMetricFor("vo2max"))
        assertEquals("vo2max", promotedMetricFor("vo2_max"))
        assertEquals("calories_burned", promotedMetricFor("calories_burned"))
        assertEquals("active_calories", promotedMetricFor("active_calories"))
        assertEquals("hrv", promotedMetricFor(" HRV ")) // case/space tolerant
        assertNull(promotedMetricFor("hydration")) // genuinely custom, left alone
        assertNull(promotedMetricFor(null))
    }

    @Test
    fun series_key_folds_legacy_other_rows_onto_the_promoted_metric() {
        // Regression: without this a person's HRV history splits into two charts the moment
        // the connectors start writing the first-class type. Must hold pre-migration.
        fun m(metric: String, custom: String?) = MeasurementOut(
            id = "m1", member_id = "p1", metric_type = metric, custom_metric = custom,
            measured_at = "2026-07-20T06:00:00Z", value = 44.0,
        )
        assertEquals("hrv", seriesKeyOf(m("other", "hrv")))
        assertEquals("hrv", seriesKeyOf(m("hrv", null)))
        assertEquals(seriesKeyOf(m("other", "hrv")), seriesKeyOf(m("hrv", null)))
        assertEquals("other:hydration", seriesKeyOf(m("other", "hydration")))
        assertEquals("weight", seriesKeyOf(m("weight", null)))
        assertEquals("other", seriesKeyOf(m("other", null)))
    }

    // --- body composition (web twin: schedule.ts) ----------------------------------------

    @Test
    fun body_composition_formulas() {
        assertEquals(22.9, computeBmi(70.0, 175.0)!!, eps) // 70 / 1.75^2 = 22.857 → 22.9
        assertNull(computeBmi(0.0, 175.0)) // non-positive input
        assertEquals(0.5, computeWhtr(80.0, 160.0)!!, eps)
        assertEquals(0.9, computeWhr(90.0, 100.0)!!, eps)
        assertEquals(2.4, computeBri(80.0, 180.0)!!, 0.1) // visceral-adiposity estimate
    }

    // Adult BMI cut-points only for adults. Same vectors as web analytics.test.ts /
    // iOS TwinLogicTests `bmiCategory`.
    @Test
    fun bmi_category_is_adult_only() {
        assertEquals(18, ADULT_BMI_MIN_AGE)
        assertEquals("Adult BMI bands don't apply under 18 — see Growth for centiles", BMI_CHILD_NOTE)
        assertNull(bmiCategory(16.0, true))
        assertEquals("Underweight", bmiCategory(16.0))
        assertNull(bmiCategory(31.0, true))
        assertEquals("Obese", bmiCategory(31.0, false))
        // The analytics panel's tiles: a known child keeps "Latest BMI" but gets no "Category".
        val bmi = listOf(15.8, 16.0).mapIndexed { i, x ->
            MeasurementOut(
                id = "bmi$i", member_id = "m1", metric_type = "bmi",
                measured_at = LocalDate.parse("2026-01-05").plusDays(i.toLong())
                    .atStartOfDay(java.time.ZoneId.systemDefault()).toInstant().toString(),
                value = x,
            )
        }
        fun tiles(minor: Boolean) =
            metricInsightTiles("bmi", bmi, analyzeSeries(bmi, false)!!, null, null, null, false, minor).toMap()
        assertEquals(mapOf("Latest BMI" to "16"), tiles(true))
        assertEquals("Underweight", tiles(false)["Category"])
    }

    // The body-shape cut-points are adults' too. Same vectors as web analytics.test.ts /
    // iOS TwinLogicTests `testBodyShapeCategoriesAreAdultOnly`.
    @Test
    fun body_shape_categories_are_adult_only() {
        assertEquals("Adult waist and body-shape categories don't apply under 18.", SHAPE_CHILD_NOTE)
        assertNull(whtrCategory(0.55, true))
        assertNull(whrCategory(0.95, "female", true))
        assertNull(briCategory(3.0, true))
        assertEquals("Increased risk", whtrCategory(0.55))
        assertEquals("High risk", whrCategory(0.95, "female"))
        assertEquals("Very lean", briCategory(3.0))
    }

    // A deceased child is measured at death, like web `ageInYears` (lib/age.ts), so the BMI gate
    // keeps the note — never today's age and an adult category. Same vectors as web
    // analytics.test.ts / iOS TwinLogicTests `memberAgeYears`.
    @Test
    fun member_age_stops_at_death_for_the_bmi_gate() {
        val child = com.dossiermd.ui.memberAgeYears("1995-06-01", null, true, "2000-05-01")
        assertEquals(4, child)
        assertTrue(com.dossiermd.ui.isKnownMinor("1995-06-01", null, true, "2000-05-01"))
        assertEquals(82, com.dossiermd.ui.memberAgeYears(null, 1938, true, "2020-05-01"))
        assertEquals(81, com.dossiermd.ui.memberAgeYears("1938-06-10", null, true, "2020-05-01"))
        assertNull(com.dossiermd.ui.memberAgeYears(null, 1938, true, null))
        assertNull(com.dossiermd.ui.memberAgeYears("1938-06-10", null, true, null))
        // A death recorded before the birth is no age (web returns null), never a negative one.
        assertNull(com.dossiermd.ui.memberAgeYears("2000-06-10", null, true, "2000-05-01"))
        assertNull(com.dossiermd.ui.memberAgeYears(null, 2001, true, "2000-05-01"))
    }

    // One healthy-band label on all three clients. Same vectors as web analytics.test.ts
    // `bmiCategory` "classifies each band and boundary" / iOS TwinLogicTests.
    @Test
    fun bmi_category_labels_match_web() {
        assertEquals("Underweight", bmiCategory(18.0))
        assertEquals("Healthy weight", bmiCategory(18.5))
        assertEquals("Healthy weight", bmiCategory(24.9))
        assertEquals("Overweight", bmiCategory(25.0))
        assertEquals("Overweight", bmiCategory(29.9))
        assertEquals("Obese", bmiCategory(30.0))
    }

    // The person page and People cards read `memberAgeYears`, so a deceased person is
    // measured at their death, never today. Same vectors as web age.test.ts `ageInYears` /
    // iOS TwinLogicTests `testPersonAgeStopsAtDeath`.
    @Test
    fun person_age_stops_at_death() {
        val today = LocalDate.parse("2026-12-01")
        assertEquals(88, com.dossiermd.ui.memberAgeYears("1938-06-10", null, false, null, today))
        assertEquals(88, com.dossiermd.ui.memberAgeYears(null, 1938, false, null, today))
        assertEquals(81, com.dossiermd.ui.memberAgeYears("1938-06-10", null, true, "2020-05-01", today))
        assertEquals(82, com.dossiermd.ui.memberAgeYears(null, 1938, true, "2020-05-01", today))
        assertNull(com.dossiermd.ui.memberAgeYears("1938-06-10", null, true, null, today))
        // Born after the reference day: no age, never a negative one.
        assertNull(com.dossiermd.ui.memberAgeYears("2027-01-01", null, false, null, today))
        assertNull(com.dossiermd.ui.memberAgeYears(null, 2027, false, null, today))
        val grandma = MemberDto(
            id = "g", display_name = "Rose", relationship_label = "Grandmother",
            birth_date = "1938-06-10", is_deceased = true, deceased_on = "2020-05-01",
        )
        assertEquals("Grandmother · 81 years", com.dossiermd.ui.peopleCompactSubtitle(grandma, false, today))
        // A deceased child stays a child on the People card: height, not blood pressure.
        val child = MemberDto(id = "c", display_name = "Sam", birth_date = "1995-06-01", is_deceased = true, deceased_on = "2000-05-01")
        assertEquals("height", com.dossiermd.ui.peoplePreferredMetric(child, false, today))
    }

    // --- medianOf (web twin: percentiles.ts) ---------------------------------------------

    @Test
    fun median_handles_odd_even_and_empty() {
        assertEquals(2.0, medianOf(listOf(3.0, 1.0, 2.0))!!, eps) // unsorted, odd
        assertEquals(2.5, medianOf(listOf(1.0, 2.0, 3.0, 4.0))!!, eps) // even → mean of middle two
        assertNull(medianOf(emptyList()))
    }

    // --- pearson (web twin: analytics.ts) ------------------------------------------------

    @Test
    fun pearson_correlation() {
        assertEquals(1.0, pearson(listOf(1.0, 2.0, 3.0), listOf(2.0, 4.0, 6.0))!!, eps)
        assertEquals(-1.0, pearson(listOf(1.0, 2.0, 3.0), listOf(6.0, 4.0, 2.0))!!, eps)
        assertNull(pearson(listOf(1.0, 2.0), listOf(1.0, 2.0))) // < 3 pairs
        assertNull(pearson(listOf(1.0, 1.0, 1.0), listOf(1.0, 2.0, 3.0))) // zero variance
    }


    // --- customMetricLabel / seriesLabel (web twin: schedule.ts) -------------------------
    // Regression: connectors, importers and the demo seeder write MACHINE keys into
    // `custom_metric` ("resting_heart_rate", "hrv", "hydration") and every client rendered
    // them verbatim on tiles and chart titles. Same cases as the web vitest twin.

    @Test
    fun custom_metric_label_humanises_machine_keys_only() {
        // snake/kebab machine keys are humanised…
        assertEquals("Resting heart rate", customMetricLabel("resting_heart_rate"))
        assertEquals("Active calories", customMetricLabel("active_calories"))
        assertEquals("Body fat", customMetricLabel("body-fat"))
        assertEquals("Hydration", customMetricLabel("hydration"))
        // …with well-known acronyms kept in their canonical casing…
        assertEquals("HRV", customMetricLabel("hrv"))
        assertEquals("HRV SDNN", customMetricLabel("hrv_sdnn"))
        assertEquals("SpO2", customMetricLabel("spo2"))
        assertEquals("VO2 max", customMetricLabel("vo2max"))
        assertEquals("BMR", customMetricLabel("bmr"))
        assertEquals("Morning BP", customMetricLabel("morning_bp"))
        // …while a name the user typed keeps the casing they chose.
        assertEquals("Morning mood", customMetricLabel("Morning mood"))
        assertEquals("BBT", customMetricLabel("BBT"))
        assertEquals("Orthostatic ΔHR", customMetricLabel("Orthostatic ΔHR"))
        assertEquals("Insulin", customMetricLabel("Insulin"))
        // Stray whitespace collapses; empty input is returned as-is.
        assertEquals("Peak flow am", customMetricLabel("  peak   flow_am  "))
        assertEquals("", customMetricLabel(""))
    }

    @Test
    fun series_label_handles_the_other_prefix() {
        assertEquals("Mood", seriesLabel("other:Mood"))
        assertEquals("Resting heart rate", seriesLabel("other:resting_heart_rate"))
        assertEquals("HRV", seriesLabel("other:hrv"))
        assertEquals("Blood pressure", seriesLabel("blood_pressure"))
    }

    // Twin: iOS UI/Metrics.swift seriesAxisTitle (web MeasurementsCard/MeasurementsPage build it
    // inline). Regression: the Android person-page card passed no Y title, so a unitless custom
    // series charted with NO Y-axis title (binding axis-label convention).
    @Test
    fun series_axis_title_names_the_series_and_only_a_real_unit() {
        assertEquals("Mood", seriesAxisTitle("other:mood", null))
        // An empty unit string (the API allows one) must not render "Mood ()".
        assertEquals("Mood", seriesAxisTitle("other:mood", ""))
        assertEquals("Weight (kg)", seriesAxisTitle("weight", "kg"))
        assertEquals("HRV (ms)", seriesAxisTitle("other:hrv", "ms"))
    }

    // --- REMINDER_EVENT_TYPES (twin: web schedule.ts / backend SELF_LOG_REMINDER_TYPES) ---
    // Recurring self-log nudges are kept out of the medical-history timeline (they leaked in
    // as "appointments" — e.g. a supplement reminder "Take Vitamin C") and drive the Reminders
    // tab. This set went stale before (missing assessment/checkin); pin it so it can't again.

    @Test
    fun reminder_event_types_cover_every_self_log_nudge() {
        // Keep in lockstep with backend SELF_LOG_REMINDER_TYPES (app/services/schedule.py).
        for (t in
            listOf(
                "measurement", "supplement", "sleep", "cycle", "assessment", "checkin", "journal",
            )) {
            assertTrue("$t should be a reminder type", t in REMINDER_EVENT_TYPES)
        }
        for (t in listOf("appointment", "test", "screening", "vaccination", "treatment", "review")) {
            assertFalse("$t is a clinical event, not a reminder", t in REMINDER_EVENT_TYPES)
        }
    }

    // --- analyzeCycles pregnancy + expected-length (twin: web cycle.ts) ------------------
    // An active pregnancy suspends period/fertile predictions, and a user-declared expected
    // length seeds predictions before any average is measurable (measured average then wins).

    private fun cycleLog(on: String) =
        CycleLogOut(id = on, member_id = "m", logged_on = on, flow = "medium")

    @Test
    fun cycle_pregnancy_suspends_predictions() {
        val s = analyzeCycles(listOf(cycleLog("2026-01-01")), "2026-01-10", CycleOptions(pregnant = true))
        assertEquals("PREGNANCY", s.phase.name)
        assertNull(s.nextPeriod)
        assertNull(s.daysUntilNextPeriod)
        assertNull(s.ovulation)
        assertNull(s.fertileWindow)
    }

    @Test
    fun cycle_expected_length_seeds_then_average_wins() {
        // No average yet → expected length (30) drives the prediction.
        val one = analyzeCycles(
            listOf(cycleLog("2026-01-01")),
            "2026-01-10",
            CycleOptions(expectedCycleLength = 30),
        )
        assertEquals("2026-01-31", one.nextPeriod) // +30, not +28
        // Default (no expected) falls back to 28.
        assertEquals("2026-01-29", analyzeCycles(listOf(cycleLog("2026-01-01")), "2026-01-10").nextPeriod)
        // Measured average (27) beats an expected 40 once two cycles exist.
        val many = analyzeCycles(
            listOf(cycleLog("2026-01-01"), cycleLog("2026-01-28")),
            "2026-02-01",
            CycleOptions(expectedCycleLength = 40),
        )
        assertEquals(27, many.avgCycleLength)
        assertEquals("2026-02-24", many.nextPeriod) // +27, not +40
    }

    @Test
    fun cycle_classify_day_counts_fertility_only_logs() {
        // Twin of web cycle.test.ts "marks a fertility-only day … as logged": a day whose log
        // holds ONLY fertility data (BBT / LH) must still get the "Logged" calendar mark.
        val stats = analyzeCycles(listOf(cycleLog("2026-01-01")), "2026-01-12")
        val bbtOnly = CycleLogOut(id = "b", member_id = "m", logged_on = "2026-01-08", bbt = 36.5)
        assertEquals(DayMark.LOGGED, classifyDay("2026-01-08", mapOf("2026-01-08" to bbtOnly), stats))
        val lhOnly = CycleLogOut(id = "l", member_id = "m", logged_on = "2026-01-08", lh_test = "positive")
        assertEquals(DayMark.LOGGED, classifyDay("2026-01-08", mapOf("2026-01-08" to lhOnly), stats))
        // A day with no log at all still classifies null.
        assertNull(classifyDay("2026-01-08", emptyMap(), stats))
    }

    // --- the cycle engine's observed-signal + suspension rules (twin: web cycleEngine.test.ts)
    // Spotting is not a period start, a late period is NAMED rather than rolled forward,
    // ovulation is CONFIRMED from BBT/LH when the signals exist, the fertile window covers the
    // egg's lifespan, and postpartum / ovulation-suppressing contraception suspend what they
    // must. TWIN: web/src/lib/cycleEngine.test.ts + iOS TwinLogicTests — keep these in sync.

    private fun cycleLogX(on: String, flow: String? = null, bbt: Double? = null, lh: String? = null) =
        CycleLogOut(id = on, member_id = "m", logged_on = on, flow = flow, bbt = bbt, lh_test = lh)

    private fun cyclePeriod(start: String, length: Int = 5, flow: String = "medium") =
        (0 until length).map { cycleLogX(addDaysIso(start, it.toLong()), flow = flow) }

    @Test
    fun cycle_ignores_an_isolated_mid_cycle_spotting_day() {
        val logs = cyclePeriod("2026-01-01") +
            cycleLogX("2026-01-15", flow = "spotting") + // ovulation spotting
            cyclePeriod("2026-01-29")
        assertEquals(listOf("2026-01-01", "2026-01-29"), detectPeriodStarts(logs))
    }

    @Test
    fun cycle_starts_on_a_spotting_day_that_opens_a_real_flow() {
        val logs = listOf(cycleLogX("2026-01-01", flow = "spotting")) + cyclePeriod("2026-01-02", 4)
        assertEquals(listOf("2026-01-01"), detectPeriodStarts(logs))
    }

    @Test
    fun cycle_average_stays_honest_when_spotting_occurs_mid_cycle() {
        val logs = cyclePeriod("2026-01-01") +
            cycleLogX("2026-01-14", flow = "spotting") +
            cyclePeriod("2026-01-29") +
            cycleLogX("2026-02-11", flow = "spotting") +
            cyclePeriod("2026-02-26")
        val s = analyzeCycles(logs, "2026-03-01")
        assertEquals(2, s.completedCycles)
        assertEquals(28, s.avgCycleLength)
        assertEquals("regular", s.regularity)
    }

    @Test
    fun cycle_names_a_late_period_instead_of_rolling_it_forward() {
        // 28-day cycles, last period 2026-03-01 → next expected 2026-03-29.
        val logs = cyclePeriod("2026-01-04") + cyclePeriod("2026-02-01") + cyclePeriod("2026-03-01")
        val s = analyzeCycles(logs, "2026-04-05")
        assertEquals("LATE", s.phase.name)
        assertEquals(7, s.daysLate)
        // The prediction stays put instead of silently advancing a whole cycle.
        assertEquals("2026-03-29", s.nextPeriod)
    }

    @Test
    fun cycle_stays_in_luteal_while_inside_the_confidence_window() {
        val logs = cyclePeriod("2026-01-04") + cyclePeriod("2026-02-01") + cyclePeriod("2026-03-01")
        val s = analyzeCycles(logs, "2026-03-30")
        assertEquals("LUTEAL", s.phase.name)
        assertNull(s.daysLate)
    }

    @Test
    fun cycle_confirms_ovulation_the_day_before_a_sustained_temperature_rise() {
        // A textbook biphasic chart: ~36.3 through the follicular phase, stepping to ~36.7.
        val biphasic = (0 until 20).map {
            cycleLogX(addDaysIso("2026-01-06", it.toLong()), bbt = if (it >= 9) 36.72 else 36.31)
        }
        val s = analyzeCycles(cyclePeriod("2026-01-01") + biphasic, "2026-01-26")
        // The shift shows on 2026-01-15; ovulation is the day before it.
        assertEquals("2026-01-14", s.ovulationConfirmed)
        assertEquals("bbt", s.ovulationSource)
        // The confirmation beats the forecast-derived estimate.
        assertEquals("2026-01-14", s.ovulation)
    }

    @Test
    fun cycle_confirms_ovulation_from_a_positive_lh_test_without_temperatures() {
        val logs = cyclePeriod("2026-01-01") + cycleLogX("2026-01-13", lh = "positive")
        val s = analyzeCycles(logs, "2026-01-20")
        assertEquals("2026-01-14", s.ovulationConfirmed)
        assertEquals("lh", s.ovulationSource)
    }

    @Test
    fun cycle_reports_no_confirmation_without_a_signal() {
        val s = analyzeCycles(cyclePeriod("2026-01-01"), "2026-01-20")
        assertNull(s.ovulationConfirmed)
        assertNull(s.ovulationSource)
        // …and still forecasts one: 28-day default → next period 2026-01-29, ovulation −14.
        assertEquals("2026-01-15", s.ovulation)
    }

    @Test
    fun cycle_does_not_confirm_ovulation_from_noise_inside_one_phase() {
        val flat = (0 until 18).map {
            cycleLogX(addDaysIso("2026-01-06", it.toLong()), bbt = 36.3 + (it % 2) * 0.05)
        }
        val s = analyzeCycles(cyclePeriod("2026-01-01") + flat, "2026-01-26")
        assertNull(s.ovulationConfirmed)
    }

    @Test
    fun cycle_fertile_window_extends_one_day_past_ovulation() {
        val s = analyzeCycles(cyclePeriod("2026-01-01"), "2026-01-05")
        assertEquals("2026-01-15", s.ovulation)
        assertEquals("2026-01-10" to "2026-01-16", s.fertileWindow)
    }

    @Test
    fun cycle_postpartum_suspends_predictions_until_the_first_period_back() {
        val s = analyzeCycles(cyclePeriod("2026-01-01"), "2026-11-20", CycleOptions(postpartum = true))
        assertEquals("POSTPARTUM", s.phase.name)
        assertNull(s.nextPeriod)
        assertNull(s.fertileWindow)
        assertNull(s.currentCycleDay)
    }

    @Test
    fun cycle_postpartum_lifts_once_a_period_is_logged_after_the_birth() {
        val logs = cyclePeriod("2026-01-01") + cyclePeriod("2026-11-01")
        val s = analyzeCycles(
            logs,
            "2026-11-20",
            CycleOptions(postpartum = true, postpartumSince = "2026-10-01"),
        )
        assertTrue(s.phase.name != "POSTPARTUM")
        assertEquals("2026-11-01", s.lastPeriodStart)
    }

    @Test
    fun cycle_ovulation_suppressing_contraception_hides_the_fertile_window() {
        val logs = cyclePeriod("2026-01-01") + cyclePeriod("2026-01-29")
        val s = analyzeCycles(logs, "2026-02-05", CycleOptions(suppressesOvulation = true))
        assertNull(s.ovulation)
        assertNull(s.fertileWindow)
        assertNull(s.ovulationConfirmed)
        assertNull(s.ovulationSource)
        // Periods are still predicted — the pill has a withdrawal bleed worth expecting.
        assertEquals("2026-02-26", s.nextPeriod)
        assertTrue(s.phase.name != "FERTILE")
    }

    // cycleOptionsFor: twin of cycleEngine.test.ts, same cases.
    @Test
    fun cycle_options_suppress_the_fertile_window_for_ovulation_suppressing_contraception() {
        val opts = cycleOptionsFor(emptyList(), CyclePreferenceOut("m", 30, 4, suppresses_ovulation = true))
        assertEquals(CycleOptions(expectedCycleLength = 30, expectedPeriodLength = 4, suppressesOvulation = true), opts)
        assertNull(analyzeCycles(cyclePeriod("2026-01-01"), "2026-01-12", opts).fertileWindow)
    }

    @Test
    fun cycle_options_pause_after_the_most_recent_birth_until_a_period_follows_it() {
        fun birth(on: String) = PregnancyOut(on, "m", started_on = "2020-01-01", active = false, ended_on = on)
        val opts = cycleOptionsFor(listOf(birth("2023-02-01"), birth("2026-10-01")), null)
        assertTrue(opts.postpartum)
        assertEquals("2026-10-01", opts.postpartumSince)
        val before = cyclePeriod("2026-01-01")
        assertEquals("POSTPARTUM", analyzeCycles(before, "2026-11-20", opts).phase.name)
        assertTrue(analyzeCycles(before + cyclePeriod("2026-11-01"), "2026-11-20", opts).phase.name != "POSTPARTUM")
        val again = PregnancyOut("now", "m", started_on = "2026-11-01", active = true)
        assertTrue(cycleOptionsFor(listOf(birth("2026-10-01"), again), null).run { pregnant && !postpartum })
    }

    // --- pregnancy math (twin: web/src/lib/pregnancy.test.ts) ----------------------------
    // Obstetric convention: gestational age runs from the LMP, EDD = LMP + 280 days, and the
    // week table / kick / contraction analytics must read identically on both clients.

    private fun preg(
        due: String? = null,
        lmp: String? = null,
        active: Boolean = true,
        endedOn: String? = null,
    ) = PregnancyOut(
        id = "pg1",
        member_id = "m1",
        due_date = due,
        last_period_date = lmp,
        started_on = "2026-01-01",
        active = active,
        ended_on = endedOn,
    )

    private fun pregLog(
        kind: String = "kick_session",
        startedAt: String = "2026-01-01T00:00:00Z",
        endedAt: String? = null,
        count: Int? = null,
    ) = PregnancyLogOut(
        id = "$kind-$startedAt",
        member_id = "m1",
        pregnancy_id = "pg1",
        kind = kind,
        started_at = startedAt,
        ended_at = endedAt,
        count = count,
    )

    @Test
    fun pregnancy_due_date_prefers_the_explicit_value_then_lmp_plus_280() {
        assertEquals("2026-09-01", dueDate(preg(due = "2026-09-01", lmp = "2026-01-01")))
        assertEquals("2026-10-08", dueDate(preg(lmp = "2026-01-01")))
        assertNull(dueDate(preg()))
    }

    @Test
    fun pregnancy_lmp_prefers_the_explicit_value_then_back_computes_edd_minus_280() {
        assertEquals("2026-01-01", lmpDate(preg(lmp = "2026-01-01", due = "2026-09-01")))
        assertEquals("2026-01-01", lmpDate(preg(due = "2026-10-08")))
        assertNull(lmpDate(preg()))
    }

    @Test
    fun pregnancy_gestational_age_computes_weeks_days_trimester_and_countdown() {
        assertNull(gestationalAge(preg(), "2026-05-01"))
        // LMP 2026-01-01, today 2026-01-15 → 14 days = 2 weeks 0 days, trimester 1.
        val g = gestationalAge(preg(lmp = "2026-01-01"), "2026-01-15")!!
        assertEquals(14, g.totalDays)
        assertEquals(2, g.weeks)
        assertEquals(0, g.days)
        assertEquals(1, g.trimester)
        // EDD = 2026-10-08; daysUntilDue = days from today to EDD.
        assertEquals(266, g.daysUntilDue)
        assertEquals(14.0 / 280.0, g.progress, 1e-12)
        // 10 days = 1 week 3 days.
        val r = gestationalAge(preg(lmp = "2026-01-01"), "2026-01-11")!!
        assertEquals(1, r.weeks)
        assertEquals(3, r.days)
    }

    @Test
    fun pregnancy_trimester_boundaries_are_week_14_and_week_28() {
        val lmp = "2026-01-01"
        // 14 weeks = 98 days after LMP.
        val t2 = gestationalAge(preg(lmp = lmp), "2026-04-09")!!
        assertEquals(14, t2.weeks)
        assertEquals(2, t2.trimester)
        // 13w6d → still trimester 1 (97 days).
        val t1 = gestationalAge(preg(lmp = lmp), "2026-04-08")!!
        assertEquals(13, t1.weeks)
        assertEquals(1, t1.trimester)
        // 28 weeks = 196 days → trimester 3.
        val t3 = gestationalAge(preg(lmp = lmp), "2026-07-16")!!
        assertEquals(28, t3.weeks)
        assertEquals(3, t3.trimester)
    }

    @Test
    fun pregnancy_gestational_age_clamps_at_both_ends() {
        // Today precedes the LMP → 0, never negative.
        val before = gestationalAge(preg(lmp = "2026-06-01"), "2026-01-01")!!
        assertEquals(0, before.totalDays)
        assertEquals(0, before.weeks)
        assertEquals(0.0, before.progress, 1e-12)
        // 300 days after LMP → progress caps at 1.
        val past = gestationalAge(preg(lmp = "2026-01-01"), "2026-10-28")!!
        assertEquals(1.0, past.progress, 1e-12)
        // Past the due date → negative countdown.
        assertEquals(-10, gestationalAge(preg(due = "2026-01-10"), "2026-01-20")!!.daysUntilDue)
    }

    @Test
    fun pregnancy_gestational_age_freezes_at_ended_on() {
        // Ended at 14 days regardless of a much later "today".
        val ended = gestationalAge(
            preg(lmp = "2026-01-01", active = false, endedOn = "2026-01-15"),
            "2026-12-01",
        )!!
        assertEquals(14, ended.totalDays)
        // Inactive but no ended_on falls back to today.
        val open = gestationalAge(preg(lmp = "2026-01-01", active = false), "2026-01-15")!!
        assertEquals(14, open.totalDays)
    }

    @Test
    fun pregnancy_week_info_clamps_to_the_tracked_range() {
        assertNull(weekInfo(3)) // before the first tracked week
        val w20 = weekInfo(20)!!
        assertEquals(20, w20.week)
        assertEquals("banana", w20.size)
        assertEquals(300, w20.weightG)
        // Beyond the last week clamps to 40.
        val w45 = weekInfo(45)!!
        assertEquals(40, w45.week)
        assertEquals("small pumpkin", w45.size)
        // The first tracked week carries no weight estimate.
        val w4 = weekInfo(4)!!
        assertEquals(4, w4.week)
        assertNull(w4.weightG)
    }

    @Test
    fun pregnancy_constants_match_the_web_twin() {
        assertEquals(280L, GESTATION_DAYS)
        assertEquals(4, WEEKS.first().week)
        assertEquals(40, WEEKS.last().week)
        assertEquals("First trimester", TRIMESTER_LABEL[1])
        assertEquals("Second trimester", TRIMESTER_LABEL[2])
        assertEquals("Third trimester", TRIMESTER_LABEL[3])
    }

    @Test
    fun pregnancy_kick_stats_read_the_newest_session() {
        val none = kickStats(listOf(pregLog(kind = "contraction")))
        assertEquals(0, none.sessions)
        assertNull(none.lastCount)
        assertNull(none.lastDurationMin)
        // Logs arrive newest-first, so the head session is "last".
        val s = kickStats(
            listOf(
                pregLog(
                    count = 10,
                    startedAt = "2026-01-02T10:00:00Z",
                    endedAt = "2026-01-02T10:30:00Z",
                ),
                pregLog(count = 5),
            ),
        )
        assertEquals(2, s.sessions)
        assertEquals(10, s.lastCount)
        assertEquals(30, s.lastDurationMin)
        // An unfinished session has no duration.
        val open = kickStats(listOf(pregLog(count = 3)))
        assertEquals(1, open.sessions)
        assertEquals(3, open.lastCount)
        assertNull(open.lastDurationMin)
    }

    @Test
    fun pregnancy_contraction_stats_average_over_the_recent_window() {
        val none = contractionStats(listOf(pregLog()))
        assertEquals(0, none.count)
        assertNull(none.avgDurationSec)
        assertNull(none.avgIntervalMin)
        // Three contractions 5 min apart, each 60s long.
        val regular = listOf(
            pregLog("contraction", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"),
            pregLog("contraction", "2026-01-01T00:05:00Z", "2026-01-01T00:06:00Z"),
            pregLog("contraction", "2026-01-01T00:10:00Z", "2026-01-01T00:11:00Z"),
        )
        val s = contractionStats(regular)
        assertEquals(3, s.count)
        assertEquals(60, s.avgDurationSec)
        assertEquals(5.0, s.avgIntervalMin!!, 1e-9)
    }

    @Test
    fun pregnancy_contraction_stats_drop_anything_older_than_the_window() {
        val logs = listOf(
            pregLog("contraction", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"),
            pregLog("contraction", "2026-01-01T10:00:00Z", "2026-01-01T10:01:00Z"),
            pregLog("contraction", "2026-01-01T10:05:00Z", "2026-01-01T10:06:00Z"),
        )
        val s = contractionStats(logs)
        assertEquals(2, s.count) // the 00:00 one is > 2h before the latest
        assertEquals(5.0, s.avgIntervalMin!!, 1e-9)
        // A single unfinished contraction has neither an interval nor a duration.
        val one = contractionStats(listOf(pregLog("contraction", "2026-01-01T00:00:00Z")))
        assertEquals(1, one.count)
        assertNull(one.avgIntervalMin)
        assertNull(one.avgDurationSec)
        // Intervals of 5 and 6 minutes → 5.5, rounded to one decimal.
        val uneven = contractionStats(
            listOf(
                pregLog("contraction", "2026-01-01T00:00:00Z"),
                pregLog("contraction", "2026-01-01T00:05:00Z"),
                pregLog("contraction", "2026-01-01T00:11:00Z"),
            ),
        )
        assertEquals(5.5, uneven.avgIntervalMin!!, 1e-9)
        assertNull(uneven.avgDurationSec) // no ended_at anywhere
    }

    // --- avatarHue (byte-for-byte twin: web/src/lib/avatar.ts generatedAvatar) ------------
    // CLAUDE.md flags the generated-avatar hash/palette as needing to match byte-for-byte
    // across clients (a person must render the SAME colour everywhere). These expected hues
    // are computed from the identical web formula: seed = name.trim().toLowerCase();
    // h = Σ (h*31 + charCode) & 0x7fffffff; hue = AVATAR_HUES[h % 6].

    @Test
    fun avatar_hue_matches_web_palette_selection() {
        assertEquals(38, avatarHue("Ada Lovelace"))
        assertEquals(288, avatarHue("Grace Hopper"))
        assertEquals(210, avatarHue("Alan Turing"))
        assertEquals(174, avatarHue("Katherine Johnson"))
        // Case- and whitespace-invariant (both clients trim + lowercase the seed).
        assertEquals(avatarHue("Ada Lovelace"), avatarHue("  ADA lovelace  "))
    }

    // TWIN: web avatar.test.ts ↔ iOS TwinLogicTests: provider initials drop titles, while
    // the hue stays seeded on the FULL name (titles included).
    @Test fun `provider initials drop titles but never change the hue seed`() {
        val vectors = listOf(
            "Dr Alice Brown" to "AB", "Dr. Alice Brown" to "AB",
            "pRoF. DR. Élodie Noël" to "ÉN", "Prof Dr Alice Brown" to "AB",
            "  Dr.\tAlice   Brown  " to "AB", "Drummer Alice" to "DA",
            "Dr Alice Brown-Smith Jr" to "AB", "Dr\u00a0Alice\u00a0Brown" to "AB", "Dr" to "?", "Prof. Dr." to "?",
            "" to "?", "  " to "?",
        )
        for ((name, expected) in vectors) assertEquals(name, expected, initials(name, provider = true))
        assertEquals("DA", initials("Dr Alice Brown"))
        assertEquals(16, avatarHue("Dr Alice Brown"))
        assertEquals(288, avatarHue("Dr. Alice Brown"))
        assertEquals(152, avatarHue("Prof. Élodie Noël"))
        assertEquals(288, avatarHue("Ada 😀 Lovelace"))
    }

    // ↔ web supplements.test.ts ↔ iOS TwinLogicTests: identical kind/class vectors.
    @Test fun `regimen kind registry and vocabulary match all clients`() {
        val medication = mapOf(
            "analgesic" to "Pain relief",
            "nsaid" to "Anti-inflammatory medicine",
            "antiplatelet" to "Antiplatelet",
            "antibiotic" to "Antibiotic",
            "ace_inhibitor" to "ACE inhibitor",
            "arb" to "Angiotensin receptor blocker",
            "calcium_channel_blocker" to "Calcium channel blocker",
            "beta_blocker" to "Beta blocker",
            "statin" to "Statin",
            "antidiabetic" to "Diabetes medicine",
            "insulin" to "Insulin",
            "thyroid" to "Thyroid medicine",
            "ppi" to "Proton pump inhibitor",
            "h2_antagonist" to "H2 blocker",
            "bronchodilator" to "Bronchodilator",
            "corticosteroid" to "Corticosteroid",
            "leukotriene_antagonist" to "Leukotriene blocker",
            "antihistamine" to "Antihistamine",
            "ssri" to "SSRI antidepressant",
            "antidepressant" to "Antidepressant",
            "anticonvulsant" to "Anticonvulsant",
            "benzodiazepine" to "Benzodiazepine",
            "anticoagulant" to "Anticoagulant",
            "diuretic" to "Diuretic",
            "supplement_rx" to "Prescribed vitamin or mineral",
            "other" to "Other medicine",
        )
        assertEquals(medication, MEDICATION_CLASS_LABELS)
        medication.forEach { (code, label) -> assertEquals(label, regimenClassLabel("medication", code)) }
        val supplement = mapOf(
            "vitamin" to "Vitamin",
            "mineral" to "Mineral",
            "botanical" to "Botanical / herb",
            "enzyme" to "Enzyme",
            "probiotic" to "Probiotic",
            "amino_acid" to "Amino acid",
            "fatty_acid" to "Fatty acid",
            "protein" to "Protein",
            "other" to "Other",
        )
        supplement.forEach { (code, label) -> assertEquals(label, regimenClassLabel("supplement", code)) }
        assertEquals("Other medicine", regimenClassLabel("medication", "vitamin"))
        assertEquals("Other medicine", regimenClassLabel("medication", "future_code"))
        assertEquals("Other supplement", regimenClassLabel("supplement", "future_code"))
        assertEquals("Other medicine", regimenClassLabel("medication", null))
        assertEquals("Other supplement", regimenClassLabel("supplement", null))
        assertEquals("vitamin", classifySupplement("Vitamin D"))
        assertEquals("enzyme", classifySupplement("Xylanase"))
        listOf("medication", "supplement").forEach { kind ->
            val title = if (kind == "medication") "Medication" else "Supplement"
            val v = regimenVocabulary(kind)
            assertEquals(listOf("Add $kind", "$title added", "$title actions", "$title reminder",
                "Stop taking", "Start taking again", "Stopped taking",
                "This removes the $kind and its dose history.", "Keep taking",
                "Stop taking Example? Reminders will stop. Your dose history will be kept."),
                listOf(v.add, v.added, v.actions, v.reminder, v.stop, v.start, v.stopped,
                    v.deleteDescription, v.keepTaking, v.stopConfirmation("Example")))
            assertEquals("08:10 · 1000 IU (half dose)", doseChipLabel("08:10", "1000 IU (half dose)"))
            assertEquals("Remove dose logged earlier", removeDoseLabel("logged"))
        }
    }

    // --- classifySupplement (three-way twin: web supplements.ts ↔ backend classify_supplement) -
    // Ordered keyword rules, first match wins, then a trailing "-ase" enzyme fallback. Must
    // stay byte-for-byte identical across all three so a supplement's ingredient class agrees.

    // --- insurance tracker (twin: web/src/lib/insurance.ts) ------------------------------
    // The deductible/out-of-pocket math is computed client-side (amounts are Tier-1), so it
    // must produce the same numbers on both clients. Mirrors web/src/lib/insurance.test.ts.

    private fun exp(date: String, amount: Double, policyId: String? = null, reimb: Boolean = false, reimbursed: Double? = null) =
        MedicalExpenseOut(
            id = "e-$date-$amount",
            expense_date = date,
            category = "copay",
            amount = amount,
            reimbursable = reimb,
            reimbursed_amount = reimbursed,
            policy_id = policyId,
        )

    @Test
    fun insurance_ytd_and_reimbursable_owed() {
        val expenses = listOf(
            exp("2026-03-01", 100.0, "p1"),
            exp("2026-06-01", 250.0, "p1"),
            exp("2026-06-02", 40.0),
            exp("2025-12-31", 999.0, "p1"), // last year — excluded
        )
        assertEquals(390.0, ytdOutOfPocket(expenses, 2026), eps) // 100+250+40
        assertEquals(350.0, ytdOutOfPocket(expenses, 2026, "p1"), eps)
        assertEquals(999.0, ytdOutOfPocket(expenses, 2025), eps)

        val owed = listOf(
            exp("2026-01-01", 100.0, reimb = true, reimbursed = 30.0),
            exp("2026-01-02", 50.0, reimb = true),
            exp("2026-01-03", 999.0, reimb = false),
        )
        assertEquals(120.0, reimbursableOwed(owed), eps) // (100-30) + 50
    }

    @Test
    fun insurance_policy_progress_clamps() {
        val expenses = listOf(exp("2026-03-01", 100.0, "p1"), exp("2026-06-01", 250.0, "p1"))
        val p = InsurancePolicyOut(id = "p1", insurer = "Aegis", deductible = 500.0, out_of_pocket_max = 300.0)
        val prog = policyProgress(p, expenses, 2026)
        assertEquals(350.0, prog.ytd, eps)
        assertEquals(0.7, prog.deductiblePct!!, eps) // 350/500
        assertEquals(1.0, prog.oopPct!!, eps) // 350/300 → clamped
        // No deductible/OOP set → null pcts.
        val bare = policyProgress(InsurancePolicyOut(id = "p1", insurer = "Aegis"), expenses, 2026)
        assertNull(bare.deductiblePct)
        assertNull(bare.oopPct)
    }

    @Test
    fun insurance_labels_and_tones() {
        assertEquals("Partially approved", claimStatusLabel("partially_approved"))
        assertEquals("good", claimStatusTone("paid"))
        assertEquals("bad", claimStatusTone("denied"))
        assertEquals("warn", claimStatusTone("appealed"))
        assertEquals("neutral", claimStatusTone("submitted"))
        assertEquals("Coinsurance", expenseCategoryLabel("coinsurance"))
        assertEquals("Dental", coverageTypeLabel("dental"))
        assertEquals("", coverageTypeLabel(null))
    }

    @Test
    fun classify_supplement_matches_web_rules() {
        assertEquals("enzyme", classifySupplement("Nattokinase"))
        assertEquals("enzyme", classifySupplement("Xylanase")) // "-ase" fallback (not in the explicit list)
        assertEquals("probiotic", classifySupplement("Lactobacillus Acidophilus"))
        assertEquals("fatty_acid", classifySupplement("Omega-3 Fish Oil"))
        assertEquals("protein", classifySupplement("Whey Protein"))
        assertEquals("vitamin", classifySupplement("Vitamin D3"))
        assertEquals("mineral", classifySupplement("Magnesium Glycinate"))
        assertEquals("amino_acid", classifySupplement("Creatine Monohydrate"))
        assertEquals("botanical", classifySupplement("Ginkgo Biloba"))
        assertEquals("other", classifySupplement("Melatonin"))
        assertEquals("other", classifySupplement(""))
        assertEquals("other", classifySupplement(null))
    }

    @Test
    fun support_status_labels_and_tones_match_web() {
        // Twin: the web support page's STATUS_META.
        assertEquals("Waiting for support", supportStatusLabel("open"))
        assertEquals("Awaiting your reply", supportStatusLabel("pending"))
        assertEquals("Resolved", supportStatusLabel("resolved"))
        assertEquals("Closed", supportStatusLabel("closed"))
        // Unknown status falls back to the RAW string on both clients.
        assertEquals("weird_status", supportStatusLabel("weird_status"))
        assertEquals(com.dossiermd.ui.theme.Tone.STEEL, supportStatusTone("open"))
        assertEquals(com.dossiermd.ui.theme.Tone.OCHRE, supportStatusTone("pending"))
        assertEquals(com.dossiermd.ui.theme.Tone.SAGE, supportStatusTone("resolved"))
        assertEquals(com.dossiermd.ui.theme.Tone.MUTED, supportStatusTone("closed"))
    }

    @Test
    fun support_category_labels_match_web() {
        // Twin: the web support page's CATEGORIES/categoryLabel.
        assertEquals("Question", supportCategoryLabel("question"))
        assertEquals("Bug report", supportCategoryLabel("bug"))
        assertEquals("Account & sign-in", supportCategoryLabel("account"))
        assertEquals("My data", supportCategoryLabel("data"))
        assertEquals("Billing", supportCategoryLabel("billing"))
        assertEquals("Other", supportCategoryLabel("other"))
        // Unknown category falls back to the RAW key on both clients.
        assertEquals("mystery", supportCategoryLabel("mystery"))
    }

    @Test
    fun hr_zones_match_web() {
        // Twin: web/src/lib/workouts.ts resolveMaxHr / hrZoneBounds / zoneForBpm / zoneDistribution.
        assertEquals(185, com.dossiermd.ui.resolveMaxHr(null, 1991, 2026))
        assertEquals(190, com.dossiermd.ui.resolveMaxHr(190, 1991, 2026)) // override wins
        assertEquals(null, com.dossiermd.ui.resolveMaxHr(null, null, 2026))
        // Karvonen with resting 50, max 200 → reserve 150; zone 1 = 50+0.5*150 .. 50+0.6*150.
        val bounds = com.dossiermd.ui.hrZoneBounds(200, 50)
        assertEquals(125, bounds[0].low)
        assertEquals(140, bounds[0].high)
        assertEquals(185, bounds[4].low) // zone 5 low = 50 + 0.9*150
        // %max when no resting HR: zone bounds are plain fractions of max.
        val pmax = com.dossiermd.ui.hrZoneBounds(200, null)
        assertEquals(100, pmax[0].low)
        assertEquals(180, pmax[4].low)
        assertEquals(5, com.dossiermd.ui.zoneForBpm(190.0, bounds))
        assertEquals(0, com.dossiermd.ui.zoneForBpm(100.0, bounds)) // below zone 1
        assertEquals(listOf(0, 1, 0, 0, 1), com.dossiermd.ui.zoneDistribution(listOf(145.0, 190.0), bounds))
        // RPE/RIR conversions.
        assertEquals(2, com.dossiermd.ui.rpeToRir(8.0))
        assertEquals(8.0, com.dossiermd.ui.rirToRpe(2), 0.001)
    }



    // --- Samsung Health contributing detection (Android-only, no web twin) -----------------
    @Test
    fun samsung_health_contributing_from_origin_packages() {
        assertTrue(
            com.dossiermd.health.samsungHealthContributing(
                setOf("com.sec.android.app.shealth", "com.google.android.apps.fitness"),
            ),
        )
        assertFalse(com.dossiermd.health.samsungHealthContributing(setOf("com.fitbit.FitbitMobile")))
        assertFalse(com.dossiermd.health.samsungHealthContributing(emptySet()))
        assertEquals("Samsung Health", com.dossiermd.health.healthConnectAppLabel("com.sec.android.app.shealth"))
    }

    // --- holistic sleep quality (web twin: sleep.ts holisticSleepQuality) -----------------
    @Test
    fun holistic_sleep_quality_matches_web_twin() {
        val start = "2026-07-01T23:00:00Z"
        val end = "2026-07-02T07:00:00Z"
        fun entry(hasTimes: Boolean = true) = SleepEntryOut(
            id = "s1", member_id = "p1", night_of = "2026-07-02", source = "device",
            sleep_start = if (hasTimes) start else null, sleep_end = if (hasTimes) end else null,
        )
        fun series(values: List<Double>): List<MeasurementOut> {
            val s = java.time.Instant.parse(start).toEpochMilli()
            val step = (java.time.Instant.parse(end).toEpochMilli() - s) / values.size
            return values.mapIndexed { i, v ->
                canonicalReadingFixture(MeasurementOut(
                    id = "m$i", member_id = "p1", metric_type = "heart_rate",
                    measured_at = java.time.Instant.ofEpochMilli(s + i * step).toString(), value = v,
                ))
            }
        }
        // Untimed night → null; no sensor data → null.
        assertNull(holisticSleepQuality(entry(hasTimes = false), emptyList(), emptyList()))
        assertNull(holisticSleepQuality(entry(), emptyList(), emptyList()))

        val win = nightWindow(entry())!!
        val hr = series(listOf(60.0, 58.0, 55.0, 52.0, 50.0, 48.0, 50.0, 54.0, 58.0, 60.0, 56.0, 52.0))
        val spo2 = series(listOf(97.0, 97.0, 96.0, 97.0, 98.0, 97.0, 97.0, 96.0, 97.0, 97.0, 98.0, 97.0))
        val q = holisticSleepQuality(entry(), samplesInWindow(hr, win), samplesInWindow(spo2, win))!!
        assertTrue(q.sensors.contains("heart rate"))
        assertTrue(q.sensors.contains("SpO2"))
        assertEquals("restful", q.band)
        assertTrue(q.score >= 75)
        assertFalse(q.concern)
        assertEquals(96.0, q.spo2Min!!, 1e-9)
    }

    @Test
    fun holistic_sleep_quality_flags_a_single_signal_night_as_partial() {
        // A stages-only night scores 100 × 0.2 / 0.2 = 100 off ONE saturated signal, so the
        // headline must not claim "strong recovery signals" and coverage must say how little
        // it saw. TWIN: web sleep.ts "holisticSleepQuality coverage".
        val stagesOnly = SleepEntryOut(
            id = "s1", member_id = "p1", night_of = "2026-07-02", source = "device",
            sleep_start = "2026-07-01T23:00:00Z", sleep_end = "2026-07-02T07:00:00Z",
            duration_min = 470.0, duration_basis = "device",
            stages = listOf(
                SleepStage("light", "2026-07-01T23:00:00Z", "2026-07-02T03:00:00Z"),
                SleepStage("deep", "2026-07-02T03:00:00Z", "2026-07-02T06:50:00Z"),
                SleepStage("awake", "2026-07-02T06:50:00Z", "2026-07-02T07:00:00Z"),
            ),
        )
        val q = holisticSleepQuality(stagesOnly, emptyList(), emptyList())!!
        assertEquals(listOf("stages"), q.sensors)
        assertTrue(q.partial)
        assertEquals(0.2, q.coverage, 1e-9)
        assertFalse(q.headline.contains("strong recovery", ignoreCase = true))
        assertTrue(q.headline.contains("stages"))
    }

    // --- hypnogram per-stage totals (final-pass-2026-09-27): SAME worked night as web
    // `Hypnogram.test.tsx` and iOS `TwinLogicTests.swift`, so all three pin one example. -------
    @Test
    fun hypnogram_lane_totals_match_web_twin_worked_night() {
        val night = listOf(
            SleepStage("light", "2026-02-15T23:12:00Z", "2026-02-16T00:00:00Z"), // 48m
            SleepStage("deep", "2026-02-16T00:00:00Z", "2026-02-16T02:00:00Z"), // 2h
            SleepStage("rem", "2026-02-16T02:00:00Z", "2026-02-16T03:00:00Z"), // 1h
            SleepStage("awake", "2026-02-16T03:00:00Z", "2026-02-16T03:10:00Z"), // 10m
            SleepStage("light", "2026-02-16T03:10:00Z", "2026-02-16T07:04:00Z"), // 3h54m
        )
        val rows = hypnogramLaneTotals(night)
        // Table order Deep→Light→REM→Awake, never the physiological guess.
        assertEquals(listOf("Deep", "Light", "REM", "Awake"), rows.map { it.lane })
        // Light totals 48m + 3h54m = 4h42m; Deep a whole hour drops "0m"; Awake is sub-hour but
        // still goes through fmtDuration, never a raw "10m".
        assertEquals(
            listOf("2h", "4h 42m", "1h", "0h 10m"),
            rows.map { it.durationLabel },
        )
        // 472 total minutes: Deep 120/472=25.4%→25, Light 282/472=59.7%→60, REM 60/472=12.7%→13,
        // Awake 10/472=2.1%→2.
        assertEquals(listOf("25%", "60%", "13%", "2%"), rows.map { it.percentLabel })
    }

    // --- sleep window / formatting / schedule (web twin: sleep.ts) --------------------------

    // Same literal vectors as sleep.test.ts and TwinLogicTests.swift.
    @Test fun sleep_semantics_vectors_match_web() {
        val u = SleepEntryOut(id = "u", member_id = "p1", night_of = "2026-07-02", source = "manual",
            sleep_start = "2026-07-01T23:00:00Z", sleep_end = "2026-07-02T07:00:00Z",
            duration_min = 480.0, duration_basis = "unknown", in_bed_min = 480.0, legacy_duration_min = null,
            quality = 4, latency_min = 60.0, awakenings = 4, nocturia = 0, journal = null,
            stages = null, source_app = null, tz_offset_min = null)
        val r = u.copy(id = "r", night_of = "2026-07-03", duration_min = 420.0, duration_basis = "reported")
        val d = u.copy(id = "d", night_of = "2026-07-04", duration_min = 390.0, duration_basis = "device")
        assertEquals("Reported asleep",sleepDurationLabel(r)); assertEquals("Recorded asleep",sleepDurationLabel(d))
        assertEquals("Time in bed 8h",sleepDurationText(u))
        assertNull(eligibleAsleepMinutes(u)); assertNull(timedEfficiency(u)); assertNull(timedEfficiency(r))
        assertEquals(81.25, timedEfficiency(d)!!, 1e-9)
        assertNull(timedEfficiency(d.copy(duration_min = 600.0)))
        val s = summarise(listOf(u, r, d))
        assertEquals(4.0, s.quality!!, 1e-9); assertEquals(60.0, s.latency!!, 1e-9)
        assertEquals(4.0, s.awakenings!!, 1e-9); assertEquals(0.0, s.nocturia!!, 1e-9)
        assertEquals(405.0, s.duration!!, 1e-9); assertEquals(2, s.eligibleNights)
        assertEquals(480.0, s.inBedDuration!!, 1e-9); assertEquals(3, s.inBedNights); assertEquals(3, s.nightsLogged)
        assertEquals(150.0, sleepDebt(listOf(u,r,d),480.0)!!,1e-9)
        assertNull(shortNightThreshold(listOf(u,r,d),3))
        assertEquals(397.5,shortNightThreshold(listOf(u,r,d),2)!!,1e-9)
        assertEquals(com.dossiermd.ui.SleepSummary(null, 0, 480.0, 1, 4.0, 60.0, 4.0, 0.0, 1), summarise(listOf(u)))
        assertNull(sleepDebt(listOf(u),480.0))
        assertEquals("in_bed",sleepDurationMetric(listOf(u)).key)
        assertEquals(listOf(7.0,6.5),listOf(u,r,d).mapNotNull { sleepDurationMetric(listOf(d)).extract(it)?.div(60) })
        assertEquals(8.0,sleepDurationMetric(listOf(u)).extract(u)!!/60,1e-9)
        assertEquals(2,summarise(listOf(r,r,d)).eligibleNights)
        assertEquals(2,summarise(listOf(r,r,d)).inBedNights)
        assertEquals(com.dossiermd.ui.SleepSummary(null, 0, null, 0, null, null, null, null, 0), summarise(emptyList()))
        assertNull(eligibleAsleepMinutes(d.copy(duration_basis=null)))
        assertNull(eligibleAsleepMinutes(d.copy(duration_basis="future")))
        assertEquals(420.0,eligibleAsleepMinutes(r.copy(sleep_start=null,sleep_end=null))!!,1e-9)
        for (v in listOf(0.0,-1.0,Double.NaN,Double.POSITIVE_INFINITY,1441.0)) assertNull(eligibleAsleepMinutes(d.copy(duration_min=v)))
        assertNull(shortNightThreshold((1..14).map { u.copy(night_of="2026-07-$it") }))
        assertEquals(420.0,shortNightThreshold((1..14).map { r.copy(night_of="2026-07-$it") })!!,1e-9)
        for ((start,end,minutes) in listOf(
            Triple("2026-03-28T23:00:00+00:00","2026-03-29T07:00:00+01:00",420.0),
            Triple("2026-10-24T23:00:00+01:00","2026-10-25T07:00:00+00:00",540.0),
            Triple("2026-07-01T23:00:00+05:45","2026-07-02T07:00:00+05:45",480.0),
            Triple("2026-07-01T23:00:00","2026-07-02T07:00:00",480.0),
        )) assertEquals(minutes,inBedMinutes(d.copy(sleep_start=start,sleep_end=end,in_bed_min=999.0))!!,1e-9)
        val staged = d.copy(duration_min=420.0, stages=listOf(
            SleepStage("light","2026-07-01T23:00:00Z","2026-07-02T06:00:00Z"),
            SleepStage("awake","2026-07-02T06:00:00Z","2026-07-02T07:00:00Z")))
        assertEquals(87.5,holisticSleepQuality(staged,emptyList(),emptyList())!!.efficiencyPct!!,1e-9)
        assertNull(holisticSleepQuality(staged.copy(duration_basis="unknown"),emptyList(),emptyList()))
        assertEquals(420.0,deviceStageMinutes(staged)!!,1e-9); assertEquals(87.5,timedEfficiency(staged)!!,1e-9)
        assertNull(deviceStageMinutes(staged.copy(stages=staged.stages!!+SleepStage("deep","2026-07-01T23:00:00Z","2026-07-02T07:00:00Z"))))
        assertNull(deviceStageMinutes(staged.copy(stages=listOf(SleepStage("light","bad","2026-07-02T07:00:00Z")))))
        assertNull(deviceStageMinutes(staged.copy(stages=emptyList())))
        val unknown = (0..6).map { rNight(480.0,"2026-07-${20-it}").copy(duration_basis="unknown") }
        assertNull(computeReadiness(ReadinessInput(on=readinessOn,sleep=unknown,subjective=15.0)))
        val withHrv = computeReadiness(ReadinessInput(on=readinessOn,sleep=unknown,subjective=15.0,hrv=rBaseline("hrv",hrvBase)+rOnDay("hrv",50.0)))
        assertFalse(withHrv!!.contributors.any { it.key=="sleep" })
    }

    private fun night(
        id: String,
        nightOf: String,
        durationMin: Double? = null,
        start: String? = null,
        end: String? = null,
    ) = SleepEntryOut(
        id = id, member_id = "p1", night_of = nightOf, source = "manual",
        sleep_start = start, sleep_end = end, duration_min = durationMin, duration_basis = "device",
    )

    @Test
    fun sleep_window_keeps_the_last_n_calendar_days_inclusive() {
        // TWIN: web sleepWindow — days, not entries, and inclusive of BOTH ends. Mobile cut at
        // today.minusDays(days), which quietly made "30D" thirty-one days.
        val today = LocalDate.parse("2026-07-10")
        val es = listOf(
            night("today", "2026-07-10"),
            night("d6", "2026-07-04"),
            night("d7", "2026-07-03"), // the 8th day back — outside a 7-day window
            night("old", "2026-06-01"),
        )
        // A 7-day window ending 2026-07-10 spans 07-04..07-10; a 6-day one starts 07-05.
        assertEquals(listOf("today", "d6"), sleepWindow(es, 7, today).map { it.id })
        assertEquals(listOf("today"), sleepWindow(es, 6, today).map { it.id })
    }

    @Test
    fun sleep_window_returns_newest_first() {
        val today = LocalDate.parse("2026-07-10")
        val es = listOf(night("a", "2026-07-08"), night("b", "2026-07-09"))
        assertEquals(listOf("b", "a"), sleepWindow(es, 30, today).map { it.id })
    }

    @Test
    fun distinct_nights_counts_a_night_logged_twice_once() {
        // A night typed in AND synced from a wearable is one night, not two — otherwise it
        // inflates "N of 30" and double-weights that night in every average.
        val es = listOf(
            night("typed", "2026-07-10"),
            night("synced", "2026-07-10"),
            night("other", "2026-07-09"),
        )
        assertEquals(3, es.size)
        assertEquals(2, distinctNights(es))
    }

    @Test
    fun fmt_duration_rounds_and_drops_a_whole_hour() {
        // TWIN: web fmtDuration. Minutes ROUND (truncating showed 449.7 as "7h 29m"), a whole
        // hour is "8h" not "8h 0m", and the em dash lives in the helper.
        assertEquals("7h 30m", fmtDuration(449.7))
        assertEquals("7h 30m", fmtDuration(450.0))
        assertEquals("8h", fmtDuration(479.6))
        assertEquals("1h", fmtDuration(59.6))
        assertEquals("8h", fmtDuration(480.0))
        assertEquals("—", fmtDuration(null))
    }

    @Test
    fun fmt_clock_rounds_the_minutes_and_wraps_the_day() {
        // 23:14.7 is 23:15, not 23:14 — the old toInt() truncated an average bedtime.
        assertEquals("23:15", fmtClock(23 * 60 + 14.7))
        assertEquals("23:14", fmtClock(23 * 60 + 14.0))
        assertEquals("00:05", fmtClock(5.0))
        assertEquals("00:00", fmtClock(24 * 60.0))
        assertEquals("23:00", fmtClock(-60.0))
    }

    @Test
    fun sleep_schedule_needs_three_timed_nights_and_shifts_late_bedtimes() {
        // The assertions below are CLOCK times, and `sleepSchedule` resolves instants in the
        // ACCOUNT timezone by design (web twin: "sleepSchedule reads clock times in the account
        // timezone"). Pin it, or the test silently asserts the host machine's zone and only
        // passes where that is UTC — it failed on a BST laptop and passed on UTC CI.
        val prev = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "UTC"
            val two = listOf(
                night("a", "2026-07-02", start = "2026-07-01T23:00:00Z", end = "2026-07-02T07:00:00Z"),
                night("b", "2026-07-03", start = "2026-07-02T23:10:00Z", end = "2026-07-03T07:00:00Z"),
            )
            // Two nights isn't a pattern worth naming; mobile called it one at 2.
            assertNull(sleepSchedule(two))
            assertNull(bedtimeSdMinutes(two))

            val three = two +
                night("c", "2026-07-04", start = "2026-07-04T00:20:00Z", end = "2026-07-04T07:00:00Z")
            val s = sleepSchedule(three)!!
            // 23:00 / 23:10 / 00:20 average on the late-night axis (23:30) — never round to noon.
            assertEquals("23:30", fmtClock(s.bedtime))
            assertEquals("07:00", fmtClock(s.wake))
            assertEquals(3, s.count)
            assertEquals(35.59, bedtimeSdMinutes(three)!!, 0.01)

            // …and it is the ACCOUNT zone that decides, not the JVM default: the same instants
            // are a 01:30 bedtime in Zurich (UTC+2 in July). TWIN: the web test's Zurich case.
            DateFormatPrefs.timeZone = "Europe/Zurich"
            val zurich = sleepSchedule(three)!!
            assertEquals("01:30", fmtClock(zurich.bedtime))
            assertEquals("09:00", fmtClock(zurich.wake))
        } finally {
            DateFormatPrefs.timeZone = prev
        }
    }

    @Test
    fun derived_sleep_metrics_match_the_web_twin() {
        // sleepDebt: shortfalls net of surplus, floored at zero, null with no durations.
        val short = listOf(
            night("a", "2026-07-01", durationMin = 420.0),
            night("b", "2026-07-02", durationMin = 450.0),
        )
        assertEquals(90.0, sleepDebt(short, 480.0)!!, 1e-9)
        assertEquals(0.0, sleepDebt(listOf(night("c", "2026-07-03", durationMin = 540.0)), 480.0)!!, 1e-9)
        assertNull(sleepDebt(listOf(night("d", "2026-07-04")), 480.0))

        // timedEfficiency: device total over a valid span, unknown for inconsistent inputs.
        val timed = night(
            "e", "2026-07-05", durationMin = 420.0,
            start = "2026-07-04T23:00:00Z", end = "2026-07-05T07:00:00Z",
        )
        assertEquals(87.5, timedEfficiency(timed)!!, 1e-3)
        assertNull(timedEfficiency(timed.copy(duration_min = 600.0)))
        assertNull(timedEfficiency(night("f", "2026-07-06", durationMin = 420.0)))
        assertNull(timedEfficiency(timed.copy(duration_min = null)))
    }

    @Test
    fun short_night_threshold_matches_the_web_twin() {
        // The SAME vectors as web sleep.test.ts's "shortNightThreshold" block, so the on-device
        // journal mood correlation and the server-side trigger finder dichotomise sleep
        // identically (the linear-interpolated p25 of `_percentile` in app/services/triggers.py).
        fun nights(mins: List<Double?>) = mins.mapIndexed { i, m ->
            night("n$i", "2026-07-%02d".format(i + 1), durationMin = m)
        }

        // n=5 → rank = 0.25 × 4 = 1.0, landing exactly on the second value.
        assertEquals(360.0, shortNightThreshold(nights(listOf(300.0, 360.0, 420.0, 480.0, 540.0)), 5)!!, 1e-9)
        // n=4 → rank = 0.25 × 3 = 0.75 → 300 + 0.75 × (360 − 300).
        assertEquals(345.0, shortNightThreshold(nights(listOf(300.0, 360.0, 420.0, 480.0)), 4)!!, 1e-9)
        // Order-independent: the durations are sorted before the percentile is taken.
        assertEquals(360.0, shortNightThreshold(nights(listOf(540.0, 300.0, 480.0, 360.0, 420.0)), 5)!!, 1e-9)
        // A night with no duration isn't a night for this purpose.
        assertEquals(
            360.0,
            shortNightThreshold(nights(listOf(300.0, null, 360.0, 420.0, 480.0, 540.0)), 5)!!,
            1e-9,
        )
        // A personal baseline needs nights — below the minimum there is no threshold at all,
        // or "short" would just mean "shorter than the handful you happened to log".
        assertNotNull(shortNightThreshold(nights(listOf(300.0, 360.0, 420.0)), 3))
        assertNull(shortNightThreshold(nights(listOf(300.0, 360.0)), 3))
        assertNull(shortNightThreshold(emptyList(), 3))
        // The default sample is large enough to mean something.
        assertNull(shortNightThreshold(nights(List(13) { 420.0 })))
        assertEquals(420.0, shortNightThreshold(nights(List(14) { 420.0 }))!!, 1e-9)
    }

    // --- solo capabilities (web twin: capabilities.ts) -------------------------------------
    // --- exercise revamp twins (web twin: workouts.ts) ----------------------
    // Plate/warm-up/streak/ACWR/progression/duration math is client-side by design (the
    // server can't read decrypted workouts), so these pin the cross-client contract.

    private fun wset(
        w: Double? = null,
        r: Int? = null,
        type: String = "working",
        completed: Boolean = true,
        durationSec: Int? = null,
        rpe: Double? = null,
    ) = WorkoutSetDto(set_type = type, completed = completed, weight = w, reps = r, duration_seconds = durationSec, rpe = rpe)

    private fun wsession(
        on: String,
        sets: List<WorkoutSetDto> = emptyList(),
        started: String? = null,
        ended: String? = null,
    ) = WorkoutSessionOut(
        id = "s-$on-${started ?: ""}",
        member_id = "m",
        performed_on = on,
        started_at = started,
        ended_at = ended,
        exercises = if (sets.isEmpty()) emptyList() else listOf(WorkoutExerciseDto(name = "Bench Press", sets = sets)),
    )


/* WORKOUT_SECONDS_VECTORS_V1_BEGIN
[
{"name":"route wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":1950,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"route zero wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":0,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"vendor moving","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"vendor zero","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":0,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"manual span","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"manual fractional","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"subsecond","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30.250Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950.25,"available":true},
{"name":"missing","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0,"available":false},
{"name":"reversed span fallback","started_at":"2026-10-16T10:32:30Z","ended_at":"2026-10-16T10:00:00Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"bad span fallback","started_at":"not-a-date","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"completed sets","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":1950,"seconds":1950,"available":true},
{"name":"negative route fallback","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":-1,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"negative vendor fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":-1,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"invalid end fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"not-a-date","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"epoch zero","started_at":"1970-01-01T00:00:00Z","ended_at":"1970-01-01T00:32:30Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London spring","started_at":"2026-03-29T00:45:00+00:00","ended_at":"2026-03-29T02:17:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London autumn","started_at":"2026-10-25T01:45:00+01:00","ended_at":"2026-10-25T01:17:30+00:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"Kathmandu","started_at":"2026-10-16T10:00:00+05:45","ended_at":"2026-10-16T10:32:30+05:45","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive UTC across London spring","started_at":"2026-03-29T00:45:00","ended_at":"2026-03-29T01:17:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive start offset end","started_at":"2026-10-16T10:00:00","ended_at":"2026-10-16T11:32:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"offset start naive end","started_at":"2026-10-16T15:45:00+05:45","ended_at":"2026-10-16T10:32:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"editor minutes round trip","started_at":null,"ended_at":null,"duration_min":8.416666666666666,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":505,"available":true,"distance_m":2000,"pace":"4:13 /km"},
{"name":"millisecond pace boundary","started_at":"2026-10-16T10:00:00.000600Z","ended_at":"2026-10-16T10:32:27.400400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1947.4,"available":true,"distance_m":5200,"pace":"6:15 /km"},
{"name":"negative epoch millisecond floor","started_at":"1969-12-31T23:59:59.999600Z","ended_at":"1970-01-01T00:00:00.000400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0.001,"available":true}
]
WORKOUT_SECONDS_VECTORS_V1_END */
    @Test fun workout_exact_seconds_vectors() {
        data class Vector(val name: String, val start: String?, val end: String?, val minutes: Double?,
            val sets: Int, val source: String, val moving: Int?, val seconds: Double)
        val vectors = listOf(
            Vector("route wins", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 40.0, 0, "strava", 1950, 1950.0),
            Vector("route zero wins", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 40.0, 0, "strava", 0, 0.0),
            Vector("vendor moving", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 32.5, 0, "strava", null, 1950.0),
            Vector("vendor zero", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 0.0, 0, "strava", null, 0.0),
            Vector("manual span", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 40.0, 0, "manual", null, 1950.0),
            Vector("manual fractional", null, null, 32.5, 0, "manual", null, 1950.0),
            Vector("subsecond", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30.250Z", null, 0, "manual", null, 1950.25),
            Vector("missing", null, null, null, 0, "manual", null, 0.0),
            Vector("reversed span fallback", "2026-10-16T10:32:30Z", "2026-10-16T10:00:00Z", 32.5, 0, "manual", null, 1950.0),
            Vector("bad span fallback", "not-a-date", "2026-10-16T10:32:30Z", 32.5, 0, "manual", null, 1950.0),
            Vector("completed sets", null, null, null, 1950, "manual", null, 1950.0),
            Vector("negative route fallback", null, null, 32.5, 0, "manual", -1, 1950.0),
            Vector("negative vendor fallback", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", -1.0, 0, "strava", null, 1950.0),
            Vector("invalid end fallback", "2026-10-16T10:00:00Z", "not-a-date", 32.5, 0, "manual", null, 1950.0),
            Vector("epoch zero", "1970-01-01T00:00:00Z", "1970-01-01T00:32:30Z", null, 0, "manual", null, 1950.0),
            Vector("London spring", "2026-03-29T00:45:00+00:00", "2026-03-29T02:17:30+01:00", null, 0, "manual", null, 1950.0),
            Vector("London autumn", "2026-10-25T01:45:00+01:00", "2026-10-25T01:17:30+00:00", null, 0, "manual", null, 1950.0),
            Vector("Kathmandu", "2026-10-16T10:00:00+05:45", "2026-10-16T10:32:30+05:45", null, 0, "manual", null, 1950.0),
            Vector("naive UTC across London spring", "2026-03-29T00:45:00", "2026-03-29T01:17:30", null, 0, "manual", null, 1950.0),
            Vector("naive start offset end", "2026-10-16T10:00:00", "2026-10-16T11:32:30+01:00", null, 0, "manual", null, 1950.0),
            Vector("offset start naive end", "2026-10-16T15:45:00+05:45", "2026-10-16T10:32:30", null, 0, "manual", null, 1950.0),
            Vector("editor minutes round trip", null, null, 8.416666666666666, 0, "manual", null, 505.0),
            Vector("millisecond pace boundary", "2026-10-16T10:00:00.000600Z", "2026-10-16T10:32:27.400400Z", null, 0, "manual", null, 1947.4),
            Vector("negative epoch millisecond floor", "1969-12-31T23:59:59.999600Z", "1970-01-01T00:00:00.000400Z", null, 0, "manual", null, 0.001),
        )
        vectors.forEach { v ->
            assertEquals(v.name, v.seconds, sessionDurationSecondsK(v.start, v.end, v.minutes, v.sets, v.source, v.moving), eps)
            assertEquals(v.name, v.seconds / 60, sessionDurationMinutesK(v.start, v.end, v.minutes, v.sets, v.source, v.moving), eps)
        }
        listOf("manual", "strava").forEach { source ->
            val seconds = sessionDurationSecondsK(null, null, 505.0 / 60, 0, source)
            assertEquals(505.0, seconds, 0.0)
            assertEquals("4:13 /km", formatPaceForSystem(2000.0, seconds, "metric"))
            listOf(Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY, -0.000001).forEach { invalid ->
                assertEquals(1950.0, sessionDurationSecondsK(null, null, invalid, 1950, source), eps)
            }
        }
    }

    @Test
    fun strava_moving_duration_and_route_estimate_labels() {
        assertEquals(30.0, sessionDurationMinutesK("2026-10-05T10:00:00Z", "2026-10-05T11:00:00Z", 30.0, 0, "strava"), eps)
        assertEquals(60.0, sessionDurationMinutesK("2026-10-05T10:00:00Z", "2026-10-05T11:00:00Z", 30.0, 0), eps)
        assertEquals(0.0, sessionDurationMinutesK(null, null, 0.0, 0, "strava"), eps)
        assertEquals(60.0, sessionDurationMinutesK("2026-10-05T10:00:00Z", "2026-10-05T11:00:00Z", null, 0, "strava"), eps)
        assertEquals("Moving", movingTimeLabel("strava", 30.0))
        assertEquals("Moving", movingTimeLabel("strava", 0.0))
        assertEquals("Moving (estimated)", movingTimeLabel("strava", null))
        assertEquals("Moving (estimated)", movingTimeLabel("device", 30.0))
        val ride = wsession("2026-10-05", started = "2026-10-05T10:00:00Z", ended = "2026-10-05T11:00:00Z")
            .copy(source = "strava", duration_min = 30.0)
        assertEquals(30.0, sessionMinutes(ride), eps)
        assertEquals(0.0, sessionMinutes(ride.copy(duration_min = 0.0)), eps)
        // TWIN: workouts.test.ts / TwinLogicTests.swift — 1830 s, exact duration and load at RPE 6.
        val fractional = ride.copy(duration_min = 30.5, moving_seconds = 1830)
        assertEquals(30.5, sessionMinutes(fractional), eps)
        assertEquals(183.0, sessionLoad(fractional), eps)
        assertEquals(183.0, sessionLoad(fractional.copy(duration_min = 0.0)), eps)
        assertEquals(183.0, sessionLoad(fractional.copy(duration_min = null)), eps)
        assertEquals(183.0, sessionLoad(fractional.copy(source = "manual")), eps)
        assertEquals(0.0, sessionLoad(ride.copy(duration_min = 0.0)), eps)
        assertEquals(360.0, sessionLoad(ride.copy(duration_min = null)), eps)
        assertEquals(360.0, sessionLoad(fractional.copy(source = "manual", moving_seconds = null)), eps)
    }

    @Test
    fun session_distance_falls_back_to_route_summary() {
        // TWIN: web sessionDistanceM — set-level distances win; a GPS-imported session
        // carries only the Tier-0 route summary, which must be read as its distance.
        val gps = wsession("2026-07-01").copy(total_distance_m = 5230.0)
        assertEquals(5230.0, sessionDistanceM(gps), 1e-9)
        val both = wsession(
            "2026-07-02",
            sets = listOf(WorkoutSetDto(set_type = "working", completed = true, distance_m = 1000.0)),
        ).copy(total_distance_m = 9999.0)
        assertEquals(1000.0, sessionDistanceM(both), 1e-9)
    }

    @Test
    fun plate_breakdown_matches_spec() {
        // Metric: bar 20 kg, greedy plates/side 25/20/15/10/5/2.5/1.25.
        val m100 = plateBreakdown(100.0, "metric")
        assertEquals("kg", m100.unit)
        assertEquals(20.0, m100.bar, eps)
        assertEquals(listOf(25.0, 15.0), m100.perSide)
        assertEquals(0.0, m100.remainder, eps)
        assertEquals(listOf(25.0, 15.0, 1.25), plateBreakdown(102.5, "metric").perSide)
        assertEquals(listOf(10.0, 2.5, 1.25), plateBreakdown(47.5, "metric").perSide)
        // Non-loadable remainder is surfaced, never silently rounded.
        val m21 = plateBreakdown(21.0, "metric")
        assertTrue(m21.perSide.isEmpty())
        assertEquals(0.5, m21.remainder, eps)
        // At/below the empty bar → nothing to load.
        assertTrue(plateBreakdown(15.0, "metric").perSide.isEmpty())
        assertEquals(0.0, plateBreakdown(15.0, "metric").remainder, eps)
        // Imperial computes in lb-space: bar 45 lb, plates 45/35/25/10/5/2.5.
        val i225 = plateBreakdown(225 * KG_PER_LB, "imperial")
        assertEquals("lb", i225.unit)
        assertEquals(45.0, i225.bar, eps)
        assertEquals(listOf(45.0, 45.0), i225.perSide)
        assertEquals(0.0, i225.remainder, eps)
    }

    @Test
    fun plate_breakdown_through_the_real_input_path() {
        // CANONICAL cross-client vectors (mirrored in web workouts.test.ts): the target is
        // snapped to the display grid (0.5 lb / 0.25 kg) BEFORE the greedy loop, and the
        // running per-side remainder re-rounds to 2 dp after each plate — so an entered
        // 225 lb, stored as displayWeightToKg's 3 dp kg, still loads exactly 2×45/side.
        val stored225 = displayWeightToKg(225.0, "imperial")
        assertEquals(102.058, stored225, eps) // 3 dp canonical kg (web displayToKg twin)
        val i = plateBreakdown(stored225, "imperial")
        assertEquals(listOf(45.0, 45.0), i.perSide)
        assertEquals(0.0, i.remainder, eps)
        // The float-noise vector: 100 lb entered on web stores 45.359 kg — the snap +
        // 2 dp re-round must still load 25 + 2.5, never [25] with a 2.5 lb "remainder".
        val n = plateBreakdown(45.359, "imperial")
        assertEquals(listOf(25.0, 2.5), n.perSide)
        assertEquals(0.0, n.remainder, eps)
        // Metric is already canonical; keep exact input precision (web / iOS twins).
        assertEquals(82.5, displayWeightToKg(82.5, "metric"), eps)
        assertEquals(0.0021, displayWeightToKg(0.0021, "metric"), 0.0)
        assertEquals(0.0000001, displayWeightToKg(0.0000001, "metric"), 0.0)
        assertEquals(45.359, displayWeightToKg(100.0, "imperial"), eps)
    }

    @Test
    fun warmup_ladder_matches_spec() {
        // bar×10, 40%×8, 60%×5, 80%×3 — rounded to the smallest plate step (2.5 kg / 5 lb).
        val m100 = warmupLadder(100.0, "metric")
        assertEquals(listOf(20.0 to 10, 40.0 to 8, 60.0 to 5, 80.0 to 3), m100.map { it.weightKg to it.reps })
        // Steps collapsing to ≤ bar are dropped; 80% of 30 rounds 24 → 25 (2.5 kg grid).
        val m30 = warmupLadder(30.0, "metric")
        assertEquals(listOf(20.0 to 10, 25.0 to 3), m30.map { it.weightKg to it.reps })
        // Working at/below the bar → no ladder.
        assertTrue(warmupLadder(20.0, "metric").isEmpty())
        assertTrue(warmupLadder(0.0, "metric").isEmpty())
        // Imperial: 225 lb working → 45×10, 90×8, 135×5, 180×3 (lb), each returned as
        // canonical kg ROUNDED to 3 dp (web warmupLadder/displayToKg twin semantics).
        val i225 = warmupLadder(225 * KG_PER_LB, "imperial")
        assertEquals(listOf(10, 8, 5, 3), i225.map { it.reps })
        assertEquals(20.412, i225[0].weightKg, eps)
        assertEquals(40.823, i225[1].weightKg, eps)
        assertEquals(61.235, i225[2].weightKg, eps)
        assertEquals(81.647, i225[3].weightKg, eps)
    }

    @Test
    fun weekly_goal_streak_counts_backwards_by_iso_week() {
        val today = "2026-07-20" // a Monday — the current ISO week starts this day
        fun week(start: String, n: Int) = (0 until n).map { wsession(on = java.time.LocalDate.parse(start).plusDays(it.toLong()).toString()) }
        // Current week on target (3) + previous week on target + the one before short → 2.
        val a = week("2026-07-20", 3) + week("2026-07-13", 3) + week("2026-07-06", 1)
        assertEquals(2, weeklyGoalStreak(a, 3, today))
        // Current week not yet on target → count from LAST week.
        val b = week("2026-07-20", 1) + week("2026-07-13", 3) + week("2026-07-06", 3)
        assertEquals(2, weeklyGoalStreak(b, 3, today))
        assertEquals(0, weeklyGoalStreak(emptyList(), 3, today))
        // Degenerate target falls back to 3 (web twin `weeklyGoalStreak`).
        assertEquals(2, weeklyGoalStreak(a, 0, today))
    }

    @Test
    fun acwr_ratio_bands_and_baseline_gate() {
        val today = "2026-07-20"
        fun hour(on: String) = wsession(on, started = "${on}T10:00:00Z", ended = "${on}T11:00:00Z")
        // 60 min × fallback RPE 6 = load 360 per session.
        assertEquals(360.0, sessionLoad(hour("2026-07-17")), eps)
        assertEquals(6.0, avgSessionRpe(hour("2026-07-17")), eps) // no RPE logged → fallback
        // CANONICAL: the minutes stay an UNROUNDED float (web twin) — 30.5 min × 6 = 183.0,
        // never int-rounded to 30 × 6 = 180 (the old Android drift flipped ACWR band edges).
        val frac = wsession("2026-07-17", started = "2026-07-17T10:00:00Z", ended = "2026-07-17T10:30:30Z")
        assertEquals(183.0, sessionLoad(frac), eps)
        // < 21 days of history → building; the ratio still computes (web twin) but the
        // "Building your baseline" label suppresses it in the UI.
        val fresh = acwr(listOf(hour("2026-07-17")), today)
        assertTrue(fresh.building)
        assertEquals(4.0, fresh.ratio!!, eps) // acute 360 / chronic 90
        assertEquals("Building your baseline", fresh.label)
        // Even weekly cadence → acute == chronic → ratio 1.0 (productive zone).
        val steady = acwr(listOf(hour("2026-07-17"), hour("2026-07-10"), hour("2026-07-03"), hour("2026-06-26")), today)
        assertFalse(steady.building)
        assertEquals(360.0, steady.acuteLoad, eps)
        assertEquals(360.0, steady.chronicWeeklyLoad, eps)
        assertEquals(1.0, steady.ratio!!, eps)
        assertEquals("Productive zone — load matches what you're adapted to", steady.label)
        // A pile-on week against a thin monthly baseline → spike.
        val spike = acwr(listOf(hour("2026-07-18"), hour("2026-07-17"), hour("2026-07-16"), hour("2026-06-26")), today)
        assertEquals(3.0, spike.ratio!!, eps)
        assertEquals("Spike — big jump vs your baseline", spike.label)
        // No recent load at all → chronic < 1 → null ratio, baseline line.
        val idle = acwr(listOf(hour("2026-05-01")), today)
        assertNull(idle.ratio)
        assertEquals("Building your baseline", idle.label)
        // Band edges (building always wins the label — web twin acwrLabel(ratio, building)).
        assertEquals("Easy week — load well below your normal", acwrLabel(0.79, false))
        assertEquals("Productive zone — load matches what you're adapted to", acwrLabel(0.8, false))
        assertEquals("Productive zone — load matches what you're adapted to", acwrLabel(1.3, false))
        assertEquals("Ramping fast — watch recovery", acwrLabel(1.5, false))
        assertEquals("Spike — big jump vs your baseline", acwrLabel(1.51, false))
        assertEquals("Building your baseline", acwrLabel(null, false))
        assertEquals("Building your baseline", acwrLabel(1.0, true))
    }

    @Test
    fun progression_hint_is_double_progression() {
        // All working sets at one weight, every set ≥ 8 reps → +2.5 kg (metric).
        val up = progressionHint(listOf(wset(80.0, 8), wset(80.0, 8), wset(80.0, 8)), "metric")!!
        assertEquals(3, up.sets)
        assertEquals(8, up.reps)
        assertEquals(80.0, up.weightKg, eps)
        assertEquals(82.5, up.suggestKg!!, eps)
        // Same weight but a set below 8 reps → "add a rep" (no weight suggestion).
        val rep = progressionHint(listOf(wset(80.0, 8), wset(80.0, 8), wset(80.0, 6)), "metric")!!
        assertNull(rep.suggestKg)
        assertEquals(6, rep.reps)
        // Mixed weights → no hint; warmups/incomplete sets are ignored.
        assertNull(progressionHint(listOf(wset(80.0, 8), wset(82.5, 8)), "metric"))
        val filtered = progressionHint(
            listOf(wset(40.0, 10, type = "warmup"), wset(80.0, 8, completed = false), wset(80.0, 8), wset(80.0, 9)),
            "metric",
        )!!
        assertEquals(80.0, filtered.weightKg, eps)
        assertEquals(82.5, filtered.suggestKg!!, eps)
        assertNull(progressionHint(emptyList(), "metric"))
        // Imperial suggests +5 lb (converted to kg canonically, rounded to 3 dp like the web).
        val imp = progressionHint(listOf(wset(180 * KG_PER_LB, 8), wset(180 * KG_PER_LB, 8)), "imperial")!!
        assertEquals(Math.round(185 * KG_PER_LB * 1000) / 1000.0, imp.suggestKg!!, 1e-9)
    }

    @Test
    fun session_duration_precedence_and_mmss_parsing() {
        // started/ended span wins over duration_min, which wins over summed duration sets.
        assertEquals(
            30.0,
            sessionDurationMinutesK("2026-07-20T10:00:00Z", "2026-07-20T10:30:00Z", 50.0, 1200),
            eps,
        )
        assertEquals(50.0, sessionDurationMinutesK(null, null, 50.0, 1200), eps)
        assertEquals(20.0, sessionDurationMinutesK(null, null, null, 1200), eps)
        assertEquals(0.0, sessionDurationMinutesK(null, null, null, 0), eps)
        // "mm:ss" / "h:mm:ss" / plain minutes all parse; garbage does not.
        assertEquals(1655, parseDurationToSecondsW("27:35"))
        assertEquals(1620, parseDurationToSecondsW("27"))
        assertEquals(1650, parseDurationToSecondsW("27.5"))
        assertEquals(3730, parseDurationToSecondsW("1:02:10"))
        // CANONICAL superset semantics, pinned on BOTH clients (web parseMinSec extends to
        // match): seconds may exceed 59 in the 2-part form, and h:mm:ss is accepted.
        assertEquals(375, parseDurationToSecondsW("5:75"))
        assertEquals(150, parseDurationToSecondsW("1:90"))
        assertNull(parseDurationToSecondsW(""))
        assertNull(parseDurationToSecondsW("abc"))
        assertNull(parseDurationToSecondsW("1:xx"))
        assertEquals("27:35", formatMmSsW(1655))
        assertEquals("0:05", formatMmSsW(5))
        // CANONICAL: zero/negative durations format as "" (web formatMinSec semantics) —
        // an input prefill, so a duration_seconds=0 set prefills EMPTY, not "0:00".
        assertEquals("", formatMmSsW(0))
        assertEquals("", formatMmSsW(-5))
    }

    @Test
    fun duration_input_filter_and_comma_decimal_parse() {
        // Duration fields use a text keyboard (decimal pads have no ':');
        // retain the raw draft until the complete duration is validated.
        assertEquals("27:35", filterDurationInput("27:35"))
        assertEquals("27,5", filterDurationInput("27,5"))
        assertEquals("27m 35s", filterDurationInput("27m 35s"))
        assertEquals("abc", filterDurationInput("abc"))
        // Numeric set fields (weight/distance/RPE) parse ',' as a decimal separator so a
        // de/fr keypad's "82,5" never silently drops the value on save.
        assertEquals(82.5, parseNumW("82,5")!!, eps)
        assertEquals(82.5, parseNumW("82.5")!!, eps)
        assertEquals(82.5, parseNumW(" 82,5 ")!!, eps)
        assertNull(parseNumW("abc"))
        assertNull(parseNumW(""))
    }

    @Test
    fun session_duration_prefill_preserves_known_zero() {
        // TWIN: web CatalogueTypeahead.test.tsx / iOS TwinLogicTests.swift.
        assertEquals("0:00", sessionDurationInputW(null, null, 0.0, "manual"))
        assertEquals("", sessionDurationInputW(null, null, null, "manual"))
        assertEquals("30:30", sessionDurationInputW(null, null, 30.5, "manual"))
    }

    @Test
    fun pace_formats_pre_round_total_seconds() {
        // 2 mi in 1079 s → 539.5 s/mi: rounding the TOTAL first gives "9:00", never "8:60".
        assertEquals("9:00 /mi", formatPaceForSystem(3218.688, 1079, "imperial"))
        // Metric half-second boundary: 599 s over 2 km → 299.5 s/km → "5:00 /km".
        assertEquals("5:00 /km", formatPaceForSystem(2000.0, 599, "metric"))
        assertEquals("—", formatPaceForSystem(0.0, 100, "metric"))
        assertEquals("—", formatPaceForSystem(1000.0, 0, "metric"))
    }

    @Test
    fun session_pr_count_counts_only_vs_prior_days() {
        // TWIN: web `sessionPrCount` — bests are computed over strictly earlier sessions,
        // never the session itself, so a first-ever workout badges nothing.
        val first = wsession("2026-07-01", listOf(wset(80.0, 8)))
        val second = wsession("2026-07-10", listOf(wset(85.0, 8), wset(60.0, 8)))
        val history = listOf(first, second)
        assertEquals(0, sessionPrCount(first, history))
        // 85×8 beats the prior best weight AND its e1RM (2 badges); 60×8 beats nothing.
        assertEquals(2, sessionPrCount(second, history))
    }

    @Test
    fun session_pr_counts_precompute_matches_per_row() {
        // The feed's O(history) single-pass precompute must agree with sessionPrCount for
        // every row — including two sessions on the SAME day (neither sees the other).
        val h = listOf(
            wsession("2026-07-01", listOf(wset(80.0, 8))),
            wsession("2026-07-05", listOf(wset(82.5, 8), wset(80.0, 12))),
            wsession("2026-07-05", listOf(wset(85.0, 6)), started = "2026-07-05T10:00:00Z"),
            wsession("2026-07-10", listOf(wset(90.0, 5), wset(50.0, 20))),
            wsession("2026-07-12", listOf(wset(40.0, 10, type = "warmup"), wset(88.0, 5, completed = false))),
        )
        val counts = sessionPrCounts(h)
        for (s in h) {
            assertEquals("session ${s.id}", sessionPrCount(s, h), counts[s.id])
        }
        // Same-day sessions both compare only against 2026-07-01's bests.
        assertEquals(sessionPrCount(h[2], h), counts[h[2].id])
    }

    @Test
    fun muscle_set_status_vs_rp_landmarks() {
        // TWIN: web MUSCLE_LANDMARKS / muscleSetStatus — the body heat map's colour rules
        // key off these bands, so pin them.
        assertEquals(8 to 22, MUSCLE_LANDMARKS["chest"])
        assertEquals(4 to 16, MUSCLE_LANDMARKS["glutes"])
        assertEquals("low", muscleSetStatus("chest", 5.0))
        assertEquals("optimal", muscleSetStatus("chest", 8.0))
        assertEquals("optimal", muscleSetStatus("Chest", 22.0)) // case-insensitive, inclusive MRV
        assertEquals("high", muscleSetStatus("chest", 23.0))
        assertEquals("unknown", muscleSetStatus("cardio", 10.0))
    }

    @Test
    fun progress_trend_baseline_prefers_point_at_least_30_days_older() {
        // The trend chip compares latest vs the closest point ≥ 30 days older,
        // falling back to the earliest point.
        fun pt(d: String) = ProgPoint(date = d, e1rm = 100.0, topWeight = 80.0, volume = 1000.0, topReps = 8)
        val pts = listOf(pt("2026-05-01"), pt("2026-06-15"), pt("2026-07-14"), pt("2026-07-20"))
        assertEquals("2026-06-15", progressTrendBaseline(pts)!!.date) // closest ≤ 2026-06-20
        val recent = listOf(pt("2026-07-10"), pt("2026-07-20"))
        assertEquals("2026-07-10", progressTrendBaseline(recent)!!.date) // fallback: earliest
        assertNull(progressTrendBaseline(emptyList()))
    }

    @Test
    fun solo_capabilities_are_seat_and_data_aware() {
        fun usage(memberSeats: Int?, membersUsed: Int, userSeats: Int?, usersUsed: Int) = UsageOut(
            members_used = membersUsed, member_seats = memberSeats,
            users_used = usersUsed, user_seats = userSeats,
        )
        // No usage loaded (offline/viewer) → never solo, nothing hidden by an error.
        assertFalse(soloMembers(null))
        assertFalse(soloUsers(null))
        // Unlimited seats (self-hosting default, NULL) → not solo.
        assertFalse(soloMembers(usage(null, 1, null, 1)))
        assertFalse(soloUsers(usage(null, 1, null, 1)))
        // 1 seat AND 1 present → solo.
        assertTrue(soloMembers(usage(1, 1, 1, 1)))
        assertTrue(soloUsers(usage(1, 1, 1, 1)))
        // Downgrade never deletes: 1 seat but 2 present keeps every surface.
        assertFalse(soloMembers(usage(1, 2, 1, 2)))
        assertFalse(soloUsers(usage(1, 2, 1, 2)))
        // Family-tier seats (>1) → not solo, even with one person/login so far.
        assertFalse(soloMembers(usage(2, 1, 2, 1)))
        assertFalse(soloUsers(usage(2, 1, 2, 1)))
    }


    // ↔ web/src/lib/caregiver.test.ts ↔ iOS TwinLogicTests.swift; Python pins the vectors.
    // CAREGIVER_COVERAGE_V1_BEGIN
    private val CAREGIVER_COVERAGE_V1 = """
    [
      ["mixed",7,4,3,2,0,0,0,0,0,"attention","2 of 7 items behind; 3 not yet assessed"],
      ["unknown",7,0,7,0,0,0,0,0,0,"coverage","7 items tracked; none assessed yet"],
      ["clear",7,7,0,0,0,0,0,0,0,"clear","0 of 7 items behind; all assessed"],
      ["none",0,0,0,0,0,0,0,0,0,"untracked","No scheduled regimen to assess"],
      ["one-unknown",1,0,1,0,0,0,0,0,0,"coverage","1 item tracked; none assessed yet"],
      ["one-clear",1,1,0,0,0,0,0,0,0,"clear","0 of 1 item behind; all assessed"],
      ["partial",7,4,3,0,0,0,0,0,0,"coverage","0 of 7 items behind; 3 not yet assessed"],
      ["one-missing",2,1,1,0,0,0,0,0,0,"coverage","0 of 2 items behind; 1 not yet assessed"],
      ["results-first",7,0,7,0,3,0,1,0,0,"review","7 items tracked; none assessed yet"],
      ["critical-first",7,0,7,0,3,0,1,1,0,"attention","7 items tracked; none assessed yet"],
      ["overdue-first",7,0,7,0,0,1,0,0,1,"attention","7 items tracked; none assessed yet"],
      ["lab-only",0,0,0,0,3,0,0,0,0,"clear","No scheduled regimen to assess"],
      ["appointment-only",0,0,0,0,0,1,0,0,0,"clear","No scheduled regimen to assess"],
      ["legacy",7,null,null,0,0,0,0,0,0,"coverage","7 items tracked; assessment coverage unavailable"]
    ]
    """
    // CAREGIVER_COVERAGE_V1_END

    private fun caregiverRow() = CaregiverMemberRow(
        member_id = "m", member_name = "Robin",
        supplements_assessed = 0, supplements_unassessed = 0,
    )

    @Test
    fun caregiver_coverage_and_status_vectors() {
        for (entry in com.google.gson.JsonParser.parseString(CAREGIVER_COVERAGE_V1).asJsonArray) {
            val v = entry.asJsonArray
            val id = v[0].asString
            val m = caregiverRow().copy(
                supplements_tracked = v[1].asInt,
                supplements_assessed = v[2].takeUnless { it.isJsonNull }?.asInt,
                supplements_unassessed = v[3].takeUnless { it.isJsonNull }?.asInt,
                supplements_behind = v[4].asInt,
                labs_recent = v[5].asInt,
                appointments_tracked = v[6].asInt,
                abnormal_labs_recent = v[7].asInt,
                critical_labs_recent = v[8].asInt,
                overdue_reminders = v[9].asInt,
            )
            assertEquals(id, v[10].asString, caregiverStatus(m))
            assertEquals(id, v[11].asString, caregiverCoverageLine(m))
        }
        for ((status, label) in listOf(
            "attention" to "Needs attention", "review" to "Results to review",
            "coverage" to "Assessment incomplete", "clear" to "No flagged issues",
            "untracked" to "Not enough logged",
        )) assertEquals(label, caregiverStatusLabel(status))
    }

    @Test
    fun caregiver_legacy_coverage_is_unknown_even_with_a_percentage() {
        for ((assessed, unassessed) in listOf(null to null, null to 0, 7 to null)) {
            val m = caregiverRow().copy(
                supplements_tracked = 7, supplements_assessed = assessed,
                supplements_unassessed = unassessed, supplement_adherence = 0.9,
            )
            assertEquals("coverage", caregiverStatus(m))
            assertEquals("7 items tracked; assessment coverage unavailable", caregiverCoverageLine(m))
            assertEquals("90%", caregiverAdherenceValue(m.supplement_adherence))
            assertEquals("Lowest assessed item", caregiverPercentCaption)
        }
    }

    @Test
    fun caregiver_window_and_minimum_use_server_values_and_half_up_rounding() {
        assertEquals("Over the last 14 days", caregiverWindowLabel(14))
        assertEquals("Over the last 21 days", caregiverWindowLabel(21))
        assertEquals("Over the last 1 day", caregiverWindowLabel(1))
        assertEquals("51%", caregiverAdherenceValue(0.505))
        assertEquals("0%", caregiverAdherenceValue(0.0))
        assertEquals("100%", caregiverAdherenceValue(1.0))
        assertEquals("—", caregiverAdherenceValue(null))
    }

    @Test
    fun caregiver_screens_come_from_the_catalog_categories_in_catalog_order() {
        fun def(key: String, short: String, category: String) = phq9Def().copy(key = key, short_name = short, category = category)
        val catalog = listOf(
            def("phq9", "PHQ-9", "mental_health"),
            def("screen_b", "Screen B", "falls"),
            def("screen_a", "Screen A", "function"),
            def("screen_c", "Screen C", "cognition"),
        )
        assertEquals(
            listOf("screen_b" to "Screen B", "screen_a" to "Screen A", "screen_c" to "Screen C"),
            caregiverScreens(catalog),
        )
        assertEquals(emptyList<Pair<String, String>>(), caregiverScreens(emptyList()))
    }

    @Test
    fun caregiver_add_person_requires_known_capacity_and_write_permission() {
        val cases = listOf(
            null to false,
            UsageOut(member_seats = 1, members_used = 1) to false,
            UsageOut(member_seats = 5, members_used = 1) to true,
            UsageOut(member_seats = 5, members_used = 5) to false,
            UsageOut(member_seats = null, members_used = 1) to true,
            UsageOut(member_seats = 1, members_used = 2) to false,
        )
        for ((usage, expected) in cases) {
            assertEquals(expected, caregiverCanAddPerson(usage, true))
            assertFalse(caregiverCanAddPerson(usage, false))
        }
    }

    // --- readiness & resilience (web twin: readiness.ts + readiness.test.ts) ---------------
    // Recovery scoring is client-side by design (the server can't read decrypted readings),
    // so these pin the cross-client contract: the weights, the z→score mapping, the sleep
    // curve, the band thresholds and the per-DAY collapse rule.

    private val readinessOn = "2026-07-20"

    /** N daily readings of [metric] ending the day BEFORE [readinessOn], newest last. */
    private fun rBaseline(
        metric: String,
        values: List<Double>,
        custom: String? = null,
    ): List<MeasurementOut> {
        val end = java.time.LocalDate.parse(readinessOn)
        return values.mapIndexed { i, v ->
            val day = end.minusDays((values.size - i).toLong()).toString()
            canonicalReadingFixture(MeasurementOut(
                id = "$metric-$i", member_id = "p1",
                metric_type = if (custom != null) "other" else metric,
                unit = if(custom != null) "ms" else null, custom_metric = custom, value = v,
                measured_at = "${day}T06:00:00Z", source = "device",
            ))
        }
    }

    private fun rOnDay(
        metric: String,
        value: Double,
        custom: String? = null,
        id: String = "$metric-today",
    ) = canonicalReadingFixture(MeasurementOut(
        id = id, member_id = "p1",
        metric_type = if (custom != null) "other" else metric,
        unit = if(custom != null) "ms" else null, custom_metric = custom, value = value,
        measured_at = "${readinessOn}T06:00:00Z", source = "device",
    ))

    private fun rNight(durationMin: Double?, nightOf: String = readinessOn) = SleepEntryOut(
        id = "s1", member_id = "p1", night_of = nightOf, source = "device",
        sleep_start = "${nightOf}T23:00:00Z", sleep_end = "${nightOf}T07:00:00Z",
        duration_min = durationMin, duration_basis = "reported", quality = 4, latency_min = 10.0,
        awakenings = 1, nocturia = 0,
    )

    /** A steady 10-day HRV baseline of 50ms with a little spread, so SD > 0. */
    private val hrvBase = listOf(48.0, 52.0, 49.0, 51.0, 50.0, 52.0, 48.0, 51.0, 49.0, 50.0)
    private val rhrBase = listOf(55.0, 57.0, 54.0, 56.0, 55.0, 57.0, 54.0, 56.0, 55.0, 56.0)

    @Test
    fun z_to_score_and_sleep_curve_match_the_web_twin() {
        // Sitting exactly on your baseline is "ready" (70), not a mediocre 50.
        assertEquals(70.0, zToScore(0.0), eps)
        assertTrue(zToScore(1.0) > zToScore(0.0))
        assertTrue(zToScore(-1.0) < zToScore(0.0))
        assertEquals(100.0, zToScore(99.0), eps)
        assertEquals(0.0, zToScore(-99.0), eps)

        // Flat 100 from 7h up — oversleeping is not penalised.
        assertEquals(100.0, sleepDurationScore(7.0), eps)
        assertEquals(100.0, sleepDurationScore(9.5), eps)
        // Falls monotonically below 7h, and never leaves 0-100.
        val hours = listOf(6.5, 6.0, 5.5, 5.0, 4.5, 4.0, 3.0, 0.0)
        for (i in 1 until hours.size) {
            assertTrue(sleepDurationScore(hours[i]) < sleepDurationScore(hours[i - 1]))
        }
        for (h in listOf(-3.0, 0.0, 2.0, 5.0, 8.0, 24.0)) {
            val s = sleepDurationScore(h)
            assertTrue(s >= 0.0 && s <= 100.0)
        }
    }

    @Test
    fun readiness_requires_at_least_one_objective_signal() {
        assertNull(computeReadiness(ReadinessInput(on = readinessOn)))
        // A check-in ALONE is just the questionnaire score — never dressed up as readiness.
        assertNull(computeReadiness(ReadinessInput(on = readinessOn, subjective = 15.0)))
        // A night that isn't the scored day contributes nothing.
        assertNull(
            computeReadiness(
                ReadinessInput(on = readinessOn, sleep = listOf(rNight(480.0, "2026-07-18"))),
            ),
        )

        // Sleep alone still scores — the single weight renormalises to 1.
        val r = computeReadiness(ReadinessInput(on = readinessOn, sleep = listOf(rNight(480.0))))!!
        assertEquals(listOf("sleep"), r.contributors.map { it.key })
        assertEquals(100, r.score) // 8h
    }

    @Test
    fun readiness_z_signals_need_a_baseline_and_respect_direction() {
        // Six days of history is dropped rather than scored against a noisy mean.
        val short = rBaseline("hrv", hrvBase.take(BASELINE_MIN_DAYS - 1))
        val skipped = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                hrv = short + rOnDay("hrv", 60.0),
                sleep = listOf(rNight(480.0)),
            ),
        )!!
        assertEquals(listOf("sleep"), skipped.contributors.map { it.key })

        // HRV: higher than your own baseline is the good direction.
        val high = computeReadiness(
            ReadinessInput(on = readinessOn, hrv = rBaseline("hrv", hrvBase) + rOnDay("hrv", 62.0)),
        )!!
        val low = computeReadiness(
            ReadinessInput(on = readinessOn, hrv = rBaseline("hrv", hrvBase) + rOnDay("hrv", 38.0)),
        )!!
        assertTrue(high.score > low.score)
        assertEquals("good", high.contributors[0].tone)
        assertEquals("bad", low.contributors[0].tone)

        // Resting heart rate INVERTS — lower than baseline is the good direction.
        val lowRhr = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                restingHr = rBaseline("resting_heart_rate", rhrBase) +
                    rOnDay("resting_heart_rate", 49.0),
            ),
        )!!
        val highRhr = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                restingHr = rBaseline("resting_heart_rate", rhrBase) +
                    rOnDay("resting_heart_rate", 63.0),
            ),
        )!!
        assertTrue(lowRhr.score > highRhr.score)
        assertEquals("good", lowRhr.contributors[0].tone)
        assertEquals("bad", highRhr.contributors[0].tone)
    }

    @Test
    fun readiness_folds_legacy_rows_and_weights_each_baseline_day_equally() {
        // A legacy `other:hrv` history must score identically to a first-class `hrv` one.
        val legacy = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                hrv = rBaseline("other", hrvBase, "hrv") + rOnDay("other", 62.0, "hrv"),
            ),
        )!!
        val modern = computeReadiness(
            ReadinessInput(on = readinessOn, hrv = rBaseline("hrv", hrvBase) + rOnDay("hrv", 62.0)),
        )!!
        assertEquals(modern.score, legacy.score)

        // One day that synced 20 readings must not outvote 20 ordinary days.
        val base = rBaseline("hrv", hrvBase)
        val dense = base + (0 until 19).map { base[0].copy(id = "dense-$it") }
        val plain = computeReadiness(
            ReadinessInput(on = readinessOn, hrv = base + rOnDay("hrv", 55.0)),
        )!!
        val withDense = computeReadiness(
            ReadinessInput(on = readinessOn, hrv = dense + rOnDay("hrv", 55.0)),
        )!!
        assertEquals(plain.score, withDense.score)

        // Several readings on the scored day average: mean(40, 60) == 50.
        val one = computeReadiness(
            ReadinessInput(on = readinessOn, hrv = base + rOnDay("hrv", 50.0)),
        )!!
        val two = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                hrv = base + rOnDay("hrv", 40.0, id = "a") + rOnDay("hrv", 60.0, id = "b"),
            ),
        )!!
        assertEquals(one.score, two.score)

        // The scored day is EXCLUDED from its own baseline — a wild value can't drag its
        // own reference (10 baseline days, not 11).
        val wild = computeReadiness(
            ReadinessInput(on = readinessOn, hrv = base + rOnDay("hrv", 200.0)),
        )!!
        assertEquals(100.0, wild.contributors[0].score, eps)
        assertTrue(wild.contributors[0].detail.contains("above your 10-day average"))
    }

    @Test
    fun readiness_blends_signals_by_weight_and_explains_every_one() {
        val r = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                hrv = rBaseline("hrv", hrvBase) + rOnDay("hrv", 50.0),
                restingHr = rBaseline("resting_heart_rate", rhrBase) +
                    rOnDay("resting_heart_rate", 55.5),
                sleep = listOf(rNight(480.0)),
                subjective = SUBJECTIVE_MAX.toDouble(),
            ),
        )!!
        assertEquals(listOf("hrv", "resting_hr", "sleep", "subjective"), r.contributors.map { it.key })
        assertTrue(r.sensors.contains("HRV"))
        // On baseline for HRV/RHR (70 each), perfect sleep (100) and perfect check-in (100).
        // 0.35*70 + 0.25*70 + 0.25*100 + 0.15*100 = 82
        assertEquals(82, r.score)
        // The score is never a bare number — every contributor carries its reason.
        for (c in r.contributors) {
            assertTrue(c.detail.isNotEmpty())
            assertTrue(c.label.isNotEmpty())
        }
        assertTrue(r.headline.isNotBlank())

        val worst = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                hrv = rBaseline("hrv", hrvBase) + rOnDay("hrv", 5.0),
                restingHr = rBaseline("resting_heart_rate", rhrBase) +
                    rOnDay("resting_heart_rate", 120.0),
                sleep = listOf(rNight(120.0)),
                subjective = 0.0,
            ),
        )!!
        assertTrue(worst.score >= 0)
        assertEquals("take_it_easy", worst.band)

        val best = computeReadiness(
            ReadinessInput(
                on = readinessOn,
                hrv = rBaseline("hrv", hrvBase) + rOnDay("hrv", 90.0),
                restingHr = rBaseline("resting_heart_rate", rhrBase) +
                    rOnDay("resting_heart_rate", 40.0),
                sleep = listOf(rNight(500.0)),
                subjective = SUBJECTIVE_MAX.toDouble(),
            ),
        )!!
        assertTrue(best.score <= 100)
        assertEquals("primed", best.band)
    }

    /** N consecutive nights of HRV ending on [readinessOn]. */
    private fun rNights(values: List<Double>, custom: String? = null): List<MeasurementOut> {
        val end = java.time.LocalDate.parse(readinessOn)
        return values.mapIndexed { i, v ->
            val day = end.minusDays((values.size - 1 - i).toLong()).toString()
            canonicalReadingFixture(MeasurementOut(
                id = "n$i", member_id = "p1",
                metric_type = if (custom != null) "other" else "hrv",
                custom_metric = custom, value = v, unit = "ms",
                measured_at = "${day}T06:00:00Z", source = "device",
            ))
        }
    }

    @Test
    fun resilience_needs_enough_nights_and_grades_stability() {
        assertNull(computeResilience(rNights(listOf(50.0, 52.0, 48.0, 51.0)), readinessOn))

        val steady = computeResilience(
            rNights(listOf(50.0, 51.0, 49.0, 50.0, 52.0, 50.0, 49.0)), readinessOn,
        )!!
        val erratic = computeResilience(
            rNights(listOf(20.0, 80.0, 30.0, 95.0, 25.0, 70.0, 40.0)), readinessOn,
        )!!
        assertEquals("steady", steady.band)
        assertEquals("erratic", erratic.band)
        assertTrue(steady.score > erratic.score)
        // The raw CV rides along so the number is auditable.
        assertTrue(steady.cvPercent > 0.0 && steady.cvPercent < 10.0)
        assertEquals(7, steady.nights)

        // Legacy `other:hrv` rows fold in, exactly like readiness.
        val legacy = computeResilience(
            rNights(listOf(50.0, 51.0, 49.0, 50.0, 52.0, 50.0, 49.0), "hrv"), readinessOn,
        )!!
        assertEquals(steady.score, legacy.score)
    }

    @Test
    fun resilience_is_self_normalising_and_clamped() {
        // The whole reason CV is the right statistic: absolute HRV isn't comparable between
        // people, so a 20ms and an 80ms person with equal RELATIVE spread must score the same.
        val low = computeResilience(
            rNights(listOf(20.0, 22.0, 18.0, 20.0, 22.0, 18.0, 20.0)), readinessOn,
        )!!
        val high = computeResilience(
            rNights(listOf(80.0, 88.0, 72.0, 80.0, 88.0, 72.0, 80.0)), readinessOn,
        )!!
        assertEquals(high.score, low.score)
        assertEquals(high.cvPercent, low.cvPercent, 1e-6)

        // Non-positive readings are dropped and must not drag the mean.
        val withJunk = rNights(listOf(50.0, 51.0, 49.0, 50.0, 52.0, 50.0, 49.0)).toMutableList()
        withJunk[0] = withJunk[0].copy(value = 0.0, canonical_value = 0.0)
        val junked = computeResilience(withJunk, readinessOn)!!
        assertEquals(6, junked.nights)
        assertEquals("steady", junked.band)

        // Clamped to 0-100 at both ends; zero variation is a perfect 100.
        val wild = computeResilience(
            rNights(listOf(1.0, 200.0, 3.0, 180.0, 2.0, 190.0, 4.0)), readinessOn,
        )!!
        assertTrue(wild.score >= 0)
        val flat = computeResilience(
            rNights(listOf(50.0, 50.0, 50.0, 50.0, 50.0, 50.0, 50.0)), readinessOn,
        )!!
        assertEquals(100, flat.score)
    }

    // --- rollup grain routing (ui/Rollup.kt ↔ web/src/lib/rollup.ts ↔ iOS UI/Rollup.swift) ---
    // These mirror web/src/lib/rollup.test.ts case for case: the thresholds and the coverage gate
    // must be identical across clients, or the same window would be charted at a different
    // resolution (and a different honesty story) per platform.

    @Test
    fun grain_for_span_matches_the_web_thresholds() {
        // Raw readings up to a fortnight…
        assertEquals(Grain.RAW, grainForSpan(0))
        assertEquals(Grain.RAW, grainForSpan(7))
        assertEquals(Grain.RAW, grainForSpan(RAW_MAX_DAYS))
        // …hour buckets just past it, up to 90 days…
        assertEquals(Grain.HOUR, grainForSpan(RAW_MAX_DAYS + 1))
        assertEquals(Grain.HOUR, grainForSpan(30))
        assertEquals(Grain.HOUR, grainForSpan(HOUR_MAX_DAYS))
        // …day buckets beyond 90.
        assertEquals(Grain.DAY, grainForSpan(HOUR_MAX_DAYS + 1))
        assertEquals(Grain.DAY, grainForSpan(365))
        assertEquals(Grain.DAY, grainForSpan(10_000))
        // The query-param spelling the backend accepts.
        assertEquals("hour", Grain.HOUR.param)
        assertEquals("day", Grain.DAY.param)
    }

    @Test
    fun grain_for_range_routes_the_shared_presets() {
        val now = LocalDate.parse("2026-08-12")
        assertEquals(Grain.RAW, grainForRange(TimeRangeSel(preset = "7d"), now))
        assertEquals(Grain.RAW, grainForRange(TimeRangeSel(preset = "14d"), now))
        assertEquals(Grain.HOUR, grainForRange(TimeRangeSel(preset = "30d"), now))
        assertEquals(Grain.HOUR, grainForRange(TimeRangeSel(preset = "90d"), now))
        assertEquals(Grain.DAY, grainForRange(TimeRangeSel(preset = "1y"), now))
        // An unbounded "All" window routes to daily buckets, never to raw.
        assertEquals(Grain.DAY, grainForRange(TimeRangeSel(preset = "all"), now))
        // A custom range routes by its own span, not by being custom.
        assertEquals(
            Grain.RAW,
            grainForRange(TimeRangeSel("custom", "2026-08-01", "2026-08-10"), now),
        )
        assertEquals(
            Grain.HOUR,
            grainForRange(TimeRangeSel("custom", "2026-06-01", "2026-08-10"), now),
        )
        assertEquals(
            Grain.DAY,
            grainForRange(TimeRangeSel("custom", "2020-01-01", "2026-08-10"), now),
        )
    }

    @Test
    fun bucketed_vocabulary_is_shared_with_the_other_clients() {
        // These strings ARE the honesty contract: they tell the user a line is bucket means.
        assertEquals("daily mean, shaded daily range", grainLabel(Grain.DAY))
        assertEquals("hourly mean, shaded hourly range", grainLabel(Grain.HOUR))
        assertEquals("", grainLabel(Grain.RAW))
        // "82 readings" is a lie for a bucketed series — it is 82 days.
        assertEquals("day", grainNoun(Grain.DAY))
        assertEquals("hour", grainNoun(Grain.HOUR))
        assertEquals("daily", grainAdjective(Grain.DAY))
        assertEquals("hourly", grainAdjective(Grain.HOUR))
        assertEquals("", grainAdjective(Grain.RAW))
    }

    @Test
    fun buckets_are_only_drawable_when_coverage_is_complete() {
        val end = LocalDate.parse("2026-08-10")
        // An unbuilt or rebuilding cache would render a confidently EMPTY chart over data that
        // exists (a restored, imported or newly-upgraded family) — the client must fall back.
        assertTrue(canRenderBuckets(RollupCoverage(version = 2, complete = true)))
        assertFalse(canRenderBuckets(null))
        assertFalse(canRenderBuckets(RollupCoverage(version = 0, complete = false)))
        assertFalse(
            canRenderBuckets(RollupCoverage(version = 2, complete = false, rebuilding = true)),
        )
        // Truncation is a labelling problem, not a rendering one — the buckets are still real.
        assertTrue(canRenderBuckets(RollupCoverage(version = 2, complete = true, truncated = true)))

        // clampWindow: a window inside the bound is untouched; a wider one keeps its END; the
        // all-time sentinel (no start) lands exactly on the server's per-request bound.
        assertEquals(LocalDate.parse("2026-07-20"), clampWindowStart(LocalDate.parse("2026-07-20"), end, 30))
        assertEquals(LocalDate.parse("2026-07-11"), clampWindowStart(LocalDate.parse("2020-01-01"), end, 30))
        assertEquals(end.minusDays(BUCKET_MAX_DAYS), clampWindowStart(null, end, BUCKET_MAX_DAYS))
    }

    @Test
    fun bucket_to_point_carries_the_exact_extremes_and_its_own_timestamp() {
        val day = MeasurementDailyOut(
            member_id = "m1", metric_type = "blood_glucose", day = "2026-08-10",
            grain = "day", hour = -1, count = 96, mean = 6.5, min = 3.9, max = 12.4,
            first = 5.1, last = 6.0, total = 624.0, unit = "mmol/L",
        )
        val p = requireNotNull(bucketToPoint(day))
        assertEquals(6.5, p.value, 1e-9)
        // The bucket's unit rides along — a null unit would silently re-read as the metric default.
        assertEquals("mmol/L", p.unit)
        // A day bucket is stamped at midday; an hour bucket at its own UTC hour.
        assertEquals("2026-08-10T12:00:00Z", p.measured_at)
        assertEquals("2026-08-10T07:00:00Z", requireNotNull(bucketToPoint(day.copy(grain = "hour", hour = 7))).measured_at)
        assertEquals("2026-08-10T00:00:00Z", requireNotNull(bucketToPoint(day.copy(grain = "hour", hour = 0))).measured_at)
        // Each bucket has its own id (a day AND its hours can be in flight).
        assertTrue(requireNotNull(bucketToPoint(day)).id != requireNotNull(bucketToPoint(day.copy(grain = "hour", hour = 7))).id)
        // The exact extremes travel as the chart's shaded band.
        val band = bucketToBand(day)!!
        assertEquals(3.9, band.min, 1e-9)
        assertEquals(12.4, band.max, 1e-9)
        // A cumulative metric plots the bucket's exact SUM, with no band (a total has no spread).
        val steps = day.copy(metric_type = "steps", mean = 420.0, total = 10_500.0)
        assertEquals(10_500.0, requireNotNull(bucketToPoint(steps, cumulative = true)).value, 1e-9)
        assertNull(bucketToBand(steps, cumulative = true))
        // A blood-pressure bucket pairs with the diastolic MEAN of the SAME bucket.
        assertEquals(
            78.0,
            requireNotNull(bucketToPoint(day.copy(metric_type = "blood_pressure", value2_mean = 78.0))).value2!!,
            1e-9,
        )
    }

    @Test
    fun bucket_weighted_mean_averages_readings_not_bucket_means() {
        // Four CGM days (288 readings averaging 5.0) and one day of three fingerpricks averaging
        // 15.0. Averaging the five daily MEANS gives 7.0 — it lets 3 readings outweigh 1,152.
        fun bucket(day: String, count: Int, mean: Double) = MeasurementDailyOut(
            member_id = "m1", metric_type = "blood_glucose", day = day, grain = "day", hour = -1,
            count = count, mean = mean, min = mean, max = mean, first = mean, last = mean,
            total = count * mean, unit = "mmol/L",
        )
        val days = listOf(
            bucket("2026-08-06", 288, 5.0),
            bucket("2026-08-07", 288, 5.0),
            bucket("2026-08-08", 288, 5.0),
            bucket("2026-08-09", 288, 5.0),
            bucket("2026-08-10", 3, 15.0),
        )
        assertEquals(5805.0 / 1155.0, bucketWeightedMean(days)!!, 1e-9)
        assertEquals(7.0, days.mapNotNull { it.mean }.average(), 1e-9) // what it must NOT report
        // Equal counts collapse to the plain mean, and there's nothing to weight an empty (or
        // reading-less) window by.
        assertEquals(
            6.0,
            bucketWeightedMean(listOf(bucket("2026-08-09", 96, 5.0), bucket("2026-08-10", 96, 7.0)))!!,
            1e-9,
        )
        assertNull(bucketWeightedMean(emptyList()))
        assertNull(bucketWeightedMean(listOf(bucket("2026-08-10", 0, 0.0))))
    }

    // --- sparse series -------
    // Rollup.kt ↔ web rollup.test.ts, TimeRange.kt ↔ web timeRange.test.ts, Analytics.kt ↔ web
    // analytics.test.ts, and iOS TwinLogicTests.swift: the SAME literals on every platform, so a
    // one-reading series opens on the same window and says the same thing everywhere.

    private fun counted(count: Int) = MeasurementDailyOut(
        member_id = "m1", metric_type = "other", custom_metric = "mood", day = "2026-09-01",
        count = count, mean = 4.0,
    )

    @Test
    fun sparse_series_thresholds_are_shared() {
        assertEquals(5, SPARSE_READINGS)
        assertEquals(1000, RAW_PROMOTE_MAX_READINGS)
        assertEquals(0, bucketReadingCount(emptyList()))
        // Readings across buckets, not buckets.
        assertEquals(292, bucketReadingCount(listOf(counted(1), counted(288), counted(3))))
    }

    @Test
    fun a_bucketed_window_is_promoted_to_raw_only_when_it_holds_1_to_1000_readings() {
        // Regression: one mood reading at 90D charted as "hourly mean · n = 1 hour".
        assertTrue(shouldPromoteToRaw(listOf(counted(1))))
        assertTrue(shouldPromoteToRaw(listOf(counted(600), counted(400))))
        assertFalse(shouldPromoteToRaw(listOf(counted(600), counted(401))))
        // An empty window is empty either way — no second request.
        assertFalse(shouldPromoteToRaw(emptyList()))
        assertFalse(shouldPromoteToRaw(listOf(counted(0))))
    }

    @Test
    fun the_sparse_nudge_speaks_only_while_the_known_total_is_below_five() {
        assertNull(sparseNudge(null))
        assertNull(sparseNudge(0))
        assertEquals("1 reading so far · log another to start a trend", sparseNudge(1))
        assertEquals("3 readings so far · statistics and patterns appear at 5", sparseNudge(3))
        assertEquals("4 readings so far · statistics and patterns appear at 5", sparseNudge(4))
        assertNull(sparseNudge(5))
    }

    private val fitNow = java.time.Instant.parse("2026-09-26T12:00:00Z").toEpochMilli()
    private val fitDay = 86_400_000L

    @Test
    fun auto_fit_opens_on_the_narrowest_window_holding_the_newest_reading() {
        fun at(ageDays: Double) = autoFitPreset(fitNow - (ageDays * fitDay).toLong(), fitNow)
        assertEquals("14d", at(0.0))
        assertEquals("14d", at(13.0))
        assertEquals("30d", at(13.5))
        assertEquals("30d", at(29.0))
        // The regression: one mood reading 32 days old opened a window onto nothing.
        assertEquals("90d", at(32.0))
        assertEquals("90d", at(89.0))
        assertEquals("1y", at(90.0))
        assertEquals("1y", at(364.0))
        assertEquals("all", at(365.0))
        assertEquals("all", at(4000.0))
        assertEquals("14d", autoFitPreset(null, fitNow))
        // Never narrows below the floor, even for a reading a minute old.
        assertEquals("14d", autoFitPreset(fitNow - 60_000, fitNow))
    }

    @Test
    fun auto_fit_starts_from_the_platform_default_window() {
        // Android opens at 90D and passes it as the floor: auto-fit only ever WIDENS it.
        fun at90(ageDays: Double?) =
            autoFitPreset(ageDays?.let { fitNow - (it * fitDay).toLong() }, fitNow, "90d")
        assertEquals("90d", at90(null))
        assertEquals("90d", at90(0.0))
        assertEquals("90d", at90(32.0))
        assertEquals("1y", at90(90.0))
        assertEquals("all", at90(365.0))
    }

    @Test
    fun the_empty_window_line_names_the_window_and_the_jump_out_of_it() {
        assertEquals("in the last 7 days", windowPhrase(TimeRangeSel(preset = "7d")))
        assertEquals("in the last 14 days", windowPhrase(TimeRangeSel(preset = "14d")))
        assertEquals("in the last year", windowPhrase(TimeRangeSel(preset = "1y")))
        assertEquals(
            "in this date range",
            windowPhrase(TimeRangeSel("custom", "2026-01-01", "2026-02-01")),
        )
        assertEquals("on record", windowPhrase(TimeRangeSel(preset = "all")))
        assertEquals("Show 30 days", showWindowLabel("30d"))
        assertEquals("Show 90 days", showWindowLabel("90d"))
        assertEquals("Show 1 year", showWindowLabel("1y"))
        assertEquals("Show all", showWindowLabel("all"))
    }

    @Test
    fun analytics_tiers_hide_below_two_trim_below_five_and_show_all_from_five() {
        assertEquals(AnalyticsTier.HIDDEN, analyticsTier(0))
        assertEquals(AnalyticsTier.HIDDEN, analyticsTier(1))
        assertEquals(AnalyticsTier.SPARSE, analyticsTier(2))
        assertEquals(AnalyticsTier.SPARSE, analyticsTier(4))
        assertEquals(AnalyticsTier.FULL, analyticsTier(5))
    }

    @Test
    fun analytics_tier_counts_readings_or_days_for_a_cumulative_metric() {
        val t0 = LocalDate.parse("2026-01-01").atStartOfDay(java.time.ZoneId.systemDefault())
        fun inr(day: Long, v: Double) = MeasurementOut(
            id = "m$day", member_id = "p1", metric_type = "inr",
            measured_at = t0.plusDays(day).toInstant().toString(), value = v,
        )
        val three = analyzeSeries(listOf(inr(0, 2.5), inr(1, 2.6), inr(2, 2.7)), false)
        assertEquals(3, analyticsTierCount(three))
        // The server's count wins over a possibly-decimated payload.
        assertEquals(40, analyticsTierCount(three, 40))
        assertEquals(0, analyticsTierCount(null))
        // Five water readings on one day are ONE day of data.
        val sameDay = (0L..4L).map { h ->
            MeasurementOut(
                id = "w$h", member_id = "p1", metric_type = "other", custom_metric = "water",
                measured_at = t0.plusHours(h).toInstant().toString(), value = 250.0,
            )
        }
        val stats = analyzeSeries(sameDay, true)
        assertEquals(1, analyticsTierCount(stats, 5))
        assertEquals(AnalyticsTier.HIDDEN, analyticsTier(analyticsTierCount(stats, 5)))
    }

    @Test
    fun the_panel_header_states_the_true_reading_count() {
        // Under a chart reading "n = 4032 (showing 1000)", the panel said "1000 readings".
        // The screen's true count (the summary's n) wins; buckets and day totals keep their nouns.
        val t0 = LocalDate.parse("2026-01-01").atStartOfDay(java.time.ZoneId.systemDefault())
        val six = (0L..5L).map { d ->
            MeasurementOut(
                id = "g$d", member_id = "p1", metric_type = "heart_rate",
                measured_at = t0.plusDays(d).toInstant().toString(), value = 60.0 + d,
            )
        }
        val raw = analyzeSeries(six, false)!!
        assertEquals("4032 readings", analyticsCountLine(raw, Grain.RAW, false, 4032))
        assertEquals("6 readings", analyticsCountLine(raw, Grain.RAW, false, null))
        assertEquals("6 days", analyticsCountLine(raw, Grain.DAY, false, 4032))
        assertEquals("6 hours", analyticsCountLine(raw, Grain.HOUR, false, null))
        val water = analyzeSeries(six.map { it.copy(metric_type = "other", custom_metric = "water") }, true)!!
        assertEquals("6 days", analyticsCountLine(water, Grain.RAW, true, 40))
    }

    @Test
    fun the_sparse_panel_says_what_unlocks_the_rest() {
        assertEquals(
            "Median, spread and patterns appear once there are 5 readings in this window.",
            sparseStatsHint(false),
        )
        assertEquals(
            "Spread and patterns appear once there are 5 days in this window.",
            sparseStatsHint(true),
        )
    }

    // ---- Outlier-robust display. Twin: web lib/analytics.test.ts / iOS
    // TwinLogicTests.swift — the same vectors on all three.

    @Test
    fun extreme_fence_constants_match_the_web_twin() {
        assertEquals(3.0, EXTREME_IQR_K, 0.0)
        assertEquals(0.05, EXTREME_SPREAD_FLOOR, 0.0)
    }

    @Test
    fun fencesFromQuartiles_puts_the_fences_three_spreads_outside_the_box() {
        assertEquals(40.0 to 96.0, fencesFromQuartiles(64.0, 72.0, 68.0))
        assertEquals(44.0 to 100.0, fencesFromQuartiles(68.0, 76.0, 72.0))
        // The spread is floored at 5% of the median so a flat box doesn't flag noise.
        val flat = fencesFromQuartiles(82.0, 82.0, 82.0)!!
        assertEquals(69.7, flat.first, 1e-9)
        assertEquals(94.3, flat.second, 1e-9)
        // No spread at all: no fences.
        assertNull(fencesFromQuartiles(0.0, 0.0, 0.0))
    }

    @Test
    fun extreme_readings_match_the_web_vectors() {
        // A: a typo far above the rest, averaged without it.
        val a = extremeReadings(listOf(82.0, 82.4, 82.6, 83.0, 260.0))!!
        assertEquals(70.01, a.low, 1e-9)
        assertEquals(95.39, a.high, 1e-9)
        assertEquals(listOf(0, 1), listOf(a.below, a.above))
        assertEquals(82.5, a.fencedMean, 1e-9)
        assertEquals(listOf(82.0, 83.0), listOf(a.typicalMin, a.typicalMax))
        // Order-independent.
        assertEquals(a, extremeReadings(listOf(260.0, 83.0, 82.0, 82.6, 82.4)))
        // B: an ordinary series has nothing extreme.
        assertNull(extremeReadings(listOf(82.0, 82.4, 82.6, 83.0, 84.0)))
        // C: fewer than five readings are never judged.
        assertNull(extremeReadings(listOf(82.5, 260.0)))
        assertNull(extremeReadings(listOf(82.0, 82.4, 82.6, 260.0)))
        // D: a zero-spread, zero-median series has no fences.
        assertNull(extremeReadings(listOf(0.0, 0.0, 0.0, 0.0, 7.0)))
        // E: a flat series still flags a far-off reading.
        val e = extremeReadings(listOf(82.0, 82.0, 82.0, 82.0, 260.0))!!
        assertEquals(69.7, e.low, 1e-9)
        assertEquals(94.3, e.high, 1e-9)
        assertEquals(1, e.above)
        assertEquals(82.0, e.fencedMean, 1e-9)
        assertEquals(listOf(82.0, 82.0), listOf(e.typicalMin, e.typicalMax))
        // F: a reading far BELOW the rest (stones typed as kg).
        val f = extremeReadings(listOf(82.1, 82.3, 82.5, 82.8, 83.0, 13.0))!!
        assertEquals(69.79, f.low, 1e-9)
        assertEquals(95.085, f.high, 1e-9)
        assertEquals(listOf(1, 0), listOf(f.below, f.above))
        assertEquals(82.54, f.fencedMean, 1e-9)
        assertEquals(listOf(82.1, 83.0), listOf(f.typicalMin, f.typicalMax))
        // G: several extremes.
        val g = extremeReadings(listOf(60.0, 62.0, 64.0, 66.0, 68.0, 70.0, 72.0, 200.0, 210.0))!!
        assertEquals(listOf(40.0, 96.0), listOf(g.low, g.high))
        assertEquals(2, g.above)
        assertEquals(66.0, g.fencedMean, 1e-9)
        assertEquals(listOf(60.0, 72.0), listOf(g.typicalMin, g.typicalMax))
        // H: a reading exactly on a fence is an inlier.
        assertNull(extremeReadings(listOf(10.0, 10.0, 10.0, 10.0, 11.5)))
        val h = extremeReadings(listOf(10.0, 10.0, 10.0, 10.0, 11.6))!!
        assertEquals(11.5, h.high, 1e-9)
        assertEquals(1, h.above)
        assertEquals(10.0, h.fencedMean, 1e-9)
    }

    @Test
    fun extreme_readings_fence_each_blood_pressure_series_on_its_own() {
        val sys = extremeReadings(listOf(118.0, 120.0, 122.0, 125.0, 240.0))!!
        assertEquals(101.7, sys.low, 1e-9)
        assertEquals(143.3, sys.high, 1e-9)
        assertEquals(1, sys.above)
        assertEquals(121.25, sys.fencedMean, 1e-9)
        // Pooled with the diastolic values, the systolic typo hides.
        assertNull(extremeReadings(listOf(118.0, 120.0, 122.0, 125.0, 240.0, 78.0, 80.0, 79.0, 81.0, 82.0)))
    }

    @Test
    fun extreme_average_note_and_off_axis_caption_copy_is_identical() {
        assertEquals(
            "1 extreme reading pulls this average up. Without it: 82.5 kg.",
            extremeAverageNote(0, 1, true, "82.5 kg"),
        )
        assertEquals(
            "2 extreme readings pull this average up. Without them: 66 bpm.",
            extremeAverageNote(0, 2, true, "66 bpm"),
        )
        assertEquals(
            "1 extreme reading pulls this average down. Without it: 82.5 kg.",
            extremeAverageNote(1, 0, false, "82.5 kg"),
        )
        assertEquals("Focused on usual readings: 1 reading above the axis", offAxisCaption(1, 0))
        assertEquals("Focused on usual readings: 2 readings above and 1 below the axis", offAxisCaption(2, 1))
        assertEquals("Focused on usual readings: 1 reading below the axis", offAxisCaption(0, 1))
        assertEquals("Focused on usual readings: 3 points above the axis", offAxisCaption(3, 0, "point"))
    }

    // The chart half of C4 — "Focus on usual readings". Web inlines it in MeasurementChart's chart
    // memo (its component tests use these series); iOS `usualReadingsFit` pins the same cases.

    @Test
    fun the_usual_readings_fit_keeps_every_reading_countable() {
        // A typo far above the rest: the axis fits 82–83 (+10 %) and counts the 260 off it.
        val w = usualReadingsFit(listOf(82.0, 82.4, 82.6, 83.0, 260.0), emptyList(), emptyList())!!
        assertEquals(81.9, w.lo, 1e-9)
        assertEquals(83.1, w.hi, 1e-9)
        assertEquals(listOf(1, 0), listOf(w.above, w.below))
        // A typo far below (stones typed as kg) counts too.
        val s = usualReadingsFit(listOf(82.0, 82.4, 82.6, 83.0, 13.0), emptyList(), emptyList())!!
        assertEquals(listOf(0, 1), listOf(s.above, s.below))
        // Fenced PER SERIES — pooled, BP's two bimodal series would hide the systolic typo. The
        // clean diastolic series keeps its raw values, and both bands stay on the axis.
        val bp = usualReadingsFit(
            listOf(118.0, 120.0, 122.0, 125.0, 240.0),
            listOf(78.0, 80.0, 79.0, 81.0, 82.0),
            listOf(90.0, 120.0, 60.0, 80.0),
        )!!
        assertEquals(53.5, bp.lo, 1e-9)
        assertEquals(131.5, bp.hi, 1e-9)
        assertEquals(1, bp.above)
        // A reading counts ONCE, even with both its values off the axis.
        val both = usualReadingsFit(
            listOf(118.0, 120.0, 122.0, 125.0, 240.0),
            listOf(78.0, 80.0, 79.0, 81.0, 160.0),
            emptyList(),
        )!!
        assertEquals(listOf(1, 0), listOf(both.above, both.below))
        // Nothing to offer: no extreme reading, too few readings to judge, or an extreme reading
        // the reference band already keeps on the fitted axis.
        assertNull(usualReadingsFit(listOf(82.0, 82.4, 82.6, 83.0, 83.5), emptyList(), emptyList()))
        assertNull(usualReadingsFit(listOf(82.0, 82.4, 82.6, 260.0), emptyList(), emptyList()))
        assertNull(usualReadingsFit(listOf(60.0, 61.0, 62.0, 63.0, 95.0), emptyList(), listOf(60.0, 100.0)))
    }

    @Test
    fun band_runs_break_across_a_gap_instead_of_shading_it() {
        val day = 86_400_000L
        val t0 = 1_754_827_200_000L // 2026-08-10T12:00Z
        // Three consecutive days, then a two-month hole, then two more days.
        val bands = listOf(0L, 1L, 2L, 62L, 63L).map { ChartBand(t0 + it * day, 4.0, 9.0) }
        // The line's threshold for daily buckets: max(2h, 4× the 1-day median gap).
        val runs = bandRuns(bands, 4 * day)
        assertEquals(2, runs.size)
        assertEquals(3, runs[0].size)
        assertEquals(2, runs[1].size)
        // Nothing is dropped, and each run stays in time order (the ribbon is drawn along it).
        assertEquals(bands.size, runs.sumOf { it.size })
        assertEquals(bands.map { it.t }, runs.flatten().map { it.t })
        // A lone bucket after a gap is its own run — the chart still draws its spread as a
        // hairline rather than joining it to a distant neighbour.
        assertEquals(
            listOf(3, 1),
            bandRuns(bands.dropLast(1), 4 * day).map { it.size },
        )
        // Unsorted input is ordered first, so the run split can't depend on arrival order.
        assertEquals(runs.map { it.size }, bandRuns(bands.reversed(), 4 * day).map { it.size })
    }

    // --- food provenance (twin: web nutrition.ts, iOS UI/Nutrients.swift) -----------------

    private fun foodEntry(calories: Double, source: String) = FoodEntryOut(
        id = "e",
        member_id = "m",
        logged_on = "2026-08-24",
        meal = "lunch",
        name = "Food",
        nutrients = Nutrients(calories = calories),
        source = source,
    )

    @Test
    fun only_the_two_estimate_sources_are_approximate() {
        assertTrue(isApprox("text_estimate"))
        assertTrue(isApprox("photo_estimate"))
        for (s in listOf("manual", "catalog", "barcode", "preset", null, "nonsense")) {
            assertFalse(isApprox(s))
        }
    }

    @Test
    fun food_source_labels_match_the_web_twin() {
        assertEquals("Approximate — estimated from a photo", foodSourceLabel("photo_estimate"))
        assertEquals(
            "Approximate — estimated, re-logged",
            foodSourceLabel("photo_estimate", hasPhoto = false),
        )
        assertEquals(
            "Approximate — estimated from a description",
            foodSourceLabel("text_estimate"),
        )
        assertEquals("Barcode scan", foodSourceLabel("barcode"))
        assertEquals("Typed in", foodSourceLabel(null))
    }

    // Twin of web nutrition.test.ts / iOS TwinLogicTests "Open Food Facts attribution".
    @Test
    fun open_food_facts_attribution_shows_only_with_an_off_product_on_screen() {
        assertTrue(showsOffAttribution(listOf("usda", "off")))
        assertFalse(showsOffAttribution(listOf("seed", "custom", null)))
        assertFalse(showsOffAttribution(emptyList()))
        assertEquals("Product data from Open Food Facts (ODbL)", OFF_ATTRIBUTION)
    }

    @Test
    fun estimated_share_is_weighted_by_calories_not_row_count() {
        val entries = listOf(
            foodEntry(300.0, "photo_estimate"),
            foodEntry(100.0, "manual"),
            foodEntry(100.0, "catalog"),
        )
        // 300 of 500 kcal are estimated — 60%, even though only 1 of 3 rows is.
        assertEquals(0.6, estimatedShare(entries), 1e-9)
        assertEquals(
            "~60% of these calories are estimated",
            estimatedShareLine(estimatedShare(entries)),
        )
    }

    @Test
    fun estimated_share_is_zero_for_an_empty_or_calorie_free_day() {
        assertEquals(0.0, estimatedShare(emptyList()), 1e-9)
        assertEquals(0.0, estimatedShare(listOf(foodEntry(0.0, "photo_estimate"))), 1e-9)
    }

    @Test
    fun the_estimated_share_line_says_nothing_below_the_floor() {
        assertEquals("", estimatedShareLine(0.04))
        assertEquals(
            "~5% of these calories are estimated",
            estimatedShareLine(ESTIMATED_SHARE_FLOOR),
        )
    }

    // --- nutrient status vs a daily reference intake (twin: web nutrition.ts) -------------

    private fun foodEntryOn(day: String, calories: Double) = FoodEntryOut(
        id = "e",
        member_id = "m",
        logged_on = day,
        meal = "lunch",
        name = "Food",
        nutrients = Nutrients(calories = calories),
    )

    @Test
    fun nutrient_status_mirrors_the_web_twin() {
        assertEquals("met", nutrientStatus("sodium_mg", 2300.0, 2300.0, true))
        assertEquals("over", nutrientStatus("sodium_mg", 2400.0, 2300.0, true))
        // A DECLARED limit key at zero is a genuine pass...
        assertEquals("met", nutrientStatus("cholesterol_mg", 0.0, 300.0, true))
        // ...but an UNDECLARED one is untracked, not a free pass — the diary can't back up
        // "0/300mg — On target" when the catalog carries no cholesterol data at all.
        assertEquals("untracked", nutrientStatus("cholesterol_mg", 0.0, 300.0, false))
        assertEquals("met", nutrientStatus("calcium_mg", 720.0, 800.0, true))
        assertEquals("partial", nutrientStatus("calcium_mg", 600.0, 800.0, true))
        assertEquals("low", nutrientStatus("calcium_mg", 100.0, 800.0, true))
        assertEquals("untracked", nutrientStatus("calcium_mg", 0.0, 800.0, false))
    }

    @Test
    fun nutrient_gap_mirrors_the_web_twin() {
        assertEquals(200.0, nutrientGap("calcium_mg", 600.0, 800.0), eps)
        assertEquals(0.0, nutrientGap("calcium_mg", 900.0, 800.0), eps)
        assertEquals(200.0, nutrientGap("sodium_mg", 2500.0, 2300.0), eps)
    }

    @Test
    fun daily_totals_zero_fill_unlogged_days() {
        val entries = listOf(foodEntryOn("2026-08-03", 500.0))
        val out = dailyTotals(entries, "2026-08-01", "2026-08-03")
        assertEquals(listOf("2026-08-01", "2026-08-02", "2026-08-03"), out.map { it.day })
        assertEquals(listOf(false, false, true), out.map { it.logged })
        // Twin: web `emptyNutrients()` explicitly zeros all 19 keys. An unlogged day must match
        // that shape — not a structurally empty map — or a key-enumerating renderer (the nutrient
        // grid) draws zero rows on Android vs fifteen zero-valued rows on web for the same data.
        assertEquals(Nutrients().byKey(), out[0].nutrients)
    }

    @Test
    fun daily_totals_rounds_the_day_sum_to_one_decimal_like_the_web_twin() {
        // Twin: web `sumNutrients` rounds `Math.round(out[k] * 10) / 10` after summing.
        val entries = listOf(foodEntryOn("2026-08-01", 100.05), foodEntryOn("2026-08-01", 100.02))
        val out = dailyTotals(entries, "2026-08-01", "2026-08-01")
        assertEquals(200.1, out[0].nutrients["calories"]!!, 1e-9)
    }

    @Test
    fun consistency_counts_logged_and_on_target_days_separately() {
        val entries = listOf(foodEntryOn("2026-08-01", 2000.0), foodEntryOn("2026-08-02", 3000.0))
        val days = dailyTotals(entries, "2026-08-01", "2026-08-03")
        val c = consistency(days, mapOf("calories" to 2000.0), "calories")
        assertEquals(3, c.totalDays)
        assertEquals(2, c.loggedDays)
        assertEquals(1, c.withinTarget)
    }

    @Test
    fun low_nutrients_excludes_limit_and_untracked_keys_and_sorts_worst_first() {
        // calcium: 100/800 = 0.125 -> "low". magnesium: 250/400 = 0.625 -> "partial".
        // sodium is a LIMIT key (excluded regardless of status, even though it's over target).
        // zinc has no declared source (excluded as "untracked", not "low").
        val values = mapOf(
            "calcium_mg" to 100.0,
            "magnesium_mg" to 250.0,
            "sodium_mg" to 3000.0,
            "zinc_mg" to 0.0,
        )
        val targets = mapOf(
            "calcium_mg" to 800.0,
            "magnesium_mg" to 400.0,
            "sodium_mg" to 2300.0,
            "zinc_mg" to 11.0,
        )
        val declared = { k: String -> k != "zinc_mg" }
        assertEquals(
            listOf("calcium_mg", "magnesium_mg"),
            lowNutrients(values, targets, declared),
        )
    }

    @Test
    fun nutrition_chart_data_stamps_local_noon_so_far_east_zones_dont_read_a_day_late() {
        // Regression for a bug where the chart point was stamped at UTC noon: PersonScreen's
        // cumulative bucketing (and the trend chart's own x-axis) both bucket by
        // `Instant.atZone(ZoneId.systemDefault()).toLocalDate()`, so a UTC-noon stamp resolves
        // to the NEXT calendar day at UTC+12 and beyond (NZ, Fiji, Kamchatka, Kiritimati…).
        // Twin: web `nutritionChartData` (naive local-noon stamp, no `Z`).
        val originalDefault = java.util.TimeZone.getDefault()
        try {
            java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Pacific/Kiritimati")) // UTC+14
            // A logged day: nutritionChartData omits unlogged days, so an empty diary
            // here would leave nothing to stamp and check.
            val days = dailyTotals(listOf(foodEntryOn("2026-08-24", 500.0)), "2026-08-24", "2026-08-24")
            val out = nutritionChartData(days, "calories", "mem_1")
            val zone = java.time.ZoneId.systemDefault()
            val resolvedDay = java.time.Instant.parse(out[0].measured_at).atZone(zone).toLocalDate().toString()
            assertEquals("2026-08-24", resolvedDay)
        } finally {
            java.util.TimeZone.setDefault(originalDefault)
        }
    }

    @Test
    fun nutrition_chart_data_omits_an_unlogged_day_instead_of_plotting_it_as_zero() {
        // The trends chart used to map every DayTotal including unlogged ones with
        // `value = d.nutrients[metric] ?: 0.0`, drawing a literal 0-kcal dip on a day the person
        // simply didn't log — visually indistinguishable from a genuine zero-intake day, and
        // contradicting `DayTotal.logged`'s own contract ("the two must never be averaged
        // together"). The middle day here (2026-08-21) has no entry at all.
        val days = dailyTotals(
            listOf(foodEntryOn("2026-08-20", 1800.0), foodEntryOn("2026-08-22", 2000.0)),
            "2026-08-20",
            "2026-08-22",
        )
        assertEquals(3, days.size) // the unlogged day is still IN the daily-totals series…
        assertEquals(false, days[1].logged)
        val out = nutritionChartData(days, "calories", "mem_1")
        assertEquals(2, out.size) // …but never reaches the chart, so it renders as a gap.
        assertEquals(1800.0, out[0].value, 0.0)
        assertEquals(2000.0, out[1].value, 0.0)
    }

    @Test
    fun nutrition_trends_chart_actually_breaks_the_line_around_a_missing_day() {
        // Follow-up to the case above: omitting the point from `nutritionChartData` is necessary
        // but not sufficient. `MeasurementChart`'s adaptive gap threshold
        // (`chartGapThreshold` = max(2h, 4x median gap)) SCALES to whatever cadence is actually
        // present, so for a week of mostly-adjacent logged days a single missing day (a 2-day gap
        // between its neighbours) stays well under that threshold and the line bridges straight
        // across it instead of breaking — the median gap among six 1-day-apart points is 1 day,
        // so the threshold is 4 days, comfortably over the 2-day gap. `breakGapMs` (passed by
        // `NutritionTrendsScreen` as 1.5 days) fixes the threshold instead of adapting it.
        fun millisOf(day: String) = java.time.LocalDate.parse(day).atTime(12, 0)
            .atZone(java.time.ZoneId.of("UTC")).toInstant().toEpochMilli()
        // A week where every day but one (08-22) is logged.
        val loggedDays = listOf("20", "21", "23", "24", "25", "26").map { millisOf("2026-08-$it") }
        val dayBeforeGap = millisOf("2026-08-21")
        val dayAfterGap = millisOf("2026-08-23")
        val breakGapMs = (1.5 * 24 * 60 * 60 * 1000).toLong()

        // The bug this guards: the ADAPTIVE heuristic (no override) does NOT split the two days
        // either side of the missing one — it bridges them, exactly the reported bug.
        val adaptiveThreshold = chartGapThreshold(loggedDays, breakGapMs = null)
        val adaptiveRuns = bandRuns(loggedDays.map { ChartBand(it, 0.0, 0.0) }, adaptiveThreshold)
        assertEquals(
            "the adaptive heuristic bridges a single missing day among mostly-adjacent ones " +
                "(the gap this guards)",
            1,
            adaptiveRuns.size,
        )

        // With the fixed threshold NutritionTrendsScreen now passes, the same points split —
        // this is what "fails on revert" if `breakGapMs`/its call site is removed: it collapses
        // back to the single-run assertion above.
        val fixedThreshold = chartGapThreshold(loggedDays, breakGapMs = breakGapMs)
        val fixedRuns = bandRuns(loggedDays.map { ChartBand(it, 0.0, 0.0) }, fixedThreshold)
        assertEquals(2, fixedRuns.size)
        assertTrue(
            "the day before the gap and the day after it must land in different segments",
            fixedRuns.none { run -> run.any { it.t == dayBeforeGap } && run.any { it.t == dayAfterGap } },
        )
    }
    // --- Feature route guard (web twin: RequireFlag in lib/featureFlags.tsx; Android
    // NavGraphBuilder.appComposable in ui/AppRoot.kt; iOS RequireFlag in App/RouteBuilder.swift)

    /** The six features that ship OFF by default behind a seeded operator flag — the ones the
     *  route guard wraps on every client. */
    private val defaultOffFeatures = listOf(
        "year_review", "genetics", "insurance", "screening", "travel", "treatments",
    )

    private fun sessionWith(
        flags: Map<String, Boolean> = emptyMap(),
        hidden: List<String> = emptyList(),
    ) = Session(
        me = Me(id = "u1", email = "a@example.com", display_name = "A", hidden_features = hidden, units = emptyList()),
        activeFamilyId = "f1",
        selfMemberId = null,
        featureFlags = flags,
        flagResolution = com.dossiermd.data.FlagResolution.RESOLVED,
    )

    @Test
    fun every_default_off_feature_names_itself_on_the_feature_off_page() {
        // FeatureOffPage resolves its title from <label> from this registry; a key missing here
        // would silently degrade to "This page".
        for (key in defaultOffFeatures) {
            assertNotNull(key, HIDEABLE_FEATURES.firstOrNull { it.key == key })
        }
    }

    @Test
    fun the_route_guard_flag_composition_matches_the_web_twin() {
        for (key in defaultOffFeatures) {
            // Missing flags never grant active-family availability.
            assertFalse(key, sessionWith().flag(key))
            assertTrue(key, sessionWith(flags = mapOf(key to true)).flag(key))
            // Operator switched it off ⇒ OFF, whatever the user prefers (guard redirects home).
            assertFalse(key, sessionWith(flags = mapOf(key to false)).flag(key))
            assertFalse(
                key,
                sessionWith(flags = mapOf(key to false), hidden = listOf(key)).flag(key),
            )
            // The user hid it themselves ⇒ OFF (guard shows FeatureOffPage).
            assertFalse(key, sessionWith(flags = mapOf(key to true), hidden = listOf(key)).flag(key))
        }
    }

    // --- Help center vs. switched-off features (web twin: FLAG_BY_ROUTE + isRouteEnabled in
    // pages/HelpCenter.tsx over the shared useArticleVisible(); iOS: flagByRoute in
    // App/Navigation.swift + HelpScreen's isRouteEnabled)

    @Test
    fun only_articles_about_a_flag_gated_feature_carry_an_app_route() {
        assertEquals(
            mapOf(
                "genetics" to HelpRoutes.GENETICS,
                "screening-planner" to HelpRoutes.SCREENING,
                "treatment-cycles" to HelpRoutes.TREATMENTS,
                "insurance-wallet" to HelpRoutes.INSURANCE,
                "year-in-review" to HelpRoutes.YEAR_REVIEW,
                "email-in" to HelpRoutes.INBOX,
            ),
            HELP_ARTICLES.filter { it.appRoute != null }.associate { it.slug to it.appRoute },
        )
    }

    @Test
    fun every_tagged_help_route_resolves_through_the_nav_derived_flag_map() {
        // ui/AppRoot.kt derives `flagByRoute` from navGroups so there's no second route -> flag
        // map; an article tagged with a route the nav doesn't gate would silently never hide.
        assertEquals("genetics", flagByRoute[HelpRoutes.GENETICS])
        assertEquals("screening", flagByRoute[HelpRoutes.SCREENING])
        assertEquals("treatments", flagByRoute[HelpRoutes.TREATMENTS])
        assertEquals("insurance", flagByRoute[HelpRoutes.INSURANCE])
        assertEquals("year_review", flagByRoute[HelpRoutes.YEAR_REVIEW])
        assertEquals("email_in", flagByRoute[HelpRoutes.INBOX])
        for (article in HELP_ARTICLES) {
            val route = article.appRoute ?: continue
            assertNotNull(article.slug, flagByRoute[route])
        }
    }

    @Test
    fun the_help_center_hides_articles_about_a_switched_off_feature() {
        // The one predicate the screen filters EVERY consumption point with (category lists +
        // counts, search hits, prev/next siblings, opening by slug).
        val genetics = HELP_ARTICLES.first { it.slug == "genetics" }
        assertTrue(helpArticleVisible(genetics) { true })
        assertFalse(helpArticleVisible(genetics) { it != HelpRoutes.GENETICS })
        // An article with no appRoute is general guidance — shown whatever is switched off.
        val welcome = HELP_ARTICLES.first { it.slug == "welcome" }
        assertTrue(helpArticleVisible(welcome) { false })
    }

    @Test
    fun the_guard_tells_an_operator_switch_off_apart_from_a_self_hidden_page() {
        // The two branches are read separately by the guard — operator-off redirects SILENTLY,
        // self-hidden shows the named panel. Same split as web RequireFlag.
        val operatorOff = sessionWith(flags = mapOf("genetics" to false))
        assertFalse(operatorOff.featureFlags["genetics"] ?: true)
        assertFalse("genetics" in operatorOff.me.hidden_features)

        val selfHidden = sessionWith(hidden = listOf("genetics"))
        assertTrue(selfHidden.featureFlags["genetics"] ?: true)
        assertTrue("genetics" in selfHidden.me.hidden_features)
    }

    // --- journal visibility -------------------------------
    // TWIN of web `lib/journal.test.ts` "journal visibility" — same cases, same expectations.
    // These mirror the server's require_journal_access; drift here means the UI either hides a
    // control the API allows or offers one it refuses with a 403.

    private fun member(userId: String?, visibility: String = "private") =
        MemberDto(id = "m-1", display_name = "P", user_id = userId, journal_visibility = visibility)

    @Test
    fun journal_author_is_the_linked_login() {
        assertTrue(isJournalAuthor(member("user-1"), "user-1"))
        assertFalse(isJournalAuthor(member("user-2"), "user-1"))
        assertFalse(isJournalAuthor(member(null), "user-1"))
        assertFalse(isJournalAuthor(member("user-1"), null))
    }

    @Test
    fun the_author_always_reads_their_own_journal() {
        assertTrue(canReadJournal(member("user-1"), "user-1", true))
        assertTrue(canReadJournal(member("user-1", "family"), "user-1", true))
        // …even as a read-only viewer: reading your own diary is not a write.
        assertTrue(canReadJournal(member("user-1"), "user-1", false))
    }

    @Test
    fun another_adults_private_journal_is_hidden_from_everyone() {
        assertFalse(canReadJournal(member("user-2"), "user-1", true))
        assertFalse(canReadJournal(member("user-2"), "user-1", false))
    }

    @Test
    fun another_adults_journal_opens_only_once_they_share_it() {
        assertTrue(canReadJournal(member("user-2", "family"), "user-1", true))
        assertTrue(canReadJournal(member("user-2", "family"), "user-1", false))
    }

    @Test
    fun a_caregiver_but_not_a_viewer_reads_an_unclaimed_persons_journal() {
        assertTrue(canReadJournal(member(null), "user-1", true))
        assertFalse(canReadJournal(member(null), "user-1", false))
    }

    @Test
    fun only_the_author_or_an_unclaimed_persons_caregiver_may_share() {
        assertTrue(canSetJournalVisibility(member("user-1"), "user-1", true))
        assertTrue(canSetJournalVisibility(member(null), "user-1", true))
        // reading a shared journal must not let you re-share it
        assertFalse(canSetJournalVisibility(member("user-2", "family"), "user-1", true))
        assertFalse(canSetJournalVisibility(member("user-2"), "user-1", true))
        // a read-only viewer never gets the switch
        assertFalse(canSetJournalVisibility(member("user-1"), "user-1", false))
    }

    // --- episode kinds + episodeDay (web twin: lib/episodes.ts) ---------------------------
    // The log dialog's suggestion list is a twin of web EPISODE_KINDS — same values, same
    // labels, same order. The value is what every surface groups and filters by, so a
    // one-sided edit has to fail here instead of shipping two vocabularies.

    @Test
    fun episode_kinds_match_the_web_twin() {
        assertEquals(
            listOf(
                "migraine" to "Migraine",
                "headache" to "Headache",
                "asthma_attack" to "Asthma attack",
                "ibd_flare" to "IBD flare",
                "gut_flare" to "Gut / IBS flare",
                "pain_flare" to "Pain flare",
                "hot_flush" to "Hot flush",
                "night_sweat" to "Night sweat",
                "seizure" to "Seizure",
                "hypo" to "Hypo (low blood sugar)",
                "panic_attack" to "Panic attack",
                "allergy_reaction" to "Allergic reaction",
                "vertigo" to "Vertigo / dizziness",
                "pots_flare" to "POTS flare",
                // One-off bouts of ordinary illness — without these nothing tells you that a
                // week of flu belongs in the diary at all.
                "flu" to "Flu",
                "cold" to "Cold",
                "covid" to "COVID-19",
                "fever" to "Fever",
                "sore_throat" to "Sore throat",
                "chest_infection" to "Chest infection",
                "stomach_bug" to "Stomach bug",
                "food_poisoning" to "Food poisoning",
                "uti" to "UTI",
                "sprain" to "Sprain / strain",
                // Stays last on both clients.
                "dose_change" to "Medication dose change",
            ),
            EPISODE_KINDS,
        )
    }

    @Test
    fun episode_day_is_the_local_start_day_not_the_utc_one() {
        val prev = DateFormatPrefs.timeZone
        try {
            // 23:30 on 1 Feb in New York is already 2 Feb in UTC. The web twin builds the day
            // from the LOCAL calendar, so the episode files under the day the person actually
            // had it — a plain `started_at.take(10)` would push it to the next day.
            val late = EpisodeOut(
                id = "e-1",
                member_id = "m-1",
                started_at = "2026-02-02T04:30:00Z",
                kind = "flu",
            )
            DateFormatPrefs.timeZone = "America/New_York"
            assertEquals("2026-02-01", episodeDay(late))
            assertEquals("2026-02-02", late.started_at.take(10)) // the naive slice, for contrast
            // …and it is the ACCOUNT timezone that decides, not the JVM default.
            DateFormatPrefs.timeZone = "Europe/Berlin"
            assertEquals("2026-02-02", episodeDay(late))
        } finally {
            DateFormatPrefs.timeZone = prev
        }
    }

    @Test
    fun trigger_correlations_count_an_evening_episode_on_the_account_day() {
        val prev = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "America/New_York"
            // 21:00 in New York on 4, 7, 10 and 13 June, each the evening after a short night.
            val episodes = listOf("05", "08", "11", "14").map {
                EpisodeOut(id = it, member_id = "m-1", started_at = "2026-06-${it}T01:00:00Z", kind = "migraine")
            }
            val sleep = (1..12).associate { "2026-06-%02d".format(it) to if (it % 3 == 0) 5.0 else 8.0 }
            val out = episodeTriggerCorrelations(episodes, listOf("Sleep" to sleep))
            assertEquals(1, out.size)
            assertEquals(-1.0, out[0].r, 1e-9)
            assertEquals(4, out[0].episodeDays)
        } finally {
            DateFormatPrefs.timeZone = prev
        }
    }

    // --- Labs: flag derivation (TWIN of web/src/lib/labs.test.ts + tests/test_labs.py) -------
    //
    // Flags are DERIVED, not trusted from storage. If a value here moves without the web and
    // Python sides moving, the twin has drifted.

    @Test
    fun `qualitative result is never flagged normal for lack of a number`() {
        // A REACTIVE hepatitis serology has no numeric value at all; it used to be stamped
        // `normal` at write time and rendered a green "Normal" badge.
        assertEquals("abnormal", computeQualitativeFlag("REACTIVE", "Non-reactive"))
        assertEquals("normal", computeQualitativeFlag("Negative", "Negative"))
        assertEquals("normal", computeQualitativeFlag("Not detected", "Negative"))
    }

    @Test
    fun `qualitative flag declines to judge numeric or unknown references`() {
        assertEquals("indeterminate", computeQualitativeFlag("0.3", "<0.5"))
        assertEquals("indeterminate", computeQualitativeFlag("Group A", "Group B"))
        assertEquals("indeterminate", computeQualitativeFlag("Positive", null))
        assertEquals("indeterminate", computeQualitativeFlag(null, "Negative"))
    }

    // Each range's source, the report's own flag, and no catalogue
    // critical thresholds. TWIN: shared vectors tests/fixtures/lab_reference_ranges_v1.json ↔ web
    // labs.test.ts ↔ iOS TwinLogicTests.swift ↔ tests/test_lab_reference_ranges.py.
    @Test
    fun lab_reference_range_sources_follow_the_shared_vectors() {
        val fixture = requireNotNull(javaClass.getResourceAsStream("/lab_reference_ranges_v1.json"))
            .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        fun str(o: com.google.gson.JsonObject, key: String) = o[key].takeUnless { it.isJsonNull }?.asString
        fun num(o: com.google.gson.JsonObject, key: String) = o[key].takeUnless { it.isJsonNull }?.asDouble
        val copy = fixture["copy"].asJsonObject
        assertEquals(copy["suggested_suffix"].asString, SUGGESTED_SUFFIX)
        assertEquals(copy["report_flag_label"].asString, REPORT_FLAG_LABEL)
        assertEquals(copy["report_flag_not_marked"].asString, REPORT_FLAG_NOT_MARKED)
        assertEquals(copy["range_unread_note"].asString, RANGE_UNREAD_NOTE)
        assertEquals(copy["lab_dialog_intro"].asString, LAB_DIALOG_INTRO)
        assertEquals(copy["collection_date_needed"].asString, com.dossiermd.ui.COLLECTION_DATE_NEEDED)
        assertEquals(copy["lab_disclaimer"].asString, LAB_DISCLAIMER)
        assertEquals(fixture["report_flag_options"].asJsonArray.map { it.asString }, REPORT_FLAG_OPTIONS)
        // The options read as the FLAG_LABEL twin, after a leading "Not marked".
        assertEquals(listOf("Low", "High", "Critical low", "Critical high", "Abnormal"), REPORT_FLAG_OPTIONS.map { flagLabel(it) })

        val suffixes = fixture["ref_source_suffix"].asJsonArray.map { it.asJsonObject }
        assertEquals(4, suffixes.size)
        for (row in suffixes) assertEquals(row["expected"].asString, refSourceSuffix(str(row, "ref_source")))

        val seeds = fixture["seed_ref_source"].asJsonArray.map { it.asJsonObject }
        assertEquals(4, seeds.size)
        for (row in seeds) {
            assertEquals(row["name"].asString, str(row, "expected"), seedRefSource(
                num(row, "printed_low"), num(row, "printed_high"), num(row, "filled_low"), num(row, "filled_high")))
        }

        val flags = fixture["row_flag"].asJsonArray.map { it.asJsonObject }
        assertEquals(10, flags.size)
        for (row in flags) {
            assertEquals(row["name"].asString, row["expected"].asString, rowFlag(
                str(row, "report_flag"), num(row, "value"), num(row, "ref_low"), num(row, "ref_high"),
                str(row, "value_text"), str(row, "ref_text")))
            // Without a recorded flag the row flag IS the range comparison.
            if (str(row, "report_flag") == null) {
                assertEquals(row["name"].asString, row["expected"].asString, autoFlag(
                    num(row, "value"), num(row, "ref_low"), num(row, "ref_high"), str(row, "value_text"), str(row, "ref_text")))
            }
        }

        val ranges = fixture["seed_range"].asJsonArray.map { it.asJsonObject }
        assertEquals(5, ranges.size)
        for (row in ranges) {
            val expected = row["expected"].asJsonObject
            assertEquals(row["name"].asString,
                SeedRange(num(expected, "low"), num(expected, "high"), str(expected, "source")),
                seedRange(num(row, "printed_low"), num(row, "printed_high"), num(row, "catalog_low"), num(row, "catalog_high")))
        }
    }

    // A suggestion holds only in a unit it can be stated in: the catalogue range re-stated in a row's
    // unit, converted only the way convertLabValue converts. TWIN: `suggested_range_in` of
    // tests/fixtures/lab_reference_ranges_v1.json ↔ web labs.test.ts ↔ iOS TwinLogicTests.swift.
    @Test
    fun suggested_range_in_follows_the_shared_vectors() {
        val fixture = requireNotNull(javaClass.getResourceAsStream("/lab_reference_ranges_v1.json"))
            .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        fun num(o: com.google.gson.JsonObject, key: String) = o[key].takeUnless { it.isJsonNull }?.asDouble
        fun close(name: String, expected: Double?, actual: Double?) {
            if (expected == null) assertNull(name, actual) else assertEquals(name, expected, requireNotNull(actual) { name }, 1e-9)
        }
        val vectors = fixture["suggested_range_in"].asJsonArray.map { it.asJsonObject }
        assertEquals(8, vectors.size)
        for (row in vectors) {
            val name = row["name"].asString
            val actual = suggestedRangeIn(row["analyte"].asString, num(row, "catalog_low"), num(row, "catalog_high"),
                row["catalog_unit"].takeUnless { it.isJsonNull }?.asString, row["unit"].takeUnless { it.isJsonNull }?.asString)
            val expected = row["expected"].takeUnless { it.isJsonNull }?.asJsonObject
            if (expected == null) { assertNull(name, actual); continue }
            requireNotNull(actual) { name }
            close("$name (low)", num(expected, "low"), actual.first)
            close("$name (high)", num(expected, "high"), actual.second)
        }
    }

    // Each result on a lab trend is drawn with its OWN range — one band only
    // when every plotted result shares one. TWIN: `trend_ranges` + `copy` of
    // tests/fixtures/lab_reference_ranges_v1.json ↔ web labs.test.ts ↔ iOS TwinLogicTests.swift.
    @Test
    fun lab_trend_ranges_follow_the_shared_vectors() {
        val fixture = requireNotNull(javaClass.getResourceAsStream("/lab_reference_ranges_v1.json"))
            .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        fun num(o: com.google.gson.JsonObject, key: String) = o[key].takeUnless { it.isJsonNull }?.asDouble
        val copy = fixture["copy"].asJsonObject
        assertEquals(copy["ranges_differ_note"].asString, RANGES_DIFFER_NOTE)
        assertEquals(copy["per_point_ranges_spoken"].asString, PER_POINT_RANGES_SPOKEN)
        assertEquals(copy["reference_band_label"].asString, REFERENCE_BAND_LABEL)
        assertEquals(copy["suggested_band_label"].asString, SUGGESTED_BAND_LABEL)
        assertEquals(copy["some_suggested_note"].asString, SOME_SUGGESTED_NOTE)

        val vectors = fixture["trend_ranges"].asJsonArray.map { it.asJsonObject }
        assertEquals(12, vectors.size)
        for (row in vectors) {
            val points = row["points"].asJsonArray.map { it.asJsonObject }
                .map { LabPointRange(num(it, "low"), num(it, "high"), it["suggested"].asBoolean) }
            val expected = row["expected"].asJsonObject
            val band = expected["band"].takeUnless { it.isJsonNull }?.asJsonObject
                ?.let { it["low"].asDouble to it["high"].asDouble }
            val perPoint = expected["per_point"].takeUnless { it.isJsonNull }?.asJsonArray
                ?.map { e -> e.takeUnless { it.isJsonNull }?.asJsonObject?.let { num(it, "low") to num(it, "high") } }
            assertEquals(row["name"].asString,
                LabTrendRanges(band, perPoint, expected["differ"].asBoolean, expected["suggested"].asBoolean),
                labTrendRanges(points))
        }
    }

    private fun trendPoint(
        id: String, value: Double, unit: String?, low: Double?, high: Double?,
        source: String? = null, date: String = "2026-01-01", panel: String = "p-$id",
    ) = LabTrendPoint(panel_id = panel, collected_on = date, value = value, unit = unit,
        ref_low = low, ref_high = high, ref_source = source, id = id)

    @Test
    fun a_lab_trend_converts_each_results_own_range_onto_the_axis() {
        // An HbA1c series moving from % (DCCT) to mmol/mol (IFCC) plots on the % axis; the IFCC
        // report's own 20–38 mmol/mol range is converted with it, never left in mmol/mol.
        // (TWIN: web labs.test.ts "converts each plotted result's own range into the axis unit".)
        val plot = labTrendSeries("hba1c", listOf(
            trendPoint("a", 6.2, "%", 4.0, 5.6, "report", "2026-01-01"),
            trendPoint("b", 42.0, "mmol/mol", 20.0, 38.0, "suggested", "2026-02-01"),
        ))
        assertEquals("%", plot.unit)
        val (dcct, ifcc) = labTrendPointRanges("hba1c", plot)
        assertEquals(LabPointRange(4.0, 5.6, false), dcct)
        assertEquals(20 / 10.929 + 2.15, ifcc.low!!, 1e-12)
        assertEquals(38 / 10.929 + 2.15, ifcc.high!!, 1e-12)
        assertTrue(ifcc.suggested)
        // 3.98–5.63 % is not the % report's 4.0–5.6, so each result keeps its own.
        assertTrue(labTrendRanges(listOf(dcct, ifcc)).differ)
    }

    @Test
    fun a_lab_range_that_cannot_be_converted_draws_nothing() {
        // There is no % → mmol/mol conversion, so a % range on a mmol/mol axis draws nothing.
        val onIfcc = LabTrendSeries("mmol/mol", null, listOf(trendPoint("a", 6.2, "%", 4.0, 5.6, "report") to 42.0), 1, 0)
        assertEquals(listOf(LabPointRange(null, null, false)), labTrendPointRanges("hba1c", onIfcc))
        // A unitless axis cannot vouch for a range carrying a unit.
        val unitless = LabTrendSeries(null, null, listOf(trendPoint("a", 1.5, "mg/L", 1.0, 2.0, "suggested") to 1.5), 0, 0)
        assertEquals(listOf(LabPointRange(null, null, true)), labTrendPointRanges("custom", unitless))
    }

    @Test
    fun only_our_own_suggestion_is_called_suggested() {
        val plot = labTrendSeries("custom", listOf(
            trendPoint("a", 1.0, "mg/L", 1.0, 2.0, "user"),
            trendPoint("b", 1.0, "mg/L", 1.0, 2.0),
            trendPoint("c", 1.0, "mg/L", 1.0, 2.0, null),
            trendPoint("d", 1.0, "mg/L", null, 2.0, "suggested"),
        ))
        assertEquals(listOf(false, false, false, true), labTrendPointRanges("custom", plot).map { it.suggested })
    }

    @Test
    fun each_trend_point_keeps_its_own_range_even_in_one_panel_on_one_date() {
        // One panel holding the analyte twice on one date: the panel id cannot tell the two
        // results apart, so each range is keyed by the RESULT id the chart point carries.
        val plot = labTrendSeries("custom", listOf(
            trendPoint("r1", 2.0, "mg/L", 1.0, 3.0, panel = "p1"),
            trendPoint("r2", 5.0, "mg/L", 4.0, 6.0, panel = "p1"),
        ))
        val chart = labTrendChart("custom", "m", plot)
        assertEquals(listOf("r1", "r2"), chart.points.map { it.id })
        assertEquals(listOf(2.0, 5.0), chart.points.map { it.value })
        assertEquals(LabPointRange(1.0, 3.0, false), chart.pointRanges["r1"])
        assertEquals(LabPointRange(4.0, 6.0, false), chart.pointRanges["r2"])
        assertNull(chart.ranges.band)
        assertTrue(chart.ranges.differ)
        // One shared range is a band, and the chart gets no per-result ranges at all.
        val shared = labTrendChart("custom", "m", labTrendSeries("custom", listOf(
            trendPoint("r1", 2.0, "mg/L", 1.0, 6.0, date = "2026-01-01"),
            trendPoint("r2", 5.0, "mg/L", 1.0, 6.0, date = "2026-02-01"),
        )))
        assertEquals(1.0 to 6.0, shared.ranges.band)
        assertTrue(shared.pointRanges.isEmpty())
    }

    // TWIN: iOS testALabTrendPointIsItsOwnCollectionDayInEveryZone ↔ web LabResultsCard.test.tsx.
    @Test
    fun a_lab_trend_point_is_its_own_collection_day_in_every_zone() {
        val previous = DateFormatPrefs.timeZone
        try {
            for ((zone, noon) in listOf("America/New_York" to "2026-09-19T16:00:00Z", "Pacific/Auckland" to "2026-09-19T00:00:00Z")) {
                DateFormatPrefs.timeZone = zone
                val chart = labTrendChart("custom", "m", labTrendSeries("custom", listOf(
                    trendPoint("a", 2.0, "mg/L", null, null, date = "2026-09-19"))))
                val at = com.dossiermd.ui.measuredMillis(chart.points.single().measured_at)
                assertEquals(java.time.Instant.parse(noon).toEpochMilli(), at)
                assertEquals(com.dossiermd.ui.fmtDate("2026-09-19"), com.dossiermd.ui.fmtDay(at))
                // A custom range of that one day holds the point, whatever the offset.
                val day = com.dossiermd.ui.chartWindow(at, at, 1, com.dossiermd.ui.TimeRangeSel("custom", "2026-09-19", "2026-09-19"),
                    null, null, dayZone = java.time.ZoneId.of(zone))
                assertTrue(at in day.min..day.max)
                assertEquals(com.dossiermd.ui.fmtDay(day.min), com.dossiermd.ui.fmtDay(day.max))
            }
            // Fourteen days back across the autumn clock change is still inside 14D.
            DateFormatPrefs.timeZone = "America/New_York"
            val first = com.dossiermd.ui.measuredMillis(com.dossiermd.ui.civilNoonIso("2026-10-25"))
            val last = com.dossiermd.ui.measuredMillis(com.dossiermd.ui.civilNoonIso("2026-11-08"))
            val preset = com.dossiermd.ui.chartWindow(first, last, 9, com.dossiermd.ui.TimeRangeSel("14d"),
                null, null, dayZone = java.time.ZoneId.of("America/New_York"))
            assertEquals(first, preset.min)
            assertEquals(last, preset.max)
        } finally {
            DateFormatPrefs.timeZone = previous
        }
    }

    @Test
    fun a_trend_point_without_a_result_id_is_refused_at_the_boundary() {
        // The Labs screen used to throw on the null id; now it never gets one.
        val refused = org.junit.Assert.assertThrows(com.google.gson.JsonParseException::class.java) {
            com.dossiermd.data.AppGson.fromJson(
                """[{"panel_id":"p1","collected_on":"2026-01-01","value":2,"unit":"mg/L","ref_low":1,"ref_high":3}]""",
                Array<LabTrendPoint>::class.java,
            )
        }
        assertEquals("LabTrendPoint.id is missing", refused.message)
    }

    @Test
    fun `a value far outside its own range is high, never critical from a catalogue`() {
        // A potassium of 6.8 used to preview "Critical high" from our catalogue's panic threshold.
        // Only the report can say critical now; the range comparison says high.
        assertEquals("high", autoFlag(6.8, 3.5, 5.1))
        assertEquals("low", autoFlag(2.1, 3.5, 5.1))
        assertEquals("indeterminate", autoFlag(25.0, null, null))
        assertEquals("critical_high", rowFlag("critical_high", 6.8, 3.5, 5.1, null, null))
    }

    // TWIN: Python tests/test_lab_units.py ↔ web/src/lib/labs.test.ts ↔ Android
    // TwinLogicTest.kt ↔ iOS TwinLogicTests.swift; execute the same frozen JSON rows.
    // LAB_UNIT_VECTORS_V1_BEGIN
    private val labUnitVectorsJson = """
{
  "normalise": [["umol/L","µmol/l"],["µmol/l","µmol/l"],["μmol/L","µmol/l"],[" UMOL / L ","µmol/l"],["\tμmol\u00a0/ L\n","µmol/l"],["ug/L","µg/l"],["uIU/mL","µiu/ml"],["uL","µl"],["U/L","u/l"],["IU/L","iu/l"],["ugly/L","ugly/l"],["mmol/mol","mmol/mol"],["mmol*mol","mmol*mol"],[null,""],["10^3/uL","10^3/µl"],["K/uL","k/µl"],["x10E3/uL","x10e3/µl"],["cells/uL","cells/µl"],["pg/uL","pg/µl"],["ug/uL","µg/µl"],["mU/L","mu/l"],["mg/U","mg/u"],["U/uL","u/µl"],["/ug","/µg"]],
  "factors": [["hba1c",62,"mmol/mol","%",7.8229801445694935],["total_cholesterol",38.67,"mg/dL","mmol/L",1],["ldl",38.67,"mg/dL","mmol/L",1],["hdl",38.67,"mg/dL","mmol/L",1],["triglycerides",88.57,"mg/dL","mmol/L",1],["glucose_fasting",18.016,"mg/dL","mmol/L",1],["glucose_random",18.016,"mg/dL","mmol/L",1],["creatinine",1,"mg/dL","µmol/L",88.4],["bilirubin",1,"mg/dL","µmol/L",17.1],["calcium",4,"mg/dL","mmol/L",1],["hemoglobin",13,"g/dL","g/L",130]]
}
"""
    // LAB_UNIT_VECTORS_V1_END

    @Test
    fun lab_unit_golden_vectors() {
        val vectors = Gson().fromJson(labUnitVectorsJson, com.google.gson.JsonObject::class.java)
        for (row in vectors["normalise"].asJsonArray) {
            val r = row.asJsonArray
            assertEquals(r[1].asString, normaliseLabUnit(if (r[0].isJsonNull) null else r[0].asString))
        }
        for (row in vectors["factors"].asJsonArray) {
            val r = row.asJsonArray
            assertEquals(r[4].asDouble, convertLabValue(r[0].asString, r[1].asDouble, r[2].asString, r[3].asString)!!, 1e-9)
        }
        listOf("umol/L", "µmol/l", "μmol/L", " UMOL / L ", "\tμmol\u00a0/ L\n").forEach {
            assertEquals(78.0, convertLabValue("creatinine", 78.0, it, " µMOL / L ")!!, 1e-9)
        }
        assertNull(convertLabValue("creatinine", 78.0, "U/L", "µmol/L"))
        assertNull(convertLabValue("custom", 1.0, "IU/L", "µIU/L"))
        assertNull(convertLabValue("custom", 1.0, "µg/L", "µg/mL"))
        assertEquals("ug/L", canonicalUnit("custom", listOf("ug/L", " μg / L ")))
        assertEquals("µg^2", normaliseLabUnit("ug^2"))
        assertEquals("µl·l", normaliseLabUnit("uL·L"))
        assertEquals("umolar/l", normaliseLabUnit("umolar/L"))
    }

    @Test
    fun lab_prototype_keys_are_opaque_analytes_and_units() {
        for (key in listOf("constructor", "__proto__", "toString", "hasOwnProperty")) {
            assertNull(canonicalUnit(key, listOf(null, null)))
            assertEquals("ng/mL", canonicalUnit(key, listOf("ng/mL", "ng/mL")))
            assertNull(canonicalUnit(key, listOf("ng/mL", "µg/L")))
            assertNull(convertLabValue(key, 0.004, "mg/dL", "mmol/L"))
            assertEquals(0.004, convertLabValue(key, 0.004, "ng/mL", "ng/mL")!!, 1e-12)
            assertEquals(key, canonicalUnit("custom", listOf(key, key)))
            assertNull(convertLabValue("hba1c", 0.004, key, "%"))
            assertNull(convertLabValue("hba1c", 0.004, "%", key))
            assertEquals(0.004, convertLabValue("custom", 0.004, key, key)!!, 1e-12)
        }
    }

    @Test
    fun lab_micro_aliases_at_each_unit_component() {
        for (unit in listOf("10^3/uL", "K/uL", "x10E3/uL", "cells/uL", "pg/uL", "ug/uL")) {
            val target = unit.replace('u', 'µ')
            assertEquals(unit, canonicalUnit("platelets", listOf(unit, target)))
            assertEquals(123.0, convertLabValue("platelets", 123.0, unit, target)!!, 1e-9)
            assertEquals(123.0, convertLabValue("platelets", 123.0, target, unit)!!, 1e-9)
        }
    }

    // TWIN: web/src/lib/labs.test.ts ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
    // LAB_TREND_VECTORS_V1_BEGIN
    private val labTrendVectorsJson = """
{
  "series": [
    ["custom",[[1,"mg/L"],[2,"ug/L"]],"ug/L",[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1," MG/L"],[2,"mg/l"]],"mg/l",[1,2],0,0,null],
    ["custom",[[1,null],[2,null]],null,[1,2],0,0,null],
    ["custom",[[1,"mg/L"],[2,null]],null,[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,null],[2,"mg/L"]],"mg/L",[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,"mg/L"],[2,"ug/L"],[3,"mg/L"]],"mg/L",[1,3],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,"ug/L"],[2," μg / L "]]," μg / L ",[1,2],0,0,null],
    ["hba1c",[[62,"mmol/mol"],[7,"%"]],"%",[7.8229801445694935,7],1,0,"1 result converted to %."],
    ["custom",[[1,null],[2,""],[3,"  "]],null,[1,2,3],0,0,null],
    ["hba1c",[[1,null],[2,null]],"%",[],0,2,"2 results in another unit are not shown."],
    ["custom",[],null,[],0,0,null],
    ["custom",[[1,"mg/L","2026-10-16","f0000000-0000-4000-8000-000000000001"],[2,"ug/L","2026-10-16","90000000-0000-4000-8000-000000000002"]],"mg/L",[1],0,1,"1 result in another unit is not shown."]
  ]
}
"""
    // LAB_TREND_VECTORS_V1_END

    @Test
    fun lab_trends_use_one_unit_and_count_exclusions() {
        val vectors = Gson().fromJson(labTrendVectorsJson, com.google.gson.JsonObject::class.java)
        for (row in vectors["series"].asJsonArray) {
            val r = row.asJsonArray
            val source = r[1].asJsonArray.mapIndexed { i, item ->
                val p = item.asJsonArray
                LabTrendPoint(panel_id = if (p.size() > 3) p[3].asString else "p$i",
                    collected_on = if (p.size() > 2) p[2].asString else "2026-10-${10 + i}",
                    value = p[0].asDouble, unit = if (p[1].isJsonNull) null else p[1].asString, id = "r$i")
            }
            for (input in listOf(source, source.reversed())) {
                val before = input.map { it.copy() }
                val plot = labTrendSeries(r[0].asString, input)
                assertEquals(if (r[2].isJsonNull) null else r[2].asString, plot.unit)
                assertEquals(r[3].asJsonArray.map { it.asDouble }, plot.points.map { it.second })
                assertEquals(r[4].asInt, plot.converted)
                assertEquals(r[5].asInt, plot.excluded)
                assertEquals(if (r[6].isJsonNull) null else r[6].asString,
                    unitNote(plot.converted, plot.excluded, plot.unit))
                assertEquals(before, input)
            }
        }
        val samePanel = listOf(2.0, 1.0).map { value ->
            LabTrendPoint(panel_id = "f0000000-0000-4000-8000-000000000001",
                collected_on = "2026-10-16", value = value, unit = "mg/L", id = "r$value")
        }
        val before = samePanel.map { it.copy() }
        assertEquals(listOf(2.0, 1.0), labTrendSeries("custom", samePanel).points.map { it.second })
        assertEquals(before, samePanel)
    }

    // TWIN: Python tests/test_lab_units.py (payload drift only) ↔ web/src/lib/labs.test.ts
    // ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
    // LAB_DISPLAY_VECTORS_V1_BEGIN
    private val labDisplayVectorsJson = """
{
  "numeric": [
    ["hba1c",7.8229801445694935,"%","en-GB","7.8"],
    ["hba1c",7,"%","en-GB","7.0"],
    ["hba1c",62.5,"mmol/mol","en-GB","63"],
    ["hba1c",-62.5,"mmol/mol","en-GB","-63"],
    ["hba1c",7.85,"%","en-GB","7.9"],
    ["hba1c",-7.85,"%","en-GB","-7.9"],
    ["ldl",0.005,"mmol/L","en-GB","0.01"],
    ["ldl",-0.005,"mmol/L","en-GB","-0.01"],
    ["ldl",1.005,"mmol/L","en-GB","1.01"],
    ["ldl",-1.005,"mmol/L","en-GB","-1.01"],
    ["creatinine",0.845,"mg/dL","en-GB","0.85"],
    ["psa",0.004,"ng/mL","en-GB","0.004"],
    ["tsh",0.005,"mIU/L","en-GB","0.005"],
    ["troponin_i",0.012,"ng/mL","en-GB","0.012"],
    ["custom",0.30000000000000004,"mg/L","en-GB","0.3"],
    ["custom",1.005,"mg/L","en-GB","1.005"],
    ["custom",1.2,"mg/L","en-GB","1.2"],
    ["custom",-0.0,"mg/L","en-GB","0"],
    ["ldl",0,"mmol/L","en-GB","0"],
    ["ldl",-0.004,"mmol/L","en-GB","0"],
    ["hba1c",0,"%","en-GB","0.0"],
    ["custom",null,null,"en-GB","—"],
    ["hba1c",7.8229801445694935,"%","de-DE","7,8"],
    ["ldl",1234.567,"mmol/L","de-DE","1234,57"],
    ["ldl",1.005,"mmol/L","invalid_locale","1.01"],
    ["ldl",1.005,"mmol/L","de-a","1.01"],
    ["hba1c",7.85," % ","en-GB","7.9"],
    ["creatinine",0.845," μMOL / L ","en-GB","0.85"],
    ["hba1c",0.004,"ng/mL","en-GB","0.004"],
    ["ldl",1.005,"mg/L","en-GB","1.005"],
    ["custom",1e-10,"mg/L","en-GB","0.0000000001"],
    ["custom",1.23456789014,"mg/L","en-GB","1.2345678901"],
    ["custom",-1.23456789015,"mg/L","en-GB","-1.2345678902"],
    ["constructor",0.004,null,"en-GB","0.004"],
    ["constructor",0.004,"ng/mL","en-GB","0.004"],
    ["constructor",0.004,"constructor","en-GB","0.004"],
    ["hba1c",0.004,"constructor","en-GB","0.004"],
    ["ldl",0.004,"constructor","en-GB","0.004"],
    ["__proto__",0.004,null,"en-GB","0.004"],
    ["__proto__",0.004,"ng/mL","en-GB","0.004"],
    ["__proto__",0.004,"__proto__","en-GB","0.004"],
    ["hba1c",0.004,"__proto__","en-GB","0.004"],
    ["ldl",0.004,"__proto__","en-GB","0.004"],
    ["toString",0.004,null,"en-GB","0.004"],
    ["toString",0.004,"ng/mL","en-GB","0.004"],
    ["toString",0.004,"toString","en-GB","0.004"],
    ["hba1c",0.004,"toString","en-GB","0.004"],
    ["ldl",0.004,"toString","en-GB","0.004"],
    ["hasOwnProperty",0.004,null,"en-GB","0.004"],
    ["hasOwnProperty",0.004,"ng/mL","en-GB","0.004"],
    ["hasOwnProperty",0.004,"hasOwnProperty","en-GB","0.004"],
    ["hba1c",0.004,"hasOwnProperty","en-GB","0.004"],
    ["ldl",0.004,"hasOwnProperty","en-GB","0.004"]
  ]
}
"""
    // LAB_DISPLAY_VECTORS_V1_END

    @Test
    fun lab_display_golden_vectors() {
        val vectors = Gson().fromJson(labDisplayVectorsJson, com.google.gson.JsonObject::class.java)
        for (row in vectors["numeric"].asJsonArray) {
            val r = row.asJsonArray
            val value = if (r[1].isJsonNull) null else r[1].asDouble
            val unit = if (r[2].isJsonNull) null else r[2].asString
            assertEquals(r[4].asString, formatLabValue(r[0].asString, value, unit, r[3].asString))
        }
        val converted = convertLabValue("hba1c", 62.0, "mmol/mol", "%")!!
        assertEquals("7.8", formatLabValue("hba1c", converted, "%", "en-GB"))
        assertEquals(62.0 / 10.929 + 2.15, converted, 1e-12)
        assertTrue(converted != 7.8)
        assertEquals("0.3", formatLabValue("custom", 0.1 + 0.2, "mg/L", "en-GB"))
        for (value in listOf(Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY)) {
            assertEquals("—", formatLabValue("hba1c", value, "%", "en-GB"))
        }
    }

    // --- Labs: unit conversion ----------------------------------------------------------
    // TWIN: Python tests/test_lab_units.py ↔ web/src/lib/labs.test.ts ↔ Android
    // TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
    //
    // The factors are clinically critical: if a number here moves without web moving, one
    // platform is charting a different patient.

    @Test
    fun `hba1c converts between IFCC and DCCT rather than plotting both`() {
        // 42 mmol/mol IS 6.0 % — plotted raw against 6.2 % on an axis labelled "%" it drew a
        // steep RISE, i.e. an improvement rendered as a sixfold deterioration.
        assertEquals(6.0, convertLabValue("hba1c", 42.0, "mmol/mol", "%")!!, 0.05)
        assertEquals(6.2, convertLabValue("hba1c", 6.2, "%", "%")!!, 1e-9)
        assertEquals("%", canonicalUnit("hba1c", listOf("%", "mmol/mol")))
    }

    @Test
    fun `lipids and glucose convert from mg per dL`() {
        assertEquals(2.586, convertLabValue("ldl", 100.0, "mg/dL", "mmol/L")!!, 0.005)
        assertEquals(4.995, convertLabValue("glucose_fasting", 90.0, "mg/dL", "mmol/L")!!, 0.005)
        assertEquals(1.694, convertLabValue("triglycerides", 150.0, "mg/dL", "mmol/L")!!, 0.005)
    }

    @Test
    fun `an unconvertible unit is excluded, never coerced`() {
        // Silent coercion is exactly how the mixed-unit bug hid; returning null makes the
        // caller drop the point and say so.
        assertNull(convertLabValue("hba1c", 5.0, "bananas", "%"))
        assertNull(convertLabValue("ldl", 3.0, null, "mmol/L"))
    }

    @Test
    fun `canonicalUnit falls back to the unit a series already agrees on`() {
        assertNull(canonicalUnit("hep_c_ab", listOf(null, null)))
        assertEquals("ng/mL", canonicalUnit("custom_thing", listOf("ng/mL", "ng/mL")))
        assertNull(canonicalUnit("custom_thing", listOf("ng/mL", "µg/L")))
    }

    @Test
    fun `the chart says out loud what it converted and what it dropped`() {
        assertNull(unitNote(0, 0, "%"))
        assertEquals("2 results converted to %.", unitNote(2, 0, "%"))
        assertEquals("1 result in another unit is not shown.", unitNote(0, 1, "%"))
        assertEquals(
            "1 result converted to % · 3 results in another unit are not shown.",
            unitNote(1, 3, "%"),
        )
    }

    @Test
    fun `a raw analyte slug never reaches the screen`() {
        assertEquals("Hep c ab", humanizeAnalyte("hep_c_ab"))
        assertEquals("Hba1c", humanizeAnalyte("hba1c"))
    }


    // ── Measurements UX spec ──────────────────────────────
    //
    // The chart drew ticks at max / midpoint / min trimmed to one decimal, so a step
    // chart's axis read "14304.4 steps" — a fraction of a discrete thing — and a five-digit
    // label ran back under the rotated Y-axis title in a fixed-width gutter.
    // TWIN: web/src/lib/chartAxis.ts (mirror any change to either side).

    @Test
    fun niceTicks_lands_on_round_numbers_not_fractions_of_the_range() {
        val ticks = niceTicks(320.0, 14304.0)
        assertTrue(ticks.contains(5000.0))
        assertTrue(ticks.contains(10000.0))
    }

    @Test
    fun niceTicks_keeps_a_count_metric_whole() {
        for (t in niceTicks(0.0, 9.0, 4, integer = true)) {
            assertEquals(t, kotlin.math.floor(t), 1e-9)
        }
    }

    @Test
    fun niceTicks_stays_inside_the_data_range() {
        val ticks = niceTicks(3.4, 9.2)
        assertTrue(ticks.size >= 2)
        assertTrue(ticks.min() >= 3.4)
        assertTrue(ticks.max() <= 9.2)
    }

    @Test
    fun niceTicks_survives_degenerate_input() {
        assertEquals(listOf(5.0), niceTicks(5.0, 5.0))
        assertTrue(niceTicks(10.0, 0.0).size >= 2) // inverted range still readable
        assertTrue(niceTicks(Double.NaN, 1.0).isEmpty())
        assertTrue(niceTicks(0.0, Double.POSITIVE_INFINITY).isEmpty())
        assertTrue(niceTicks(1.0001, 1.0002).size >= 2) // narrower than one step
    }

    @Test
    fun lab_chart_ticks_use_the_german_device_separator_independently_of_lab_rounding() {
        val previous = java.util.Locale.getDefault()
        try {
            java.util.Locale.setDefault(java.util.Locale.GERMANY)
            assertEquals("62,5", com.dossiermd.ui.formatTick(62.5, tickDecimals(listOf(62.5, 63.5))))
            assertEquals("63", formatLabValue("hba1c", 62.5, "mmol/mol"))
        } finally { java.util.Locale.setDefault(previous) }
    }

    @Test
    fun tickDecimals_matches_the_web_rule() {
        assertEquals(0, tickDecimals(listOf(0.0, 5000.0, 10000.0)))
        assertTrue(tickDecimals(listOf(4.0, 4.5, 5.0)) >= 1)
        assertTrue(tickDecimals(listOf(0.0, 0.05, 0.1)) >= 2)
    }

    @Test
    fun axisLeftPad_grows_for_wide_labels() {
        val narrow = axisLeftPadDp(listOf("0", "5", "9"), hasTitle = true)
        val wide = axisLeftPadDp(listOf("0", "7,500", "15,000"), hasTitle = true)
        assertTrue(wide > narrow)
        assertTrue(axisLeftPadDp(listOf("100"), hasTitle = true) > axisLeftPadDp(listOf("100"), hasTitle = false))
    }

    @Test
    fun looksIntegral_identifies_a_count_series() {
        assertTrue(looksIntegral(listOf(1.0, 2.0, 30000.0)))
        assertFalse(looksIntegral(listOf(1.0, 2.5)))
        assertFalse(looksIntegral(emptyList()))
    }

    // metricNormalRange returns the SYSTOLIC band for blood pressure — its own comment
    // says so — so a paired chart needs a second band or the diastolic series is judged
    // against the systolic one. TWIN: web metricNormalRange2 / effectiveRange.

    @Test
    fun metricNormalRange2_is_the_diastolic_band_for_blood_pressure_only() {
        assertEquals(60.0 to 80.0, metricNormalRange2("blood_pressure", "mmHg"))
        assertNull(metricNormalRange2("heart_rate", "bpm"))
        assertNull(metricNormalRange2("weight", "kg"))
    }





    @Test
    fun a_delivered_personal_diastolic_band_drives_the_verdict() {
        val own = delivered("mmHg", 100.0, 130.0, 65.0, 85.0, "Personal target")
        // The general 60–80 band would call 120/83 high.
        assertEquals("normal", bpBandStatus(120.0, 83.0, own))
        assertEquals("low", bpBandStatus(120.0, 62.0, own))
    }

    // ---- the paired chart's second band + captions (twin: web MeasurementChart `band2` memo and
    // legend, iOS TwinLogicTests.swift chartBand2 / bandCaptions)

    @Test
    fun the_diastolic_chart_band_follows_the_web_rules() {
        // No built-in default — only the caller's (delivered) band.
        assertNull(chartBand2("blood_pressure", "mmHg", null, null, 90.0 to 120.0, false))
        assertEquals(65.0 to 85.0, chartBand2("blood_pressure", "mmHg", 65.0, 85.0, 100.0 to 130.0, false))
        // No systolic band means no diastolic band; a cumulative chart has neither.
        assertNull(chartBand2("blood_pressure", "mmHg", 65.0, 85.0, null, false))
        assertNull(chartBand2("blood_pressure", "mmHg", 60.0, 80.0, 90.0 to 120.0, true))
        // The drawableBand hand-off the person card and Measurements screen make.
        val e = drawableBand(delivered("mmHg", 90.0, 120.0, 60.0, 80.0))
        assertEquals(
            60.0 to 80.0,
            chartBand2("blood_pressure", "mmHg", e.value2Low, e.value2High, e.low!! to e.high!!, false),
        )
    }

    @Test
    fun paired_chart_captions_name_each_series() {
        assertEquals(
            listOf("typical range (systolic) 90–120 mmHg", "typical range (diastolic) 60–80 mmHg"),
            bandCaptions("typical range", 90.0 to 120.0, 60.0 to 80.0, true, " mmHg"),
        )
        assertEquals(
            listOf("typical range 90–120 mmHg"),
            bandCaptions("typical range", 90.0 to 120.0, 60.0 to 80.0, false, " mmHg"),
        )
        assertEquals(listOf("your range 100–130 mmHg"), bandCaptions("your range", 100.0 to 130.0, null, true, " mmHg"))
        assertEquals(listOf("typical range 5.5–7"), bandCaptions("typical range", 5.5 to 7.0, null, false, ""))
        assertEquals(emptyList<String>(), bandCaptions("typical range", null, null, false, " mmHg"))
    }

    // ---- rangeBandError (twin: iOS UI/Metrics.swift; web lib/measurementBounds.ts)

    @Test
    fun rangeBandError_names_the_inverted_half() {
        assertEquals(
            "The low value must be less than the high value.",
            rangeBandError(false, "130", "90", "", ""),
        )
        assertEquals(
            "Systolic low must be less than systolic high.",
            rangeBandError(true, "130", "90", "", ""),
        )
        assertEquals(
            "Diastolic low must be less than diastolic high.",
            rangeBandError(true, "90", "130", "90", "60"),
        )
        assertNull(rangeBandError(true, "90", "120", "60", "80"))
        // Equal is allowed — the server rejects only low > high.
        assertNull(rangeBandError(true, "90", "90", "70", "70"))
        // An unpaired band ignores the diastolic fields.
        assertNull(rangeBandError(false, "90", "130", "90", "60"))
        // Blank is unset; non-numeric text must never clear a saved bound.
        assertNull(rangeBandError(false, "", "120", "", ""))
        assertEquals(DECIMAL_HINT, rangeBandError(false, "abc", "5", "", ""))
        // A comma decimal (a German keyboard) is a number, as the editor saves it: it
        // used to read as blank here — no error, Save enabled — while iOS flagged it.
        assertEquals(
            "Systolic low must be less than systolic high.",
            rangeBandError(true, "90,5", "90", "", ""),
        )
        assertEquals(
            "Systolic low must be less than systolic high.",
            rangeBandError(true, "95,5", "80", "", ""),
        )
        assertEquals(
            "Diastolic low must be less than diastolic high.",
            rangeBandError(true, "90", "120", "80,5", "60"),
        )
        assertNull(rangeBandError(false, "4,5", "7,8", "", ""))
    }

    // ---- the range editor's prefill + PUT body (twin: iOS Screens/MeasurementsScreen.swift;
    //      web EditRangeDialog sync/save)

    @Test
    fun the_range_editor_opens_on_the_override_then_the_suggestion_only_for_a_person_with_no_bounds() {
        // A diastolic band set on another client opens as itself — prefilled 60/80 instead, a save
        // would overwrite it with the default.
        assertEquals("65", rangeFieldPrefill(65.0, "mmHg", "mmHg", 60.0, "blood_pressure", hasBounds = true))
        assertEquals("65", rangeFieldPrefill(65.0, "mmHg", "mmHg", 60.0, "blood_pressure", hasBounds = false))
        // No bounds of their own: the empty field opens on the suggestion.
        assertEquals("60", rangeFieldPrefill(null, null, "mmHg", 60.0, "blood_pressure", hasBounds = false))
        // Any bound of their own: a blank side STAYS blank ("Use suggested range" is the way to fill it).
        assertEquals("", rangeFieldPrefill(null, null, "mmHg", 60.0, "blood_pressure", hasBounds = true))
        // An override saved in another unit opens converted into the unit shown.
        assertEquals("90.09", rangeFieldPrefill(5.0, "mmol/L", "mg/dL", 70.0, "blood_glucose", hasBounds = true))
        assertEquals("5.5", rangeFieldPrefill(null, null, "mmol/L", 5.5, "blood_glucose", hasBounds = false))
        assertEquals("", rangeFieldPrefill(null, null, "kg", null, "weight", hasBounds = false))
    }

    @Test
    fun a_blood_pressure_range_save_carries_its_diastolic_band() {
        // Regression (R-RANGE): the PUT REPLACES the stored row, and the mobile editors sent no
        // value2 — saving any BP range on Android/iOS wiped a diastolic band set on web.
        assertEquals(
            MetricRangeUpsert(
                member_id = "m1", metric_type = "blood_pressure", unit = "mmHg",
                low = 100.0, high = 130.0, value2_low = 65.0, value2_high = 85.0,
            ),
            rangeUpsert("m1", "blood_pressure", null, "mmHg", "100", "130", "", "65", "85"),
        )
        // A cleared diastolic pair is sent as cleared (web parity: the fields are the band).
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "blood_pressure", unit = "mmHg", low = 100.0, high = 130.0),
            rangeUpsert("m1", "blood_pressure", null, "mmHg", "100", "130", "", "", ""),
        )
        // An unpaired metric never sends a second band, whatever the (hidden) fields hold.
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "weight", unit = "kg", low = 60.0, high = 80.0, target = 72.5),
            rangeUpsert("m1", "weight", null, "kg", "60", "80", "72.5", "65", "85"),
        )
        // A custom series keeps its name; a standard metric never carries one.
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "other", custom_metric = "mood", low = 3.0, high = 5.0),
            rangeUpsert("m1", "other", "mood", null, "3", "5", "", "", ""),
        )
        assertEquals(null, rangeUpsert("m1", "weight", "stray", "kg", "", "", "", "", "").custom_metric)
        // A comma decimal is saved as the number it is — it used to be sent as null,
        // which the PUT's replace semantics turned into a wiped (or silently unsaved) band.
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "blood_glucose", unit = "mmol/L", low = 4.5, high = 7.8),
            rangeUpsert("m1", "blood_glucose", null, "mmol/L", "4,5", "7,8", "", "", ""),
        )
        assertEquals(
            MetricRangeUpsert(
                member_id = "m1", metric_type = "blood_pressure", unit = "mmHg",
                low = 95.5, high = 120.0, target = 110.5, value2_low = 60.5, value2_high = 80.0,
            ),
            rangeUpsert("m1", "blood_pressure", null, "mmHg", "95,5", "120", "110,5", "60,5", "80"),
        )
    }

    // ---- user-owned ranges: suggestion, Use suggested, Remove (twin: web EditRangeDialog,
    //      iOS suggestedRangeUpsert) -----

    private fun suggestion(unit: String, low: Double?, high: Double?, low2: Double? = null, high2: Double? = null,
        target: Double? = null, label: String = "General reference"): ResolvedRangeOut {
        fun st(v: Double?) = if (v != null) "available" else "absent"
        return ResolvedRangeOut(
            low = low, high = high, target = target, value2_low = low2, value2_high = high2, unit = unit, label = label,
            states = RangeStatesOut(low = st(low), high = st(high), target = st(target), value2_low = st(low2), value2_high = st(high2)),
        )
    }

    @Test
    fun the_range_copy_object_is_byte_identical_to_the_shared_strings() {
        assertEquals("Choose a range", RangeCopy.CHOOSE_RANGE)
        assertEquals("Use suggested range", RangeCopy.USE_SUGGESTED)
        assertEquals("Remove my range", RangeCopy.REMOVE_RANGE)
        assertEquals("General adult reference", RangeCopy.SOURCE_GENERAL)
        assertEquals("Based on a condition in this person's record", RangeCopy.SOURCE_CONDITION)
        assertEquals("Leave a field blank for no limit on that side.", RangeCopy.FIELD_BLANK_NOTE)
        assertEquals("Within your range", RangeCopy.WITHIN)
        assertEquals("Above your range", RangeCopy.ABOVE)
        assertEquals("Below your range", RangeCopy.BELOW)
        assertEquals("Remove your range?", RangeCopy.REMOVE_CONFIRM_TITLE)
        assertEquals("Readings will no longer be compared with a range until you choose one again.", RangeCopy.REMOVE_CONFIRM_BODY)
        assertEquals("Keep it", RangeCopy.KEEP_RANGE)
        assertEquals("Could not remove the range. Try again.", RangeCopy.REMOVE_FAILED)
        assertEquals(
            "Suggested: 90–120/60–80 mmHg — General adult reference. This is general information, not medical advice. " +
                "Use the range your clinician gave you if you have one.",
            RangeCopy.suggestionNote("90–120/60–80", "mmHg", RangeCopy.SOURCE_GENERAL),
        )
        assertEquals("90–120/60–80", suggestionBandText(suggestion("mmHg", 90.0, 120.0, 60.0, 80.0)))
        // A one-sided suggestion is named too (the note shows whenever any edge is suggested).
        assertEquals("≥ 90", suggestionBandText(suggestion("mmHg", 90.0, null)))
        assertEquals("≤ 7.8", suggestionBandText(suggestion("mmol/L", null, 7.8)))
        assertEquals("90–120/≥ 60", suggestionBandText(suggestion("mmHg", 90.0, 120.0, 60.0, null)))
        assertEquals("—/60–80", suggestionBandText(suggestion("mmHg", null, null, 60.0, 80.0)))
        assertEquals(null, suggestionBandText(suggestion("kg", null, null)))
        assertEquals(null, suggestionBandText(null))
        assertEquals(
            "Suggested: ≥ 3.9 mmol/L — General adult reference. This is general information, not medical advice. " +
                "Use the range your clinician gave you if you have one.",
            RangeCopy.suggestionNote(suggestionBandText(suggestion("mmol/L", 3.9, null))!!, "mmol/L", RangeCopy.SOURCE_GENERAL),
        )
        assertEquals("Below your range", rangeVerdictWord("low"))
        assertEquals("Above your range", rangeVerdictWord("high"))
        assertEquals("Within your range", rangeVerdictWord("normal"))
    }

    // The log dialog's range offer. TWIN: shared vectors
    // tests/fixtures/lab_reference_ranges_v1.json (`offers_range_choice`, `copy.no_range_yet`) ↔ web
    // ranges.test.ts ↔ iOS TwinLogicTests.swift.
    @Test
    fun the_log_dialog_range_offer_follows_the_shared_vectors() {
        val fixture = requireNotNull(javaClass.getResourceAsStream("/lab_reference_ranges_v1.json"))
            .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        assertEquals(fixture["copy"].asJsonObject["no_range_yet"].asString, RangeCopy.NO_RANGE_YET)
        val rows = fixture["offers_range_choice"].asJsonArray.map { it.asJsonObject }
        assertEquals(6, rows.size)
        for (row in rows) {
            val resolved = row["resolved"].takeUnless { it.isJsonNull }?.asJsonObject?.let { r ->
                fun edge(key: String) = r[key].takeUnless { it.isJsonNull }?.asDouble
                ResolvedRangeOut(low = edge("low"), high = edge("high"), target = edge("target"),
                    value2_low = edge("value2_low"), value2_high = edge("value2_high"))
            }
            assertEquals(row["name"].asString, row["expected"].asBoolean, offersRangeChoice(row["delivered"].asBoolean, resolved))
        }
    }

    @Test
    fun the_range_editor_prefills_from_the_delivered_suggestion_in_the_shown_unit() {
        // A delivered suggestion (canonical mmol/L) opens converted into the unit shown.
        val e = suggestedEdges(suggestion("mmol/L", 3.9, 7.8), "blood_glucose", "mg/dL")
        assertEquals(3.9 * 18.0182, e.low!!, 0.01)
        // The person's own side wins; the unset side takes the suggestion.
        val bp = suggestedEdges(suggestion("mmHg", 90.0, 120.0, 60.0, 80.0), "blood_pressure", "mmHg")
        assertEquals("100", rangeFieldPrefill(100.0, "mmHg", "mmHg", bp.low, "blood_pressure", hasBounds = true))
        assertEquals("120", rangeFieldPrefill(null, null, "mmHg", bp.high, "blood_pressure", hasBounds = false))
        assertEquals("60", rangeFieldPrefill(null, null, "mmHg", bp.low2, "blood_pressure", hasBounds = false))
        // A delivered suggestion that leaves a side out is NOT topped up from the built-in band.
        val oneSided = suggestedEdges(suggestion("mmHg", null, 120.0), "blood_pressure", "mmHg")
        assertEquals(null, oneSided.low)
        // No summary delivered at all (offline / older server): the built-in band, so the editor is never empty.
        val fallback = suggestedEdges(null, "blood_pressure", "mmHg", summaryDelivered = false)
        assertEquals(90.0, fallback.low)
        assertEquals(120.0, fallback.high)
        assertEquals(60.0, fallback.low2)
        assertEquals(80.0, fallback.high2)
        assertEquals(null, suggestedEdges(null, "weight", "kg").low)
        // A summary WAS delivered but carried no suggestion (temperature, resting heart rate, INR …):
        // that is an answer - nothing is pre-filled, the built-in band is not substituted.
        val delivered = suggestedEdges(null, "blood_pressure", "mmHg", summaryDelivered = true)
        assertEquals(SuggestedEdges(null, null, null, null), delivered)
        assertEquals(SuggestedEdges(null, null, null, null), suggestedEdges(null, "heart_rate", "bpm", summaryDelivered = true))
        // A delivered suggestion still wins over the flag.
        assertEquals(90.0, suggestedEdges(suggestion("mmHg", 90.0, 120.0, 60.0, 80.0), "blood_pressure", "mmHg", true).low)
    }

    @Test
    fun use_suggested_range_fills_the_unset_components_and_keeps_the_persons_own() {
        val sug = suggestion("mmHg", 90.0, 120.0, 60.0, 80.0)
        // Nothing stored: both pairs go out exactly as received.
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "blood_pressure", unit = "mmHg",
                low = 90.0, high = 120.0, value2_low = 60.0, value2_high = 80.0),
            suggestedRangeUpsert("m1", "blood_pressure", null, null, sug),
        )
        // The person set systolic low and a target: those stay, the rest fills in.
        val mine = MetricRangeOut(id = "r1", member_id = "m1", metric_type = "blood_pressure", unit = "mmHg", low = 100.0, target = 110.0)
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "blood_pressure", unit = "mmHg",
                low = 100.0, high = 120.0, target = 110.0, value2_low = 60.0, value2_high = 80.0),
            suggestedRangeUpsert("m1", "blood_pressure", null, mine, sug),
        )
        // A weight goal line survives accepting a suggestion for the (unset) band.
        val goal = MetricRangeOut(id = "r2", member_id = "m1", metric_type = "weight", unit = "kg", target = 70.0, favorite = true)
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "weight", unit = "kg", low = 60.0, high = 80.0, target = 70.0),
            suggestedRangeUpsert("m1", "weight", null, goal, suggestion("kg", 60.0, 80.0)),
        )
        // A stored value in another unit is converted into the suggestion's canonical unit.
        val lb = MetricRangeOut(id = "r3", member_id = "m1", metric_type = "weight", unit = "lb", target = 154.324)
        assertEquals(70.0, suggestedRangeUpsert("m1", "weight", null, lb, suggestion("kg", 60.0, 80.0))!!.target!!, 0.01)
        // A suggested target (condition-based) is filled when the person has none; theirs wins otherwise.
        assertEquals(
            68.0,
            suggestedRangeUpsert("m1", "weight", null, null, suggestion("kg", 60.0, 80.0, target = 68.0))!!.target!!, 0.0,
        )
        assertEquals(
            70.0,
            suggestedRangeUpsert("m1", "weight", null, goal, suggestion("kg", 60.0, 80.0, target = 68.0))!!.target!!, 0.0,
        )
        assertTrue(hasRangeSuggestion(sug))
        assertFalse(hasRangeSuggestion(suggestion("kg", null, null)))
        assertFalse(hasRangeSuggestion(null))
    }

    @Test
    fun remove_my_range_deletes_the_row_unless_it_is_a_favourite() {
        val plain = MetricRangeOut(id = "r1", member_id = "m1", metric_type = "heart_rate", unit = "bpm", low = 55.0, high = 95.0)
        val star = plain.copy(favorite = true)
        assertTrue(removeRangeDeletesRow(plain))
        assertFalse(removeRangeDeletesRow(star))
        // A favourite keeps its star: the PUT carries every bound null (the server leaves `favorite` alone).
        assertEquals(
            MetricRangeUpsert(member_id = "m1", metric_type = "heart_rate", unit = "bpm"),
            clearedRangeUpsert("m1", "heart_rate", null, star),
        )
        assertTrue(hasStoredRange(plain))
        // A bare favourite carries no range, so there is nothing to remove.
        assertFalse(hasStoredRange(MetricRangeOut(id = "r4", member_id = "m1", metric_type = "heart_rate", favorite = true)))
        assertFalse(hasStoredRange(null))
    }

    // ---- bpBandStatus (twin: web lib/schedule.ts bpBandStatus) -------------------------

    @Test
    fun bpBandStatus_considers_both_values() {
        val band = delivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        // High diastolic alone (118/95) is High, not Normal.
        assertEquals("high", bpBandStatus(118.0, 95.0, band))
        assertEquals("high", bpBandStatus(130.0, 78.0, band))
        assertEquals("normal", bpBandStatus(118.0, 76.0, band))
        assertEquals("normal", bpBandStatus(90.0, 80.0, band)) // available edges are included
        assertEquals("low", bpBandStatus(85.0, 70.0, band))
        assertEquals("low", bpBandStatus(110.0, 55.0, band))
        // High wins a split.
        assertEquals("high", bpBandStatus(130.0, 55.0, band))
        // A missing partner is never Normal.
        assertEquals("high", bpBandStatus(130.0, null, band))
        assertNull(bpBandStatus(110.0, null, band))
        // A paired verdict needs BOTH pairs - a systolic-only band is never "normal" for a pair.
        val sysOnly = delivered("mmHg", 90.0, 120.0)
        assertNull(bpBandStatus(110.0, 70.0, sysOnly))
        assertNull(bpBandStatus(110.0, null, sysOnly))
        assertEquals("high", bpBandStatus(130.0, 70.0, sysOnly)) // the outside direction is still reported
        assertEquals("low", bpBandStatus(85.0, 70.0, sysOnly))
        // One diastolic edge: outside direction only.
        val diaHighOnly = delivered("mmHg", 90.0, 120.0, null, 80.0)
        assertNull(bpBandStatus(110.0, 70.0, diaHighOnly))
        assertEquals("high", bpBandStatus(110.0, 81.0, diaHighOnly))
        // Nothing personal at all (the suggestion judges nothing).
        assertNull(bpBandStatus(150.0, 95.0, delivered("mmHg", null, null)))
    }

    @Test
    fun bpBandStatus_is_null_without_a_delivered_policy() {
        assertNull(bpBandStatus(120.0, 80.0, null))
    }

    // ---- the sparkline tile's status line (twin: iOS Screens/MeasurementsScreen.swift
    //      sparkStatus, web MeasurementSparklines) ------------------------------------------

    @Test
    fun a_blood_pressure_tile_names_both_bands_beside_its_verdict() {
        // "Above your range · 90–120" under 118/95 read as a bug — 118 IS inside 90–120; the diastolic band
        // is the one it broke.
        val general = delivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        val high = canonicalReading("blood_pressure", "mmHg", 118.0, 95.0)
        assertEquals("Above your range · 90–120/60–80" to "warn",
            sparkStatus("blood_pressure", null, "mmHg", 118.0, 95.0, high, policyFor(general, high)))
        val normal = canonicalReading("blood_pressure", "mmHg", 118.0, 76.0)
        assertEquals("Within your range · 90–120/60–80" to "good",
            sparkStatus("blood_pressure", null, "mmHg", 118.0, 76.0, normal, policyFor(general, normal)))
        // A delivered personal diastolic band, a non-whole end included.
        val own = delivered("mmHg", 95.0, 125.0, 62.5, 82.0, "Personal target")
        val low = canonicalReading("blood_pressure", "mmHg", 110.0, 60.0)
        assertEquals("Below your range · 95–125/62.5–82" to "warn",
            sparkStatus("blood_pressure", null, "mmHg", 110.0, 60.0, low, policyFor(own, low)))
        // Every other metric keeps its single band.
        val hr = canonicalReading("heart_rate", "bpm", 72.0)
        assertEquals("Within your range · 60–100" to "good",
            sparkStatus("heart_rate", null, "bpm", 72.0, null, hr, policyFor(delivered("bpm", 60.0, 100.0), hr)))
        // No delivered policy: no status, and no sampled Rising/Falling stand-in.
        assertEquals("" to "neutral", sparkStatus("heart_rate", null, "bpm", 72.0, null, hr, SummaryState.Unavailable()))
    }

    // ---- the home-screen vitals widget's status (twin: iOS Data/WidgetRefresh.swift
    //      WidgetRefresh.vitalStatus) -------------------------------------------------------

    @Test
    fun the_vitals_widget_judges_blood_pressure_on_both_values() {
        val bp = delivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        fun status(metric: String, unit: String, v: Double, v2: Double?, range: ResolvedRangeOut) =
            canonicalReading(metric, unit, v, v2).let { vitalStatus(it, policyFor(range, it)) }
        // 118/95 read "IN RANGE" on the widget while the app's own tile said High.
        assertEquals("HIGH", status("blood_pressure", "mmHg", 118.0, 95.0, bp))
        assertEquals("IN RANGE", status("blood_pressure", "mmHg", 118.0, 76.0, bp))
        assertEquals("LOW", status("blood_pressure", "mmHg", 110.0, 55.0, bp))
        // A stored BP row without a checked diastolic is not computable: no widget status.
        assertEquals("", status("blood_pressure", "mmHg", 130.0, null, bp))
        assertEquals("", status("blood_pressure", "mmHg", 110.0, null, bp))
        // Single-value series; a series with no delivered policy says nothing.
        val hr = delivered("bpm", 60.0, 100.0)
        assertEquals("HIGH", status("heart_rate", "bpm", 110.0, null, hr))
        assertEquals("IN RANGE", status("heart_rate", "bpm", 72.0, null, hr))
        assertEquals("LOW", status("heart_rate", "bpm", 50.0, null, hr))
        assertEquals("", vitalStatus(canonicalReading("weight", "kg", 82.0), SummaryState.Unavailable()))
    }

    // (user-owned ranges): the widget never says IN RANGE off one personal edge, and a blood
    // pressure pair needs both pairs (python classify_component / classify_range(paired=True)).
    @Test
    fun the_vitals_widget_never_says_in_range_without_both_personal_edges() {
        val hrHighOnly = delivered("bpm", null, 100.0)
        val hrLowOnly = delivered("bpm", 60.0, null)
        fun status(metric: String, unit: String, v: Double, v2: Double?, range: ResolvedRangeOut) =
            canonicalReading(metric, unit, v, v2).let { vitalStatus(it, policyFor(range, it)) }
        assertEquals("HIGH", status("heart_rate", "bpm", 110.0, null, hrHighOnly))
        assertEquals("", status("heart_rate", "bpm", 72.0, null, hrHighOnly))
        assertEquals("LOW", status("heart_rate", "bpm", 50.0, null, hrLowOnly))
        assertEquals("", status("heart_rate", "bpm", 72.0, null, hrLowOnly))
        assertEquals("", status("blood_pressure", "mmHg", 110.0, 70.0, delivered("mmHg", 90.0, 120.0)))
        assertEquals("HIGH", status("blood_pressure", "mmHg", 130.0, 70.0, delivered("mmHg", 90.0, 120.0)))
        // The cached-glucose patch uses the same rule.
        assertEquals("HIGH", statusOf(11.0, null, 10.0))
        assertEquals("", statusOf(9.0, null, 10.0))
        assertEquals("LOW", statusOf(3.0, 3.9, null))
        assertEquals("", statusOf(5.0, 3.9, null))
        assertEquals("IN RANGE", statusOf(5.0, 3.9, 10.0))
        assertEquals("", statusOf(5.0, null, null))
    }

    // ---- BP paired analytics (twin: web lib/analytics.ts, iOS UI/Analytics.swift) -----------

    /** One BP reading per day at 08:00 LOCAL, oldest first — the helpers bucket in the device zone. */
    private fun bpSeries(vararg pairs: Pair<Double, Double?>): List<MeasurementOut> =
        pairs.mapIndexed { i, (sys, dia) ->
            MeasurementOut(
                id = "bp$i", member_id = "m1", metric_type = "blood_pressure", unit = "mmHg",
                measured_at = LocalDate.parse("2026-01-05").plusDays(i.toLong()).atTime(8, 0)
                    .atZone(java.time.ZoneId.systemDefault()).toInstant().toString(),
                value = sys, value2 = dia,
            )
        }

    private val bpV1 = bpSeries(118.0 to 72.0, 132.0 to 88.0, 121.0 to 79.0, 128.0 to 84.0, 120.0 to 80.0)
    private val bpV3 = bpSeries(118.0 to 76.0, 125.0 to null, 131.0 to 84.0)
    private val bpV4 = bpSeries(118.0 to 76.0, 131.0 to 84.0, 125.0 to null)
    private val bpV5 = bpSeries(118.0 to null, 125.0 to null)
    private val bpSplit = bpSeries(118.0 to 95.0, 85.0 to 70.0, 130.0 to 55.0, 110.0 to 55.0, 110.0 to 70.0)

    @Test
    fun diastolicSeries_is_the_second_value_as_its_own_series() {
        val dia = diastolicSeries(bpV3)
        assertEquals(listOf(76.0, 84.0), dia.map { it.value })
        assertTrue(dia.all { it.value2 == null })
        // The same readings, times and ids — a reading without a diastolic is dropped.
        assertEquals(listOf("bp0", "bp2"), dia.map { it.id })
        assertEquals(listOf(bpV3[0].measured_at, bpV3[2].measured_at), dia.map { it.measured_at })
        assertTrue(diastolicSeries(bpV5).isEmpty())
    }

    @Test
    fun bpFigures_pair_the_newest_reading_and_round_whole_mmHg() {
        val f = bpFigures(bpV1)!!
        assertEquals(120.0, f.latestSys, 0.0)
        assertEquals(80.0, f.latestDia!!, 0.0)
        assertEquals(124, f.meanSys) // 123.8
        assertEquals(81, f.meanDia) // 80.6
        assertEquals(118.0, f.minSys, 0.0)
        assertEquals(132.0, f.maxSys, 0.0)
        assertEquals(72.0, f.minDia, 0.0)
        assertEquals(88.0, f.maxDia, 0.0)

        val v3 = bpFigures(bpV3)!!
        assertEquals(125, v3.meanSys)
        assertEquals(80, v3.meanDia)
        assertEquals(131.0, v3.latestSys, 0.0)
        assertEquals(84.0, v3.latestDia!!, 0.0)
        assertEquals(76.0, v3.minDia, 0.0)
        assertEquals(84.0, v3.maxDia, 0.0)

        // Both halves of "Latest" come from the SAME reading — never the newest diastolic on hand.
        val v4 = bpFigures(bpV4)!!
        assertEquals(125.0, v4.latestSys, 0.0)
        assertNull(v4.latestDia)

        assertNull(bpFigures(bpV5))
        assertNull(bpFigures(emptyList()))
        // Half-up, never truncated.
        assertEquals(120, bpFigures(bpSeries(119.0 to 79.0, 120.0 to 79.0))!!.meanSys)
        // The newest reading is found by time, not by position…
        val shuffled = bpFigures(listOf(bpV1[4], bpV1[0], bpV1[2], bpV1[1], bpV1[3]))!!
        assertEquals(listOf(120.0, 80.0), listOf(shuffled.latestSys, shuffled.latestDia))
        // …and readings taken at the same moment keep their input order.
        val same = listOf(bpV1[0].copy(value = 120.0, value2 = 80.0), bpV1[0].copy(id = "later", value = 125.0, value2 = 85.0))
        assertEquals(125.0, bpFigures(same)!!.latestSys, 0.0)
    }

    @Test
    fun bpKeyFigureTiles_read_like_the_web_key_figures() {
        assertEquals(
            listOf("Latest" to "120/80 mmHg", "Range" to "118/72–132/88 mmHg"),
            bpKeyFigureTiles(bpV1, "mmHg"),
        )
        assertEquals("Latest" to "125/— mmHg", bpKeyFigureTiles(bpV4, "mmHg").first())
        assertEquals("Latest" to "120/80", bpKeyFigureTiles(bpV1, null).first())
        assertTrue(bpKeyFigureTiles(bpV5, "mmHg").isEmpty())
    }

    @Test
    fun bpBelowStage1Pct_counts_only_readings_with_both_values() {
        // 118/76 and 124/79 are below; 131/84 and 126/82 are not; 120/— has no pair and doesn't
        // count at all (the old filter read it as 120/0, "below").
        assertEquals(
            50,
            bpBelowStage1Pct(bpSeries(118.0 to 76.0, 124.0 to 79.0, 131.0 to 84.0, 120.0 to null, 126.0 to 82.0)),
        )
        assertEquals(40, bpBelowStage1Pct(bpV1))
        // (125, —) is in neither numerator nor denominator: 1 of 2.
        assertEquals(50, bpBelowStage1Pct(bpV3))
        // Half-up: 2 of 3 is 67, not 66.
        assertEquals(67, bpBelowStage1Pct(bpSeries(118.0 to 76.0, 124.0 to 79.0, 131.0 to 84.0)))
        // Strict cut-offs: 129/79 is below, 130/79 and 129/80 are not.
        assertEquals(100, bpBelowStage1Pct(bpSeries(129.0 to 79.0)))
        assertEquals(0, bpBelowStage1Pct(bpSeries(130.0 to 79.0)))
        assertEquals(0, bpBelowStage1Pct(bpSeries(129.0 to 80.0)))
        assertNull(bpBelowStage1Pct(bpV5))
        assertNull(bpBelowStage1Pct(emptyList()))
    }

    @Test
    fun below_130_80_is_exactly_the_normal_and_elevated_categories() {
        // The tile and the Category tile must never contradict each other on one reading value.
        // Five of each component: a mean category needs them (bpMeanSufficient).
        for (sys in listOf(100.0, 119.0, 120.0, 129.0, 130.0, 139.0, 140.0, 179.0, 180.0)) {
            for (dia in listOf(60.0, 79.0, 80.0, 89.0, 90.0, 119.0, 120.0)) {
                val five = bpSeries(*Array(5) { sys to dia })
                val category = metricInsightTiles(
                    "blood_pressure", five, analyzeSeries(five, false)!!, "mmHg", 90.0, 120.0, false,
                ).toMap()["Category"]
                val below = category == "Normal" || category == "Elevated"
                assertEquals("$sys/$dia", if (below) 100 else 0, bpBelowStage1Pct(five))
            }
        }
    }

    @Test
    fun rangeDistribution_rounds_half_up_like_the_web_twin() {
        assertEquals(RangeDist(20, 60, 20), rangeDistribution(listOf(1.0, 2.0, 3.0, 4.0, 5.0), 2.0, 4.0))
        // A share "within" needs BOTH edges; one personal edge gives no share at all (the
        // server's `range_shares/no_reference`), where it used to treat the blank side as open.
        assertNull(rangeDistribution(listOf(1.0, 2.0, 3.0), 2.0, null))
        assertNull(rangeDistribution(listOf(1.0, 2.0, 3.0), null, 2.0))
        assertNull(rangeDistribution(listOf(1.0, 2.0), null, null))
        assertNull(rangeDistribution(emptyList(), 1.0, 2.0))
    }

    @Test
    fun bp_mean_verdict_requires_five_of_each_component() {
        // ↔ web analytics.test.ts / Python summary policy / iOS TwinLogicTests.
        for (count in listOf(0, 1, 4)) {
            assertFalse(bpMeanSufficient(5, count))
            assertFalse(bpMeanSufficient(count, 5))
        }
        assertTrue(bpMeanSufficient(5, 5))
    }

    @Test
    fun bpRangeDistribution_counts_a_reading_out_if_either_value_is() {
        val band = DrawableBand(90.0, 120.0, null, 60.0, 80.0)
        // 118/95 above (diastolic) · 110/70 within · 125/75 above · 85/70 below · 100/65 within
        assertEquals(
            RangeDist(20, 40, 40),
            bpRangeDistribution(bpSeries(118.0 to 95.0, 110.0 to 70.0, 125.0 to 75.0, 85.0 to 70.0, 100.0 to 65.0), band),
        )
        assertEquals(RangeDist(0, 40, 60), bpRangeDistribution(bpV1, band))
        // High wins a split.
        assertEquals(RangeDist(0, 0, 100), bpRangeDistribution(bpSeries(85.0 to 95.0), band))
        assertEquals(RangeDist(40, 20, 40), bpRangeDistribution(bpSplit, band))
        // A missing partner cannot establish a normal paired share.
        assertNull(bpRangeDistribution(bpSeries(110.0 to null), band))
        assertNull(bpRangeDistribution(bpSeries(125.0 to null), band))
        // ↔ web analytics.test.ts / Python summary policy / iOS TwinLogicTests.
        val paired = bpSeries(*Array(100) { 110.0 to 70.0 })
        assertEquals(RangeDist(0, 100, 0), bpRangeDistribution(paired + bpSeries(110.0 to null), band))
        assertEquals(RangeDist(0, 100, 0), bpRangeDistribution(paired + bpSeries(125.0 to null), band))
        // Shares need BOTH pairs complete (Python `component_band_complete` on value and value2),
        // so a band missing any edge - the diastolic pair, or one edge of either pair - gives none.
        assertNull(bpRangeDistribution(bpSeries(110.0 to 95.0), DrawableBand(90.0, 120.0)))
        assertNull(bpRangeDistribution(bpSeries(110.0 to 70.0), DrawableBand(90.0, null, null, 60.0, 80.0)))
        assertNull(bpRangeDistribution(bpSeries(110.0 to 70.0), DrawableBand(90.0, 120.0, null, 60.0, null)))
        // Null without a systolic band or without readings.
        assertNull(bpRangeDistribution(bpV1, DrawableBand(value2Low = 60.0, value2High = 80.0)))
        assertNull(bpRangeDistribution(emptyList(), band))
    }

    @Test
    fun bpRangeCaption_names_both_bands() {
        assertEquals(
            "Systolic 90–120 · diastolic 60–80 mmHg. A reading counts as above or below if either value is.",
            bpRangeCaption(90.0, 120.0, 60.0, 80.0, "mmHg"),
        )
        assertEquals(
            "Systolic 90–120 mmHg. A reading counts as above or below if either value is.",
            bpRangeCaption(90.0, 120.0, null, null, "mmHg"),
        )
        assertEquals(
            "Systolic 90–120 · diastolic 60–80. A reading counts as above or below if either value is.",
            bpRangeCaption(90.0, 120.0, 60.0, 80.0, ""),
        )
        assertEquals(
            "Systolic 90.5–120 · diastolic 60–80. A reading counts as above or below if either value is.",
            bpRangeCaption(90.5, 120.0, 60.0, 80.0, null),
        )
        assertEquals(
            "Systolic 92.5–120 · diastolic 60–85.5 mmHg. A reading counts as above or below if either value is.",
            bpRangeCaption(92.5, 120.0, 60.0, 85.5, "mmHg"),
        )
        assertNull(bpRangeCaption(null, 120.0, 60.0, 80.0, "mmHg"))
        assertNull(bpRangeCaption(90.0, null, 60.0, 80.0, "mmHg"))
    }

    @Test
    fun the_panels_twin_copy_is_locale_stable() {
        // The panel formatted through the device locale, so a German phone read
        // "Systolic 92,5–120" beside the chart's "92.5–120" — and iOS/web always print ".".
        val prev = java.util.Locale.getDefault()
        try {
            java.util.Locale.setDefault(java.util.Locale.GERMANY)
            assertEquals(
                "Systolic 92.5–120 · diastolic 60–80 mmHg. A reading counts as above or below if either value is.",
                bpRangeCaption(92.5, 120.0, 60.0, 80.0, "mmHg"),
            )
            assertEquals("Latest" to "118.5/72 mmHg", bpKeyFigureTiles(bpSeries(118.5 to 72.0), "mmHg").first())
        } finally {
            java.util.Locale.setDefault(prev)
        }
    }

    @Test
    fun the_diastolic_series_runs_through_the_existing_pattern_helpers() {
        fun at(date: String, h: Int, m: Int = 0) = LocalDate.parse(date).atTime(h, m)
            .atZone(java.time.ZoneId.systemDefault()).toInstant().toString()
        fun bp(i: Int, sys: Double, dia: Double?, iso: String) = MeasurementOut(
            id = "p$i", member_id = "m1", metric_type = "blood_pressure", unit = "mmHg",
            measured_at = iso, value = sys, value2 = dia,
        )
        val parts = listOf(
            bp(0, 130.0, 80.0, at("2026-01-05", 2)),
            bp(1, 140.0, 90.0, at("2026-01-05", 8)),
            bp(2, 120.0, null, at("2026-01-05", 8, 30)),
        )
        val dia = partOfDayAverages(diastolicSeries(parts))
        assertEquals(80.0, dia[0].mean, 1e-9)
        assertEquals(1, dia[0].count)
        assertEquals(90.0, dia[1].mean, 1e-9)
        assertEquals(1, dia[1].count)
        // The systolic series is unchanged: Morning averages both 08:xx readings.
        val sys = partOfDayAverages(parts)
        assertEquals(130.0, sys[1].mean, 1e-9)
        assertEquals(2, sys[1].count)

        val days = listOf(
            bp(0, 130.0, 80.0, at("2026-01-05", 8)),
            bp(1, 140.0, 90.0, at("2026-01-05", 20)),
            bp(2, 120.0, null, at("2026-01-06", 8)),
        )
        val week = dayOfWeekAverages(diastolicSeries(days), false)
        assertEquals("Mon", week[0].label)
        assertEquals(85.0, week[0].mean, 1e-9)
        assertEquals(1, week[0].count)
        assertEquals(0, week[1].count) // Tuesday's reading had no diastolic
    }

    // The same people as tests/test_report_builder.py and viewer report.test.ts.
    @Test
    fun a_known_minor_is_under_18_by_either_birth_field() {
        val today = LocalDate.of(2026, 7, 1)
        fun minor(date: String?, year: Int?, died: Boolean = false, on: String? = null) =
            com.dossiermd.ui.isKnownMinor(date, year, died, on, today)
        assertFalse(minor("2008-07-01", 2008))
        assertTrue(minor("2008-07-02", 2008))
        assertTrue(minor(null, 2009))
        assertFalse(minor(null, 2008))
        assertTrue(minor("1988-07-02", 2016))
        assertFalse(minor(null, null))
        assertTrue(minor("1980-01-01", 1980, true, "1990-01-01"))
        assertTrue(minor("2016-01-01", 2016, true, null))
        // The people list hasn't loaded or failed to load.
        assertTrue(com.dossiermd.ui.mayBeMinor(null))
        assertNull(com.dossiermd.ui.minorIfRead(null))
    }

    @Test
    fun bp_insight_tiles_round_the_average_and_label_the_stage_1_share() {
        val five = bpSeries(119.0 to 79.0, 120.0 to 79.0, 119.0 to 79.0, 120.0 to 79.0, 119.5 to 79.0)
        val tiles = metricInsightTiles("blood_pressure", five, analyzeSeries(five, false)!!, "mmHg", 90.0, 120.0, false)
        // A mean of 119.5 is 120 — "Elevated" — not a truncated 119 "Normal".
        assertEquals(
            listOf("Average BP" to "120/79 mmHg", "Category" to "Elevated", "Below 130/80" to "100%"),
            tiles,
        )
        // Fewer than five of each component: no mean category (bpMeanSufficient).
        val two = bpSeries(119.0 to 79.0, 120.0 to 79.0)
        // The stages are adults' cut-points: a known child gets the average alone.
        assertEquals(
            listOf("Average BP" to "120/79 mmHg"),
            metricInsightTiles("blood_pressure", five, analyzeSeries(five, false)!!, "mmHg", 90.0, 120.0, false, true),
        )
        assertEquals(
            listOf("Average BP" to "120/79 mmHg", "Below 130/80" to "100%"),
            metricInsightTiles("blood_pressure", two, analyzeSeries(two, false)!!, "mmHg", 90.0, 120.0, false),
        )
        val sysOnly = metricInsightTiles("blood_pressure", bpV5, analyzeSeries(bpV5, false)!!, "mmHg", 90.0, 120.0, false)
        // No diastolic at all: an average, no invented "/0", no share of nothing and no category.
        assertEquals(listOf("Average BP" to "122/— mmHg"), sysOnly)
    }

    @Test
    fun every_mobile_insight_percentage_rounds_half_up() {
        fun series(metric: String, vararg v: Double) = v.mapIndexed { i, x ->
            MeasurementOut(
                id = "$metric$i", member_id = "m1", metric_type = metric,
                measured_at = LocalDate.parse("2026-01-05").plusDays(i.toLong())
                    .atStartOfDay(java.time.ZoneId.systemDefault()).toInstant().toString(),
                value = x,
            )
        }
        fun tiles(metric: String, s: List<MeasurementOut>, low: Double? = null, high: Double? = null) =
            metricInsightTiles(metric, s, analyzeSeries(s, false)!!, null, low, high, false).toMap()
        // Two of three is 67% on web (Math.round); the mobile floor division said 66%.
        // (The fixed-band tiles "In 60–100 bpm" / "In 12–20 /min" were removed: user-owned ranges.)
        assertEquals("67%", tiles("respiratory_rate", series("respiratory_rate", 14.0, 16.0, 22.0), 12.0, 20.0)["Within range"])
        assertEquals(null, tiles("heart_rate", series("heart_rate", 58.0, 72.0, 90.0))["In 60–100 bpm"])
        assertEquals("67%", tiles("other", series("other", 3.0, 4.0, 6.0), 1.0, 5.0)["Within range"])
        // A one-sided personal band can say above/below, never "within": no share at all.
        assertEquals(null, tiles("other", series("other", 3.0, 4.0, 6.0), null, 5.0)["Within range"])
        assertEquals(null, tiles("other", series("other", 3.0, 4.0, 6.0), 1.0, null)["Within range"])
        assertEquals(null, tiles("other", series("other", 3.0, 4.0, 6.0))["Within range"])
    }

    // ---- swap / big-jump / alt-unit (twin: web lib/measurementBounds.ts) --------------

    @Test
    fun looksSwapped_flags_a_reversed_blood_pressure() {
        assertTrue(looksSwapped(120.0, 130.0))
        assertTrue(looksSwapped(120.0, 120.0))
        assertFalse(looksSwapped(120.0, 80.0))
        assertFalse(looksSwapped(90.0, 60.0))
    }

    @Test
    fun bigJump_flags_only_implausible_moves() {
        assertTrue(bigJump("weight", 82.5, 260.0, 0))
        assertFalse(bigJump("weight", 82.0, 84.0, 30))
        assertFalse(bigJump("weight", 82.0, 110.0, 400))
        // Glucose legitimately swings — no table entry, never flags.
        assertFalse(bigJump("blood_glucose", 4.0, 18.0, 0))
    }

    @Test
    fun altUnitHint_offers_the_other_unit_for_a_unit_confusion() {
        assertEquals(Pair(181.0, "lb"), altUnitHint("weight", 181.0, "kg", 82.5))
        assertNull(altUnitHint("weight", 83.0, "kg", 82.5))
        assertNull(altUnitHint("heart_rate", 400.0, "bpm", 70.0))
    }

    // The log dialogs' soft confirm against the series' own previous reading. Pinned
    // with the same vectors in web measurementBounds.test.ts and iOS TwinLogicTests.swift.
    private val jumpT = 1_760_000_000_000L
    private val jumpDay = 86_400_000L

    @Test
    fun bigJumpNote_offers_the_other_unit_or_a_plain_confirm() {
        val hint = "That's a big change from your last reading. Did you mean 181 lb?"
        val plain = "That's a big change from your last reading. Save it if it's right."
        assertEquals(hint, bigJumpNote("weight", 181.0, "kg", 82.5, "kg", jumpT, jumpT))
        assertEquals(plain, bigJumpNote("weight", 260.0, "kg", 82.5, "kg", jumpT, jumpT))
        assertNull(bigJumpNote("weight", 83.2, "kg", 82.5, "kg", jumpT, jumpT))
        // A month allows 49.5 kg of change; the same move on one day does not.
        assertNull(bigJumpNote("weight", 88.0, "kg", 82.5, "kg", jumpT, jumpT + 30 * jumpDay))
        assertEquals(plain, bigJumpNote("weight", 88.0, "kg", 82.5, "kg", jumpT, jumpT))
        // A unit slip is a unit slip however old the previous reading is.
        assertEquals(hint, bigJumpNote("weight", 181.0, "kg", 82.5, "kg", jumpT, jumpT + 60 * jumpDay))
        // The previous reading is compared in the canonical unit.
        assertNull(bigJumpNote("weight", 83.0, "kg", 182.0, "lb", jumpT, jumpT))
        assertEquals(
            "That's a big change from your last reading. Did you mean 5.7 ft?",
            bigJumpNote("height", 5.7, "cm", 170.0, "cm", jumpT, jumpT),
        )
        // No unit means the canonical one.
        assertEquals(hint, bigJumpNote("weight", 181.0, null, 82.5, null, jumpT, jumpT))
        // Metrics that legitimately swing never flag.
        assertNull(bigJumpNote("blood_glucose", 18.0, "mmol/L", 4.0, "mmol/L", jumpT, jumpT))
        assertNull(bigJumpNote("blood_pressure", 200.0, "mmHg", 120.0, "mmHg", jumpT, jumpT))
    }

    @Test
    fun hasJumpRule_gates_the_previous_reading_fetch() {
        listOf("weight", "height", "head_circumference").forEach { assertTrue(it, hasJumpRule(it)) }
        listOf("blood_pressure", "blood_glucose", "other", "waist").forEach { assertFalse(it, hasJumpRule(it)) }
    }

    // The mobile log dialog's soft confirm: swap ?: jump against the SAME series' own
    // previous reading. Twin: iOS TwinLogicTests.swift; web AddMeasurementDialog (which puts its
    // unusual-value prompt first — not on mobile yet).

    private fun jumpReading(metric: String, value: Double, unit: String?, atMs: Long) = canonicalReadingFixture(MeasurementOut(
        id = "$metric$atMs", member_id = "m", metric_type = metric,
        measured_at = java.time.Instant.ofEpochMilli(atMs).toString(), value = value, unit = unit,
    ))

    @Test
    fun the_log_dialog_asks_about_a_swap_before_a_jump() {
        val swap = "Diastolic is higher than systolic — did you swap them?"
        val hint = "That's a big change from your last reading. Did you mean 181 lb?"
        val prev = jumpReading("weight", 82.5, "kg", jumpT - jumpDay)
        assertEquals(swap, measurementSoftPrompt("blood_pressure", 80.0, 120.0, "mmHg", null, jumpT))
        assertNull(measurementSoftPrompt("blood_pressure", 120.0, 80.0, "mmHg", null, jumpT))
        assertEquals(hint, measurementSoftPrompt("weight", 181.0, null, "kg", prev, jumpT))
        // A blank unit field means the canonical unit.
        assertEquals(hint, measurementSoftPrompt("weight", 181.0, null, "  ", prev, jumpT))
        // No previous reading (a first reading, the fetch still in flight or failed), or no value.
        assertNull(measurementSoftPrompt("weight", 181.0, null, "kg", null, jumpT))
        assertNull(measurementSoftPrompt("weight", null, null, "kg", prev, jumpT))
        // An ordinary change says nothing.
        assertNull(measurementSoftPrompt("weight", 83.0, null, "kg", prev, jumpT))
    }

    @Test
    fun the_soft_confirm_button_says_what_it_does() {
        // "Save anyway" used to be the label that did NOT save (it only acknowledged the prompt),
        // and the committing click was a plain "Save". The prompt is on screen as the user types,
        // so the first click reads "Save" and acknowledges; only the committing one says anyway.
        val prompt = "Diastolic is higher than systolic — did you swap them?"
        assertEquals("Save", softSaveLabel(null, false))
        assertEquals("Save", softSaveLabel(null, true))
        assertEquals("Save", softSaveLabel(prompt, false))
        assertEquals("Save anyway", softSaveLabel(prompt, true))
    }

    // Both native clients edit with the canonical log form, without a prior-reading baseline.
    @Test
    fun the_shared_editor_confirms_unusual_before_swap_and_keeps_urgent_values_loggable() {
        assertEquals("220 mmHg is outside the usual entry range of 80–200 mmHg. Check the value and unit before saving.",
            measurementSoftPrompt("blood_pressure", 220.0, 220.0, "mmHg", null, jumpT))
        assertEquals("Diastolic is higher than systolic — did you swap them?",
            measurementSoftPrompt("blood_pressure", parseNumber("120,5"), parseNumber("130,2"), "mmHg", null, jumpT))
        assertNull(measurementSoftPrompt("blood_pressure", 321.0, 120.0, "mmHg", null, jumpT))
        assertEquals("41.5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.",
            measurementSoftPrompt("temperature", 41.5, null, "°C", null, jumpT))
    }

    @Test
    fun the_log_dialog_compares_against_its_own_series_only() {
        val rows = listOf(
            jumpReading("weight", 80.0, "kg", jumpT - 2 * jumpDay),
            jumpReading("height", 170.0, "cm", jumpT),
            jumpReading("weight", 82.5, "kg", jumpT - jumpDay),
        )
        // The rows a just-switched metric still holds belong to the OLD series: never compare
        // against them (web's false "big change" nag for a first height after a weight).
        assertEquals(82.5, previousReading(rows, "weight")?.value)
        assertEquals(170.0, previousReading(rows, "height")?.value)
        assertNull(previousReading(rows, "head_circumference"))
        assertNull(previousReading(emptyList(), "weight"))
    }

    @Test
    fun glucoseDefaultUnit_follows_country_not_the_imperial_toggle() {
        assertEquals("mg/dL", glucoseDefaultUnit("US"))
        assertEquals("mg/dL", glucoseDefaultUnit("de"))
        assertEquals("mmol/L", glucoseDefaultUnit("GB"))
        assertEquals("mmol/L", glucoseDefaultUnit(null))
        // The imperial toggle no longer forces mg/dL for glucose.
        assertEquals("mmol/L", metricDefaultUnit("blood_glucose", "imperial"))
    }

    // ---- AGP day overlay (twin: web AgpChart.tsx + server _agp_profile) ----------------

    private fun glucoseAt(iso: String, v: Double) = MeasurementOut(
        id = iso,
        member_id = "m1",
        metric_type = "blood_glucose",
        unit = "mmol/L",
        measured_at = iso,
        value = v,
    )

    @Test
    fun agpQuantile_interpolates_like_the_server() {
        // The server's `_quantile` is linear-interpolation over a pre-sorted list; a client
        // that rounded to a nearest rank would draw a visibly different envelope.
        val vals = listOf(1.0, 2.0, 3.0, 4.0)
        assertEquals(2.5, agpQuantile(vals, 0.5)!!, 1e-9)
        assertEquals(1.45, agpQuantile(vals, 0.15)!!, 1e-9)
        assertEquals(1.0, agpQuantile(listOf(1.0), 0.95)!!, 1e-9)
        assertEquals(null, agpQuantile(emptyList(), 0.5))
    }

    @Test
    fun agpProfile_overlays_every_day_onto_one_clock() {
        // Three days, one reading an hour, rising through the day — the overlay must collapse
        // them onto ONE 24-hour axis with every reading landing in exactly one slot.
        val rows = mutableListOf<MeasurementOut>()
        for (d in 1..3) {
            for (h in 0..23) {
                rows.add(glucoseAt("2026-03-0${d}T%02d:00:00Z".format(h), 4.0 + h * 0.1))
            }
        }
        val prof = agpProfile(rows, slots = 24, zone = java.time.ZoneOffset.UTC)
        assertEquals(24, prof.size)
        assertEquals(72, prof.sumOf { it.n })
        prof.forEach {
            assertTrue(it.p5 <= it.p25 && it.p25 <= it.p50 && it.p50 <= it.p75 && it.p75 <= it.p95)
            assertTrue(it.fromMinute < it.toMinute)
        }
        // Each slot saw the same value on all three days, so its envelope collapses to it.
        assertEquals(4.0, prof.first { it.slot == 0 }.p50, 1e-9)
        assertEquals(6.3, prof.first { it.slot == 23 }.p50, 1e-9)
    }

    @Test
    fun agpProfile_cuts_slots_in_the_requested_timezone() {
        // "Time of day" only means anything on the person's own clock.
        val rows = listOf(glucoseAt("2026-03-01T22:30:00Z", 5.5))
        assertEquals(listOf(22), agpProfile(rows, 24, java.time.ZoneOffset.UTC).map { it.slot })
        assertEquals(
            listOf(11),
            agpProfile(rows, 24, java.time.ZoneId.of("Pacific/Auckland")).map { it.slot },
        )
    }

    @Test
    fun agpProfile_omits_empty_slots_rather_than_interpolating() {
        // A gap in the profile is information — the sensor was off. It must never be filled
        // in from a neighbouring slot.
        val rows = listOf(7, 8, 9).map { glucoseAt("2026-03-01T0$it:00:00Z", 5.0 + it * 0.1) }
        val prof = agpProfile(rows, 24, java.time.ZoneOffset.UTC)
        assertEquals(listOf(7, 8, 9), prof.map { it.slot })
    }

    @Test
    fun agpRuns_breaks_the_envelope_across_gaps() {
        // Two clusters of readings must draw as TWO bands, not one ribbon spanning the hours
        // in between that hold no data at all.
        val rows = listOf(1, 2, 3, 14, 15).map {
            glucoseAt("2026-03-01T%02d:00:00Z".format(it), 5.0)
        }
        val runs = agpRuns(agpProfile(rows, 24, java.time.ZoneOffset.UTC))
        assertEquals(2, runs.size)
        assertEquals(listOf(1, 2, 3), runs[0].map { it.slot })
        assertEquals(listOf(14, 15), runs[1].map { it.slot })
    }

    @Test
    fun agpRunPoints_draws_a_slot_with_no_neighbours_across_its_own_width() {
        // Finger-sticks at fixed times fill slots that never touch: one point per run paints nothing.
        val rows = listOf(6, 20, 21).map { glucoseAt("2026-03-01T%02d:00:00Z".format(it), 5.0) }
        val runs = agpRuns(agpProfile(rows, 24, java.time.ZoneOffset.UTC))
        assertEquals(listOf(360f, 420f), agpRunPoints(runs[0]).map { it.second })
        assertEquals(listOf(1230f, 1290f), agpRunPoints(runs[1]).map { it.second })
    }

    // --- assessments: item-level risk flags ----------
    // TWIN of web `src/lib/questionnaires.test.ts` and the backend's own tests. If one of
    // these numbers moves on a single client, the twin has drifted.

    private fun freqOptions() = listOf(
        QuestionnaireOptionOut("Not at all", 0),
        QuestionnaireOptionOut("Several days", 1),
        QuestionnaireOptionOut("More than half the days", 2),
        QuestionnaireOptionOut("Nearly every day", 3),
    )

    private fun phq9Def(): QuestionnaireDefOut = QuestionnaireDefOut(
        key = "phq9",
        name = "Patient Health Questionnaire (PHQ-9)",
        short_name = "PHQ-9",
        category = "mental_health",
        description = "A nine-item screen for depression.",
        instructions = "Over the last 2 weeks...",
        min_age = 12,
        disclaimer = "Screening, not a diagnosis.",
        citation = "Kroenke et al.",
        max_score = 27,
        questions = (1..9).map {
            QuestionnaireQuestionOut(id = "q$it", text = "Item $it", options = freqOptions())
        },
        item_flags = listOf(
            QuestionnaireItemFlagOut(
                question_id = "q9",
                min_value = 1,
                severity = "high",
                label = "You mentioned thoughts of self-harm",
                advice = "Please talk to someone today.",
                crisis = true,
            ),
        ),
        bands = listOf(
            QuestionnaireBandOut(0, 4, "Minimal depression", "none"),
            QuestionnaireBandOut(5, 9, "Mild depression", "low"),
            QuestionnaireBandOut(20, 27, "Severe depression", "severe"),
        ),
    )

    @Test
    fun itemFlagFiresRegardlessOfTotalScore() {
        val def = phq9Def()
        val clean = (1..9).associate { "q$it" to 0 }
        assertTrue(firedFlags(def, clean).isEmpty())

        // A single item-9 answer of 3 scores 3/27 — the lowest, greenest band.
        val answers = clean + ("q9" to 3)
        val fired = firedFlags(def, answers)
        assertEquals(1, fired.size)
        assertTrue(fired[0].crisis)
        assertEquals("high", severityWithFlags("none", fired.map { it.severity }))
    }

    @Test
    fun itemFlagFiresAtTheBoundaryAndNotBelow() {
        val def = phq9Def()
        val clean = (1..9).associate { "q$it" to 0 }
        assertTrue(firedFlags(def, clean + ("q9" to 0)).isEmpty())
        assertEquals(1, firedFlags(def, clean + ("q9" to 1)).size)
        // Mid-form, before q9 is reached: no premature crisis callout.
        assertTrue(firedFlags(def, mapOf("q1" to 3, "q2" to 3)).isEmpty())
    }

    @Test
    fun severityWithFlagsRaisesButNeverLowers() {
        assertEquals("high", severityWithFlags("none", listOf("high")))
        assertEquals("high", severityWithFlags("low", listOf("high")))
        assertEquals("severe", severityWithFlags("severe", listOf("high")))
        assertEquals("none", severityWithFlags("none", emptyList()))
        assertEquals(null, severityWithFlags(null, emptyList()))
        assertEquals("high", severityWithFlags(null, listOf("high")))
        // The ladder itself, ordered exactly as the backend and web spell it.
        assertEquals(
            mapOf("none" to 0, "low" to 1, "moderate" to 2, "high" to 3, "severe" to 4),
            SEVERITY_RANK,
        )
    }

    @Test
    fun crisisResourcesTriggerRule() {
        assertTrue(needsCrisisResources(anyCrisisFlag = true, bandSeverity = "none"))
        assertTrue(needsCrisisResources(anyCrisisFlag = false, bandSeverity = "severe"))
        assertFalse(needsCrisisResources(anyCrisisFlag = false, bandSeverity = "high"))
        assertFalse(needsCrisisResources(anyCrisisFlag = false, bandSeverity = null))
    }

    // --- assessments: picker grouping + filtering --------------------------------

    private fun defNamed(
        key: String,
        name: String,
        category: String,
        description: String = "",
    ) = phq9Def().copy(
        key = key,
        name = name,
        short_name = key.uppercase(),
        category = category,
        description = description,
    )

    @Test
    fun pickerGroupsInTheCuratedOrder() {
        val defs = listOf(
            defNamed("ess", "Example Symptom Score (ESS)", "urology"),
            defNamed("auditc", "Alcohol Use Screen (AUDIT-C)", "substance_use", "risky drinking"),
            defNamed("phq9", "Patient Health Questionnaire (PHQ-9)", "mental_health"),
        )
        assertEquals(
            listOf("mental_health", "substance_use", "urology"),
            groupByCategory(defs).map { it.first },
        )
    }

    @Test
    fun everyCatalogCategoryHasALabel() {
        for (category in listOf(
            "mental_health", "substance_use", "urology", "cognition",
            "function", "falls", "respiratory", "digestive", "risk", "fitness",
        )) {
            assertTrue(category, CATEGORY_LABELS.containsKey(category))
        }
        // An unknown category still renders a section header rather than a blank one.
        assertEquals("Something new", categoryLabel("something_new"))
    }

    @Test
    fun pickerFiltersOnNameShortNameAndDescription() {
        val defs = listOf(
            defNamed("phq9", "Patient Health Questionnaire (PHQ-9)", "mental_health"),
            defNamed("auditc", "Alcohol Use Screen (AUDIT-C)", "substance_use", "A screen for risky drinking."),
        )
        assertEquals(listOf("auditc"), filterQuestionnaires(defs, "alc").map { it.key })
        assertEquals(listOf("auditc"), filterQuestionnaires(defs, "risky drinking").map { it.key })
        assertEquals(2, filterQuestionnaires(defs, "  ").size)
        assertTrue(filterQuestionnaires(defs, "zzz").isEmpty())
    }

    // --- regimen overlay -------------------------------------------------------------
    // TWIN of web/src/lib/regimenOverlay.test.ts and ios/DossierMDTests/TwinLogicTests.swift.
    // These are the SAME vectors and the same numbers; change one, change all three.

    private fun lisinopril(
        id: String = "s1",
        name: String = "Lisinopril",
        kind: String = "medication",
        frequency: String = "daily",
        active: Boolean = true,
        startedOn: String? = "2026-01-10",
        endedOn: String? = null,
        dose: Double? = 10.0,
        doseUnit: String? = "mg",
        priv: Boolean = false,
        spans: List<SupplementSpanOut>? = listOf(SupplementSpanOut("2026-01-10", null)),
        schedule: DoseScheduleDto? = null,
    ) = SupplementOut(
        id = id,
        member_id = "m1",
        kind = kind,
        active = active,
        frequency = frequency,
        started_on = startedOn,
        ended_on = endedOn,
        spans = spans,
        name = name,
        dose = dose,
        dose_unit = doseUnit,
        exclude_from_processing = priv,
        schedule = schedule,
    )

    private val overlayWindow = RegimenWindow(dayCell("2026-01-01"), dayCell("2026-12-31"))
    private val overlayNow = dayCell("2026-08-25")

    @Test
    fun regimen_overlay_weekly_item_gets_per_day_cells() {
        // The overlay reads expectedDoses(scheduleOf(s)) — a Monday-only medication has a dose
        // day every Monday and a NEUTRAL day otherwise. 2026-01-12 and 2026-01-19 are Mondays;
        // only the first has a dose. A dose on a non-dose day (the 14th) is full, never a miss.
        val monOnly = lisinopril(
            schedule = DoseScheduleDto(
                pattern = "weekdays",
                weekdays = listOf(0),
                anchor_date = "2026-01-10",
                slots = listOf(DoseSlotDto("08:00")),
            ),
        )
        val lanes = buildRegimenLanes(
            RegimenInput(
                supplements = listOf(monOnly),
                intakes = listOf(intake("s1", "2026-01-12"), intake("s1", "2026-01-14")),
            ),
            RegimenWindow(dayCell("2026-01-11"), dayCell("2026-01-20")),
            BuildOptions(nowMs = overlayNow),
        )
        val levels = lanes[0].days!!.associate { isoDay(it.day) to it.level }
        assertEquals(10, levels.size)
        assertEquals(LaneLevel.FULL, levels["2026-01-12"])
        assertEquals(LaneLevel.INCOMPLETE, levels["2026-01-19"])
        assertEquals(LaneLevel.FULL, levels["2026-01-14"])
        for (d in listOf("2026-01-11", "2026-01-13", "2026-01-15", "2026-01-16", "2026-01-17", "2026-01-18", "2026-01-20")) {
            assertEquals(d, LaneLevel.OFF, levels[d])
        }

        // A legacy weekly row (no stored schedule) is anchored on its start day — 2026-01-10,
        // a Saturday — so it gets cells too, instead of the old 1/7-per-day nothing.
        val legacy = buildRegimenLanes(
            RegimenInput(supplements = listOf(lisinopril(frequency = "weekly"))),
            RegimenWindow(dayCell("2026-01-10"), dayCell("2026-01-17")),
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(
            listOf(LaneLevel.INCOMPLETE) + List(6) { LaneLevel.OFF } + LaneLevel.INCOMPLETE,
            legacy[0].days!!.map { it.level },
        )
    }

    @Test
    fun as_needed_has_no_cells() {
        // Nothing to be adherent to — legacy frequency or a stored as-needed schedule alike.
        val legacyPrn = lisinopril(id = "p", frequency = "as_needed")
        val prn = lisinopril(id = "q", schedule = DoseScheduleDto(pattern = "as_needed"))
        val lanes = buildRegimenLanes(
            RegimenInput(supplements = listOf(legacyPrn, prn)),
            overlayWindow,
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(2, lanes.size)
        assertTrue(lanes.all { it.days == null })
    }

    @Test
    fun dayCell_anchors_at_noon_utc() {
        assertEquals(
            java.time.Instant.parse("2026-03-01T12:00:00Z").toEpochMilli(),
            dayCell("2026-03-01"),
        )
        // UTC has no DST — which is exactly why it is the key.
        for (d in listOf("2026-03-28", "2026-03-29", "2026-03-30", "2026-10-25")) {
            assertEquals(d, isoDay(dayCell(d)))
        }
    }

    @Test
    fun overlay_labels_a_lane_with_its_dose() {
        val lanes = buildRegimenLanes(
            RegimenInput(supplements = listOf(lisinopril())),
            overlayWindow,
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(1, lanes.size)
        assertEquals("sup:s1", lanes[0].id)
        assertEquals("Lisinopril 10 mg", lanes[0].label)
        assertEquals(LaneKind.MEDICATION, lanes[0].kind)
        assertEquals(false, lanes[0].approximate)
    }

    @Test
    fun overlay_keeps_a_stop_then_restart_as_two_spans() {
        val restarted = lisinopril(
            spans = listOf(
                SupplementSpanOut("2026-01-10", "2026-03-15"),
                SupplementSpanOut("2026-08-01", null),
            ),
        )
        val lanes = buildRegimenLanes(
            RegimenInput(supplements = listOf(restarted)),
            overlayWindow,
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(2, lanes[0].spans.size)
        assertEquals(dayCell("2026-03-15"), lanes[0].spans[0].end)
        assertNull(lanes[0].spans[1].end)
    }

    @Test
    fun overlay_flags_an_inferred_period_approximate() {
        val legacy = lisinopril(spans = null)
        val lanes = buildRegimenLanes(
            RegimenInput(supplements = listOf(legacy)),
            overlayWindow,
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(1, lanes[0].spans.size)
        assertEquals(true, lanes[0].approximate)
    }

    @Test
    fun overlay_closes_an_inactive_item_at_its_last_dose() {
        val stopped = lisinopril(active = false, endedOn = null)
        val lanes = buildRegimenLanes(
            RegimenInput(
                supplements = listOf(stopped),
                intakes = listOf(intake("s1", "2026-02-20")),
            ),
            overlayWindow,
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(dayCell("2026-02-20"), lanes[0].spans[0].end)
        assertEquals(true, lanes[0].approximate)
    }

    @Test
    fun overlay_excludes_private_items_by_default() {
        val priv = lisinopril(id = "s2", name = "Estradiol", priv = true)
        assertEquals(
            0,
            buildRegimenLanes(
                RegimenInput(supplements = listOf(priv)),
                overlayWindow,
                BuildOptions(nowMs = overlayNow),
            ).size,
        )
        val shown = buildRegimenLanes(
            RegimenInput(supplements = listOf(priv)),
            overlayWindow,
            BuildOptions(nowMs = overlayNow, includePrivate = true),
        )
        assertEquals(1, shown.size)
        assertEquals(true, shown[0].isPrivate)
    }

    // TWIN: web regimenOverlay.test.ts / iOS TwinLogicTests.swift.
    @Test fun overlay_household_role_never_permits_another_persons_private_lane() {
        val source = RegimenInput(supplements = listOf(lisinopril(priv = true)))
        for (role in listOf("owner", "admin", "member", "viewer")) {
            for (isSelf in listOf(false, true)) {
                val lanes = buildRegimenLanes(source, overlayWindow, BuildOptions(nowMs = overlayNow, includePrivate = isSelf))
                assertEquals(role, if (isSelf) 1 else 0, lanes.size)
            }
        }
        // The authorized offline archive deliberately includes private lanes.
        assertEquals(1, buildRegimenLanes(source, overlayWindow, BuildOptions(nowMs = overlayNow, includePrivate = true)).size)
    }

    @Test
    fun overlay_marks_a_missed_day_incomplete_and_a_met_day_full() {
        val lanes = buildRegimenLanes(
            RegimenInput(
                supplements = listOf(lisinopril()),
                // 2026-01-11 deliberately missing
                intakes = listOf(intake("s1", "2026-01-10"), intake("s1", "2026-01-12")),
            ),
            RegimenWindow(dayCell("2026-01-10"), dayCell("2026-01-12")),
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(
            listOf(LaneLevel.FULL, LaneLevel.INCOMPLETE, LaneLevel.FULL),
            lanes[0].days!!.map { it.level },
        )
    }

    @Test
    fun overlay_reads_a_twice_daily_day_with_one_dose_as_incomplete() {
        val bd = lisinopril(frequency = "twice_daily")
        val lanes = buildRegimenLanes(
            RegimenInput(supplements = listOf(bd), intakes = listOf(intake("s1", "2026-01-10"))),
            RegimenWindow(dayCell("2026-01-10"), dayCell("2026-01-10")),
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(LaneLevel.INCOMPLETE, lanes[0].days!![0].level)
    }

    @Test
    fun overlay_drops_lanes_outside_the_window() {
        val old = lisinopril(spans = listOf(SupplementSpanOut("2020-01-01", "2020-06-01")))
        assertEquals(
            0,
            buildRegimenLanes(
                RegimenInput(supplements = listOf(old)),
                overlayWindow,
                BuildOptions(nowMs = overlayNow),
            ).size,
        )
    }

    @Test
    fun overlay_groups_ad_hoc_doses_by_kind() {
        val lanes = buildRegimenLanes(
            RegimenInput(
                doses = listOf(
                    dose("d1", "insulin", "2026-03-01T08:00:00Z"),
                    dose("d2", "insulin", "2026-03-01T20:00:00Z"),
                    dose("d3", "inhaler", "2026-03-02T09:00:00Z"),
                ),
            ),
            overlayWindow,
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(listOf("dose:inhaler", "dose:insulin"), lanes.map { it.id }.sorted())
        assertEquals(2, lanes.first { it.id == "dose:insulin" }.marks.size)
    }

    @Test
    fun overlay_puts_dose_changes_on_their_own_lane_verbatim() {
        val lanes = buildRegimenLanes(
            RegimenInput(
                episodes = listOf(
                    EpisodeOut(
                        id = "e1",
                        member_id = "m1",
                        started_at = "2026-04-01T09:00:00Z",
                        kind = "dose_change",
                        notes = "Sertraline: 50 mg -> 100 mg",
                    ),
                    EpisodeOut(
                        id = "e2",
                        member_id = "m1",
                        started_at = "2026-04-02T09:00:00Z",
                        kind = "migraine",
                        notes = "ignore me",
                    ),
                ),
            ),
            overlayWindow,
            BuildOptions(nowMs = overlayNow),
        )
        assertEquals(1, lanes.size)
        assertEquals("changes", lanes[0].id)
        assertEquals("Sertraline: 50 mg -> 100 mg", lanes[0].marks[0].label)
    }

    @Test
    fun overlay_caps_lanes_most_recently_started_first() {
        val many = (0 until 8).map { i ->
            lisinopril(
                id = "s$i",
                name = "Drug $i",
                dose = null,
                doseUnit = null,
                spans = listOf(SupplementSpanOut("2026-0${i + 1}-01", null)),
            )
        }
        val lanes = buildRegimenLanes(
            RegimenInput(supplements = many),
            overlayWindow,
            BuildOptions(nowMs = overlayNow, cap = 5),
        )
        assertEquals(5, lanes.size)
        assertEquals("Drug 7", lanes[0].label)
        assertEquals("Drug 3", lanes[4].label)
    }

    @Test
    fun laneDetail_switches_to_density_past_92_days() {
        assertEquals(LaneDetail.DOTS, laneDetailFor(92.0))
        assertEquals(LaneDetail.DENSITY, laneDetailFor(93.0))
    }

    @Test
    fun laneAriaLabel_names_lanes_and_omissions() {
        val lanes = buildRegimenLanes(
            RegimenInput(
                supplements = listOf(lisinopril()),
                intakes = listOf(intake("s1", "2026-01-10")),
            ),
            RegimenWindow(dayCell("2026-01-10"), dayCell("2026-01-11")),
            BuildOptions(nowMs = overlayNow),
        )
        val label = laneAriaLabel(lanes, hidden = 2)
        assertTrue(label.contains("Lisinopril 10 mg"))
        assertTrue(label.contains("1 day missed"))
        assertTrue(label.contains("2 more not shown"))
        assertEquals("No regimen overlay", laneAriaLabel(emptyList()))
    }

    private fun intake(supplementId: String, day: String) = SupplementIntakeOut(
        id = "i-$supplementId-$day",
        supplement_id = supplementId,
        member_id = "m1",
        taken_on = day,
    )

    private fun dose(id: String, kind: String, at: String) = DoseLogOut(
        id = id,
        member_id = "m1",
        taken_at = at,
        kind = kind,
        name = kind,
    )

    // --- dose schedule (five-way twin) -------------------------------------------------------
    // TWIN of tests/test_dose_schedule.py, web/src/lib/doseSchedule.test.ts and
    // ios/DossierMDTests/TwinLogicTests.swift. The fixture table is the shared one, copied
    // verbatim — change all four suites together.

    private val anchorMon = "2026-09-07" // a Monday — the anchor of every fixture row

    private fun slot(time: String? = null, label: String? = null) = DoseSlotDto(time, label)

    private fun hours(from: Int, to: Int) = (from..to).map { slot("${it.toString().padStart(2, '0')}:00") }

    private fun sched(
        pattern: String,
        slots: List<DoseSlotDto> = emptyList(),
        every: Int = 1,
        weekdays: List<Int> = emptyList(),
        monthDay: Int? = null,
        cycleOn: Int? = null,
        cycleOff: Int? = null,
        remind: Boolean = false,
    ) = DoseScheduleDto(
        pattern = pattern,
        every = every,
        weekdays = weekdays,
        month_day = monthDay,
        cycle_on = cycleOn,
        cycle_off = cycleOff,
        anchor_date = anchorMon,
        slots = slots,
        remind = remind,
    )

    private data class DoseFixture(
        val id: String,
        val schedule: DoseScheduleDto,
        val days: List<Triple<String, Boolean, Int?>>,
        val describe: String,
        val frequency: String,
    )

    private fun d(iso: String, doseDay: Boolean, expected: Int?) = Triple(iso, doseDay, expected)

    private val doseFixtures: List<DoseFixture> by lazy {
        listOf(
            DoseFixture(
                "F1", sched("daily", listOf(slot("08:00"), slot("20:00"))),
                listOf(d("2026-09-07", true, 2), d("2026-09-10", true, 2)),
                "Every day · twice a day · 08:00 and 20:00", "twice_daily",
            ),
            DoseFixture(
                "F2", sched("weekdays", listOf(slot("08:00")), weekdays = listOf(0, 2, 4)),
                listOf(
                    d("2026-09-07", true, 1), d("2026-09-08", false, 0),
                    d("2026-09-09", true, 1), d("2026-09-13", false, 0),
                ),
                "Mon, Wed, Fri · 08:00", "custom",
            ),
            DoseFixture(
                "F3", sched("weekdays", listOf(slot("08:00", "with_breakfast")), every = 2, weekdays = listOf(0)),
                listOf(
                    d("2026-09-07", true, 1), d("2026-09-14", false, 0), d("2026-09-21", true, 1),
                    d("2026-08-31", false, 0), d("2026-08-24", true, 1),
                ),
                "Every 2 weeks on Mon · with breakfast (08:00)", "custom",
            ),
            DoseFixture(
                "F4", sched("interval", listOf(slot()), every = 3),
                listOf(
                    d("2026-09-07", true, 1), d("2026-09-08", false, 0), d("2026-09-10", true, 1),
                    d("2026-09-04", true, 1), d("2026-09-05", false, 0),
                ),
                "Every 3 days · once a day", "custom",
            ),
            DoseFixture(
                "F5", sched("interval", listOf(slot("22:00", "bedtime")), every = 2),
                listOf(d("2026-09-08", false, 0), d("2026-09-09", true, 1)),
                "Every other day · at bedtime (22:00)", "custom",
            ),
            DoseFixture(
                "F6", sched("monthly", listOf(slot("09:00")), every = 2, monthDay = 15),
                listOf(
                    d("2026-09-15", true, 1), d("2026-10-15", false, 0), d("2026-11-15", true, 1),
                    d("2026-11-14", false, 0), d("2026-07-15", true, 1), d("2026-08-15", false, 0),
                ),
                "Every 2 months on day 15 · 09:00", "custom",
            ),
            DoseFixture(
                "F7", sched("monthly", listOf(slot("09:00")), monthDay = 1),
                listOf(d("2026-10-01", true, 1), d("2026-10-02", false, 0)),
                "Monthly on day 1 · 09:00", "custom",
            ),
            DoseFixture(
                "F8", sched("cycle", listOf(slot("20:00")), cycleOn = 21, cycleOff = 7),
                listOf(
                    d("2026-09-07", true, 1), d("2026-09-27", true, 1), d("2026-09-28", false, 0),
                    d("2026-10-04", false, 0), d("2026-10-05", true, 1), d("2026-09-06", false, 0),
                    d("2026-08-17", true, 1),
                ),
                "21 days on, 7 off · 20:00", "custom",
            ),
            DoseFixture(
                "F9", sched("as_needed"),
                listOf(d("2026-09-07", false, null)),
                "As needed", "as_needed",
            ),
            DoseFixture(
                "F10",
                sched(
                    "weekdays",
                    listOf(slot("07:30", "before_breakfast"), slot("13:00"), slot(null, "bedtime")),
                    weekdays = listOf(0, 1, 2, 3, 4),
                ),
                listOf(d("2026-09-11", true, 3), d("2026-09-12", false, 0)),
                "Weekdays · 3 times a day · before breakfast (07:30), 13:00 and at bedtime", "custom",
            ),
            DoseFixture(
                "F11", sched("weekdays", listOf(slot("08:00")), weekdays = listOf(0, 1, 2, 3, 4, 5, 6)),
                listOf(d("2026-09-12", true, 1)),
                "Every day · 08:00", "daily",
            ),
            DoseFixture(
                "F12", sched("weekdays", listOf(slot("10:00")), weekdays = listOf(5, 6)),
                listOf(d("2026-09-12", true, 1), d("2026-09-11", false, 0)),
                "Weekends · 10:00", "custom",
            ),
            DoseFixture(
                "F13", sched("daily", SCHEDULE_PRESETS.first { it.key == "meals" }.slots),
                listOf(d("2026-09-07", true, 3)),
                "Every day · 3 times a day · with breakfast (08:00), with lunch (12:30) and with dinner (18:30)",
                "thrice_daily",
            ),
            DoseFixture(
                "F14", sched("daily", listOf(slot())),
                listOf(d("2026-09-07", true, 1)),
                "Every day · once a day", "daily",
            ),
            DoseFixture(
                "F15", sched("weekdays", listOf(slot("09:00")), weekdays = listOf(3)),
                listOf(d("2026-09-10", true, 1), d("2026-09-11", false, 0)),
                "Thu · 09:00", "weekly",
            ),
        )
    }

    @Test
    fun dose_schedule_fixture_table_matches_the_twins() {
        assertEquals(15, doseFixtures.size)
        for (f in doseFixtures) {
            for ((iso, doseDay, expected) in f.days) {
                assertEquals("${f.id} isDoseDay $iso", doseDay, isDoseDay(f.schedule, iso))
                assertEquals("${f.id} expectedDoses $iso", expected, expectedDoses(f.schedule, iso))
            }
            assertEquals(f.id, f.describe, describeSchedule(f.schedule) { it })
            assertEquals(f.id, f.frequency, derivedFrequency(f.schedule))
        }
    }

    @Test
    fun describe_schedule_uses_the_time_formatter() {
        val s = sched("daily", listOf(slot("08:00"), slot("20:00", "bedtime")))
        assertEquals(
            "Every day · twice a day · <08:00> and at bedtime (<20:00>)",
            describeSchedule(s) { "<$it>" },
        )
    }

    @Test
    fun legacy_schedule_rows() {
        val twice = legacySchedule("twice_daily", anchorMon, listOf("09:00", "21:00"))
        assertEquals("daily", twice.pattern)
        assertEquals(listOf("09:00", "21:00"), twice.slots.map { it.time })
        assertTrue(twice.remind)
        assertNull(twice.tz)

        val weekly = legacySchedule("weekly", "2026-09-10", emptyList())
        assertEquals("weekdays", weekly.pattern)
        assertEquals(listOf(3), weekly.weekdays)
        assertEquals(1, weekly.every)
        assertEquals(listOf<String?>(null), weekly.slots.map { it.time })
        assertFalse(weekly.remind)
        assertEquals("2026-09-10", weekly.anchor_date)

        val thrice = legacySchedule("thrice_daily", anchorMon, emptyList())
        assertEquals("daily", thrice.pattern)
        assertEquals(3, thrice.slots.size)
        assertFalse(thrice.remind)

        for (f in listOf("as_needed", "bogus")) {
            val s = legacySchedule(f, anchorMon, emptyList())
            assertEquals(f, "as_needed", s.pattern)
            assertEquals(f, emptyList<DoseSlotDto>(), s.slots)
            assertFalse(f, s.remind)
            assertNull(f, s.tz)
        }

        // A legacy twice-daily with ONE reminder time keeps two doses and reminds at the one time.
        val one = legacySchedule("twice_daily", anchorMon, listOf("09:00"))
        assertEquals(listOf("09:00", null), one.slots.map { it.time })
        assertTrue(one.remind)
    }

    @Test
    fun legacy_schedule_keeps_every_stored_reminder_time() {
        // max(the frequency's doses, distinct reminder times), so no stored reminder
        // time is lost. Pinned identically in all four twin suites.
        val daily = legacySchedule("daily", anchorMon, listOf("08:00", "20:00"))
        assertEquals("daily", daily.pattern)
        assertEquals(listOf("08:00", "20:00"), daily.slots.map { it.time })
        assertTrue(daily.remind)
        assertEquals("twice_daily", derivedFrequency(daily))

        val weekly = legacySchedule("weekly", "2026-09-10", listOf("09:00", "21:00"))
        assertEquals("weekdays", weekly.pattern)
        assertEquals(listOf(3), weekly.weekdays)
        assertEquals(listOf("09:00", "21:00"), weekly.slots.map { it.time })
        assertTrue(weekly.remind)
        assertEquals("custom", derivedFrequency(weekly))
    }

    @Test
    fun legacy_schedule_skips_a_stored_time_that_cannot_be_a_dose_time() {
        // The old API stored reminder times unvalidated ("9:00" fits the column). One that can't
        // be a dose slot's ("HH:MM", ASCII digits) is skipped, exactly like the server's
        // `legacy_schedule` — the same rows as tests/test_dose_schedule.py
        // test_legacy_schedule_skips_malformed_times and web doseSchedule.test.ts.
        var s = legacySchedule("twice_daily", anchorMon, listOf("9:00", "21:00"))
        assertEquals(listOf("21:00", null), s.slots.map { it.time })
        assertTrue(s.remind)
        s = legacySchedule("daily", anchorMon, listOf("9am", "0٨:0٠", "25:00"))
        assertEquals(listOf<String?>(null), s.slots.map { it.time })
        assertFalse(s.remind)
        s = legacySchedule("weekly", "2026-09-10", listOf("9:00"))
        assertEquals(listOf(3), s.weekdays)
        assertEquals(listOf<String?>(null), s.slots.map { it.time })
        assertFalse(s.remind)
    }

    @Test
    fun a_schedule_without_every_decodes_as_every_one() {
        // The server's default. iOS decodes the same (DoseScheduleDto's DefaultOneInt); a 0
        // would read "Every 0 weeks" and flag a valid schedule as out of range.
        val gson = com.google.gson.Gson()
        assertEquals(1, gson.fromJson("""{"pattern":"weekdays","weekdays":[0]}""", DoseScheduleDto::class.java).every)
        assertEquals(1, gson.fromJson("""{"pattern":"daily","every":null}""", DoseScheduleDto::class.java).every)
        assertEquals(3, gson.fromJson("""{"pattern":"interval","every":3}""", DoseScheduleDto::class.java).every)
    }

    @Test
    fun evenly_spaced_times_rows() {
        assertEquals(listOf("06:00", "14:00", "22:00"), evenlySpacedTimes("06:00", 8, "23:59"))
        assertEquals(listOf("08:00", "12:00", "16:00", "20:00"), evenlySpacedTimes("08:00", 4, "20:00"))
        assertEquals(hours(8, 19).map { it.time }, evenlySpacedTimes("08:00", 1, "23:59"))
    }

    @Test
    fun schedule_presets_patterns_and_labels_match_the_spec() {
        assertEquals(12, MAX_SLOTS)
        assertEquals(400, CYCLE_REMINDER_CAP)
        assertEquals(
            listOf("once", "twice", "thrice", "four", "meals", "bedtime"),
            SCHEDULE_PRESETS.map { it.key },
        )
        assertEquals(
            listOf("Once a day", "Twice a day", "3 times a day", "4 times a day", "With meals", "At bedtime"),
            SCHEDULE_PRESETS.map { it.label },
        )
        assertEquals(
            listOf(
                "08:00",
                "08:00 20:00",
                "08:00 14:00 20:00",
                "08:00 12:00 16:00 20:00",
                "with_breakfast@08:00 with_lunch@12:30 with_dinner@18:30",
                "bedtime@22:00",
            ),
            SCHEDULE_PRESETS.map { p ->
                p.slots.joinToString(" ") { if (it.label != null) "${it.label}@${it.time}" else "${it.time}" }
            },
        )
        assertEquals(
            listOf("daily", "weekdays", "interval", "monthly", "cycle", "as_needed"),
            PATTERN_OPTIONS.map { it.value },
        )
        assertEquals(
            listOf("Every day", "Specific days", "Every few days", "Monthly", "On/off cycle", "As needed"),
            PATTERN_OPTIONS.map { it.label },
        )
        assertEquals(
            listOf(
                "wake|On waking|routine|07:00",
                "morning|In the morning|routine|08:00",
                "before_breakfast|Before breakfast|meals|07:30",
                "with_breakfast|With breakfast|meals|08:00",
                "after_breakfast|After breakfast|meals|08:30",
                "noon|At noon|routine|12:00",
                "before_lunch|Before lunch|meals|12:00",
                "with_lunch|With lunch|meals|12:30",
                "after_lunch|After lunch|meals|13:00",
                "afternoon|In the afternoon|routine|15:00",
                "evening|In the evening|routine|18:00",
                "before_dinner|Before dinner|meals|18:00",
                "with_dinner|With dinner|meals|18:30",
                "after_dinner|After dinner|meals|19:00",
                "night|At night|routine|21:00",
                "bedtime|At bedtime|routine|22:00",
            ),
            SLOT_LABELS.map { "${it.value}|${it.label}|${it.group}|${it.defaultTime}" },
        )
        assertEquals("With dinner", slotLabelText("with_dinner"))
    }

    @Test
    fun default_schedule_is_daily_at_eight_without_reminders() {
        val s = defaultSchedule("Europe/London")
        assertEquals("daily", s.pattern)
        assertEquals(listOf(slot("08:00")), s.slots)
        assertFalse(s.remind)
        assertEquals("Europe/London", s.tz)
        assertNull(scheduleProblem(s))
    }

    // Editor operations O1–O7 (ported 1:1 from the web).

    @Test
    fun editor_o1_specific_days_starts_on_todays_weekday() {
        val s = setPattern(sched("daily", listOf(slot())), "weekdays", "2026-09-10")
        assertEquals("weekdays", s.pattern)
        assertEquals(listOf(3), s.weekdays)
        assertEquals(1, s.every)
    }

    @Test
    fun editor_o2_monthly_clamps_the_day_to_28() {
        val s = setPattern(sched("daily", listOf(slot("08:00"))), "monthly", "2026-09-30")
        assertEquals(28, s.month_day)
        assertEquals("2026-09-30", s.anchor_date)
        assertEquals(1, s.every)
    }

    @Test
    fun editor_o3_cycle_defaults_to_21_on_7_off() {
        val s = setPattern(sched("daily", listOf(slot("08:00"))), "cycle", "2026-09-10")
        assertEquals(21, s.cycle_on)
        assertEquals(7, s.cycle_off)
        assertEquals("2026-09-10", s.anchor_date)
        // Fields irrelevant to the new pattern are reset.
        val interval = setPattern(s, "interval", "2026-09-12")
        assertNull(interval.cycle_on)
        assertNull(interval.cycle_off)
        assertEquals(2, interval.every)
        assertEquals("2026-09-12", interval.anchor_date)
        val tuesdays = sched("weekdays", listOf(slot("08:00")), weekdays = listOf(1))
        assertEquals(emptyList<Int>(), setPattern(tuesdays, "daily", "2026-09-12").weekdays)
    }

    @Test
    fun editor_o4_as_needed_then_daily_gets_a_default_time() {
        val prn = setPattern(sched("daily", listOf(slot("08:00"), slot("20:00")), remind = true), "as_needed", "2026-09-10")
        assertEquals(emptyList<DoseSlotDto>(), prn.slots)
        assertFalse(prn.remind)
        assertEquals(listOf(slot("08:00")), setPattern(prn, "daily", "2026-09-10").slots)
    }

    @Test
    fun editor_o5_add_slot_picks_the_next_free_hour() {
        assertEquals("21:00", addSlot(sched("daily", listOf(slot("08:00"), slot("20:00")))).slots.last().time)
        assertEquals("00:00", addSlot(sched("daily", listOf(slot("23:00")))).slots.last().time)
        val untimed = addSlot(sched("daily", listOf(slot())))
        assertEquals(listOf(null, "08:00"), untimed.slots.map { it.time })
        assertNull(untimed.slots.last().label)
        val full = sched("daily", hours(8, 19))
        assertEquals(full, addSlot(full)) // no-op at MAX_SLOTS
    }

    // The old rule "a customised time is kept" no longer holds: a chosen label always brings its time.
    @Test
    fun editor_set_slot_label_always_brings_the_label_time() {
        assertEquals(
            slot("18:30", "with_dinner"),
            setSlotLabel(sched("daily", listOf(slot())), 0, "with_dinner").slots[0],
        )
        assertEquals(
            slot("12:30", "with_lunch"),
            setSlotLabel(sched("daily", listOf(slot("08:00", "with_breakfast"))), 0, "with_lunch").slots[0],
        )
        assertEquals(
            slot("12:30", "with_lunch"),
            setSlotLabel(sched("daily", listOf(slot("09:15", "with_breakfast"))), 0, "with_lunch").slots[0],
        )
        // Clearing the label never changes the time.
        assertEquals(
            slot("12:30", null),
            setSlotLabel(sched("daily", listOf(slot("12:30", "with_lunch"))), 0, null).slots[0],
        )
    }

    @Test
    fun editor_o7_schedule_problem_messages() {
        val eight = listOf(slot("08:00"))
        assertEquals("Pick at least one day.", scheduleProblem(sched("weekdays", eight)))
        assertEquals(
            "Each time can only be used once.",
            scheduleProblem(sched("daily", listOf(slot("08:00"), slot("08:00")))),
        )
        assertEquals(
            "Add a time to every dose to get reminders.",
            scheduleProblem(sched("daily", listOf(slot("08:00"), slot()), remind = true)),
        )
        assertEquals("Repeat every 2 to 366 days.", scheduleProblem(sched("interval", eight, every = 1)))
        assertEquals("Repeat every 2 to 366 days.", scheduleProblem(sched("interval", eight, every = 367)))
        assertEquals(
            "Repeat every 1 to 52 weeks.",
            scheduleProblem(sched("weekdays", eight, every = 53, weekdays = listOf(0))),
        )
        assertEquals("Pick a day from 1 to 28.", scheduleProblem(sched("monthly", eight, monthDay = 29)))
        assertEquals("Pick a day from 1 to 28.", scheduleProblem(sched("monthly", eight)))
        assertEquals(
            "Repeat every 1 to 12 months.",
            scheduleProblem(sched("monthly", eight, every = 13, monthDay = 1)),
        )
        assertEquals(
            "Use 1 to 90 days on and off.",
            scheduleProblem(sched("cycle", eight, cycleOn = 91, cycleOff = 7)),
        )
        assertEquals("Use 1 to 90 days on and off.", scheduleProblem(sched("cycle", eight, cycleOn = 21)))
        assertEquals(
            "Too many reminders for this cycle — use fewer times or turn reminders off.",
            scheduleProblem(sched("cycle", hours(8, 12), cycleOn = 90, cycleOff = 7, remind = true)), // 450 > 400
        )
        assertNull(scheduleProblem(sched("cycle", hours(8, 12), cycleOn = 80, cycleOff = 7, remind = true))) // 400
        assertEquals("Add at least one time.", scheduleProblem(sched("daily")))
        assertNull(scheduleProblem(doseFixtures[0].schedule))
        assertNull(scheduleProblem(sched("as_needed")))
    }

    @Test
    fun editor_remove_slot_refuses_the_last_one() {
        val one = sched("daily", listOf(slot("08:00")))
        assertEquals(one, removeSlot(one, 0))
        assertEquals(
            listOf(slot("20:00")),
            removeSlot(sched("daily", listOf(slot("08:00"), slot("20:00"))), 0).slots,
        )
    }

    @Test
    fun editor_toggle_weekday_keeps_days_sorted_and_unique() {
        var s = sched("weekdays", listOf(slot("08:00")), weekdays = listOf(3))
        s = toggleWeekday(toggleWeekday(s, 4), 0)
        assertEquals(listOf(0, 3, 4), s.weekdays)
        assertEquals(listOf(0, 4), toggleWeekday(s, 3).weekdays)
    }

    @Test
    fun editor_set_remind_fills_untimed_slots() {
        val on = setRemind(sched("daily", listOf(slot("08:00"), slot(null, "bedtime"), slot())), true)
        assertTrue(on.remind)
        // bedtime takes its label default; the unlabelled slot the next free hour from 08:00.
        assertEquals(listOf("08:00", "22:00", "09:00"), on.slots.map { it.time })
        val off = setRemind(on, false)
        assertFalse(off.remind)
        assertEquals(on.slots, off.slots)
    }

    // The silent collision shift is gone (web/iOS carry the same rule).
    @Test
    fun editor_set_remind_keeps_a_taken_label_default_as_a_visible_duplicate() {
        fun times(vararg slots: DoseSlotDto) = setRemind(sched("daily", slots.toList()), true).slots.map { it.time }
        assertEquals(listOf("22:00", "22:00"), times(slot("22:00"), slot(null, "bedtime")))
        assertEquals(listOf("22:00", "22:00"), times(slot(null, "bedtime"), slot(null, "bedtime")))
        // A free default is used as it is; an unlabelled slot still takes a free hour.
        assertEquals(listOf("08:00", "09:00"), times(slot(null, "with_breakfast"), slot()))
        val filled = setRemind(sched("daily", listOf(slot("08:00"), slot(null, "bedtime"))), true)
        assertEquals(listOf("08:00", "22:00"), filled.slots.map { it.time })
        assertNull(scheduleProblem(filled))
        val collided = setRemind(sched("daily", listOf(slot("22:00"), slot(null, "bedtime"))), true)
        assertEquals("Each time can only be used once.", scheduleProblem(collided))
    }

    // Byte-identical TIMING_VECTORS in tests/test_dose_schedule.py, doseSchedule.test.ts, TwinLogicTests.swift.
    @Test fun timingSharedVectors() {
        val vectors = com.google.gson.JsonParser.parseString("""[
{"id":"T1","slots":[{"time":"08:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T2","slots":[{"time":"09:15","label":"with_breakfast"}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T3","slots":[{"time":"22:00","label":"bedtime"}],"remind":false,"op":"label","index":0,"value":null,"expected":{"slots":[{"time":"22:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4","slots":[{"time":"21:00","label":"night"}],"remind":false,"op":"time","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Check timing: ‘At night’ is saved with 08:00.","announcement":null}},
{"id":"T4-time-only","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4-label-time","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T5","slots":[{"time":"08:00","label":null},{"time":"21:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"21:00","label":null}],"remind":false,"conflicts":[],"problem":"Each time can only be used once.","announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T5-precedence","slots":[{"time":"08:00","label":"night"},{"time":"09:00","label":null}],"remind":false,"op":"time","index":1,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"},{"time":"08:00","label":null}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T8","slots":[{"time":null,"label":"with_breakfast"},{"time":null,"label":"with_breakfast"}],"remind":false,"op":"remind","index":0,"value":true,"expected":{"slots":[{"time":"08:00","label":"with_breakfast"},{"time":"08:00","label":"with_breakfast"}],"remind":true,"conflicts":[],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T9-use-default","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T9-keep-time","slots":[{"time":"08:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"U1","slots":[{"time":"21:00","label":"dawn"}],"remind":false,"op":"time","index":0,"value":"21:00","expected":{"slots":[{"time":"21:00","label":"dawn"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"R1","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":0}},
{"id":"R2","slots":[{"time":"12:00","label":null},{"time":"08:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":1}},
{"id":"R3","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"09:00","expected":{"target":null}},
{"id":"R4","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":2,"value":"08:00","expected":{"target":null}}
]""").asJsonArray
        fun str(e: com.google.gson.JsonElement?): String? = e?.takeUnless { it.isJsonNull }?.asString
        fun slots(a: com.google.gson.JsonArray) = a.map { val o = it.asJsonObject; slot(str(o["time"]), str(o["label"])) }
        for (raw in vectors) {
            val v = raw.asJsonObject
            val id = v["id"].asString
            val s = sched("daily", slots(v["slots"].asJsonArray), remind = v["remind"].asBoolean)
            val index = v["index"].asInt
            val expected = v["expected"].asJsonObject
            if (v["op"].asString == "target") {
                val want = expected["target"].takeUnless { it.isJsonNull }?.asInt
                assertEquals(id, want, refusalSlotIndex(s.slots, index, v["value"].asString))
                continue
            }
            val after = when (v["op"].asString) {
                "label" -> setSlotLabel(s, index, str(v["value"]))
                "time" -> setSlotTime(s, index, str(v["value"]))
                "remind" -> setRemind(s, v["value"].asBoolean)
                "time_only" -> timingUseTimeOnly(s, index, v["value"].asString)
                else -> timingUseLabelTime(s, index, v["value"].asString)
            }
            assertEquals(id, slots(expected["slots"].asJsonArray), after.slots)
            assertEquals(id, expected["remind"].asBoolean, after.remind)
            val conflicts = expected["conflicts"].asJsonArray.map {
                val o = it.asJsonObject
                TimingConflict(o["slot_index"].asInt, o["label"].asString, o["time"].asString, o["default_time"].asString)
            }
            assertEquals(id, conflicts, timingConflicts(after))
            assertEquals(id, str(expected["problem"]), scheduleProblem(after))
            val announcement = if (v["op"].asString == "label") str(v["value"])?.let(::labelTimeAnnouncement) else null
            assertEquals(id, str(expected["announcement"]), announcement)
        }
    }

    // Byte-identical AVAILABILITY_VECTORS in tests/test_dose_schedule.py, doseSchedule.test.ts, TwinLogicTests.swift.
    @Test fun availabilitySharedVectors() {
        val vectors = com.google.gson.JsonParser.parseString("""[
{"id":"H1-1","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H1-2","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":2}},
{"id":"H1-3","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"14:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":3}},
{"id":"H2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":1,"expected":1}},
{"id":"H2-day15","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-21","window_start":"2026-08-23","expected":{"status":"available"},"window":{"days":15,"expected":3}},
{"id":"H3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-08","ended_on":null,"as_of":"2026-09-08","window_start":"2026-08-10","expected":{"status":"waiting","minimum_days":21,"available_on":"2026-09-29"},"window":{"days":1,"expected":0}},
{"id":"H4-monthly","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H4-yearly","schedule":{"pattern":"monthly","every":12,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H5-unknown-start","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":null,"ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"start_unknown"},"window":{"days":0,"expected":0}},
{"id":"H5-prn","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":null,"window":{"days":1,"expected":0}},
{"id":"H5-course","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H6-archive","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2024-01-01","expected":{"status":"available"},"window":{"days":1004,"expected":33}},
{"id":"H6-live","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2026-09-01","expected":{"status":"too_sparse"},"window":{"days":30,"expected":1}},
{"id":"H7","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-14","window_start":"2026-09-07","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":8,"expected":2}},
{"id":"H8-start-after-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-20","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-20","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}},
{"id":"H10-window-slides","schedule":{"pattern":"cycle","every":1,"weekdays":[],"month_day":null,"cycle_on":2,"cycle_off":27,"anchor_date":"2026-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"as_of":"2026-01-10","window_start":"2025-12-12","expected":{"status":"too_sparse"},"window":{"days":10,"expected":2}},
{"id":"H11-course-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-09","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H9-start-beyond-400","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2028-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}}
]""").asJsonArray
        val gson = com.google.gson.Gson()
        fun str(e: com.google.gson.JsonElement?): String? = e?.takeUnless { it.isJsonNull }?.asString
        for (raw in vectors) {
            val v = raw.asJsonObject
            val id = v["id"].asString
            val schedule = gson.fromJson(v["schedule"], DoseScheduleDto::class.java)
            val started = str(v["started_on"]); val ended = str(v["ended_on"])
            val asOf = v["as_of"].asString; val ws = str(v["window_start"])
            val expected = v["expected"].takeUnless { it.isJsonNull }?.let { gson.fromJson(it, AdherenceAvailabilityOut::class.java) }
            assertEquals(id, expected, adherenceAvailability(schedule, started, ended, asOf, ws))
            val window = v["window"].asJsonObject
            assertEquals(id, HistoryWindow(window["days"].asInt, window["expected"].asInt), historyWindow(schedule, started, ended, ws, asOf))
        }
    }

    @Test fun treatment_cycles_pointer_keeps_the_wording_shared_with_web_and_ios() {
        assertEquals(
            "On a repeating course of chemo, biologics or infusions? Track it in Treatment cycles.",
            com.dossiermd.ui.TREATMENT_CYCLES_POINTER,
        )
    }

    @Test fun adherenceHistoryCopyIsExact() {
        assertEquals("Not enough history yet — adherence appears after 15 days",
            ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut("waiting", 15, "2026-09-21")))
        assertEquals("Not enough history yet — fewer than 3 doses are expected in this scoring period.",
            ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut("too_sparse")))
        assertEquals("Add a start date to show adherence.", ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut("start_unknown")))
        assertNull(ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut("available")))
        assertNull(ADHERENCE_NO_HISTORY(null))
        assertEquals("Not enough history at export — this archive covers 8 days and 2 expected doses.",
            ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut("waiting", 15, "2026-09-21"), HistoryWindow(8, 2)))
        assertEquals("Building history", ADHERENCE_BUILDING)
        assertEquals(listOf(3, 3), listOf(AVAILABILITY_MIN_ACTIVE_DAYS, AVAILABILITY_MIN_EXPECTED_DOSES))
    }

    // A cached response without the field is worked out on the schedule's OWN day.
    @Test fun historyFallbackUsesTheSchedulesOwnZoneDay() {
        val daily = com.dossiermd.data.SupplementOut(
            id = "s", member_id = "m", name = "N", frequency = "daily", started_on = "2026-09-07",
            schedule = DoseScheduleDto(pattern = "daily", anchor_date = "2026-09-07",
                slots = listOf(com.dossiermd.data.DoseSlotDto("08:00")), tz = "Europe/London"),
        )
        val at = java.time.Instant.parse("2026-09-08T23:30:00Z") // already 09-09 in London
        assertNull(com.dossiermd.ui.regimenHistoryMessage(daily, "2026-09-08", at))
        assertEquals("Not enough history yet — adherence appears after 3 days",
            com.dossiermd.ui.regimenHistoryMessage(daily.copy(schedule = daily.schedule!!.copy(tz = null)), "2026-09-08", at))
    }

    @Test fun supplementOutDecodesAvailabilityAndOldCaches() {
        val gson = com.google.gson.Gson()
        val old = gson.fromJson("""{"id":"s","member_id":"m","name":"N","adherence_30d":null}""", com.dossiermd.data.SupplementOut::class.java)
        assertNull(old.adherence_availability)
        val fresh = gson.fromJson(
            """{"id":"s","member_id":"m","name":"N","adherence_availability":{"status":"waiting","minimum_days":15,"available_on":"2026-09-21"}}""",
            com.dossiermd.data.SupplementOut::class.java,
        )
        assertEquals(AdherenceAvailabilityOut("waiting", 15, "2026-09-21"), fresh.adherence_availability)
    }

    // A refusal stays pending only while it still names a slot of the draft.
    @Test fun pendingRefusalReleasesOnceTheDraftNoLongerMapsIt() {
        val refusal = ScheduleTimingRefusal("schedule_label_time_conflict", "m", 0, "night", "08:00", "21:00")
        val draft = sched("daily", listOf(slot("08:00"), slot("12:00")))
        assertEquals(refusal, pendingRefusal(refusal, draft))
        assertNull(pendingRefusal(refusal, setSlotTime(draft, 0, "07:00"))) // hand-edited Time 1
        assertNull(pendingRefusal(refusal, removeSlot(draft, 0)))
        assertNull(pendingRefusal(refusal, setPattern(draft, "as_needed", "2026-09-07")))
        assertNull(pendingRefusal(null, draft))
    }

    @Test fun timingRefusalDecodesOnlyTheTypedDetail() {
        val wire = """{"detail":{"code":"schedule_label_time_conflict","message":"Check timing: ‘At night’ is saved with 08:00.","slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}}"""
        assertEquals(
            ScheduleTimingRefusal("schedule_label_time_conflict", "Check timing: ‘At night’ is saved with 08:00.", 0, "night", "08:00", "21:00"),
            scheduleTimingRefusalFromBody(wire),
        )
        assertNull(scheduleTimingRefusalFromBody(wire.replace("schedule_label_time_conflict", "regimen_class_invalid")))
        assertNull(scheduleTimingRefusalFromBody(wire.replace("\"slot_index\":0", "\"slot_index\":\"0\"")))
        assertNull(scheduleTimingRefusalFromBody(wire.replace("\"label\":\"night\"", "\"label\":\"dawn\"")))
        assertNull(scheduleTimingRefusalFromBody("""{"detail":"Check timing"}"""))
        assertNull(scheduleTimingRefusalFromBody("<html>"))
        assertEquals("Use 21:00", timingUseDefaultChoice("21:00"))
        assertEquals("Keep 08:00 without a label", timingKeepTimeChoice("08:00"))
        assertEquals(listOf("Use time only", "Keep label time"), listOf(TIMING_USE_TIME_ONLY, TIMING_KEEP_LABEL_TIME))
    }

    @Test
    fun editor_apply_preset_and_set_slot_time() {
        val s = applyPreset(sched("daily", listOf(slot("07:00")), remind = true), "twice")
        assertEquals(listOf("08:00", "20:00"), s.slots.map { it.time })
        assertTrue(s.remind) // remind unchanged
        assertEquals("09:30", setSlotTime(s, 1, "09:30").slots[1].time)
        assertNull(setSlotTime(s, 0, null).slots[0].time)
    }

    @Test
    fun normalize_for_save_orders_slots_and_resets_irrelevant_fields() {
        val s = normalizeForSave(
            DoseScheduleDto(
                pattern = "weekdays",
                weekdays = listOf(4, 0, 4),
                month_day = 3,
                cycle_on = 2,
                cycle_off = 2,
                slots = listOf(slot(null, "bedtime"), slot("20:00"), slot("08:00")),
                remind = true,
            ),
            "Europe/London",
        )
        assertEquals(listOf(0, 4), s.weekdays)
        assertEquals(listOf("08:00", "20:00", null), s.slots.map { it.time }) // timed ascending, untimed after
        assertNull(s.month_day)
        assertNull(s.cycle_on)
        assertNull(s.cycle_off)
        assertEquals("Europe/London", s.tz)

        val daily = normalizeForSave(
            DoseScheduleDto(pattern = "daily", every = 5, weekdays = listOf(1), slots = listOf(slot("08:00"))),
            null,
        )
        assertEquals(1, daily.every)
        assertEquals(emptyList<Int>(), daily.weekdays)

        val prn = normalizeForSave(
            DoseScheduleDto(pattern = "as_needed", slots = listOf(slot("08:00")), remind = true),
            "UTC",
        )
        assertEquals(emptyList<DoseSlotDto>(), prn.slots)
        assertFalse(prn.remind)
    }

    @Test
    fun schedule_of_falls_back_to_the_legacy_frequency() {
        // A snapshot or server from before the schedule field: derive it from frequency.
        val weekly = scheduleOf(lisinopril(frequency = "weekly", startedOn = "2026-09-10"), "2026-09-26")
        assertEquals("weekdays", weekly.pattern)
        assertEquals(listOf(3), weekly.weekdays)

        val noStart = lisinopril(frequency = "twice_daily", startedOn = null)
            .copy(reminder_times = listOf("09:00", "21:00"))
        val twice = scheduleOf(noStart, "2026-09-26")
        assertEquals("daily", twice.pattern)
        assertEquals(listOf("09:00", "21:00"), twice.slots.map { it.time })
        assertEquals("2026-09-26", twice.anchor_date)

        val stored = sched("interval", listOf(slot("08:00")), every = 3)
        assertEquals(stored, scheduleOf(lisinopril(schedule = stored), "2026-09-26"))

        // A stored schedule without an anchor is anchored on the start date, else today — the
        // server's with_anchor rule, so the phase never floats with the day being asked about.
        val unanchored = stored.copy(anchor_date = null)
        assertEquals("2026-01-10", scheduleOf(lisinopril(schedule = unanchored), "2026-09-26").anchor_date)
        assertEquals(
            "2026-09-26",
            scheduleOf(lisinopril(schedule = unanchored, startedOn = null), "2026-09-26").anchor_date,
        )
        // The legacy derivation anchors on the date part only.
        assertEquals("2026-09-10", legacySchedule("weekly", "2026-09-10T08:00:00Z", emptyList()).anchor_date)
    }

    @Test
    fun is_due_today_is_decided_by_the_schedule_never_the_servers_due_today() {
        // `due_today` was the server process's date (UTC), and an offline snapshot's
        // is the day it was cached — a zoneless schedule is read on the caller's own day.
        val daily = lisinopril(schedule = sched("daily", listOf(slot("08:00"))))
        assertTrue(isDueToday(daily, "2026-09-08"))
        assertTrue(isDueToday(daily.copy(due_today = false), "2026-09-08"))

        val monOnly = lisinopril(schedule = sched("weekdays", listOf(slot("08:00")), weekdays = listOf(0)))
        assertFalse(isDueToday(monOnly, "2026-09-08")) // a Tuesday
        assertTrue(isDueToday(monOnly, "2026-09-14")) // a Monday
        assertFalse(isDueToday(monOnly.copy(due_today = true), "2026-09-08"))

        assertFalse(isDueToday(lisinopril(frequency = "as_needed"), "2026-09-08"))
    }

    @Test
    fun is_due_today_reads_a_zoned_schedule_on_its_own_local_day() {
        // Pinned identically in web doseSchedule.test.ts and iOS TwinLogicTests.swift: the "Not
        // due today" chip must agree with the timed reminder, which fires on the schedule's
        // local day.
        val monInAuckland = lisinopril(
            schedule = sched("weekdays", listOf(slot("08:00")), weekdays = listOf(0)).copy(tz = "Pacific/Auckland"),
        )
        // Sunday 20:00 UTC is already Monday 09:00 in Auckland: due, whatever the viewer's day
        // (Sunday on a UTC phone) or a stale `due_today: false` says.
        val sundayUtc = java.time.Instant.parse("2026-09-27T20:00:00Z")
        assertTrue(isDueToday(monInAuckland.copy(due_today = false), "2026-09-27", sundayUtc))
        // Monday 12:00 UTC is Tuesday 01:00 in Auckland: not due, though the viewer's day is Monday.
        val mondayUtc = java.time.Instant.parse("2026-09-28T12:00:00Z")
        assertFalse(isDueToday(monInAuckland.copy(due_today = true), "2026-09-28", mondayUtc))
    }

    @Test
    fun today_in_is_the_calendar_day_in_the_zone() {
        val at = java.time.Instant.parse("2026-09-27T20:00:00Z")
        assertEquals("2026-09-28", todayIn("Pacific/Auckland", at))
        assertEquals("2026-09-27", todayIn("UTC", at))
        assertEquals("2026-09-26", todayIn("America/Los_Angeles", java.time.Instant.parse("2026-09-27T04:05:00Z")))
        // A zone this device doesn't know reads as UTC, like the server's `local_today`.
        assertEquals("2026-09-27", todayIn("Not/AZone", at))
    }

    @Test
    fun an_edit_keeps_the_schedules_own_zone_and_the_editor_names_it() {
        // Saving an edit never re-stamps a stored zone with the editor's (the item
        // may be someone else's, in their zone); only a zoneless schedule takes the editor's.
        val sydney = sched("daily", listOf(slot("18:00")), remind = true).copy(tz = "Australia/Sydney")
        assertEquals("Australia/Sydney", scheduleZone(sydney, own = "Europe/London"))
        assertEquals("Europe/London", scheduleZone(sydney.copy(tz = null), own = "Europe/London"))
        assertEquals(
            "Australia/Sydney",
            normalizeForSave(sydney, scheduleZone(sydney, own = "Europe/London")).tz,
        )
        // The helper line under "Remind me at these times" — web DoseScheduleEditor's words.
        assertEquals("Times are in Australia/Sydney", scheduleZoneLine(sydney, own = "Europe/London"))
        assertEquals("Uses your time zone: Australia/Sydney", scheduleZoneLine(sydney, own = "Australia/Sydney"))
        assertEquals("Uses your time zone: Europe/London", scheduleZoneLine(sydney.copy(tz = null), own = "Europe/London"))
    }

    // --- widget Meds slices (port twin: ios/DossierMD/Data/WidgetRefresh.swift medsSlices) ---

    @Test
    fun widget_private_regimen_names_are_neutral() {
        val medication = lisinopril(id = "m", name = "SECRET-HRT")
            .copy(kind = "medication", exclude_from_processing = true, dose = 7.5, dose_unit = "mg", notes = "Zinnia private reason")
        val supplement = lisinopril(id = "s", name = "SECRET-SUPPLEMENT")
            .copy(kind = "supplement", exclude_from_processing = true, dose = 7.5, dose_unit = "mg", notes = "Zinnia private reason")
        val public = lisinopril(id = "p", name = "Vitamin D3")
        val slices = medsSlices(listOf(medication, supplement, public), "2026-09-07")
        val rows = slices.meds.associateBy { it.id }
        val serialized = com.dossiermd.widget.WidgetSnapshot(meds = slices.meds, doses = slices.doses).toJson()
        for (sentinel in listOf("SECRET-HRT", "SECRET-SUPPLEMENT", "7.5", "Zinnia private reason")) {
            assertFalse(serialized.contains(sentinel))
        }
        assertTrue(serialized.contains("Medication reminder"))
        assertTrue(serialized.contains("Supplement reminder"))
        assertTrue(serialized.contains("Vitamin D3"))
        assertEquals(com.dossiermd.widget.WidgetMode.LOCKED,
            com.dossiermd.widget.widgetMode(true, true, true, true, lockDueAtMs = 1_000L, nowMs = 2_000L))
        assertEquals(com.dossiermd.widget.WidgetMode.REDACTED,
            com.dossiermd.widget.widgetMode(false, true, true, false))
        assertEquals("Medication reminder", rows["m"]?.name)
        assertEquals("Supplement reminder", rows["s"]?.name)
        assertEquals("Vitamin D3", rows["p"]?.name)
    }

    @Test
    fun widget_counts_and_lists_only_what_is_due_today() {
        val tuesday = "2026-09-08"
        val daily = lisinopril(id = "d", name = "Daily", schedule = sched("daily", listOf(slot("08:00"), slot("20:00"))))
            .copy(target_per_day = 2, doses_today = 1)
        val mondays = sched("weekdays", listOf(slot("09:00")), weekdays = listOf(0))
        val monOnly = lisinopril(id = "m", name = "Monday", schedule = mondays).copy(target_per_day = 1)
        val prn = lisinopril(id = "p", name = "Prn", frequency = "as_needed")

        val r = medsSlices(listOf(daily, monOnly, prn), tuesday, com.dossiermd.ui.resolveFormatContext(
            com.dossiermd.ui.AccountFormatPreferences(country = "GB", timezone = "UTC"), com.dossiermd.ui.DisplayRuntime("en-US", "UTC")))
        // The Monday-only item is neither owed nor listed on a Tuesday.
        assertEquals(DosesSnap(taken = 1, target = 2), r.doses)
        assertEquals(listOf("d", "p"), r.meds.map { it.id })
        // The row's time is the first timed dose slot; an as-needed item has none.
        assertEquals(listOf("08:00", ""), r.meds.map { it.time })
        // Each row carries its own progress, which a widget tap counts its dose into when the
        // rebuild that would confirm it doesn't land (`withDoseLogged`): today's count and the
        // per-day target (none for as-needed, so the tally never moves for it).
        assertEquals(listOf(1, 0), r.meds.map { it.dosesToday })
        assertEquals(listOf(2, null), r.meds.map { it.perDay })

        // On a Monday it counts and lists — from the schedule, never a stale server `due_today`
        // (a snapshot's flag is the day it was cached).
        val monday = medsSlices(listOf(daily, monOnly), "2026-09-14")
        assertEquals(DosesSnap(taken = 1, target = 3), monday.doses)
        assertEquals(listOf("d", "m"), monday.meds.map { it.id })
        assertEquals(
            DosesSnap(taken = 1, target = 3),
            medsSlices(listOf(daily, monOnly.copy(due_today = false)), "2026-09-14").doses,
        )
        assertNull(medsSlices(listOf(prn), tuesday).doses)
    }

    // --- File-import format registry (backend twin: app/services/health_import.py IMPORTERS;
    // web: FORMATS in web/src/pages/ImportDataPage.tsx - same seven keys, its own display
    // order; iOS twin: IMPORT_FORMATS in ios/DossierMD/Screens/ImportSection.swift)

    /** Walks up from the JVM working directory (Gradle runs `:app` unit tests with it set to
     *  the `android/app` module dir, not the repo root) looking for `app/services/health_import.py`,
     *  bounded so a missing file fails loudly instead of walking forever. */
    // --- Email in — inbox twin (web: web/src/lib/inbox.ts; iOS: UI/Inbox.swift). Vectors = the canonical table,
    // identical in web inbox.test.ts and iOS TwinLogicTests.swift.

    @Test
    fun inbox_untitled_proposal_falls_back_to_clinician() {
        // TWIN: web inbox.test.ts ↔ iOS TwinLogicTests.swift.
        for ((title, clinician, expected) in listOf(
            Triple(null, "Fixture clinician", "Fixture clinician"),
            Triple("", "Fixture clinician", ""),
            Triple("Fixture title", "Fixture clinician", "Fixture title"),
            Triple(null, null, ""),
        )) {
            val p = com.dossiermd.data.InboxProposalOut(proposal_id = "p1", kind = "new",
                date = "2026-10-14", title = title, clinician = clinician)
            assertEquals(expected, com.dossiermd.ui.draftFor(p, "m1", null).title)
        }
    }

    @Test
    fun inbox_deletes_in_days_rounds_up_and_floors_at_zero() {
        val now = 1_790_000_000_000L
        val day = 86_400_000L
        assertEquals(0, deletesInDays(now - 5000, now))
        assertEquals(0, deletesInDays(now - 1, now))
        assertEquals(0, deletesInDays(now, now))
        assertEquals(1, deletesInDays(now + 1, now))
        assertEquals(1, deletesInDays(now + day, now))
        assertEquals(2, deletesInDays(now + day + 1, now))
        assertEquals(30, deletesInDays(now + 30 * day, now))
        assertEquals("Deletes today", deletesInLabel(-3))
        assertEquals("Deletes today", deletesInLabel(0))
        assertEquals("Deletes tomorrow", deletesInLabel(1))
        assertEquals("Deletes in 2 days", deletesInLabel(2))
        assertEquals("Deletes in 30 days", deletesInLabel(30))
    }

    @Test
    fun inbox_sections_order_and_headings() {
        assertEquals(listOf("ready", "held", "failed", "paused", "processing"), SECTION_ORDER)
        val sections = listOf(
            "ready" to "ready", "held" to "held", "failed" to "failed", "policy_paused" to "paused", "received" to "processing",
            "processing" to "processing", "filed" to "processing", "weird" to "processing",
        )
        for ((status, section) in sections) assertEquals(status, section, inboxSection(status))
        assertEquals("Ready to file", sectionLabel("ready"))
        assertEquals("From an unknown sender", sectionLabel("held"))
        assertEquals("Couldn't read", sectionLabel("failed"))
        assertEquals("Processing paused", sectionLabel("paused"))
        assertEquals("Reading…", sectionLabel("processing"))
        assertEquals("weird", sectionLabel("weird"))
    }

    @Test
    fun inbox_labels_match_the_canonical_table() {
        assertEquals("A private item doesn't add appointments to the calendar. Add one yourself if you need it.", PRIVATE_PROPOSALS_NOTE)
        assertNull(labHintLabel(-2))
        assertNull(labHintLabel(0))
        assertEquals("About 1 lab value found", labHintLabel(1))
        assertEquals("About 6 lab values found", labHintLabel(6))
        assertEquals("Logo or signature image", dropReasonLabel("logo"))
        assertEquals("Tracking image", dropReasonLabel("tracking_pixel"))
        assertEquals("Email signature file", dropReasonLabel("signature"))
        assertEquals("Contact card", dropReasonLabel("vcard"))
        assertEquals("Too many attachments", dropReasonLabel("too_many_parts"))
        assertEquals("Blocked by the virus check", dropReasonLabel("infected"))
        assertEquals("Blocked: this file type can run code", dropReasonLabel("blocked_type"))
        assertEquals("Blocked: it may contain files that run code", dropReasonLabel("blocked_container"))
        assertEquals("Couldn't be checked for viruses", dropReasonLabel("unscanned"))
        assertEquals("This server doesn't check attachments for viruses. Only open files you were expecting.", ATTACHMENTS_UNSCANNED_NOTE)
        assertEquals("Left out", dropReasonLabel(null))
        assertEquals("weird", dropReasonLabel("weird"))
        assertEquals("constructor", dropReasonLabel("constructor"))
        assertEquals("New appointment", proposalKindLabel("new"))
        assertEquals("Changed appointment", proposalKindLabel("reschedule"))
        assertEquals("Cancelled appointment", proposalKindLabel("cancel"))
        assertEquals("weird", proposalKindLabel("weird"))
        assertNull(homeInboxLine(0))
        assertEquals("1 forwarded email to file", homeInboxLine(1))
        assertEquals("3 forwarded emails to file", homeInboxLine(3))
        assertEquals("1 waiting", waitingLabel(1))
        assertEquals("4 waiting", waitingLabel(4))
        assertEquals("Your results", inboxItemTitle("Your results", "clinic@example.com"))
        assertEquals("clinic@example.com", inboxItemTitle("", "clinic@example.com"))
        assertEquals("Forwarded email", inboxItemTitle("  ", null))
        assertEquals("Forwarded email", inboxItemTitle(null, null))
        assertEquals("A forwarded email is ready to file", inboxNotificationTitle("inbox"))
        assertEquals("An email from an unknown sender is waiting", inboxNotificationTitle("inbox_held"))
        assertNull(inboxNotificationTitle("support"))
        assertEquals("Added from Inbox", trustedSenderChip("accepted", true))
        assertEquals("Added from Inbox", trustedSenderChip("accepted", false))
        assertEquals("Confirmed", trustedSenderChip("own", true))
        assertEquals("Pending", trustedSenderChip("own", false))
    }

    @Test
    fun inbox_trust_note_matches_the_canonical_table() {
        val unknown = "From an unknown sender. We haven't opened it."
        val thisSender = "We couldn't confirm this came from this sender. Only accept it if you expected it."
        assertEquals(unknown, trustNote("unknown", "x@example.com"))
        assertEquals(unknown, trustNote("unknown", null))
        assertEquals(
            "We couldn't confirm this came from maya@example.com. Only accept it if you expected it.",
            trustNote("unverified", "maya@example.com"),
        )
        assertEquals(thisSender, trustNote("unverified", null))
        assertEquals(thisSender, trustNote("unverified", ""))
        assertNull(trustNote("trusted", "a@example.com"))
        assertNull(trustNote(null, null))
    }

    @Test
    fun inbox_proposal_zone_note_matches_r48() {
        // web lib/inbox.ts ↔ Android ui/Inbox.kt ↔ iOS UI/Inbox.swift.
        val zones = listOf(
            Triple("America/New_York", "Europe/London", "New York time"),
            Triple("Europe/London", "Europe/London", null),
            Triple(null, "Europe/London", null),
            Triple("America/Argentina/Buenos_Aires", "Europe/Berlin", "Buenos Aires time"),
            Triple("Europe/London", null, null),
        )
        for ((tz, accountTz, note) in zones) assertEquals(note, proposalZoneNote(tz, accountTz))
    }

    @Test
    fun inbox_proposal_zone_note_suppresses_blank_zones() {
        for (blank in listOf("", " \t\r\n")) {
            assertNull(proposalZoneNote(blank, "Europe/London"))
            assertNull(proposalZoneNote("Europe/London", blank))
        }
    }

    @Test
    fun inbox_discard_includes_received_and_processing_and_requires_write_access() {
        for (status in listOf("received", "processing", "policy_paused", "ready", "held", "failed")) {
            assertTrue(status, com.dossiermd.ui.canDiscardInboxItem(status, true))
            assertFalse(status, com.dossiermd.ui.canDiscardInboxItem(status, false))
        }
        for (status in listOf(null, "filed", "discarded", "expired", "unknown")) {
            assertFalse(com.dossiermd.ui.canDiscardInboxItem(status, true))
        }
    }

    @Test
    fun inbox_attention_count_and_proposal_actions_match_the_canonical_table() {
        assertEquals(10, inboxAttentionCount(InboxCountsOut(ready = 1, held = 2, failed = 3, processing = 9, paused = 4)))
        assertEquals(4, inboxAttentionCount(InboxCountsOut(ready = 2, held = 1, failed = 1, processing = 5)))
        assertEquals(0, inboxAttentionCount(InboxCountsOut(ready = 0, held = 0, failed = 0, processing = 3)))
        assertEquals(0, inboxAttentionCount(null))
        // (kind, matched) → actions, default
        val actions = listOf(
            Triple("new", false, listOf("add", "skip")),
            Triple("new", true, listOf("add", "skip")),
            Triple("reschedule", true, listOf("update", "add", "skip")),
            Triple("reschedule", false, listOf("add", "skip")),
            Triple("cancel", true, listOf("cancel", "skip")),
            Triple("cancel", false, listOf("skip")),
            Triple("weird", false, listOf("add", "skip")),
        )
        for ((kind, matched, expected) in actions) {
            assertEquals("$kind/$matched", expected, proposalActions(kind, matched))
            assertEquals("$kind/$matched", expected.first(), defaultProposalAction(kind, matched))
        }
        assertEquals("Add to calendar", proposalActionLabel("add", "new", false))
        assertEquals("Add as new", proposalActionLabel("add", "reschedule", true))
        assertEquals("Add to calendar", proposalActionLabel("add", "reschedule", false))
        assertEquals("Update this event", proposalActionLabel("update", "reschedule", true))
        assertEquals("Cancel this event", proposalActionLabel("cancel", "cancel", true))
        assertEquals("Skip", proposalActionLabel("skip", "new", false))
        assertEquals("weird", proposalActionLabel("weird", "new", false))
    }

    // --- Email in → "Add to your records". The vectors verbatim, identical
    // in web inbox.test.ts and iOS TwinLogicTests.swift.

    @Test
    fun inbox_records_copy_matches_the_spec() {
        assertEquals("Add to your records", RECORDS_HEADING)
        assertEquals("Anything you add is saved when you file.", RECORDS_HINT)
        assertEquals("Add", RECORDS_ADD)
        assertEquals("Private items are filed as documents only.", PRIVATE_RECORDS_NOTE)
        assertEquals("Linked file", LINKED_FILE_LABEL)
        assertEquals("This email", EMAIL_FILE_LABEL)
        assertEquals("No file", NO_FILE_LABEL)
        assertEquals("none", NO_FILE)
        assertEquals(
            listOf("appointment", "claim", "expense", "medication"),
            RecordKind.entries.map { it.wire },
        )
        assertEquals(listOf("create", "update"), RecordOp.entries.map { it.wire })
    }

    @Test
    fun inbox_linked_file_vectors() {
        assertEquals("2", defaultLinkedFile(true, listOf("2")))
        assertEquals("email", defaultLinkedFile(true, emptyList()))
        assertNull(defaultLinkedFile(false, emptyList()))
        assertEquals("2", defaultLinkedFile(false, listOf("2", "3")))
        assertNull(effectiveLinkedFile("none", true, listOf("2")))
        assertEquals("email", effectiveLinkedFile("email", true, listOf("2")))
        assertEquals("2", effectiveLinkedFile("email", false, listOf("2")))
        assertEquals("2", effectiveLinkedFile("3", true, listOf("2"))) // stale part falls back
        assertNull(effectiveLinkedFile(null, false, emptyList()))
    }

    @Test
    fun inbox_record_menu_and_labels_vectors() {
        val everything = listOf("appointment", "claim", "expense", "medication")
        assertEquals(
            listOf(
                "New appointment", "New insurance claim", "Update an insurance claim", "New expense",
                "Update an expense", "New medication", "Change a medication",
            ),
            recordMenuItems(everything) { true }.map { it.label },
        )
        val insuranceOff: (RecordKind) -> Boolean = { it != RecordKind.CLAIM && it != RecordKind.EXPENSE }
        assertEquals(
            listOf("New appointment", "New medication", "Change a medication"),
            recordMenuItems(everything, insuranceOff).map { it.label },
        )
        assertEquals(emptyList<Any>(), recordMenuItems(emptyList()) { true })
        assertEquals("Insurance claim update", recordDraftTitle(RecordKind.CLAIM, RecordOp.UPDATE))
        assertEquals("Remove New expense", draftRemoveLabel(recordDraftTitle(RecordKind.EXPENSE, RecordOp.CREATE)))
        assertEquals("No medications for Alex.", pickerEmpty(RecordKind.MEDICATION, "Alex"))
    }

    @Test
    fun inbox_record_menu_keeps_the_spec_order_and_ops_and_never_gates_appointments() {
        val items = recordMenuItems(listOf("medication", "expense", "claim", "appointment")) { true }
        assertEquals(
            listOf(
                RecordKind.APPOINTMENT to RecordOp.CREATE, RecordKind.CLAIM to RecordOp.CREATE,
                RecordKind.CLAIM to RecordOp.UPDATE, RecordKind.EXPENSE to RecordOp.CREATE,
                RecordKind.EXPENSE to RecordOp.UPDATE, RecordKind.MEDICATION to RecordOp.CREATE,
                RecordKind.MEDICATION to RecordOp.UPDATE,
            ),
            items.map { it.kind to it.op },
        )
        // An appointment needs no flag; every other kind needs its own, and what the server did not
        // advertise is never offered (an unknown kind is ignored).
        assertEquals(listOf("New appointment"), recordMenuItems(listOf("appointment", "weird")) { false }.map { it.label })
        assertEquals(
            listOf("New insurance claim", "Update an insurance claim"),
            recordMenuItems(listOf("claim")) { true }.map { it.label },
        )
    }

    @Test
    fun inbox_record_titles_labels_and_pickers_match_the_spec() {
        val titles = listOf(
            Triple(RecordKind.APPOINTMENT, RecordOp.CREATE, "New appointment"),
            Triple(RecordKind.CLAIM, RecordOp.CREATE, "New insurance claim"),
            Triple(RecordKind.CLAIM, RecordOp.UPDATE, "Insurance claim update"),
            Triple(RecordKind.EXPENSE, RecordOp.CREATE, "New expense"),
            Triple(RecordKind.EXPENSE, RecordOp.UPDATE, "Expense update"),
            Triple(RecordKind.MEDICATION, RecordOp.CREATE, "New medication"),
            Triple(RecordKind.MEDICATION, RecordOp.UPDATE, "Medication change"),
        )
        for ((kind, op, title) in titles) assertEquals("$kind/$op", title, recordDraftTitle(kind, op))
        assertEquals("Edit New appointment", draftEditLabel("New appointment"))
        assertEquals("Remove Medication change", draftRemoveLabel("Medication change"))
        assertEquals("Which claim?", pickerTitle(RecordKind.CLAIM))
        assertEquals("Which expense?", pickerTitle(RecordKind.EXPENSE))
        assertEquals("Which medication?", pickerTitle(RecordKind.MEDICATION))
        assertEquals("No claims for Alex.", pickerEmpty(RecordKind.CLAIM, "Alex"))
        assertEquals("No expenses for Alex.", pickerEmpty(RecordKind.EXPENSE, "Alex"))
    }

    // The filing-polish vectors, identical in web inbox.test.ts and
    // iOS TwinLogicTests.swift.
    @Test
    fun inbox_records_polish_vectors() {
        assertEquals("That record is for someone else.", RECORD_OTHER_PERSON)
        assertEquals("Keep current file", KEEP_FILE_LABEL)
        assertEquals("claims", pickerNoun(RecordKind.CLAIM))
        assertEquals("expenses", pickerNoun(RecordKind.EXPENSE))
        assertEquals("medications", pickerNoun(RecordKind.MEDICATION))
        assertEquals("No expenses for Alex.", pickerEmpty(RecordKind.EXPENSE, "Alex"))
        assertTrue(updateTargetFits(RecordKind.CLAIM, null, "m1"))
        assertTrue(updateTargetFits(RecordKind.CLAIM, "m1", "m1"))
        assertFalse(updateTargetFits(RecordKind.CLAIM, "m2", "m1"))
        assertTrue(updateTargetFits(RecordKind.EXPENSE, null, "m1"))
        assertTrue(updateTargetFits(RecordKind.MEDICATION, "m1", "m1"))
        assertFalse(updateTargetFits(RecordKind.MEDICATION, null, "m1"))
        assertFalse(updateTargetFits(RecordKind.MEDICATION, "m2", "m1"))
        assertEquals("No file", noFileLabel(false, false))
        assertEquals("No file", noFileLabel(false, true))
        assertEquals("No file", noFileLabel(true, false))
        assertEquals("Keep current file", noFileLabel(true, true))
    }

    // The record-draft vectors, identical in web inbox.test.ts and iOS
    // TwinLogicTests.swift. Outputs compare as maps: key order is not asserted.
    @Test
    fun inbox_changed_fields_vectors() {
        fun json(s: String) = com.google.gson.JsonParser.parseString(s).asJsonObject
        fun check(vector: String, record: String, body: String, expected: String) =
            assertEquals(vector, json(expected), com.dossiermd.ui.changedFields(json(record), json(body)))
        check(
            "V1",
            """{"id":"c1","provider":"City Hospital","status":"submitted","billed_amount":240,"currency":"USD"}""",
            """{"provider":"City Hospital","status":"paid","billed_amount":240,"currency":"USD"}""",
            """{"status":"paid"}""",
        )
        check("V2", """{"billed_amount":240,"policy_id":"p1"}""", """{"billed_amount":null,"policy_id":null}""",
            """{"billed_amount":null,"policy_id":null}""")
        check("V3", """{"notes":null}""", """{"notes":""}""", "{}")
        check("V4", """{"claim_number":"A1"}""", """{"claim_number":""}""", """{"claim_number":""}""")
        check("V5", """{"amount":40}""", """{"amount":40.0}""", "{}")
        check(
            "V6",
            """{"schedule":{"pattern":"daily","slots":[{"time":"08:00","label":null}],"tz":null}}""",
            """{"schedule":{"slots":[{"time":"08:00"}],"pattern":"daily"}}""",
            "{}",
        )
        check("V7", """{"reminder_times":["08:00","20:00"]}""", """{"reminder_times":["20:00","08:00"]}""",
            """{"reminder_times":["20:00","08:00"]}""")
        check(
            "V8",
            """{"member_id":"m1","document_id":"d1","exclude_from_processing":true,"name":"Metformin"}""",
            """{"member_id":"m2","document_id":null,"exclude_from_processing":false,"name":"Metformin"}""",
            "{}",
        )
        check("V9", """{"dose":500}""", """{"dose":"500"}""", """{"dose":"500"}""")
        check("V10", """{"id":"s1","created_at":"2026-10-01T00:00:00Z","name":"A"}""", """{"name":"B"}""", """{"name":"B"}""")
        check("V11", "{}", """{"currency":"EUR"}""", """{"currency":"EUR"}""")
        // A cleared field stays an explicit null in the change set, so it reaches the wire.
        assertTrue(com.dossiermd.ui.changedFields(json("""{"notes":"Old"}"""), json("""{"notes":null}"""))["notes"].isJsonNull)
    }

    @Test
    fun inbox_nothing_to_change_and_private_medication_copy_and_vectors() {
        fun json(s: String) = com.google.gson.JsonParser.parseString(s).asJsonObject
        assertEquals("Nothing to change", com.dossiermd.ui.NOTHING_TO_CHANGE)
        assertEquals(
            "Private medications aren't listed. Change them from Medications.",
            com.dossiermd.ui.PRIVATE_MEDICATIONS_NOTE,
        )
        assertTrue(com.dossiermd.ui.changesNothing(RecordKind.MEDICATION, json("{}"), null))
        // A medication change links no file, so a linked-file value never rescues an empty change.
        assertTrue(com.dossiermd.ui.changesNothing(RecordKind.MEDICATION, json("{}"), "email"))
        assertFalse(com.dossiermd.ui.changesNothing(RecordKind.MEDICATION, json("""{"dose":2}"""), null))
        assertFalse(com.dossiermd.ui.changesNothing(RecordKind.CLAIM, json("{}"), "email"))
        assertTrue(com.dossiermd.ui.changesNothing(RecordKind.CLAIM, json("{}"), null))
        assertFalse(com.dossiermd.ui.changesNothing(RecordKind.EXPENSE, json("""{"notes":null}"""), null))
        assertFalse(com.dossiermd.ui.changesNothing(RecordKind.EXPENSE, json("{}"), "1.2"))
    }

    @Test
    fun inbox_draft_fits_vectors() {
        val nothing = com.google.gson.JsonObject()
        fun claim(owner: String?) = com.dossiermd.ui.RecordDraft.ClaimUpdate(
            "c", com.dossiermd.data.InsuranceClaimOut(id = "c1", member_id = owner, status = "submitted"), nothing,
        )
        // SupplementOut.member_id is non-null in Kotlin; the server never sends null, so a
        // family-wide medication only arrives through Gson, which is how this one is made.
        fun medication(owner: String?) = com.dossiermd.ui.RecordDraft.MedicationChange(
            "g",
            Gson().fromJson("""{"id":"s1","member_id":${owner?.let { "\"$it\"" } ?: "null"},"name":"Metformin"}""", SupplementOut::class.java),
            nothing,
        )
        assertTrue(com.dossiermd.ui.draftFits(claim("m1"), "m1"))
        assertTrue(com.dossiermd.ui.draftFits(claim(null), "m1"))
        assertFalse(com.dossiermd.ui.draftFits(claim("m2"), "m1"))
        assertFalse(com.dossiermd.ui.draftFits(medication(null), "m1"))
        assertTrue(com.dossiermd.ui.draftFits(medication("m1"), "m1"))
        val creates = listOf(
            com.dossiermd.ui.RecordDraft.NewAppointment("a", com.dossiermd.data.InboxFileNewAppointment("2026-10-20", title = "Dr Shah")),
            com.dossiermd.ui.RecordDraft.NewClaim("b", com.dossiermd.data.InsuranceClaimCreate(member_id = "m2")),
            com.dossiermd.ui.RecordDraft.NewExpense(
                "d", com.dossiermd.data.MedicalExpenseCreate(member_id = "m2", expense_date = "2026-10-01", amount = 1.0),
            ),
            com.dossiermd.ui.RecordDraft.NewMedication("f", com.dossiermd.data.SupplementCreate(member_id = "m2", name = "Metformin")),
        )
        for (create in creates) assertTrue(create.toString(), com.dossiermd.ui.draftFits(create, "m1"))
    }

    @Test
    fun email_in_is_fail_closed_until_the_server_says_otherwise() {
        // Twins: web operatorFlagValue (lib/featureFlags.tsx), iOS operatorFlagValue. An absent key
        // (flags still loading, or an old server) must NOT open the Inbox on an unconfigured host.
        assertFalse(operatorFlagValue(emptyMap(), "email_in"))
        assertTrue(operatorFlagValue(mapOf("email_in" to true), "email_in"))
        assertFalse(operatorFlagValue(mapOf("email_in" to false), "email_in"))
        assertFalse(sessionWith().flag("email_in"))
        assertTrue(sessionWith(flags = mapOf("email_in" to true)).flag("email_in"))
        assertFalse(sessionWith(flags = mapOf("email_in" to true), hidden = listOf("email_in")).flag("email_in"))
    }

    @Test
    fun email_is_a_document_type_with_its_label() {
        assertTrue(DOCUMENT_TYPE_FILTERS.contains("email" to "Email"))
    }

    // --- Email preview (web twin: parseEmail in web/src/lib/documents.ts, the preview text inlined in
    // web components/DocumentPreview.tsx; iOS UI/EmailPreview.swift). Canonical vectors E1–E9 — the overview's
    // "Client twins — canonical definitions and vectors", proven against the real web parseEmail.

    private data class EmailVector(
        val id: String,
        val raw: String,
        val headers: Map<String, String>,
        val body: String,
        val preview: String,
    )

    private val emailVectors = listOf(
        EmailVector(
            "E1",
            "From: Clinic <clinic@example.com>\nTo: me@example.com\nSubject: Your results\nDate: Tue, 14 Oct 2026 10:40:00 +0100\n\nHello,\nYour results are ready.",
            mapOf(
                "from" to "Clinic <clinic@example.com>",
                "to" to "me@example.com",
                "subject" to "Your results",
                "date" to "Tue, 14 Oct 2026 10:40:00 +0100",
            ),
            "Hello,\nYour results are ready.",
            "From: Clinic <clinic@example.com>\nTo: me@example.com\nDate: Tue, 14 Oct 2026 10:40:00 +0100\nSubject: Your results\n\nHello,\nYour results are ready.",
        ),
        EmailVector(
            "E2",
            "From: Clinic <clinic@example.com>\r\nTo: maya@example.com\r\nSubject: Your results\r\nDate: Tue, 14 Oct 2026 09:30:00 +0100\r\n\r\nHello Maya,\r\nYour results are ready.\r\n",
            mapOf(
                "from" to "Clinic <clinic@example.com>",
                "to" to "maya@example.com",
                "subject" to "Your results",
                "date" to "Tue, 14 Oct 2026 09:30:00 +0100",
            ),
            "Hello Maya,\r\nYour results are ready.",
            "From: Clinic <clinic@example.com>\nTo: maya@example.com\nDate: Tue, 14 Oct 2026 09:30:00 +0100\nSubject: Your results\n\nHello Maya,\r\nYour results are ready.",
        ),
        EmailVector(
            "E3",
            "Subject: A very\r\n long subject\r\nFrom: a@example.com\r\n\r\nBody line\r\n",
            mapOf("subject" to "A very long subject", "from" to "a@example.com"),
            "Body line",
            "From: a@example.com\nSubject: A very long subject\n\nBody line",
        ),
        EmailVector(
            "E4",
            "Content-Type: multipart/alternative; boundary=\"XYZ\"\n\n--XYZ\nContent-Type: text/html\n\n<p>Hi <b>there</b></p>\n--XYZ\nContent-Type: text/plain\n\nHi there\n--XYZ--\n",
            mapOf("content-type" to "multipart/alternative; boundary=\"XYZ\""),
            "Hi there",
            "Hi there",
        ),
        EmailVector(
            "E5",
            "Content-Type: text/html\n\n<html><style>p{color:red}</style><p>Dear&nbsp;Maya,</p><p>See you on 14 Oct.</p></html>",
            mapOf("content-type" to "text/html"),
            "Dear Maya,  See you on 14 Oct.",
            "Dear Maya,  See you on 14 Oct.",
        ),
        EmailVector(
            "E6",
            "Content-Type: multipart/alternative; boundary=b1\nSubject: Html\n\n--b1\nContent-Type: text/html\n\n<style>p{color:red}</style><p>Hello <b>there</b></p>&nbsp;\n--b1--\n",
            mapOf("content-type" to "multipart/alternative; boundary=b1", "subject" to "Html"),
            "Hello  there",
            "Subject: Html\n\nHello  there",
        ),
        EmailVector("E7", "Subject: No body", mapOf("subject" to "No body"), "", "Subject: No body"),
        EmailVector(
            "E8",
            "Subject: QP\n\nLine one is =\nlong\n\n\n\nEnd",
            mapOf("subject" to "QP"),
            "Line one is long\n\nEnd",
            "Subject: QP\n\nLine one is long\n\nEnd",
        ),
        EmailVector("E9", "X-Test: 1\nx-test: 2\n\nb", mapOf("x-test" to "2"), "b", "b"),
        EmailVector("E10", "Content-Type: text/html\n\n" + "<style>".repeat(16384) + "Clinical marker", mapOf("content-type" to "text/html"), "Clinical marker", "Clinical marker"),
        EmailVector("E11", "Subject:\u00a0Results\n\nBody", mapOf("subject" to "Results"), "Body", "Subject: Results\n\nBody"),
        EmailVector("E12", "Subject: BOM\n\n\ufeffBody\ufeff", mapOf("subject" to "BOM"), "Body", "Subject: BOM\n\nBody"),
        EmailVector("E13", "Subject:" + "\u00a0".repeat(16384) + "X\u2028Y\n\nBody", emptyMap(), "Body", "Body"),
    )

    @Test
    fun parse_email_matches_the_canonical_vectors() {
        for (v in emailVectors) {
            val parsed = parseEmail(v.raw)
            assertEquals(v.id, v.headers, parsed.headers)
            assertEquals(v.id, v.body, parsed.body)
            assertEquals(v.id, v.preview, emailPreviewText(parsed))
        }
    }

    /** The same vectors as web documents.test.ts ↔ TwinLogicTests.swift: the body is cut at
     *  100,000 UTF-16 units (never mid surrogate pair) and the preview says so. */
    @Test
    fun email_preview_body_is_capped_with_a_note() {
        assertEquals(100_000, com.dossiermd.ui.EMAIL_PREVIEW_MAX_CHARS)
        assertEquals("Preview shortened. Download the original to read all of it.", com.dossiermd.ui.PREVIEW_SHORTENED_NOTE)
        val exact = parseEmail("Subject: Long\n\n" + "a".repeat(100_000))
        assertFalse(exact.truncated)
        assertEquals(100_000, exact.body.length)
        val long = parseEmail("Subject: Long\n\n" + "a".repeat(100_000) + "TAIL")
        assertTrue(long.truncated)
        assertEquals("a".repeat(100_000), long.body)
        assertEquals("Subject: Long\n\n" + "a".repeat(100_000) + "\n\nPreview shortened. Download the original to read all of it.",
            emailPreviewText(long))
        val pair = parseEmail("Subject: Pair\n\n" + "a".repeat(99_999) + "\uD83D\uDE00b")
        assertTrue(pair.truncated)
        assertEquals("a".repeat(99_999), pair.body)
    }

    @Test
    fun email_hostile_style_and_tag_scans_are_bounded() {
        val start = System.nanoTime()
        assertEquals("Clinical marker", parseEmail("Content-Type: text/html\n\n" + "<style>".repeat(32768) + "Clinical marker").body)
        assertEquals("<a".repeat(32768), parseEmail("Subject: Tags\n\n" + "<a".repeat(32768)).body)
        assertEquals("<".repeat(32768), parseEmail("Subject: Tags\n\n<a>" + "<".repeat(32768)).body)
        assertTrue("Hostile preview must settle in under 2 seconds", System.nanoTime() - start < 2_000_000_000L)
    }

    @Test
    fun email_parsing_checks_cancellation_during_cpu_work() {
        var checks = 0
        try {
            parseEmail("Subject: Tags\n\n" + "<style>".repeat(32768)) {
                if (++checks == 5) throw kotlinx.coroutines.CancellationException("Fixture cancellation")
            }
            org.junit.Assert.fail("Parser must propagate cancellation before finishing")
        } catch (_: kotlinx.coroutines.CancellationException) {
            assertEquals(5, checks)
        }
    }

    @Test
    fun email_malformed_header_after_long_whitespace_is_bounded() {
        val start = System.nanoTime()
        val parsed = parseEmail("Subject:" + "\u00a0".repeat(65536) + "X\u2028Y\n\nBody")
        assertEquals(emptyMap<String, String>(), parsed.headers)
        assertEquals("Body", parsed.body)
        assertTrue("Malformed header must settle in under 2 seconds", System.nanoTime() - start < 2_000_000_000L)
    }

    @Test
    fun email_parsing_checks_cancellation_inside_a_single_long_header() {
        var checks = 0
        try {
            parseEmail("Subject:" + "\u00a0".repeat(65536) + "X\u2028Y\n\nBody") {
                if (++checks == 5) throw kotlinx.coroutines.CancellationException("Fixture cancellation")
            }
            org.junit.Assert.fail("Header scan must propagate cancellation before finishing")
        } catch (_: kotlinx.coroutines.CancellationException) { assertEquals(5, checks) }
    }

    private fun repoRoot(): File {
        var dir: File? = File(".").absoluteFile
        repeat(8) {
            val found = dir
            if (found != null && File(found, "app/services/health_import.py").isFile) return found
            dir = dir?.parentFile
        }
        error(
            "Could not locate app/services/health_import.py by walking up from " +
                File(".").absolutePath + " - the import-format parity guard cannot run",
        )
    }

    /** The parser keys the backend actually registers, in registry order — parsed from
     *  `app/services/health_import.py` at test time, exactly as the web twin
     *  (`ImportDataPage.test.tsx`) reads it, so this guard cannot go stale: it fails, rather
     *  than silently passing, the moment the backend registry and this parser disagree. NO
     *  hand-typed copy of the seven keys lives in this file — that was the bug in the first
     *  draft of this test (it compared two Android-side literals and could never see the
     *  backend add an eighth parser). */
    private fun backendImporterKeys(): List<String> {
        val file = File(repoRoot(), "app/services/health_import.py")
        val source = file.readText()
        val block = Regex("""(?m)^IMPORTERS[^\n]*=\s*\{\n([\s\S]*?)^}""").find(source)
            ?: error("IMPORTERS dict not found in ${file.path} - regex is stale")
        val keys = Regex("""(?m)^\s*"([a-z_]+)":""").findAll(block.groupValues[1])
            .map { it.groupValues[1] }
            .toList()
        if (keys.isEmpty()) error("Parsed zero importer keys from ${file.path} - regex is stale")
        return keys
    }

    @Test
    fun the_android_import_formats_match_the_backend_importer_registry() {
        // Regression: Android and iOS shipped 4 of the backend's 7 parsers for two releases —
        // a user with a Dexcom, Fitbit or Garmin export simply had no way to pick it, and
        // nothing in CI noticed. Android and iOS carry the BACKEND registry order (this
        // assertion); web deliberately leads with Apple Health for discoverability, so
        // only the SET of keys is shared with web, not the order.
        val keys = backendImporterKeys()
        assertEquals(7, keys.size)
        assertEquals(keys, IMPORT_FORMATS.map { it.first })
    }

    // --- Report share sections (twins: app/schemas/__init__.py REPORT_SECTIONS +
    // DEFAULT_OFF_REPORT_SECTIONS, web/src/lib/report.ts). The client list is what the share
    // dialog ticks, so a key missing here is a section a user can never share and — worse —
    // a section the "is everything selected?" collapse silently miscounts.

    private fun backendReportSections(): List<String> {
        val file = File(repoRoot(), "app/schemas/__init__.py")
        val source = file.readText()
        val block = Regex("""(?m)^REPORT_SECTIONS[^\n]*=\s*\(\n([\s\S]*?)^\)""").find(source)
            ?: error("REPORT_SECTIONS tuple not found in ${file.path} - regex is stale")
        val keys = Regex(""""([a-z_]+)"""").findAll(block.groupValues[1])
            .map { it.groupValues[1] }
            .toList()
        if (keys.isEmpty()) error("Parsed zero report sections from ${file.path} - regex is stale")
        return keys
    }

    // Doctor-v1 policy, independently literal (never read from the fixture) so a
    // regenerated fixture cannot bless a broader default.
    private val SAFE = listOf(
        "profile", "records", "measurements", "labs", "supplements",
        "treatments", "lifestyle", "exercise", "sleep", "documents",
    )

    private fun reportSectionsFixture(): com.google.gson.JsonObject =
        com.google.gson.JsonParser.parseReader(
            javaClass.getResourceAsStream("/report_sections_doctor_v1.json")!!.reader(),
        ).asJsonObject

    private fun com.google.gson.JsonElement.strings(): List<String> = asJsonArray.map { it.asString }

    @Test
    fun the_share_dialog_offers_every_section_the_backend_can_render() {
        // Android was missing "treatments" (and the builder "documents"): ONE list, in the
        // backend's canonical order, each key exactly once.
        assertEquals(backendReportSections(), REPORT_SECTIONS.map { it.first })
        assertEquals(1, REPORT_SECTIONS.count { it.first == "treatments" })
        assertEquals(1, REPORT_SECTIONS.count { it.first == "documents" })
    }

    @Test
    fun reportSectionRegistryMatchesTheSharedFixture() {
        val fixture = reportSectionsFixture()
        assertEquals(
            fixture["sections"].asJsonArray.map { it.asJsonObject["key"].asString to it.asJsonObject["label"].asString },
            REPORT_SECTIONS,
        )
        assertEquals(SAFE, fixture["safe"].strings())
        assertEquals(SAFE, SAFE_REPORT_SECTIONS)
        assertEquals(fixture["optional"].strings(), OPTIONAL_REPORT_SECTIONS)
        assertEquals(fixture["sensitive"].strings(), SENSITIVE_REPORT_SECTIONS)
        assertEquals(setOf("hereditary", "nutrition", "assessments", "cycle", "triggers"), DEFAULT_OFF_REPORT_SECTIONS)
        for (case in fixture["initial"].asJsonArray.map { it.asJsonObject }) {
            val preset = case["preset"].takeUnless { it.isJsonNull }?.strings()
            assertEquals(case["name"].asString, case["expected"].strings(), initialReportSections(case["available"].strings(), preset))
        }
    }

    @Test fun reportAvailabilityMatchesTheServerMapAndNeverSendsAnOffSection() {
        val fixture = reportSectionsFixture()
        assertEquals(
            fixture["features"].asJsonObject.entrySet().associate { (k, v) -> k to v.strings() },
            REPORT_SECTION_FEATURES,
        )
        for (case in fixture["available"].asJsonArray.map { it.asJsonObject }) {
            val on = case["on"].strings().toSet()
            assertEquals(case["name"].asString, case["expected"].strings(), availableReportSections { it in on })
        }
        // The builder's and link dialog's opening list on a default install never holds treatments.
        val defaultInstall = availableReportSections { it != "treatments" }
        assertEquals(SAFE - "treatments", initialReportSections(defaultInstall))
        // A saved template holding a now-off section never sends it.
        assertEquals(listOf("records"), sendableReportSections(setOf("treatments", "records"), defaultInstall))
    }

    @Test fun reportDefaultsExcludeEveryOptionalSection() {
        assertEquals(SAFE, initialReportSections(REPORT_SECTIONS.map { it.first }))
        assertEquals(emptyList<String>(), initialReportSections(listOf("profile"), emptyList()))
        assertEquals(listOf("records"), initialReportSections(listOf("records", "cycle"), listOf("cycle", "records")))
    }

    @Test fun reportAsksForRelativesOnlyWhenRelativesArePresent() {
        val empty = ReportOut(member_name = "Alex", generated_at = "2026-11-01T12:00:00Z", expires_at = "2026-11-15T12:00:00Z")
        assertFalse(reportNeedsHereditaryAcknowledgment(empty))
        val populated = empty.copy(hereditary = listOf(HereditaryRiskItem(title = "Familial condition", relative_id = "relative-fixture", relation = "Parent", degree = 1)))
        assertTrue(reportNeedsHereditaryAcknowledgment(populated))
    }

    @Test
    fun every_import_format_key_is_unique_and_labelled() {
        assertEquals(IMPORT_FORMATS.size, IMPORT_FORMATS.map { it.first }.toSet().size)
        for ((value, label) in IMPORT_FORMATS) {
            assertTrue(value, label.isNotBlank())
        }
    }

    // --- Help copy about file import (twins: shared/src/help/content/integrations.tsx,
    // ios/DossierMD/Help/HelpContentB.swift). Every claim here was FALSE at the time the
    // Import data page was rebuilt; these assertions stop the false versions coming back.

    private fun articleText(slug: String): String {
        val a = HELP_ARTICLES.first { it.slug == slug }
        return a.body.joinToString("\n") { b ->
            when (b) {
                is Block.Para -> b.text
                is Block.Heading -> b.text
                is Block.Bullets -> b.items.joinToString("\n")
                is Block.Steps -> b.items.joinToString("\n")
                is Block.Callout -> b.text
                is Block.Action -> b.label
                is Block.Matrix -> b.rows.joinToString("\n") { r -> "${r.name} — ${r.notes}" }
            }
        }
    }

    @Test
    fun the_import_article_no_longer_claims_you_can_register_a_source() {
        // web's API client does not even expose `registerHealthSource` (see web/src/lib/api.ts)
        // — the mobile clients call it automatically (ensureSource/ensureCgmSource) to create a
        // source on first Health Connect / CGM sync, but no UI on any client lets a USER register
        // one by hand. So the "lets you register where readings come from" section described a
        // feature that does not exist. Sources are created FOR you, either by a sync or by an
        // import (one per person+format, stamped on commit).
        val text = articleText("import-measurements")
        assertFalse(text.contains("lets you register"))
        assertFalse(text.contains("Registering a health data source"))
    }

    @Test
    fun the_import_article_names_all_seven_supported_formats() {
        val text = articleText("import-measurements").lowercase()
        for (name in listOf("apple health", "google fit", "fitbit", "garmin", "dexcom", "libreview", "csv")) {
            assertTrue(name, text.contains(name))
        }
    }

    @Test
    fun no_help_article_points_at_settings_for_file_import() {
        // The importer moved to the Import data page; "Import a file instead" -> SETTINGS was
        // a dead pointer on Android AND iOS.
        val stale = HELP_ARTICLES.flatMap { it.body }
            .filterIsInstance<Block.Action>()
            .filter { it.label.contains("Import", ignoreCase = true) && it.route == HelpRoutes.SETTINGS }
        assertTrue(stale.toString(), stale.isEmpty())
    }

    @Test
    fun the_support_matrix_no_longer_calls_on_device_sync_planned_on_shipped_platforms() {
        // HealthConnectSyncCard (Android) and HealthKitSyncCard (iOS) both ship.
        val row = HELP_ARTICLES.first { it.slug == "integrations-overview" }
            .body.filterIsInstance<Block.Matrix>().first()
            .rows.first { it.name.contains("on-device sync") }
        assertEquals(Support.YES, row.android)
        assertEquals(Support.YES, row.ios)
    }

    private data class WebMatrixRow(val name: String, val notes: String)

    /** Parses the `IntegrationMatrix` `rows` array out of the shared/web help content
     *  (`shared/src/help/content/integrations.tsx`) at test time — the same approach as
     *  [backendImporterKeys] above, and for the same reason: NO hand-typed copy of web's row
     *  names/notes lives in this file, so this guard cannot go stale. A previous fix made
     *  Android's and iOS's file-import / on-device-sync rows agree with EACH OTHER but drift
     *  from web (a "mirror the merged file" rule got applied backwards); this reads web fresh
     *  on every run instead. */
    private fun webIntegrationMatrixRows(): List<WebMatrixRow> {
        val file = File(repoRoot(), "shared/src/help/content/integrations.tsx")
        if (!file.isFile) {
            error("Could not find ${file.path} - the matrix parity guard cannot run")
        }
        val source = file.readText()
        val block = Regex("""<IntegrationMatrix\s+rows=\{\[(.*?)\]\}""", RegexOption.DOT_MATCHES_ALL)
            .find(source)
            ?: error("IntegrationMatrix rows array not found in ${file.path} - regex is stale")
        val body = block.groupValues[1]
        val names = Regex("""name:\s*${'"'}((?:[^${'"'}\\]|\\.)*)${'"'}""")
            .findAll(body).map { it.groupValues[1] }.toList()
        val notesBlocks = Regex("""notes:\s*((?:${'"'}(?:[^${'"'}\\]|\\.)*${'"'}\s*\+?\s*)+)""")
            .findAll(body).map { it.groupValues[1] }.toList()
        val notes = notesBlocks.map { raw ->
            Regex("""${'"'}((?:[^${'"'}\\]|\\.)*)${'"'}""").findAll(raw).joinToString("") { it.groupValues[1] }
        }
        if (names.isEmpty() || notes.isEmpty()) {
            error("Parsed zero rows from ${file.path} - regex is stale")
        }
        if (names.size != notes.size) {
            error(
                "Parsed ${names.size} names but ${notes.size} notes blocks from ${file.path} " +
                    "- regex is stale",
            )
        }
        return names.zip(notes).map { (n, no) -> WebMatrixRow(n, no) }
    }

    @Test
    fun the_android_file_import_matrix_rows_match_web() {
        // Regression: an earlier change made iOS's rows byte-identical to Android's
        // without checking web first, so iOS and Android agreed with each other but BOTH drifted
        // from web (the actual merged-file authority). Web's row order is fixed: index 0 is the
        // CSV row, 1 is the "Health data import" row, 6 is the on-device-sync row.
        val webRows = webIntegrationMatrixRows()
        val androidRows = HELP_ARTICLES.first { it.slug == "integrations-overview" }
            .body.filterIsInstance<Block.Matrix>().first().rows
        for (i in listOf(0, 1, 6)) {
            val web = webRows[i]
            val android = androidRows[i]
            assertEquals("row $i name", web.name, android.name)
            assertEquals("row $i notes", web.notes, android.notes)
        }
    }

    // --- "Create your account" help vs the sign-up form (twins: shared/src/help/content/
    // getting-started.tsx, ios/DossierMD/Help/HelpContent.swift). Every new-account form makes the
    // user tick three statements before Create account enables; the article listed only email,
    // password, name and country, so nothing explained the disabled button.

    /** The statements the forms show under the default policy — `current_account_policy()` in
     *  `app/services/account_acceptance.py` with the default settings (age 18). The
     *  article leaves out the controller's name, which each service sets. Change these with that wording. */
    private val accountPolicyStatements = listOf(
        "I confirm that I am 18 or older.",
        "I agree to the Terms of Service and acknowledge the Privacy Policy.",
        "I explicitly consent to … storing and processing my health data to provide the " +
            "record-keeping features I choose to use.",
    )

    /** Another platform's `create-account` article source, from its slug to the next article's,
     *  whitespace-collapsed so a statement wrapped across source lines still matches. */
    private fun createAccountSource(path: String): String {
        val source = File(repoRoot(), path).readText()
        val start = source.indexOf("slug: \"create-account\"")
        if (start < 0) error("create-account article not found in $path")
        val end = source.indexOf("slug: ", start + 1).takeIf { it >= 0 } ?: source.length
        return source.substring(start, end).replace(Regex("""\s+"""), " ")
    }

    @Test
    fun the_create_account_article_names_every_sign_up_confirmation_on_every_platform() {
        val sources = mapOf(
            "android" to articleText("create-account").replace(Regex("""\s+"""), " "),
            "web" to createAccountSource("shared/src/help/content/getting-started.tsx"),
            "ios" to createAccountSource("ios/DossierMD/Help/HelpContent.swift"),
        )
        for ((platform, text) in sources) {
            for (statement in accountPolicyStatements) assertTrue("$platform: $statement", text.contains(statement))
            assertTrue(platform, text.contains("stays disabled until all three are ticked"))
        }
    }

    private fun hcResult(accepted: Int, submitted: Int) =
        com.dossiermd.data.HealthSyncResult(accepted, incremental = true, submitted = submitted)

    // --- Health Connect sync receipt: accepted rows, not rows read off the phone -----------

    @Test
    fun the_health_sync_receipt_names_both_figures_only_when_they_differ() {
        // /measurements/batch validates PER ROW and skips, returning 200, so a partial import
        // used to read as a complete one — the hero counted what the device offered.
        assertEquals("1204 of 1310 readings", healthSyncFigure(hcResult(1204, 1310)))
        // No skips: stay quiet about the submitted count rather than printing "N of N".
        assertEquals("42 readings", healthSyncFigure(hcResult(42, 42)))
        assertEquals("1 reading", healthSyncFigure(hcResult(1, 1)))
        // A single accepted row out of many still reads naturally.
        assertEquals("1 of 9 readings", healthSyncFigure(hcResult(1, 9)))
    }

    // TWIN: web/src/lib/parseNumber.test.ts ↔ iOS TwinLogicTests.swift.
    private val PARSE_NUMBER_VECTORS_V1 = """
[
  ["6,2", 6.2],
  ["6.2", 6.2],
  [" -0,5 ", -0.5],
  [".5", 0.5],
  [",5", 0.5],
  ["5.", 5],
  ["5,", 5],
  ["1,234", 1.234],
  ["+6,2", 6.2],
  ["+.5", 0.5],
  ["-,5", -0.5],
  ["0", 0],
  ["0006,20", 6.2],
  ["\t\n6,2\r ", 6.2],
  ["\u00a06,2\u202f", 6.2],
  ["\ufeff6,2\ufeff", 6.2],
  ["1.234,5", null],
  ["1,234.5", null],
  ["1 000", null],
  ["1\u00a0000", null],
  ["1\u202f000", null],
  ["1'000", null],
  ["6\t2", null],
  ["6\n2", null],
  ["1e3", null],
  ["1E3", null],
  ["1e-3", null],
  ["0x10", null],
  ["0x1p3", null],
  ["1d", null],
  ["1f", null],
  ["inf", null],
  ["nan", null],
  ["0b10", null],
  ["NaN", null],
  ["Infinity", null],
  ["-Infinity", null],
  ["+", null],
  ["-", null],
  [",", null],
  [".", null],
  ["+.", null],
  ["-,", null],
  ["", null],
  ["   ", null],
  ["6,,2", null],
  ["6..2", null],
  ["6,2,", null],
  ["++6", null],
  ["+ 6", null],
  ["6kg", null],
  ["６", null],
  ["٦", null],
  ["−6", null],
  ["6\u200b", null],
  ["9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999", null]
]
"""

    // ↔ web/src/lib/parseNumber.test.ts ↔ iOS TwinLogicTests.swift.
    private val FORMAT_DECIMAL_INPUT_VECTORS_V1 = """
[
  "0.0001",
  "1e-7",
  "123456789012345680000",
  "75.5",
  "-0.5",
  "0",
  "-0",
  "5e-324",
  "1.7976931348623157e308",
  "-1.7976931348623157e308"
]
"""

    @Test
    fun decimal_input_prefills_round_trip_losslessly() {
        for (entry in com.google.gson.JsonParser.parseString(FORMAT_DECIMAL_INPUT_VECTORS_V1).asJsonArray) {
            val raw = entry.asString
            val value = raw.toDouble()
            val text = formatDecimalInput(value)
            assertTrue(raw, Regex("""-?[0-9]+(?:\.[0-9]+)?""").matches(text))
            assertEquals(raw, value.toRawBits(), parseNumber(text)!!.toRawBits())
        }
        assertEquals("75.5", formatDecimalInput(75.5))
        assertEquals("70", formatDecimalInput(70.0))
        assertEquals("70.0", formatDecimalInput(70.0, true))
        assertEquals("-0", formatDecimalInput(-0.0))
        assertEquals("0.0000001", formatDecimalInput(1e-7))
        assertEquals("123456789012345680000", formatDecimalInput(1.2345678901234568e20))
    }

    @Test
    fun parse_number_vectors_v1_and_hint_match_all_clients() {
        for (entry in com.google.gson.JsonParser.parseString(PARSE_NUMBER_VECTORS_V1).asJsonArray) {
            val row = entry.asJsonArray
            val raw = row[0].asString
            val actual = parseNumber(raw)
            if (row[1].isJsonNull) assertNull(raw, actual)
            else {
                assertNotNull(raw, actual)
                assertEquals(raw, row[1].asDouble, actual!!, 0.0)
            }
        }
        assertEquals("Use a dot or comma for decimals. Don't use thousands separators.", DECIMAL_HINT)
    }

    // ↔ web measurementBounds.test.ts ↔ iOS TwinLogicTests.swift; reuse the parseNumber literal vectors.
    @Test
    fun measurement_bounds_callers_use_parse_number_vectors_v1() {
        for (entry in com.google.gson.JsonParser.parseString(PARSE_NUMBER_VECTORS_V1).asJsonArray) {
            val row = entry.asJsonArray
            val raw = row[0].asString
            val expected = if (row[1].isJsonNull) null else row[1].asDouble
            val allowed = expected?.let { it >= 0.0 } ?: raw.none { it == '-' || it == '−' }
            assertEquals(raw, allowed, measurementValueAllowed("weight", raw))
            assertTrue(raw, measurementValueAllowed("other", raw))
            val error = measurementDraftError("other", raw, null, "widgets")
            assertEquals(raw, if (expected == null) "value" else null, error?.field)
            assertEquals(raw, if (expected == null) DECIMAL_HINT else null, error?.message)
            val decimalError = if (expected == null && raw.isNotBlank()) DECIMAL_HINT else null
            val inverted = expected != null && expected > 5.0
            assertEquals(raw, decimalError, rangeFieldError(raw))
            assertEquals(raw, decimalError ?: if (inverted) "The low value must be less than the high value." else null,
                rangeBandError(false, raw, "5", "", ""))
            assertEquals(raw, decimalError ?: if (inverted) "Diastolic low must be less than diastolic high." else null,
                rangeBandError(true, "", "", raw, "5"))
            assertEquals(raw, decimalError, rangeBandError(false, "", raw, "", ""))
            assertEquals(raw, decimalError, rangeBandError(true, "", "", "", raw))
            assertEquals(raw, decimalError, rangeBandError(false, "", "", "", "", raw))
            assertNull(raw, rangeBandError(false, "", "", raw, raw))
        }
    }

    @Test
    fun range_drafts_allow_blanks_and_refuse_invalid_text_before_inversion() {
        for (raw in listOf("", "   ", "\t\n", "\u00a0\u202f", "\ufeff")) {
            assertNull(raw, rangeFieldError(raw))
            assertNull(raw, rangeBandError(true, raw, raw, raw, raw, raw))
        }
        assertEquals(DECIMAL_HINT, rangeBandError(true, "130", "90", "1e3", "80"))
        assertEquals(DECIMAL_HINT, rangeBandError(false, "130", "90", "", "", "abc"))
    }

    @Test
    fun strict_decimal_callers_keep_comma_values_and_reject_exponents() {
        assertEquals(DECIMAL_HINT, rangeBandError(false, "1e3", "5", "", ""))
        assertEquals(DECIMAL_HINT, rangeBandError(false, "Infinity", "5", "", ""))
        assertEquals("The low value must be less than the high value.", rangeBandError(false, "6,2", "5.", "", ""))
        val body = rangeUpsert("m1", "blood_glucose", null, "mmol/L", "", "6,2", "5.", "", "")
        assertNull(body.low)
        assertEquals(6.2, body.high!!, 0.0)
        assertEquals(5.0, body.target!!, 0.0)
        assertNull(parseAmount("1e3"))
        assertEquals(6.2, parseAmount("6,2")!!, 0.0)
    }

    // --- Comma-decimal input (de/fr/es/it/nl/pt/pl keyboards, and EU data residency) --------

    @Test
    fun a_comma_decimal_parses_rather_than_silently_becoming_null() {
        // `String.toDoubleOrNull()` is locale-invariant and rejects ','. Reading a medication
        // dose with it meant "2,5" became null and the write still SUCCEEDED: the add form
        // created a dose-less medication, and on the edit form Gson omitted the null so the
        // server's exclude_unset kept the OLD dose while the app reported success — a silently
        // ignored dose change in a titration.
        assertEquals(2.5, parseNumber("2,5")!!, 1e-9)
        assertEquals(2.5, parseNumber("2.5")!!, 1e-9)
        assertEquals(12.0, parseNumber(" 12 ")!!, 1e-9)
        assertNull(parseNumber("abc"))
        assertNull(parseNumber(""))
        // A digit filter is NOT the fix: stripping ',' turns "2,5" into 25, a different wrong
        // answer. Pinned so nobody "simplifies" the parser into one.
        assertTrue("a digit filter would give 25.0", parseNumber("2,5")!! < 3.0)
    }

    // --- Glucose analytics: rows are normalised into mmol/L before classification -----------

    private fun glucose(value: Double, unit: String?, i: Int = 0) = canonicalReadingFixture(MeasurementOut(
        id = "g$i", member_id = "p1", metric_type = "blood_glucose", custom_metric = null,
        value = value, unit = unit, measured_at = "2026-09-01T0${i}:00:00Z", source = "manual",
    ))

    @Test
    fun glucose_rows_are_converted_into_mmol_per_litre_before_any_threshold_is_applied() {
        // The defect: the card read `value` raw against mmol/L cut-points, so a perfectly
        // in-range mg/dL series (70-180) classified as 100% "Very high" with a ~57% GMI.
        val rows = listOf(
            glucose(126.1274, "mg/dL", 1), // 7.0 mmol/L — in target
            glucose(70.0, "mg/dl", 2), // spelling variant; 3.89 mmol/L
            glucose(180.182, "mg/dL", 3), // 10.0 mmol/L
        )
        val out = normaliseGlucoseRows(rows)
        assertEquals(7.0, out[0].value, 1e-9)
        assertEquals(3.885, out[1].value, 1e-3)
        assertEquals(10.0, out[2].value, 1e-9)
        out.forEach { assertEquals(GLUCOSE_DISPLAY_UNIT, it.unit) }
    }

    @Test
    fun glucose_normalisation_keeps_canonical_and_excludes_unknown_rows() {
        // A null unit is the backend canonical (mmol/L) and must not be touched; an already
        // canonical row must not be double-converted; an unrecognised unit is excluded.
        assertEquals(6.2, normaliseGlucoseRows(listOf(glucose(6.2, null))).single().value, 1e-9)
        assertEquals(6.2, normaliseGlucoseRows(listOf(glucose(6.2, "mmol/L"))).single().value, 1e-9)
        assertTrue(normaliseGlucoseRows(listOf(glucose(6.2,"furlongs"))).isEmpty())
    }

    @Test
    fun a_mixed_unit_glucose_window_lands_in_one_band_rather_than_two() {
        // 126 mg/dL and 7.0 mmol/L are the SAME reading. Per-row conversion is exact, so a
        // window mixing manual mg/dL entries with mmol/L from LibreLinkUp/Health Connect is
        // summarised correctly instead of being split across bands or refused.
        val out = normaliseGlucoseRows(listOf(glucose(126.1274, "mg/dL", 1), glucose(7.0, "mmol/L", 2)))
        assertEquals(out[0].value, out[1].value, 1e-9)
    }

    // TWIN: iOS TwinLogicTests; the server's existing mmol/L consensus vectors.
    @Test fun glucose_consensus_edges_match_counts_and_flat_time_segments() {
        val fixture = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_summary_policy_v1.json").readText()
        ).asJsonObject.getAsJsonArray("consensus").first { it.asJsonObject["unit"].asString == "mmol/L" }.asJsonObject
        val values = fixture.getAsJsonArray("values").map { it.asDouble }
        val indices = fixture.getAsJsonArray("indices").map { it.asInt }
        values.zip(indices).forEach { (value, expected) ->
            assertEquals(expected, glucoseBandIndex(value))
            val rows = listOf(glucoseAt("2026-10-16T08:00:00Z", value), glucoseAt("2026-10-16T08:15:00Z", value))
            val weights = timeWeightedTir(rows)!!
            weights.forEachIndexed { i, fraction -> assertEquals(if (i == expected) 1.0 else 0.0, fraction, 1e-12) }
        }
        assertEquals(listOf(1, 2, 2, 2, 1), glucoseBandCounts(values).toList())
        // Inclusivity changes point/flat ownership, not the duration of non-flat crossings.
        for ((a, b) in listOf(3.9 to 13.9, 13.9 to 3.9)) {
            val weights = timeWeightedTir(listOf(glucoseAt("2026-10-16T08:00:00Z", a), glucoseAt("2026-10-16T09:00:00Z", b)))!!
            assertEquals(0.61, weights[2], 1e-12)
            assertEquals(0.39, weights[3], 1e-12)
        }
    }

    // TWIN: iOS TwinLogicTests; the server's mg/dL consensus vectors.
    @Test fun glucose_consensus_edges_in_mg_per_dl() {
        val fixture = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_summary_policy_v1.json").readText()
        ).asJsonObject.getAsJsonArray("consensus").first { it.asJsonObject["unit"].asString == "mg/dL" }.asJsonObject
        val values = fixture.getAsJsonArray("values").map { it.asDouble }
        val indices = fixture.getAsJsonArray("indices").map { it.asInt }
        assertEquals(indices, values.map { glucoseBandIndex(it, "mg/dL") })
        assertEquals(listOf(1, 2, 2, 2, 1), glucoseBandCounts(values, "mg/dL").toList())
        val flat = timeWeightedTir(
            listOf(glucoseAt("2026-10-16T08:00:00Z", 180.0), glucoseAt("2026-10-16T08:15:00Z", 180.0)), "mg/dL")!!
        assertEquals(1.0, flat[2], 1e-12)
    }

    @Test fun a_reading_entered_on_a_mg_per_dl_cut_point_keeps_its_band() {
        // 70 mg/dL is stored in mmol/L and comes back as 69.99999999999999, which is "Low".
        val out = normaliseGlucoseRows(listOf(54.0, 70.0, 180.0, 250.0).mapIndexed { i, v -> glucose(v, "mg/dL", i) }, "mg/dL")
        assertEquals(listOf(54.0, 70.0, 180.0, 250.0), out.map { it.value })
        assertEquals(listOf(1, 2, 2, 3), out.map { glucoseBandIndex(it.value, "mg/dL") })
    }

    // TWIN: web units.test.ts ↔ iOS TwinLogicTests.
    @Test fun interval_scales_are_the_temperatures() {
        for ((metric, unit, expected) in listOf(
            Triple("temperature", "°C", true), Triple("temperature", "°F", true), Triple("temperature", null, true),
            Triple("other", "°F", true), Triple("other", "celsius", true), Triple("other", "", false),
            Triple("other", null, false), Triple("other", "ml", false), Triple("weight", "kg", false),
            Triple("blood_glucose", "mg/dL", false), Triple("heart_rate", "bpm", false),
        )) assertEquals("$metric $unit", expected, com.dossiermd.ui.isIntervalScale(metric, unit))
    }

    // --- Growth: monthsBetween (twin of web growth.ts / iOS GrowthScreen.swift) -------------

    @Test
    fun months_between_adds_a_signed_day_fraction_without_decrementing_the_month() {
        // The defect: the month difference was decremented AND a negative day fraction added,
        // so the partial month came off twice and every such age was ~1 month too young.
        // Born 20 Mar, weighed 10 May = 51 days ≈ 1.68 months (the bug reported 0.667).
        assertEquals(1.6667, monthsBetween("2024-03-20", "2024-05-10"), 1e-3)
        // A measurement inside the first month is no longer clamped to zero.
        assertEquals(0.8333, monthsBetween("2020-01-15", "2020-02-10"), 1e-3)
        // web growth.test.ts pins this same case at 6 + (10-15)/30.
        assertEquals(5.8333, monthsBetween("2020-01-15", "2020-07-10"), 1e-3)
        // Cases the fix must NOT move.
        assertEquals(0.0, monthsBetween("2020-01-01", "2020-01-01"), 1e-9)
        assertEquals(12.0, monthsBetween("2020-01-15", "2021-01-15"), 1e-9)
        assertEquals(3.1667, monthsBetween("2020-01-15", "2020-04-20"), 1e-3)
        // A target before the birth date still clamps to zero.
        assertEquals(0.0, monthsBetween("2020-06-01", "2020-01-01"), 1e-9)
    }

    @Test
    fun a_median_infant_reads_as_the_fiftieth_percentile_not_the_ninety_fourth() {
        // End-to-end guard on the clinical consequence: with the double-subtraction, a boy of
        // exactly median weight for his true age was plotted a month young against the steep
        // WHO 0-2mo anchors and reported at ~93rd-94th percentile.
        val weight = GROWTH_CHARTS.first { it.metric == "weight" }
        val months = monthsBetween("2024-03-20", "2024-05-10")
        val medianAtTrueAge = bandAt(weight.bands.getValue("male"), months).p50
        assertEquals(50, estimatePercentile(weight, "male", months, medianAtTrueAge))
        // And the same weight judged a month young is emphatically not median — this is the
        // number the screen used to print, kept here so the regression is unmistakable.
        assertEquals(93, estimatePercentile(weight, "male", months - 1.0, medianAtTrueAge))
    }

    // -------------------------------------------------------------------------
    // The ACCOUNT timezone decides what "today" is, not the device.
    // TWIN: web `today()` in web/src/lib/utils.ts.
    // -------------------------------------------------------------------------

    /**
     * REGRESSION. `today()` was `LocalDate.now()` — the DEVICE zone — while every rendered date
     * went through `displayZone()`, and several screens wrote its result into a medical record as
     * a calendar day (`night_of`, `collected_on`, `logged_on`, `started_at`).
     *
     * Two zones, not one: Kiritimati is UTC+14 and Midway UTC-11, so at EVERY instant at least one
     * of them is on a different calendar day from UTC. Kiritimati alone would pass pre-fix for part
     * of the day, which is how a test like this ends up green and useless.
     */
    @Test
    fun today_answers_in_the_account_zone_not_the_device_zone() {
        val prev = DateFormatPrefs.timeZone
        try {
            val utcDate = LocalDate.now(java.time.ZoneId.of("UTC"))
            var differedFromUtc = 0
            for (zone in listOf("Pacific/Kiritimati", "Pacific/Midway")) {
                DateFormatPrefs.timeZone = zone
                val expected = LocalDate.now(java.time.ZoneId.of(zone))
                assertEquals(expected.toString(), today())
                assertEquals(expected, todayDate())
                if (expected != utcDate) differedFromUtc++
            }
            assertTrue(
                "neither extreme zone differed from UTC, so this run could not prove the " +
                    "account zone is consulted at all",
                differedFromUtc > 0,
            )
        } finally {
            DateFormatPrefs.timeZone = prev
        }
    }

    /**
     * REGRESSION. `sleepWindow`'s `today` default anchored on the device zone, while web's default
     * is the account-zone `today()` (`web/src/lib/sleep.ts`) — a live twin violation. A night
     * logged "today" in the patient's own zone fell outside the window.
     */
    @Test
    fun sleep_window_anchors_on_the_account_zone() {
        val prev = DateFormatPrefs.timeZone
        try {
            val utcDate = LocalDate.now(java.time.ZoneId.of("UTC"))
            var proved = false
            for (zone in listOf("Pacific/Kiritimati", "Pacific/Midway")) {
                DateFormatPrefs.timeZone = zone
                val accountToday = LocalDate.now(java.time.ZoneId.of(zone))
                if (accountToday == utcDate) continue // agrees with UTC at this instant
                proved = true
                val tonight = night("z", accountToday.toString())
                assertEquals(listOf("z"), sleepWindow(listOf(tonight), 7).map { it.id })
            }
            assertTrue("neither extreme zone differed from UTC on this run", proved)
        } finally {
            DateFormatPrefs.timeZone = prev
        }
    }

    /**
     * CHARACTERISATION, deliberately NOT labelled a regression: `isoAtLocal` does not exist before
     * the fix, so it cannot fail beforehand. What it pins is the behaviour that replaced a
     * genuinely wrong helper — `NotificationsScreen.isoAt` read `.toInstant(ZoneOffset.UTC)`, so a
     * dose typed as 14:30 BST was stored as 14:30Z and rendered back as 15:30. The app changed the
     * time the patient had just entered, on a MEDICATION record.
     */
    @Test
    fun iso_at_local_stores_the_instant_the_typed_clock_time_actually_names() {
        val prev = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Europe/London"
            // July -> BST (UTC+1), so 14:30 local is 13:30Z.
            assertEquals("2026-07-15T13:30:00Z", isoAtLocal("2026-07-15", "14:30"))
            // And it round-trips: what is read back in the account zone is what was typed.
            assertEquals(
                "14:30",
                java.time.Instant.parse(isoAtLocal("2026-07-15", "14:30"))
                    .atZone(displayZone())
                    .toLocalTime()
                    .toString(),
            )
            // A winter date is GMT, so the same clock time is a different instant.
            assertEquals("2026-01-15T14:30:00Z", isoAtLocal("2026-01-15", "14:30"))
        } finally {
            DateFormatPrefs.timeZone = prev
        }
    }

    // -------------------------------------------------------------------------
    // measurementValueAllowed: web/src/lib/measurementBounds.ts ↔ this ↔ iOS
    // UI/Metrics.swift. All three gate a keystroke; on iOS it is the ONLY sign
    // check in the Save gate, so a divergence there silently changes what saves.
    // -------------------------------------------------------------------------

    /**
     * REGRESSION. The sign comes from the decimal parse. Exponents are outside the shared
     * input contract, while a small positive decimal remains allowed.
     *
     * This is also the function's FIRST test on Android: it was a three-way twin that nothing
     * pinned on any platform.
     */
    @Test
    fun measurement_value_allowed_judges_the_sign_by_the_parse() {
        // The shared decimal contract rejects exponents; write the small value in decimal form.
        assertFalse(measurementValueAllowed("weight", "1e-3"))
        assertFalse(measurementValueAllowed("weight", "1E-3"))
        assertTrue(measurementValueAllowed("weight", "0.001"))
        // A genuine negative still is not allowed.
        assertFalse(measurementValueAllowed("weight", "-1"))
        assertFalse(measurementValueAllowed("weight", "-1e3"))
        assertFalse(measurementValueAllowed("blood_pressure", "−1"))

        // Custom series may be signed.
        assertTrue(measurementValueAllowed("other", "-1"))

        // Mid-typing states keep the hyphen rule: allowing them would let the field settle on "-"
        // and swallow every digit typed after it.
        assertFalse(measurementValueAllowed("weight", "-"))
        assertFalse(measurementValueAllowed("weight", "1e-"))
        // The field must stay clearable.
        assertTrue(measurementValueAllowed("weight", ""))

        // And the comma decimal this screen already submits with parses here too, so a European
        // keypad's "1,5" is judged as the positive number it is rather than by luck.
        assertTrue(measurementValueAllowed("weight", "1,5"))
    }

    // Twin: iOS IntegrationsScreen.swift POLL_FAILURE_BACKOFF = 30 / settledPollDelay; web
    // refetchInterval 30_000 while the query is in error.
    @Test
    fun a_failed_poll_backs_off_to_the_same_30_s_as_ios_and_web() {
        assertEquals(30_000L, POLL_FAILURE_BACKOFF_MS)
        assertEquals(30_000L, settledPollDelayMs(failed = true, intervalMs = 2_000))
        assertEquals(2_000L, settledPollDelayMs(failed = false, intervalMs = 2_000))
        // A cadence already slower than the backoff is not sped up by a failure.
        assertEquals(45_000L, settledPollDelayMs(failed = true, intervalMs = 45_000))
    }

    // Twin: iOS BackgroundExports.swift canPrepareExport; web BackgroundExports.tsx
    // `request.isPending || !listKnown`. The server does not dedupe a pending export, so Prepare is
    // offered only over a KNOWN list and never while one is being sent.
    @Test
    fun prepare_export_is_offered_only_over_a_known_list_like_ios_and_web() {
        assertFalse(canPrepareExport(loading = true, failed = false, known = true, preparing = false))
        assertFalse(canPrepareExport(loading = false, failed = true, known = true, preparing = false))
        assertFalse(canPrepareExport(loading = false, failed = false, known = false, preparing = false))
        assertFalse(canPrepareExport(loading = false, failed = false, known = true, preparing = true))
        assertTrue(canPrepareExport(loading = false, failed = false, known = true, preparing = false))
    }

    // Twin: iOS BackgroundExports.swift prepareExportFailure — the timeout copy is verbatim. A
    // Prepare that got no answer may still have started the job, so it must not read as "failed".
    @Test
    fun a_timed_out_prepare_says_the_same_as_ios() {
        assertEquals(
            "DossierMD didn't answer in time, so we can't tell whether the archive started. " +
                "Check the list below before preparing another.",
            prepareExportFailure("archive", java.net.SocketTimeoutException()),
        )
        assertEquals(
            "Couldn't start the backup: try again.",
            prepareExportFailure("backup", IllegalStateException()),
        )
    }

    // TWIN: web/src/lib/emailVerification.test.ts ↔ ios/DossierMDTests/TwinLogicTests.swift.
    // ASCII-only normalization and every copy/error vector must agree on all three clients.
    @Test
    fun email_verification_normalises_pasted_codes() {
        assertEquals("012345", normalizeCode(" 012 345 "))
        assertEquals("012345", normalizeCode("012-345"))
        assertEquals("012345", normalizeCode("\t012345\n"))
        assertEquals("012345", normalizeCode("012\u0085345"))
        assertEquals("012345", normalizeCode("\ufeff012345"))
        assertEquals("012345", normalizeCode("012\u00a0345"))
        assertEquals("", normalizeCode("０１２３４５"))
    }

    @Test
    fun email_verification_accepts_exactly_six_ascii_digits() {
        assertEquals(6, CODE_LENGTH)
        assertTrue(isCompleteCode("012345"))
        assertTrue(isCompleteCode("012 345"))
        assertTrue(isCompleteCode("012\u0085345"))
        assertFalse(isCompleteCode("01234"))
        assertFalse(isCompleteCode("0123456"))
        assertFalse(isCompleteCode("01234a"))
        assertFalse(isCompleteCode("０１２３４５"))
    }

    @Test
    fun email_verification_maps_status_to_badge_and_action() {
        assertEquals("Verified", emailBadge("verified"))
        assertEquals("Unverified", emailBadge("unverified"))
        assertNull(emailBadge("unchecked"))
        assertTrue(canVerify("unverified"))
        assertFalse(canVerify("verified"))
        assertFalse(canVerify("unchecked"))
    }

    @Test
    fun email_verification_pins_the_shared_copy() {
        assertEquals("That code is wrong or has expired.", CODE_INVALID_COPY)
        assertEquals("We sent a 6-digit code to a@b.c.", codeSentCopy("a@b.c"))
        assertEquals("If this address can be used, we sent a 6-digit code to a@b.c.", changeCodeSentCopy("a@b.c"))
        assertEquals("Didn't get it? Resend", RESEND_COPY)
        assertEquals("Verified", VERIFIED_COPY)
        assertEquals("Unverified", UNVERIFIED_COPY)
        assertEquals("Waiting for confirmation", PENDING_COPY)
    }

    @Test
    fun email_verification_recognises_the_verification_sent_body() {
        assertTrue(isVerificationSent(mapOf("status" to "verification_sent")))
        assertFalse(isVerificationSent(mapOf("access_token" to "x")))
        assertFalse(isVerificationSent(null))
    }

    private fun emailCodeError(status: Int = 400, detail: Any? = null): HttpException =
        HttpException(
            Response.error<Unit>(
                status,
                Gson().toJson(mapOf("detail" to detail)).toResponseBody("application/json".toMediaType()),
            ),
        )

    @Test
    fun email_code_error_uses_invalid_code_copy_even_with_a_server_message() {
        val error = emailCodeError(detail = mapOf("code" to "code_invalid", "message" to "server detail"))
        assertEquals("That code is wrong or has expired.", codeErrorMessage(error))
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(error))
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.isApiRejection(error))
        assertFalse(com.dossiermd.ui.outcomeUnknown(error))
    }

    @Test
    fun email_code_error_preserves_terminal_server_messages() {
        listOf(
            "signup_unavailable" to "This sign-up can no longer be completed. Sign in, or reset your password.",
            "email_unavailable" to "That address can no longer be used. Try a different one.",
            "other_failure" to "This request can no longer be completed.",
        ).forEach { (code, message) ->
            assertEquals(message, codeErrorMessage(emailCodeError(detail = mapOf("code" to code, "message" to message))))
        }
    }

    @Test
    fun email_code_error_uses_invalid_code_copy_without_a_structured_code() {
        listOf(null, "legacy detail", mapOf("message" to "legacy message")).forEach { detail ->
            assertEquals("That code is wrong or has expired.", codeErrorMessage(emailCodeError(detail = detail)))
        }
    }

    @Test
    fun email_code_error_leaves_other_errors_to_the_callers_generic_copy() {
        listOf(
            emailCodeError(detail = mapOf("code" to "signup_unavailable")),
            emailCodeError(detail = mapOf("code" to "signup_unavailable", "message" to 123)),
            emailCodeError(500, mapOf("code" to "signup_unavailable", "message" to "server detail")),
            IllegalStateException("offline"),
        ).forEach { error -> assertNull(codeErrorMessage(error)) }
    }

    private fun backendBetaKeys(): Set<String> {
        val file = File(repoRoot(), "app/services/integration_registry.py")
        val source = file.readText()
        val calls = Regex("""(?m)^    IntegrationDef\(\s*"([a-z_]+)"([\s\S]*?)^    \),""")
            .findAll(source).toList()
        val count = Regex("""(?m)^    IntegrationDef\(""").findAll(source).count()
        check(count > 0 && calls.size == count) {
            "IntegrationDef parser is stale in ${file.path}: ${calls.size} of $count calls"
        }
        return calls.filter {
            Regex("""(?m)^\s*beta=True,\s*$""").containsMatchIn(it.groupValues[2])
        }.map { it.groupValues[1] }.toSet()
    }

    @Test
    fun the_android_beta_integrations_match_the_backend_registry() {
        assertEquals(backendBetaKeys(), BETA_INTEGRATIONS)
        for (key in listOf("libreview", "health_connect", "samsung_health", "apple_health", "file_import", "whoop", "garmin")) {
            assertFalse(key in BETA_INTEGRATIONS)
        }
    }

    @Test fun sleepSourceLabelIsOneRuleOnEverySurface() {
        assertNull(sleepSourceLabel("manual", null))
        assertNull(sleepSourceLabel("manual", "Oura"))
        assertEquals("Device · Oura", sleepSourceLabel("device", "Oura"))
        assertEquals("Health app · Polar", sleepSourceLabel("health_app", "Polar"))
        assertEquals("Health app", sleepSourceLabel("health_app", null))
    }

    // 2026-11-12 AI assistants: a reading an assistant logged names it, never "assistant".
    // TWIN: web schedule.test.ts ↔ iOS TwinLogicTests.swift.
    @Test fun assistantSourceLabelNamesTheAssistant() {
        assertEquals("Assistant · Claude (claude.ai)", com.dossiermd.ui.sourceLabel("assistant", null, "Claude (claude.ai)"))
        assertEquals("Assistant", com.dossiermd.ui.sourceLabel("assistant", null))
    }
    // --- Hubs (twins: web/src/lib/hubs.test.ts ↔ iOS TwinLogicTests.swift `// Hubs`) ---------------
    // Vectors copied VERBATIM from the hubs plan (twins T1–T6). The three
    // suites must hold the same cases — change all three together.
    private val hubTestWindow =
        ResolvedWindow(start = "2026-06-30T00:00:00Z", end = "2026-09-28T00:00:00Z", preset = "90d")

    private fun hubResult(
        kind: String,
        status: String = "ok",
        reason: String? = null,
        stat: StatData? = null,
        correlation: CorrelationData? = null,
        series: SeriesData? = null,
        window: ResolvedWindow = hubTestWindow,
    ) = TileResult(
        tile_id = "t",
        kind = kind,
        status = status,
        reason = reason,
        window = window,
        stat = stat,
        correlation = correlation,
        series = series,
    )

    @Test
    fun hubs_t1_breakpoints_and_columns() {
        assertEquals("desktop", hubBreakpoint(1024))
        assertEquals("tablet", hubBreakpoint(1023))
        assertEquals("tablet", hubBreakpoint(600))
        assertEquals("phone", hubBreakpoint(599))
        assertEquals(HubColumns(4, 2), hubColumns("half", "desktop"))
        assertEquals(HubColumns(2, 1), hubColumns("quarter", "tablet"))
        assertEquals(HubColumns(1, 1), hubColumns("full", "phone"))
        // A missing width reads as half.
        assertEquals(HubColumns(4, 2), hubColumns(null, "desktop"))
        // The full table.
        assertEquals(HubColumns(4, 1), hubColumns("quarter", "desktop"))
        assertEquals(HubColumns(4, 4), hubColumns("full", "desktop"))
        assertEquals(HubColumns(2, 1), hubColumns("half", "tablet"))
        assertEquals(HubColumns(2, 2), hubColumns("full", "tablet"))
        assertEquals(HubColumns(1, 1), hubColumns("quarter", "phone"))
        assertEquals(HubColumns(1, 1), hubColumns("half", "phone"))
    }

    @Test
    fun hubs_t2_tile_status_messages() {
        assertEquals(
            "Not enough overlapping days yet — 9 of 14.",
            tileStatusMessage("insufficient", "not_enough_days", TileDetail(have = 9, need = 14)),
        )
        assertNull(tileStatusMessage("ok", null, null))
        assertEquals("This journal is private.", tileStatusMessage("forbidden", "journal_private", null))
        assertEquals("Not enough data yet.", tileStatusMessage("insufficient", "not_enough_days", null))
        // The full table.
        assertNull(tileStatusMessage("client", "anything", null))
        assertEquals("No data in this window yet.", tileStatusMessage("empty", null, null))
        assertEquals("No data in this window yet.", tileStatusMessage("empty", "window_too_long", null))
        assertEquals(
            "Not enough readings to compare yet — 3 of 5.",
            tileStatusMessage("insufficient", "not_enough_readings", TileDetail(have = 3, need = 5)),
        )
        assertEquals("Not enough data yet.", tileStatusMessage("insufficient", null, null))
        assertEquals(
            "Only available for windows up to 90 days.",
            tileStatusMessage("unavailable", "window_too_long", null),
        )
        assertEquals(
            "Too much data for this window — choose a shorter one.",
            tileStatusMessage("unavailable", "too_much_data", null),
        )
        assertEquals(
            "Still preparing long-range data — try a shorter window.",
            tileStatusMessage("unavailable", "rollups_incomplete", null),
        )
        assertEquals(
            "Something this tile uses no longer exists.",
            tileStatusMessage("unavailable", "reference_missing", null),
        )
        assertEquals("This tile couldn't be loaded.", tileStatusMessage("unavailable", "internal_error", null))
        assertEquals("This tile couldn't be loaded.", tileStatusMessage("unavailable", null, null))
        assertEquals("Hidden because it's marked private.", tileStatusMessage("forbidden", "private_item", null))
        assertEquals("You don't have access to this.", tileStatusMessage("forbidden", null, null))
        assertEquals(
            "No reference range is set for this series.",
            tileStatusMessage("unavailable", "no_reference_band", null),
        )
        // An unknown status falls back to the `unavailable` default.
        assertEquals("This tile couldn't be loaded.", tileStatusMessage("pending", "window_too_long", null))
    }

    @Test
    fun hubs_t3_correlation_strength_labels() {
        assertEquals("Moderate positive link", correlationStrengthLabel("moderate", "positive", false))
        assertEquals("Strong negative link", correlationStrengthLabel("strong", "negative", false))
        assertEquals("No clear link", correlationStrengthLabel("strong", "positive", true))
        assertEquals("No clear link", correlationStrengthLabel("none", "none", false))
        assertEquals("Weak positive link", correlationStrengthLabel("weak", "positive", false))
        assertEquals("An association, not a cause.", CORRELATION_CAPTION)
    }

    @Test
    fun hubs_t4_tile_kind_labels_and_groups() {
        assertEquals(
            listOf(
                TileKindGroup("At a glance", listOf("stat", "chart", "adherence", "lab_trend", "sleep", "mood", "appointments", "note")),
                TileKindGroup("Analysis", listOf("overlay", "correlation", "compare")),
                TileKindGroup(
                    "Condition panels",
                    listOf(
                        "glucose", "insulin", "carbs", "triggers", "stand_test", "episodes", "assessment",
                        "documents", "screening", "medications",
                    ),
                ),
            ),
            TILE_KIND_GROUPS,
        )
        assertEquals(
            mapOf(
                "stat" to "Number", "chart" to "Chart", "adherence" to "Adherence", "lab_trend" to "Lab trend",
                "sleep" to "Sleep", "mood" to "Mood", "appointments" to "Appointments", "note" to "Note",
                "overlay" to "Overlay chart", "correlation" to "Correlation", "compare" to "Compare periods",
                "glucose" to "Glucose (time in range)", "insulin" to "Insulin", "carbs" to "Carbs",
                "triggers" to "Trigger finder", "stand_test" to "Stand test", "episodes" to "Episodes",
                "assessment" to "Questionnaire scores", "documents" to "Documents", "screening" to "Screening",
                "medications" to "Medications",
            ),
            TILE_KIND_LABELS,
        )
        assertEquals(setOf("overlay", "correlation", "compare"), ANALYSIS_KINDS)
    }

    @Test
    fun hubs_t5_tile_descriptions() {
        assertEquals(
            "Weight: 82 kg",
            tileDescription("stat", "Weight", hubResult("stat", stat = StatData(stat = "latest", value = 82.0, unit = "kg"))),
        )
        assertEquals(
            "Blood pressure: 120/80 mmHg",
            tileDescription(
                "stat",
                "Blood pressure",
                hubResult("stat", stat = StatData(stat = "latest", value = 120.0, value2 = 80.0, unit = "mmHg")),
            ),
        )
        assertEquals(
            "Sleep vs mood: Moderate positive link, r = 0.42, 38 days.",
            tileDescription(
                "correlation",
                "Sleep vs mood",
                hubResult(
                    "correlation",
                    correlation = CorrelationData(
                        x_label = "Sleep", y_label = "Mood", n = 38, r = 0.4234, likely_chance = false,
                        strength = "moderate", direction = "positive", day_basis = "local",
                    ),
                ),
            ),
        )
        // Any non-ok status reads "{title}: {tileStatusMessage}".
        assertEquals(
            "Mood: This journal is private.",
            tileDescription("mood", "Mood", hubResult("mood", status = "forbidden", reason = "journal_private")),
        )
        // Other ok kinds read as their title.
        assertEquals("Sleep", tileDescription("sleep", "Sleep", hubResult("sleep")))
        // A `client` status's description is its title.
        assertEquals("Glucose", tileDescription("glucose", "Glucose", hubResult("glucose", status = "client")))
    }

    @Test
    fun hubs_t5_chart_and_overlay_descriptions() {
        // Preset days, or elapsed custom days rounded to the nearest day;
        // `all` renders as "all time". UTC date boundaries must not add a day in another zone.
        val glucose = SeriesData(
            series = listOf(
                SeriesPayload(ref = SeriesRef(domain = "measurement", key = "blood_glucose"), label = "Blood glucose", grain = "hour"),
            ),
        )
        assertEquals(
            "Glucose: Blood glucose, hourly ranges over 90 days.",
            tileDescription("chart", "Glucose", hubResult("chart", series = glucose)),
        )
        val sugarAndCarbs = SeriesData(
            series = listOf(
                SeriesPayload(ref = SeriesRef(domain = "measurement", key = "blood_glucose"), label = "Blood glucose", grain = "day"),
                SeriesPayload(ref = SeriesRef(domain = "nutrition", key = "carbs_g"), label = "Carbs", grain = "day"),
            ),
        )
        val allTime = ResolvedWindow(start = "2019-01-01T00:00:00Z", end = "2026-09-28T00:00:00Z", preset = "all")
        assertEquals(
            "Sugar & carbs: Blood glucose, Carbs, daily values over all time.",
            tileDescription("overlay", "Sugar & carbs", hubResult("overlay", series = sugarAndCarbs, window = allTime)),
        )
        // Custom window: inclusive date span (1–31 Jan = 31 days).
        val january = ResolvedWindow(start = "2026-01-01T00:00:00Z", end = "2026-01-31T23:59:59Z")
        assertEquals(
            "Glucose: Blood glucose, hourly ranges over 31 days.",
            tileDescription("chart", "Glucose", hubResult("chart", series = glucose, window = january)),
        )
        val daily = glucose.copy(series = glucose.series.map { it.copy(grain = "day") })
        // Verbatim web hubs.test.ts vectors: Zurich, New York across DST, and one UTC day.
        listOf(
            ResolvedWindow("2025-12-31T23:00:00Z", "2026-01-31T22:59:59.999999Z") to
                "Glucose: Blood glucose, daily values over 31 days.",
            ResolvedWindow("2026-03-01T05:00:00Z", "2026-04-01T03:59:59.999999Z") to
                "Glucose: Blood glucose, daily values over 31 days.",
            ResolvedWindow("2026-01-01T00:00:00Z", "2026-01-01T23:59:59.999999Z") to
                "Glucose: Blood glucose, daily values over 1 days.",
        ).forEach { (window, expected) ->
            assertEquals(expected, tileDescription("chart", "Glucose", hubResult("chart", series = daily, window = window)))
        }
        assertEquals(java.time.Instant.parse("2026-01-31T22:59:59.999999Z").toEpochMilli(),
            com.dossiermd.ui.hubInstantMs("2026-01-31T22:59:59.999999Z"))
    }

    @Test fun hubs_builder_uses_the_shared_fail_closed_operator_rule() {
        assertFalse(operatorFlagValue(emptyMap(), "hub_builder"))
        assertTrue(operatorFlagValue(mapOf("hub_builder" to true), "hub_builder"))
        assertFalse(operatorFlagValue(mapOf("hub_builder" to false), "hub_builder"))
        assertFalse(sessionWith().flag("hub_builder"))
    }

    @Test
    fun hubs_t5_rounding_is_half_away_from_zero() {
        // -0.425 → -0.43, 0.425 → 0.43, 82.45 → 82.5.
        assertEquals("-0.43", hubFixed(-0.425, 2))
        assertEquals("0.43", hubFixed(0.425, 2))
        assertEquals("82.5", hubNumber(82.45))
        assertEquals("-82.5", hubNumber(-82.45))
        assertEquals(
            "Weight: 82.5 kg",
            tileDescription("stat", "Weight", hubResult("stat", stat = StatData(stat = "latest", value = 82.45, unit = "kg"))),
        )
        assertEquals(
            "Steps vs sleep: Weak negative link, r = -0.43, 20 days.",
            tileDescription(
                "correlation",
                "Steps vs sleep",
                hubResult(
                    "correlation",
                    correlation = CorrelationData(
                        x_label = "Steps", y_label = "Sleep", n = 20, r = -0.425, likely_chance = false,
                        strength = "weak", direction = "negative", day_basis = "utc",
                    ),
                ),
            ),
        )
    }

    @Test
    fun hubs_t6_editor_copy() {
        assertEquals("Customize", HubCopy.CUSTOMIZE)
        assertEquals("Done", HubCopy.DONE)
        assertEquals("Add tile", HubCopy.ADD_TILE)
        assertEquals("Save", HubCopy.SAVE)
        assertEquals("Cancel", HubCopy.CANCEL)
        assertEquals("Remove tile", HubCopy.REMOVE_TILE)
        assertEquals("Move up", HubCopy.MOVE_UP)
        assertEquals("Move down", HubCopy.MOVE_DOWN)
        assertEquals("Size", HubCopy.SIZE)
        assertEquals("Share", HubCopy.SHARE)
        assertEquals("Print", HubCopy.PRINT)
        assertEquals("New hub", HubCopy.NEW_HUB)
        assertEquals("Start from a template", HubCopy.START_FROM_TEMPLATE)
        assertEquals("Add your first tile", HubCopy.ADD_FIRST_TILE)
        assertEquals("Hide this hub", HubCopy.HIDE_HUB)
        assertEquals("Show hidden hubs", HubCopy.SHOW_HIDDEN)
        assertEquals("Revert to template", HubCopy.REVERT_TO_TEMPLATE)
        assertEquals("Someone else changed this hub", HubCopy.CONFLICT_TITLE)
        assertEquals("Load theirs", HubCopy.LOAD_THEIRS)
        assertEquals("Keep mine", HubCopy.KEEP_MINE)
        assertEquals("Left out of the shared view", HubCopy.LEFT_OUT)
        assertEquals("Journals are never shared", HubCopy.DROP_JOURNAL)
        assertEquals("Marked private", HubCopy.DROP_PRIVATE)
        assertEquals(
            "This hub contains information from a private condition and cannot be shared.",
            HubCopy.SHARE_BLOCKED,
        )
        assertEquals("Editing needs a connection.", HubCopy.OFFLINE)
        assertEquals("Own window", HubCopy.OWN_WINDOW)
        assertEquals("Edit tile", HubCopy.EDIT_TILE)
        assertEquals("Delete hub", HubCopy.DELETE_HUB)
        assertEquals("Show this hub", HubCopy.SHOW_THIS_HUB)
        assertEquals("Hub name", HubCopy.HUB_NAME)
        assertEquals("Quarter width", HubCopy.WIDTH_QUARTER)
        assertEquals("Half width", HubCopy.WIDTH_HALF)
        assertEquals("Full width", HubCopy.WIDTH_FULL)
        assertEquals("Short", HubCopy.HEIGHT_SHORT)
        assertEquals("Tall", HubCopy.HEIGHT_TALL)
        assertEquals("Latest", HubCopy.STAT_LATEST)
        assertEquals("Average", HubCopy.STAT_MEAN)
        assertEquals("Lowest", HubCopy.STAT_MIN)
        assertEquals("Highest", HubCopy.STAT_MAX)
        assertEquals("Count", HubCopy.STAT_COUNT)
        assertEquals("In range", HubCopy.STAT_IN_RANGE)
        assertEquals("Previous period", HubCopy.COMPARE_PREVIOUS)
        assertEquals("Custom periods", HubCopy.COMPARE_CUSTOM)
        assertEquals("Before and after a change", HubCopy.COMPARE_REGIMEN)
        assertEquals("Before", HubCopy.BEFORE)
        assertEquals("After", HubCopy.AFTER)
        assertEquals("Same day", HubCopy.LAG_SAME_DAY)
        assertEquals("Next day", HubCopy.LAG_NEXT_DAY)
        assertEquals("Days are counted in your time zone.", HubCopy.DAY_BASIS_LOCAL)
        assertEquals("Days are counted in UTC.", HubCopy.DAY_BASIS_UTC)
        assertEquals("Each day is paired with the next day's Mood.", HubCopy.lagSentence("Mood"))
        assertEquals("Episodes", HubCopy.MARKER_EPISODES)
        assertEquals("Medication changes", HubCopy.MARKER_REGIMEN)
        assertEquals("Chart notes", HubCopy.MARKER_NOTES)
    }

    // TWIN: web/src/lib/hubs.test.ts ↔ iOS TwinLogicTests.swift.
    @Test fun hubResolvedCapabilityAndPresentation() {
        for (readiness in listOf("pending", "error", "resolved")) for (editable in listOf(false, true)) for (builder in listOf(false, true)) {
            assertEquals(readiness == "resolved" && editable && builder, hubCanBuild(editable, builder, readiness))
        }
        assertEquals("No hubs for Maya Ellison yet.", hubEmptyListMessage("Maya Ellison", false, false))
        assertEquals("No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard.", hubEmptyListMessage("Maya Ellison", true, false))
        assertEquals("No hubs for Maya Ellison yet. Start from a condition template or build your own dashboard.", hubEmptyListMessage("Maya Ellison", true, true))
        assertEquals("loading", tilePresentationState(null, true, false, null))
        assertEquals("error", tilePresentationState(null, false, true, null))
        assertEquals("unavailable", tilePresentationState(null, false, false, null))
        assertEquals("unavailable", tilePresentationState("forbidden", false, false, false))
        assertEquals("unavailable", tilePresentationState("forbidden", false, true, true))
        assertEquals("unavailable", tilePresentationState("unavailable", false, false, false))
        assertEquals("unavailable", tilePresentationState("insufficient", false, false, false))
        assertEquals("unavailable", tilePresentationState("future_status", false, false, false))
        assertEquals("empty", tilePresentationState("empty", false, false, false))
        assertEquals("populated", tilePresentationState("ok", false, false, true))
        assertEquals("empty", tilePresentationState("ok", false, false, false))
        assertEquals("unavailable", tilePresentationState("ok", false, false, null))
        assertEquals("loading", tilePresentationState("client", true, false, null))
        assertEquals("error", tilePresentationState("client", false, true, true))
        assertEquals("empty", tilePresentationState("client", false, false, false))
        assertEquals("populated", tilePresentationState("client", false, false, true))
        assertEquals("loading", tilePresentationState("client", false, false, null))
        assertEquals("error", tilePresentationState("empty", true, true, false))
        assertEquals(false, hubUsesConfiguredHeight("loading", false))
        assertEquals(true, hubUsesConfiguredHeight("loading", true))
        assertEquals(false, hubUsesConfiguredHeight("error", false))
        assertEquals(true, hubUsesConfiguredHeight("error", true))
        assertEquals(false, hubUsesConfiguredHeight("unavailable", false))
        assertEquals(true, hubUsesConfiguredHeight("unavailable", true))
        assertEquals(false, hubUsesConfiguredHeight("empty", false))
        assertEquals(true, hubUsesConfiguredHeight("empty", true))
        assertEquals(true, hubUsesConfiguredHeight("populated", false))
        assertEquals(true, hubUsesConfiguredHeight("populated", true))
        assertEquals("Dashboards for your recorded conditions, with related readings, results and documents.", HubCopy.INDEX_READ)
        assertEquals("Start from a condition template or build your own dashboard.", HubCopy.INDEX_BUILD)
        assertEquals("Build your first hub", HubCopy.FIRST_HUB_TITLE)
        assertEquals("Start from a condition template or build your own dashboard.", HubCopy.FIRST_HUB_BODY)
        assertEquals("This hub has no tiles yet", HubCopy.EMPTY_HUB_TITLE)
        assertEquals("Add available readings, results and panels, or start from a condition template.", HubCopy.EMPTY_BUILD_BODY)
        assertEquals("No hubs for {person} yet.", HubCopy.EMPTY_LIST_READ)
        assertEquals("No hubs for {person} yet. Add a supported ongoing condition to see its dashboard.", HubCopy.EMPTY_LIST_EDIT)
        assertEquals("No hubs for {person} yet. Start from a condition template or build your own dashboard.", HubCopy.EMPTY_LIST_BUILD)
        assertEquals("All hubs for {person} are hidden.", HubCopy.ALL_HIDDEN)
        assertEquals("No tiles are available in this view.", HubCopy.NO_VISIBLE_TILES)
        assertEquals("Dashboards are available for supported recorded conditions.", HubCopy.MORE_READ)
        assertEquals("Add a supported ongoing condition for {person} to see its dashboard.", HubCopy.MORE_EDIT)
        assertEquals("Add condition for {person}", HubCopy.ADD_CONDITION)
        assertEquals("Name this dashboard, then add the available tiles you want.", HubCopy.BLANK_HUB_BODY)
        assertEquals("The template is a starting layout. You can customize its available tiles.", HubCopy.TEMPLATE_BODY)
        assertEquals("This dashboard will be called “{title}”.", HubCopy.TEMPLATE_DEFAULT_NAME)
        assertEquals("No items are available to select.", HubCopy.NO_SELECTABLE_ITEMS)
        assertEquals("Loading available data…", HubCopy.LOADING_CHOICES)
        assertEquals("Couldn't load available data.", HubCopy.CHOICES_READ_ERROR)
        assertEquals("This panel uses available recorded data for this person.", HubCopy.PANEL_SETTINGS)
        assertEquals("Loading templates…", HubCopy.LOADING_TEMPLATES)
        assertEquals("Couldn't load the templates.", HubCopy.TEMPLATES_READ_ERROR)
        assertEquals("No templates are available.", HubCopy.NO_TEMPLATES)
        assertEquals("Loading this tile…", HubCopy.LOADING_TILE)
        assertEquals("Couldn't load this tile", HubCopy.TILE_READ_ERROR)
        assertEquals("No insulin doses recorded in this period.", HubCopy.NO_INSULIN)
        assertEquals("Record insulin", HubCopy.RECORD_INSULIN)
        assertEquals("No carbohydrate entries recorded in this period.", HubCopy.NO_CARBS)
        assertEquals("Add food", HubCopy.ADD_FOOD)
        assertEquals("No results recorded in this period.", HubCopy.NO_LABS)
        assertEquals("Add lab results", HubCopy.ADD_LABS)
        assertEquals("No documents linked to this condition.", HubCopy.NO_DOCUMENTS)
        assertEquals("Link a document", HubCopy.LINK_DOCUMENT)
        assertEquals("No numeric results are available to chart in this period.", HubCopy.NO_NUMERIC_LABS)
        assertEquals("This dashboard has no linked condition for its documents.", HubCopy.DOCUMENT_NEEDS_CONDITION)
        assertEquals("View {person}'s record", HubCopy.VIEW_PERSON)
        assertEquals("{action} for {person}", HubCopy.ACTION_PERSON)
        assertEquals("When dashboard building is available and you can edit this person's records, you can start from a condition template or customize the available tiles.", HubCopy.HELP_BUILDER)
        assertEquals("Supported ongoing conditions can provide a dashboard from a template.", HubCopy.HELP_TEMPLATES)
        assertEquals("View recorded dashboards and, when available, customize their tiles.", HubCopy.HELP_CATEGORY)
        assertEquals("Trigger analysis uses the last 180 days; the selected hub window does not apply.", HubCopy.TRIGGER_WINDOW)
        assertEquals("Stand-test summary uses all recorded tests; the selected hub window does not apply.", HubCopy.STAND_WINDOW)
        assertEquals("Saved dashboards as they were when this archive was made.", HubCopy.ARCHIVE_INTRO)
        assertEquals("No saved dashboards in this archive.", HubCopy.ARCHIVE_EMPTY)
    }

    // ---- The edit dialog's attempt key (twin of web idempotency.test.ts / iOS WriteSubmitTests) ----

    private val editBody = """{"name":"Fictional medicine","supply":{"on_hand":30.0}}"""

    @Test fun editAttemptKeyMintsAFreshKeyWithNothingPending() {
        val attempt = com.dossiermd.ui.editAttemptKey(null, editBody, mint = { "minted-1" })
        assertEquals(com.dossiermd.ui.EditAttempt("minted-1", editBody), attempt)
        // The default mint is inside the server's key grammar (an invalid key is silently ignored).
        assertTrue(Regex("^[A-Za-z0-9_-]{8,64}$").matches(com.dossiermd.ui.editAttemptKey(null, editBody).key))
    }

    @Test fun editAttemptKeyReusesThePendingKeyForAnIdenticalBody() {
        val pending = com.dossiermd.ui.EditAttempt("pending-1", editBody)
        assertEquals(pending, com.dossiermd.ui.editAttemptKey(pending, String(editBody.toCharArray()), mint = { "minted-1" }))
    }

    @Test fun editAttemptKeyMintsAFreshKeyForADifferentBody() {
        val pending = com.dossiermd.ui.EditAttempt("pending-1", editBody)
        val changed = editBody.replace("30.0", "29.0")
        val attempt = com.dossiermd.ui.editAttemptKey(pending, changed, mint = { "minted-1" })
        assertEquals(com.dossiermd.ui.EditAttempt("minted-1", changed), attempt)
        org.junit.Assert.assertNotEquals(pending.key, com.dossiermd.ui.editAttemptKey(pending, changed).key)
    }

}

// Real Settings/card behavior; kept in the task-owned test file.
@org.junit.runner.RunWith(org.robolectric.RobolectricTestRunner::class)
@org.robolectric.annotation.Config(sdk = [36], application = android.app.Application::class)
@org.robolectric.annotation.GraphicsMode(org.robolectric.annotation.GraphicsMode.Mode.NATIVE)
class EmailInSettingsTest {
    @get:org.junit.Rule val compose = androidx.compose.ui.test.junit4.v2.createComposeRule()
    private lateinit var api: com.dossiermd.ui.FakeApi
    private lateinit var repo: com.dossiermd.data.DossierMDRepository
    private val off = com.dossiermd.ui.emailInFixture()
    private val on = com.dossiermd.ui.emailInFixture(enabled = true, address = "fixture@inbound.example.test")

    @org.junit.Before fun setup() {
        com.dossiermd.ui.OfflineState.markOnline()
        api = com.dossiermd.ui.FakeApi().on("me/inbound-address", off).on("me/trusted-senders", "[]")
        repo = api.repository()
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("fake-access", "fake-refresh")) }
    }
    @org.junit.After fun cleanup() {
        try { compose.clearSessionStore(repo.tokens) }
        finally { api.stop(); com.dossiermd.ui.OfflineState.markOnline() }
    }

    private fun render() {
        compose.renderScreen {
            com.dossiermd.ui.ScreenColumn("Fixture settings") {
                com.dossiermd.ui.EmailInSettings(repo, com.dossiermd.ui.testSession().copy(featureFlags = mapOf("email_in" to true)), {})
            }
        }
    }

    private fun unscannedDisclosure(enabled: Boolean, disclosure: Boolean) {
        val fixture = if (disclosure) com.dossiermd.ui.emailInFixture(enabled = enabled)
            else """{"enabled":false,"attachments_scanned":false}"""
        api.on("me/inbound-address", fixture)
        render()
        compose.awaitText("This server doesn't check attachments for viruses. Only open files you were expecting.")
        if (disclosure) {
            compose.onNodeWithText(if (enabled) "Turn off" else com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).assertExists()
            compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_TEST_DISCLOSURE).assertExists()
        } else compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
    }

    @Test fun disabledAddressDisclosesUnscannedAttachments() = unscannedDisclosure(false, true)
    @Test fun enabledAddressDisclosesUnscannedAttachments() = unscannedDisclosure(true, true)
    @Test fun selfHostDisclosesUnscannedAttachmentsWithoutProcessor() = unscannedDisclosure(false, false)

    @Test fun scannedAddressSuppressesUnscannedNote() {
        api.on("me/inbound-address", off.replace("\"attachments_scanned\":false", "\"attachments_scanned\":true"))
        render()
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText("This server doesn't check attachments for viruses. Only open files you were expecting.").assertDoesNotExist()
    }

    @Test fun olderServerSuppressesUnscannedNote() {
        api.on("me/inbound-address", """{"enabled":true,"address":"legacy@example.test"}""")
        render()
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_UNAVAILABLE_NOTE)
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
        compose.onNodeWithText("legacy@example.test").assertDoesNotExist()
        compose.onNodeWithText("This server doesn't check attachments for viruses. Only open files you were expecting.").assertDoesNotExist()
    }

    @Test fun addressReadFailureIsNeverTurnedOffAndCanRetry() {
        api.on("me/inbound-address", """{"detail":"Fixture outage"}""", statusCode = 503)
        render()
        compose.awaitText("Couldn't load — pull again later.")
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
        api.on("me/inbound-address", off)
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_TEST_DISCLOSURE).assertExists()
    }

    @Test fun recoveryReadReplacesTheLastAddressMutationReceipt() {
        render()
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        api.onMethod("me/inbound-address", "POST", on)
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_CONSENT_LABEL).performScrollTo().performClick()
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).performScrollTo().performClick()
        compose.awaitText("fixture@inbound.example.test")
        api.on("me/inbound-address", com.dossiermd.ui.emailInFixture(enabled = true, address = "recovered@inbound.example.test", id = "recovered"))
        compose.runOnIdle {
            com.dossiermd.ui.OfflineState.markOffline(null)
            com.dossiermd.ui.OfflineState.markOnline()
        }
        compose.awaitText("recovered@inbound.example.test")
        compose.onNodeWithText("fixture@inbound.example.test").assertDoesNotExist()
    }

    @Test fun addressActionsRemainReachableAtLargeTextOnANarrowPhone() {
        api.on("me/inbound-address", on)
        compose.renderScreen(widthDp = 320, fontScale = 2f) {
            com.dossiermd.ui.ScreenColumn("Fixture settings") {
                com.dossiermd.ui.EmailInSettings(repo, com.dossiermd.ui.testSession().copy(featureFlags = mapOf("email_in" to true)), {})
            }
        }
        compose.awaitText("Your address")
        compose.onNodeWithText("Get a new address").performScrollTo().assertIsDisplayed()
        val offAction = compose.onNodeWithText("Turn off").performScrollTo().assertIsDisplayed()
        assertTrue("Turn off keeps a usable touch target", with(offAction.getUnclippedBoundsInRoot()) { (right - left).value >= 48f })
        offAction.performClick()
        compose.awaitText("Turn off email in?")
    }

    @Test fun copyAddressHasAnAccessibleDescriptionAndCopiesTheAddress() {
        api.on("me/inbound-address", on)
        render()
        compose.awaitText("Your address")
        org.robolectric.shadows.ShadowToast.reset()
        compose.onNodeWithContentDescription("Copy Your address").performScrollTo().assertIsDisplayed().performClick()
        compose.runOnIdle {
            val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
            val clipboard = context.getSystemService(android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
            assertEquals("fixture@inbound.example.test", clipboard.primaryClip?.getItemAt(0)?.text?.toString())
            assertEquals("Address copied", org.robolectric.shadows.ShadowToast.getTextOfLatestToast())
        }
    }

    @Test fun senderReadFailureKeepsAnExplicitRetry() {
        api.on("me/inbound-address", on)
            .on("me/trusted-senders", """{"detail":"Fixture outage"}""", statusCode = 503)
        render()
        compose.awaitText("Couldn't load — pull again later.")
        api.on("me/trusted-senders", """[{"id":"s1","address":"fixture@example.test","origin":"own","confirmed":true}]""")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Confirmed")
    }

    @Test fun enableRotateDisableRequireConfirmationAndShowReceipts() {
        render()
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        api.on("me/inbound-address", on).onMethod("me/inbound-address", "POST", on)
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_CONSENT_LABEL).performScrollTo().performClick()
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).performScrollTo().performClick()
        compose.awaitText("Your address")
        compose.onNodeWithText("Get a new address").performScrollTo().performClick()
        compose.awaitText("Get a new address?")
        assertEquals(1, api.requests.count { it == "POST me/inbound-address" })
        val rotated = com.dossiermd.ui.emailInFixture(enabled = true, address = "rotated@inbound.example.test", id = "rotated")
        api.on("me/inbound-address", rotated).onMethod("me/inbound-address", "POST", rotated)
        compose.onAllNodesWithText("Get a new address").onLast().performClick()
        compose.awaitText("rotated@inbound.example.test")
        compose.onNodeWithText("Turn off").performScrollTo().performClick()
        compose.awaitText("Turn off email in?")
        assertEquals(2, api.requests.count { it == "POST me/inbound-address" })
        api.on("me/inbound-address", off).onMethod("me/inbound-address", "POST", off)
        compose.onAllNodesWithText("Turn off").onLast().performClick()
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        assertEquals(3, api.requests.count { it == "POST me/inbound-address" })
        val actions = api.requestBodies.filter { it.first == "POST" }.map { com.google.gson.JsonParser.parseString(it.third).asJsonObject["action"].asString }
        assertEquals(listOf("enable", "rotate", "disable"), actions)
    }

    @Test fun uncertainSenderWriteRetainsInputAndDoesNotClaimFailure() {
        api.on("me/inbound-address", on)
            .onMethod("me/trusted-senders", "POST", """{"detail":"Fixture outage"}""", statusCode = 503)
        render()
        compose.awaitText("Email address")
        compose.onNodeWithText("Email address").performScrollTo().performTextInput("fixture@example.test")
        compose.onNodeWithText("Add").performScrollTo().performClick()
        compose.awaitText(com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("fixture@example.test").assertExists()
    }

    @Test fun addAndRemoveSenderShowChipsAndUseCanonicalReceipts() {
        val sender = """{"id":"s1","address":"fixture@example.test","origin":"own","confirmed":false}"""
        api.on("me/inbound-address", on).onMethod("me/trusted-senders", "POST", sender)
        render()
        compose.awaitText("Email address")
        compose.onNodeWithText("Copy").performScrollTo().performClick()
        assertEquals("Address copied", org.robolectric.shadows.ShadowToast.getTextOfLatestToast())
        compose.onNodeWithText("Email address").performScrollTo().performTextInput("fixture@example.test")
        api.on("me/trusted-senders", "[$sender]")
        compose.onNodeWithText("Add").performScrollTo().performClick()
        compose.awaitText("Pending")
        assertEquals("Confirmation sent to fixture@example.test", org.robolectric.shadows.ShadowToast.getTextOfLatestToast())
        compose.onNodeWithText("Email address").assertTextEquals("Email address", "")
        api.onMethod("me/trusted-senders/s1", "DELETE", "", statusCode = 204).on("me/trusted-senders", "[]")
        compose.onNodeWithContentDescription("Remove fixture@example.test").performScrollTo().performClick()
        compose.waitUntil(5_000) { api.requests.contains("DELETE me/trusted-senders/s1") }
        compose.awaitText("Add")
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Pending").fetchSemanticsNodes().isEmpty() }
    }

    @Test fun senderTrustedAtOnceDoesNotPromiseAConfirmationEmail() {
        // The server confirms a verified sign-in email immediately and sends no link.
        val sender = """{"id":"s1","address":"fixture@example.test","origin":"own","confirmed":true}"""
        api.on("me/inbound-address", on).onMethod("me/trusted-senders", "POST", sender)
        render()
        compose.awaitText("Email address")
        compose.onNodeWithText("Email address").performScrollTo().performTextInput("fixture@example.test")
        api.on("me/trusted-senders", "[$sender]")
        compose.onNodeWithText("Add").performScrollTo().performClick()
        compose.awaitText("Confirmed")
        compose.waitUntil(5_000) { org.robolectric.shadows.ShadowToast.getTextOfLatestToast() != null }
        assertEquals("Added fixture@example.test", org.robolectric.shadows.ShadowToast.getTextOfLatestToast())
    }

    @Test fun lateSenderSuccessCannotClearInputOrToastInAnotherSession() {
        api.on("me/inbound-address", on)
        val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
        val answer = kotlinx.coroutines.CompletableDeferred<Unit>()
        val oldApi = repo.rawApi
        repo.rebindApi(object : com.dossiermd.data.ApiService by oldApi {
            override suspend fun addTrustedSender(body: com.dossiermd.data.TrustedSenderCreate): com.dossiermd.data.TrustedSenderOut {
                entered.complete(Unit)
                kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) { answer.await() }
                return com.dossiermd.data.TrustedSenderOut("s1", body.address)
            }
        })
        val session = androidx.compose.runtime.mutableStateOf(com.dossiermd.ui.testSession().copy(featureFlags = mapOf("email_in" to true)))
        compose.renderScreen {
            com.dossiermd.ui.ScreenColumn("Fixture settings") {
                com.dossiermd.ui.EmailInSettings(repo, session.value, {})
            }
        }
        compose.awaitText("Email address")
        compose.onNodeWithText("Email address").performScrollTo().performTextInput("old@example.test")
        compose.onNodeWithText("Add").performScrollTo().performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        org.robolectric.shadows.ShadowToast.reset()
        api.on("me/inbound-address", off)
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("next-fake-access", "next-fake-refresh")) }
        compose.runOnIdle { answer.complete(Unit) }
        // The next login's card replaces this one at once, before the account itself is published.
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        assertNull(org.robolectric.shadows.ShadowToast.getTextOfLatestToast())
        compose.onNodeWithText("old@example.test").assertDoesNotExist()
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "next-user")) }
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText("old@example.test").assertDoesNotExist()
        compose.onNodeWithText(com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE).assertDoesNotExist()
    }

    @Test fun accountChangeDropsBothReadsAndSenderDraft() {
        api.on("me/inbound-address", on)
        val session = androidx.compose.runtime.mutableStateOf(com.dossiermd.ui.testSession().copy(featureFlags = mapOf("email_in" to true)))
        compose.renderScreen {
            com.dossiermd.ui.ScreenColumn("Fixture settings") {
                com.dossiermd.ui.EmailInSettings(repo, session.value, {})
            }
        }
        compose.awaitText("Your address")
        compose.onNodeWithText("Email address").performScrollTo().performTextInput("old-draft@example.test")
        api.on("me/inbound-address", off)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-user")) }
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText("fixture@inbound.example.test").assertDoesNotExist()
        compose.onNodeWithText("old-draft@example.test").assertDoesNotExist()
    }

    @Test fun settingsRootShowsCardAndReusesHelpCallback() {
        api.on("families/${com.dossiermd.ui.FAMILY_ID}/usage", """{"members_used":1,"users_used":1,"storage_used_bytes":0}""")
        val vm = com.dossiermd.ui.testViewModel(repo)
        var help = 0
        compose.renderScreen { com.dossiermd.ui.SettingsScreen(vm, com.dossiermd.ui.testSession().copy(featureFlags = mapOf("email_in" to true)), onOpenHelp = { help++ }) }
        compose.openSettingsSection("notifications")
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText("How to forward").performScrollTo().performClick()
        assertEquals(1, help)
        compose.onNodeWithText("Hide advanced").assertDoesNotExist()
    }

    @Test fun unavailableOwnersKeepHistoryButViewersNeverReadTheAddress() {
        api.on("families/${com.dossiermd.ui.FAMILY_ID}/usage", """{"members_used":1,"users_used":1,"storage_used_bytes":0}""")
        val vm = com.dossiermd.ui.testViewModel(repo)
        val session = androidx.compose.runtime.mutableStateOf(com.dossiermd.ui.testSession(role = "viewer"))
        var inbox = 0
        compose.renderScreen { com.dossiermd.ui.SettingsScreen(vm, session.value, onOpenInbox = { inbox++ }) }
        compose.awaitText("Advanced")
        compose.openSettingsSection("notifications")
        compose.onNodeWithText("Email in").assertDoesNotExist()
        assertFalse(api.requests.any { it.endsWith("me/inbound-address") })
        compose.runOnIdle { session.value = session.value.copy(role = "owner") }
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_UNAVAILABLE_NOTE)
        compose.onNodeWithText("Open Inbox").performScrollTo().performClick()
        assertEquals(1, inbox)
        compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
    }

}

@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class EmailInSessionWriteTest {
    @Test fun sharedFenceDropsLateSuccessAndFailureAfterSessionChange() = kotlinx.coroutines.test.runTest {
        for (failure in listOf(false, true)) {
            val body = com.dossiermd.ui.processorConsentAction("rotate", "v1", "a".repeat(64), "old-id", true, true, false)!!
            var generation: Long? = 1L
            var effects = 0
            val answer = kotlinx.coroutines.CompletableDeferred<Unit>()
            val result = async {
                runCatching {
                    com.dossiermd.ui.emailInSessionWrite(1L, { generation }) {
                        answer.await()
                        if (failure) throw java.net.SocketException("Fixture lost response")
                    }
                    assertEquals("v1", body.processor_consent!!.version)
                    assertEquals("a".repeat(64), body.processor_consent!!.fingerprint)
                    effects++
                }
            }
            runCurrent()
            generation = 2L
            answer.complete(Unit)
            val error = result.await().exceptionOrNull()
            assertTrue(error is kotlinx.coroutines.CancellationException)
            assertEquals(0, effects)
        }
    }

    @Test fun switchedSessionNeverSubmitsAndSameSessionPublishes() = kotlinx.coroutines.test.runTest {
        var calls = 0
        val error = runCatching { com.dossiermd.ui.emailInSessionWrite(1L, { 2L }) { calls++ } }.exceptionOrNull()
        assertTrue(error is kotlinx.coroutines.CancellationException)
        assertEquals(0, calls)
        com.dossiermd.ui.emailInSessionWrite(1L, { 1L }) { calls++ }
        assertEquals(1, calls)
    }

}

// ↔ web fileScan.test.ts ↔ iOS TwinLogicTests.swift (malware-scan file state; same literals)
class FileScanTwinTest {
    @Test fun copy_is_frozen() {
        assertEquals("Checking file…", com.dossiermd.ui.SCAN_PENDING_LABEL)
        assertEquals(
            "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle.",
            com.dossiermd.ui.SCAN_PENDING_HINT,
        )
        assertEquals("Removed", com.dossiermd.ui.SCAN_BLOCKED_LABEL)
        assertEquals(
            "This file didn't pass the security check, so it was removed. It was never shared.",
            com.dossiermd.ui.SCAN_BLOCKED_HINT,
        )
        assertEquals("This file is still being checked. It'll be ready in a minute or two.", com.dossiermd.ui.SCAN_PENDING_ERROR)
        assertEquals("This file was removed because it didn't pass the security check.", com.dossiermd.ui.SCAN_BLOCKED_ERROR)
        assertEquals(
            "A file didn't pass the security check and was removed. It was never shared.",
            com.dossiermd.ui.FILE_BLOCKED_NOTIFICATION,
        )
        assertEquals("File removed", com.dossiermd.ui.FILE_BLOCKED_TITLE)
        assertEquals("You can share this file once it's been checked.", com.dossiermd.ui.SHARE_WAIT_ERROR)
    }

    @Test fun labels() {
        assertEquals("Checking file…", com.dossiermd.ui.scanStatusLabel("pending"))
        assertEquals("Removed", com.dossiermd.ui.scanStatusLabel("blocked"))
        assertNull(com.dossiermd.ui.scanStatusLabel("clean"))
        assertNull(com.dossiermd.ui.scanStatusLabel("not_scanned"))
        assertNull(com.dossiermd.ui.scanStatusLabel(null))
    }

    // TWIN: web fileScan.test.ts ↔ iOS TwinLogicTests: a missing original is final.
    @Test fun missingOriginal() {
        assertEquals("Original not included", com.dossiermd.ui.FILE_UNAVAILABLE_LABEL)
        assertEquals("Original file was not included in the archive.", com.dossiermd.ui.FILE_UNAVAILABLE_ERROR)
        for (status in listOf("pending", "blocked", "clean", "not_scanned", null)) {
            assertEquals("Original not included", com.dossiermd.ui.scanStatusLabel(status, fileAvailable = false))
            assertFalse(com.dossiermd.ui.isFileServable(status, fileAvailable = false))
        }
        assertEquals("Removed", com.dossiermd.ui.scanStatusLabel("blocked", fileAvailable = true))
        assertTrue(com.dossiermd.ui.isFileServable("clean", fileAvailable = true))
        assertEquals(com.dossiermd.ui.FILE_UNAVAILABLE_ERROR, com.dossiermd.ui.scanErrorMessage(410, "file_unavailable"))
        assertNull(com.dossiermd.ui.scanErrorMessage(409, "file_unavailable"))
    }

    @Test fun servable() {
        assertTrue(com.dossiermd.ui.isFileServable("clean"))
        assertTrue(com.dossiermd.ui.isFileServable("not_scanned"))
        assertFalse(com.dossiermd.ui.isFileServable("pending"))
        assertFalse(com.dossiermd.ui.isFileServable("blocked"))
        // An older server sends no scan_status: its files are all served, so they stay servable.
        assertFalse(com.dossiermd.ui.isFileServable(null))
        assertFalse(com.dossiermd.ui.isFileServable("some_future_state"))
    }

    @Test fun errors() {
        assertEquals(com.dossiermd.ui.SCAN_PENDING_ERROR, com.dossiermd.ui.scanErrorMessage(409, "file_scan_pending"))
        assertEquals(com.dossiermd.ui.SCAN_BLOCKED_ERROR, com.dossiermd.ui.scanErrorMessage(410, "file_blocked"))
        assertNull(com.dossiermd.ui.scanErrorMessage(409, "something_else"))
        assertNull(com.dossiermd.ui.scanErrorMessage(404, "file_blocked"))
    }

    @Test fun poll_cadence() {
        assertEquals(5000L, com.dossiermd.ui.scanPollDelayMs(0))
        assertEquals(5000L, com.dossiermd.ui.scanPollDelayMs(119_999))
        assertEquals(30000L, com.dossiermd.ui.scanPollDelayMs(120_000))
        assertEquals(30000L, com.dossiermd.ui.scanPollDelayMs(599_999))
        assertNull(com.dossiermd.ui.scanPollDelayMs(600_000))
    }

    @Test fun nullable_bucket_is_a_gap_and_never_a_zero() {
        val missing = MeasurementDailyOut(member_id="m", metric_type="blood_glucose", day="2026-10-25", mean=null, min=null, max=null, total=null, count=0, n_total=1, excluded_unconvertible=1, unavailable_reason="no_convertible_values")
        assertNull(bucketToPoint(missing))
        assertNull(bucketToBand(missing))
        assertNull(bucketWeightedMean(listOf(missing)))
        val incomplete = missing.copy(count=1, unavailable_reason=null, mean=5.0, min=4.0, max=6.0)
        assertNull(bucketWeightedMean(listOf(incomplete)))
        assertNull(bucketToPoint(incomplete))
    }
    @Test fun overnight_samples_and_resp_average_are_canonical() {
        val start=java.time.Instant.parse("2026-10-16T00:00:00Z").toEpochMilli()
        val rows=listOf(12.0,18.0,999.0).mapIndexed { i,v -> MeasurementOut("resp$i","p","respiratory_rate",if(i == 0) "/min" else if(i == 1) null else "cups",java.time.Instant.ofEpochMilli(start+60000L*(i+1)).toString(),v,
            canonical_value=if(i<2) v else null,canonical_unit=if(i<2) "/min" else null,canonical_status=if(i<2) "ready" else "unconvertible",canonical_version=1) }
        val samples=samplesInWindow(rows,NightWindow(start,start+3600000))
        assertEquals(listOf(12.0,18.0),samples.map { it.value }); assertEquals(15.0,samples.map { it.value }.average(),0.0)
        assertTrue(samplesInWindow(listOf(rows.last()),NightWindow(start,start+3600000)).isEmpty())
    }

    // TWIN: web sleep.test.ts `sleepTargetMin` — the stored target is honoured only inside 240..840.
    @Test fun sleep_target_reads_the_stored_value_inside_the_allowed_range_else_8h() {
        fun member(target: Int?) = com.dossiermd.data.MemberDto("m", "Alex", sleep_target_min = target)
        assertEquals(480.0, com.dossiermd.ui.sleepTargetMin(null), 0.0)
        for (bad in listOf(null, 0, 100, 239, 841, 900)) {
            assertEquals("target $bad", 480.0, com.dossiermd.ui.sleepTargetMin(member(bad)), 0.0)
        }
        assertEquals(420.0, com.dossiermd.ui.sleepTargetMin(member(420)), 0.0)
        assertEquals(240.0, com.dossiermd.ui.sleepTargetMin(member(240)), 0.0)
        assertEquals(840.0, com.dossiermd.ui.sleepTargetMin(member(840)), 0.0)
    }

    @Test fun sleep_debt_and_the_today_tile_follow_the_stored_target() {
        fun night(day: String, minutes: Double) = com.dossiermd.data.SleepEntryOut(id = day, member_id = "m", night_of = day, duration_min = minutes, duration_basis = "reported")
        val nights = listOf(night("2026-10-01", 420.0), night("2026-10-02", 420.0))
        assertEquals(120.0, com.dossiermd.ui.sleepDebt(nights, 480.0)!!, 0.0)
        assertEquals(0.0, com.dossiermd.ui.sleepDebt(nights, 420.0)!!, 0.0)
        val today = java.time.LocalDate.parse("2026-10-02")
        val tile = com.dossiermd.ui.sleepTile(nights, today, "m", com.dossiermd.ui.sleepTargetMin(com.dossiermd.data.MemberDto("m", "Alex", sleep_target_min = 420)))!!
        assertEquals("On target", tile.note)
        assertEquals("60 min under your target", com.dossiermd.ui.sleepTile(nights, today, "m")!!.note)
    }

    // TWIN: web archiveImport.test.ts ↔ iOS TwinLogicTests.swift.
    @Test fun import_summary_counts_only_what_was_added() {
        fun text(vararg counts: Pair<String, Int>) = com.dossiermd.ui.importSummary(mapOf(*counts))
        assertEquals("Imported 3 items", text("members" to 1, "records" to 2))
        assertEquals(
            "Imported 1 item. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.",
            text("members" to 1, "duplicate_reminders_off" to 1),
        )
        val leftOut = listOf(
            "life_dates_skipped",
            "relationships_skipped",
            "schedule_zones_dropped",
            "schedules_unreadable",
            "duplicate_reminders_off",
            "record_document_links_dropped",
            "meal_photos_dropped_malware",
            "record_explanations_skipped_no_file",
        )
        assertTrue(
            text(*leftOut.map { it to 1 }.toTypedArray())
                .startsWith("Imported 0 items. Left out 1 impossible date and "),
        )
    }

    // TWIN: web archiveImport.test.ts ↔ iOS TwinLogicTests.swift.
    @Test fun import_left_out_names_what_was_impossible() {
        fun text(dates: Int, relationships: Int) = com.dossiermd.ui.importLeftOut(
            mapOf("life_dates_skipped" to dates, "relationships_skipped" to relationships),
        )
        assertEquals(null, text(0, 0))
        assertEquals(null, com.dossiermd.ui.importLeftOut(mapOf("members" to 3)))
        assertEquals("Left out 1 impossible date.", text(1, 0))
        assertEquals("Left out 1 relationship that contradicts the family tree.", text(0, 1))
        assertEquals("Left out 2 impossible dates and 3 relationships that contradict the family tree.", text(2, 3))
        fun changed(vararg counts: Pair<String, Int>) = com.dossiermd.ui.importLeftOut(mapOf(*counts))
        assertEquals(
            "1 medication or supplement schedule had an unknown time zone. Check its reminder times.",
            changed("schedule_zones_dropped" to 1),
        )
        assertEquals(
            "1 medication or supplement schedule couldn't be read. Set its times and reminders again.",
            changed("schedules_unreadable" to 1),
        )
        assertEquals(
            "Left out 1 impossible date. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.",
            changed("life_dates_skipped" to 1, "duplicate_reminders_off" to 1),
        )
        assertEquals(
            "2 medication or supplement schedules had an unknown time zone. Check their reminder times. " +
                "2 medication or supplement schedules couldn't be read. Set their times and reminders again. " +
                "Reminders are off for 2 copied medications or supplements, because this family already gets the same ones.",
            changed("schedule_zones_dropped" to 2, "schedules_unreadable" to 2, "duplicate_reminders_off" to 2),
        )
    }
}

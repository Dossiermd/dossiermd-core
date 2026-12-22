package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.MemberDto
import com.dossiermd.data.SupplementCreate
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplementUpdate
import com.google.gson.GsonBuilder
import com.google.gson.JsonObject
import okhttp3.RequestBody
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The add-medication and edit-medication editors in draft mode. The Inbox
 * confirms a new medication or a change in these canonical editors and saves it only when the email
 * is filed, so draft mode hides the person control, keeps the editor's own title, fields and confirm
 * label, and hands the body to `onDraft` — nothing is written, the catalogue included. A change is
 * handed back as the same JSON the PATCH sends, explicit-null clears and all.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenDraftEditorsTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi().strict()

    @After fun teardown() = api.stop()

    private val members = listOf(
        MemberDto(id = "mem-1", display_name = "Robert Ellison", is_self = true),
        MemberDto(id = "mem-2", display_name = "Alex Ellison"),
    )

    @Test fun aNewMedicationDraftHidesThePersonAndWritesNothing() {
        var saved: String? = null
        var drafted: SupplementCreate? = null
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                kind = "medication", defaultPrivate = false, onAuthorizationError = { false },
                onDismiss = {}, onSaved = { saved = it }, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Add medication")
        compose.onNodeWithContentDescription("Switch person", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name")).performTextInput("Metformin")
        compose.onNode(hasSetTextAction() and hasText("Dose")).performTextInput("500")
        compose.pickDoseUnit("mg")
        // Saving to the catalogue is a write of its own, so a draft does not offer it.
        compose.onNodeWithText("Save to my medications for next time").assertDoesNotExist()
        compose.clickRegimenAdd()
        compose.waitForIdle()

        assertNull(saved)
        val body = requireNotNull(drafted)
        assertEquals("mem-1", body.member_id)
        assertEquals("medication", body.kind)
        assertEquals("Metformin", body.name)
        assertEquals(500.0, body.dose)
        assertEquals("mg", body.dose_unit)
        assertEquals(false, body.exclude_from_processing)
        assertEquals(today(), body.started_on)
        assertTrue("a draft reads and writes nothing: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun outsideDraftModeTheAddEditorStillOffersThePersonAndTheCatalogue() {
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                kind = "medication", defaultPrivate = false, onAuthorizationError = { false },
                onDismiss = {}, onSaved = {},
            )
        }
        compose.awaitText("Add medication")
        compose.onNodeWithContentDescription("Switch person", substring = true).assertExists()
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNodeWithText("Save to my medications for next time").performScrollTo().assertExists()
    }

    @Test fun aReopenedMedicationDraftShowsWhatWasSavedAndSavesItUnchanged() {
        var drafted: SupplementCreate? = null
        // Drafted on an earlier day as a seven-day course: reopening never re-dates it to today.
        val draft = SupplementCreate(
            member_id = "mem-1", kind = "medication", name = "Metformin", dose = 500.0, dose_unit = "mg",
            route = "oral", prescriber = "Dr Shah", is_course = true, started_on = "2026-09-01", ended_on = "2026-09-07",
        )
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                kind = "medication", defaultPrivate = false, onAuthorizationError = { false },
                onDismiss = {}, onSaved = {}, draft = draft, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Add medication")
        compose.onNode(hasSetTextAction() and hasText("Metformin")).assertExists()
        compose.onNode(hasSetTextAction() and hasText("500")).assertExists()
        // The filing's own Keep private decides, so the Inbox's editor has none of its own.
        compose.onNodeWithContentDescription("Keep private").assertDoesNotExist()
        compose.clickRegimenAdd()
        compose.waitForIdle()

        val body = requireNotNull(drafted)
        assertEquals("Metformin", body.name)
        assertEquals(500.0, body.dose)
        assertEquals("mg", body.dose_unit)
        assertEquals("oral", body.route)
        assertEquals("Dr Shah", body.prescriber)
        assertEquals(false, body.exclude_from_processing)
        assertEquals("2026-09-01", body.started_on)
        assertEquals("2026-09-07", body.ended_on)
        assertTrue(api.requests.isEmpty())
    }

    @Test fun aReopenedMedicationDraftOpensOnItsFieldsWithoutTheCatalogueSearch() {
        val draft = SupplementCreate(member_id = "mem-1", kind = "medication", name = "Metformin", dose = 500.0, dose_unit = "mg")
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                kind = "medication", defaultPrivate = false, onAuthorizationError = { false },
                onDismiss = {}, onSaved = {}, draft = draft, onDraft = {},
            )
        }
        compose.awaitText("Add medication")
        compose.onNode(hasSetTextAction() and hasText("Metformin")).assertExists()
        // The saved fields are the item: there is no search to switch to, and "Back to search"
        // (which empties the name) is not offered.
        compose.onNodeWithText("Search", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Custom", substring = false).assertDoesNotExist()
        compose.onNodeWithText("‹ Back to search").assertDoesNotExist()
        assertTrue(api.requests.isEmpty())
    }

    @Test fun aReopenedMedicationDraftClosesQuietlyUntilItChanges() {
        var reopened by mutableStateOf<SupplementCreate?>(null)
        var dismissed = 0
        val repo = api.repository()
        compose.renderScreen {
            // The Inbox host: Save keeps the draft, and the draft card's Edit reopens the editor on it.
            key(reopened) {
                AddSupplementDialog(
                    repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                    kind = "medication", defaultPrivate = false, onAuthorizationError = { false },
                    onDismiss = { dismissed++ }, onSaved = {}, draft = reopened, onDraft = { reopened = it },
                )
            }
        }
        compose.awaitText("Add medication")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name")).performTextInput("Metformin")
        compose.toggleDoseNotKnown()
        compose.clickRegimenAdd()
        compose.waitUntil(5_000) { reopened != null }

        // Reopened on what was saved and left untouched: Close leaves without asking.
        compose.onNode(hasSetTextAction() and hasText("Metformin")).assertExists()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Discard this medication?").assertDoesNotExist()
        assertEquals(1, dismissed)

        // Once it differs from the draft, Close asks first.
        compose.toggleDoseNotKnown()
        compose.onNode(hasSetTextAction() and hasText("Dose")).performTextInput("500")
        compose.onNodeWithContentDescription("Close").performClick()
        compose.awaitText("Discard this medication?")
        assertEquals(1, dismissed)
        assertTrue(api.requests.isEmpty())
    }

    @Test fun aMedicationChangeDraftHandsBackThePatchWithItsClears() {
        var saved: RequestBody? = null
        var drafted: JsonObject? = null
        val medication = SupplementOut(
            id = "s1", member_id = "mem-1", kind = "medication", name = "Metformin", brand = "Glucophage",
            dose = 500.0, dose_unit = "mg", started_on = "2026-01-01",
        )
        compose.renderScreen {
            EditSupplementDialog(
                supplement = medication, owner = "Robert Ellison", busy = false,
                onDismiss = {}, onSave = { saved = it }, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit medication")
        compose.onNodeWithText("Robert", substring = false).assertDoesNotExist()
        compose.onNode(hasSetTextAction() and hasText("Dose")).performTextReplacement("1000")
        compose.onNodeWithText("More details (optional)").performScrollTo().performClick()
        compose.onNode(hasSetTextAction() and hasText("Brand")).performScrollTo().performTextClearance()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()

        assertNull(saved)
        val patch = requireNotNull(drafted)
        assertEquals("Metformin", patch["name"].asString)
        assertEquals(1000.0, patch["dose"].asDouble, 0.0)
        // Emptied fields are explicit JSON nulls, as the PATCH sends them.
        assertTrue(patch["brand"].isJsonNull)
        assertTrue(patch["notes"].isJsonNull)
        assertTrue(api.requests.isEmpty())
    }

    @Test fun theChangeDraftIsTheSameJsonThePatchSends() {
        val update = SupplementUpdate(name = "Metformin", brand = null, notes = null)
        val patch = supplementEditPatch(update, legacyTiming = "morning", dose = RegimenDose(null, null))
        val wire = Buffer().also { supplementEditBody(update, legacyTiming = "morning", dose = RegimenDose(null, null)).writeTo(it) }.readUtf8()

        assertEquals(wire, GsonBuilder().serializeNulls().create().toJson(patch))
        assertTrue(patch["dose"].isJsonNull)
        // An untouched schedule is omitted, and so is its legacy time of day.
        assertFalse("no schedule, so no time of day: $patch", patch.has("timing"))

        // A schedule that says nothing about when sends the stored time of day back with it.
        val scheduled = update.copy(schedule = DoseScheduleDto(slots = listOf(DoseSlotDto()), tz = "UTC"))
        val scheduledPatch = supplementEditPatch(scheduled, legacyTiming = "morning", dose = RegimenDose(null, null))
        val scheduledWire = Buffer().also { supplementEditBody(scheduled, legacyTiming = "morning", dose = RegimenDose(null, null)).writeTo(it) }.readUtf8()
        assertEquals(scheduledWire, GsonBuilder().serializeNulls().create().toJson(scheduledPatch))
        assertEquals("morning", scheduledPatch["timing"].asString)
    }

    // --- Edge cases -------------------------------------------

    @Test fun aNewMedicationDraftIsNeverPrivateWhateverTheFamilysDefault() {
        var drafted: SupplementCreate? = null
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                // What the Inbox passes: the default unknown. Outside draft mode that reads /usage and
                // holds Save until the read settles, so only null pins draft mode's guard. Unknown also
                // starts Keep private on (fail closed).
                kind = "medication", defaultPrivate = null, onAuthorizationError = { false },
                onDismiss = {}, onSaved = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Add medication")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name")).performTextInput("Metformin")
        compose.toggleDoseNotKnown()
        compose.onNodeWithContentDescription("Keep private").assertDoesNotExist()
        compose.clickRegimenAdd()
        compose.waitForIdle()

        assertTrue("draft mode reads no privacy default: ${api.requests}", api.requests.isEmpty())
        val body = requireNotNull(drafted) { "Save was held: draft mode must not wait on the family's default" }
        assertEquals(false, body.exclude_from_processing)
    }

    @Test fun outsideDraftModeTheMedicationEditorsStillOfferKeepPrivate() {
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                kind = "medication", defaultPrivate = true, onAuthorizationError = { false },
                onDismiss = {}, onSaved = {},
            )
        }
        compose.awaitText("Add medication")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().assertIsOn()
    }

    @Test fun aMedicationChangeDraftOffersNoKeepPrivateButThePageEditStillDoes() {
        val medication = SupplementOut(id = "s1", member_id = "mem-1", kind = "medication", name = "Metformin")
        var draftMode by mutableStateOf(true)
        compose.renderScreen {
            key(draftMode) {
                EditSupplementDialog(
                    supplement = medication, owner = "Robert Ellison", busy = false, onDismiss = {}, onSave = {},
                    onDraft = if (draftMode) ({ _ -> }) else null,
                )
            }
        }
        compose.awaitText("Edit medication")
        compose.onNodeWithContentDescription("Keep private").assertDoesNotExist()
        compose.runOnIdle { draftMode = false }
        compose.awaitText("Edit medication")
        compose.onNodeWithContentDescription("Keep private").performScrollTo().assertExists()
    }

    @Test fun aReopenedMedicationDraftForAnotherFileToPersonClosesQuietly() {
        var reopened by mutableStateOf<SupplementCreate?>(null)
        var fileTo by mutableStateOf("mem-1")
        var dismissed = 0
        val repo = api.repository()
        compose.renderScreen {
            key(reopened, fileTo) {
                AddSupplementDialog(
                    repo = repo, familyId = FAMILY_ID, memberId = fileTo, members = members, onMemberChange = {},
                    kind = "medication", defaultPrivate = false, onAuthorizationError = { false },
                    onDismiss = { dismissed++ }, onSaved = {}, draft = reopened, onDraft = { reopened = it },
                )
            }
        }
        compose.awaitText("Add medication")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name")).performTextInput("Metformin")
        compose.toggleDoseNotKnown()
        compose.clickRegimenAdd()
        compose.waitUntil(5_000) { reopened != null }
        // "File to" moves to another person. The Inbox re-stamps the person when it files, so the
        // reopened editor still holds the draft as it was saved: Close leaves without asking.
        compose.runOnIdle { fileTo = "mem-2" }
        compose.onNode(hasSetTextAction() and hasText("Metformin")).assertExists()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Discard this medication?").assertDoesNotExist()
        assertEquals(1, dismissed)
        assertTrue(api.requests.isEmpty())
    }

    /** A medication with every field the edit dialog manages set: a timed twice-daily schedule in its
     *  own zone, nutrients, a seven-day course, a legacy time of day the doses now say themselves. */
    private val fullMedication = SupplementOut(
        id = "s1", member_id = "mem-1", kind = "medication", active = true, frequency = "twice_daily",
        is_course = true, started_on = "2026-10-01", ended_on = "2026-10-07", name = "Amoxicillin",
        brand = "Amoxil", dose = 500.0, dose_unit = "mg", form = "capsule", timing = "morning",
        intake_timing = "with_food", route = "oral", prescriber = "Dr Shah", source_url = "https://example.org/amoxicillin",
        reminder_times = listOf("08:00", "20:00"), notes = "Finish the course", storage = "Keep cool",
        nutrients = mapOf("iron_mg" to 2.5), supplement_class = "other", code_system = "unii", unii_code = "804826J2HU",
        unii_display = "Amoxicillin", exclude_from_processing = false,
        schedule = com.dossiermd.data.DoseScheduleDto(
            pattern = "daily", anchor_date = "2026-10-01",
            slots = listOf(com.dossiermd.data.DoseSlotDto("08:00"), com.dossiermd.data.DoseSlotDto("20:00", "with_dinner")),
            remind = true, tz = "Europe/London",
        ),
        reminder_event_id = "ev-1", taken_today = true, doses_today = 1, target_per_day = 2, adherence_30d = 0.9,
    )

    private fun untouchedChange(medication: SupplementOut): JsonObject {
        var drafted: JsonObject? = null
        compose.renderScreen {
            EditSupplementDialog(
                supplement = medication, owner = "Robert Ellison", busy = false,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit medication")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()
        return medicationChanges(medication, requireNotNull(drafted))
    }

    @Test fun anUntouchedMedicationChangeChangesNothing() {
        assertEquals(JsonObject(), untouchedChange(fullMedication))
    }

    @Test fun anUntouchedLegacyMedicationChangeChangesNothing() {
        // A row saved before dose schedules: no schedule (the editor derives one), no zone, and a
        // legacy time of day the editor moves onto its dose.
        val legacy = fullMedication.copy(schedule = null, frequency = "daily", reminder_times = emptyList(), is_course = false, ended_on = null)
        assertEquals(JsonObject(), untouchedChange(legacy))
    }

    /** A medication from before dose schedules, once a day with no reminder and "bedtime" as its time
     *  of day. No dose says when, so the edit dialog opens "At bedtime" on dose 1 and sends no `timing`
     *  of its own. A changed schedule therefore also sends `timing` whenever it differs from the
     *  STORED one. Else dose 1 set to "No label" leaves "bedtime" stored: every summary says "At
     *  bedtime" again, and the card reopens with it back on dose 1. Twins: web RecordDrafts.test.tsx
     *  ("a time of day the dialog opens on dose 1") ↔ iOS InboxNavigationTests, the same four cases. */
    private val atBedtime = SupplementOut(
        id = "s2", member_id = "mem-1", kind = "medication", active = true, frequency = "daily",
        name = "Metformin", dose = 500.0, dose_unit = "mg", timing = "bedtime", supplement_class = "other",
    )

    @Test fun anUntouchedMedicationWithItsTimeOfDayOnDoseOneChangesNothing() {
        assertEquals(JsonObject(), untouchedChange(atBedtime))
    }

    @Test fun aDoseChangeLeavesTheStoredTimeOfDayAlone() {
        var drafted: JsonObject? = null
        compose.renderScreen {
            EditSupplementDialog(
                supplement = atBedtime, owner = "Robert Ellison", busy = false,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit medication")
        compose.onNode(hasSetTextAction() and hasText("Dose")).performTextReplacement("1000")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()
        assertEquals(JsonObject().apply { addProperty("dose", 1000.0) }, medicationChanges(atBedtime, requireNotNull(drafted)))
    }

    @Test fun doseOneSetToNoLabelClearsTheStoredTimeOfDayAndReopensWithNoLabel() {
        var shown by mutableStateOf(atBedtime)
        var drafted: JsonObject? = null
        compose.renderScreen {
            key(shown) {
                EditSupplementDialog(
                    supplement = shown, owner = "Robert Ellison", busy = false,
                    onDismiss = {}, onSave = {}, onDraft = { drafted = it },
                )
            }
        }
        compose.awaitText("Edit medication")
        compose.onNodeWithContentDescription("When 1: At bedtime").performScrollTo().performClick()
        compose.onNodeWithText("No label").performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()
        val cleared = medicationChanges(atBedtime, requireNotNull(drafted))
        assertEquals(setOf("schedule", "timing"), cleared.keySet())
        assertTrue("the stored time of day is cleared: $cleared", cleared["timing"].isJsonNull)
        val doseOne = cleared["schedule"].asJsonObject["slots"].asJsonArray[0].asJsonObject
        assertTrue("dose 1 has no label: $doseOne", doseOne["label"]?.isJsonNull ?: true)

        // Reopened on the change, as the Inbox lays it over the record: no label, and an untouched
        // Save is the same change, not "Nothing to change".
        drafted = null
        compose.runOnIdle { shown = overlaid(atBedtime, cleared) }
        compose.awaitText("Edit medication")
        compose.onNodeWithContentDescription("When 1: No label").performScrollTo().assertExists()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()
        assertEquals(cleared, medicationChanges(atBedtime, requireNotNull(drafted)))
    }

    @Test fun aScheduleChangeSendsNoTimeOfDayWhenNoneIsStored() {
        val untimed = atBedtime.copy(timing = null)
        var drafted: JsonObject? = null
        compose.renderScreen {
            EditSupplementDialog(
                supplement = untimed, owner = "Robert Ellison", busy = false,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit medication")
        compose.onNodeWithContentDescription("When 1: No label").performScrollTo().performClick()
        compose.onNodeWithText("With breakfast").performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()
        val sent = medicationChanges(untimed, requireNotNull(drafted))
        assertEquals(setOf("schedule"), sent.keySet())
        assertEquals("with_breakfast", sent["schedule"].asJsonObject["slots"].asJsonArray[0].asJsonObject["label"].asString)
    }

    /** Save trims the name, and trims the brand, source link, storage, route and prescriber, a blank one
     *  to null. So spaces around them, stored by another writer (the public API, an import), are no
     *  change the person made. The next two tests pin the fields Save does not trim. Twin: iOS
     *  InboxNavigationTests `testAnUntouchedMedicationStoredWithSpacesInItsTextChangesNothing`, which
     *  pins its own Save's trims. */
    @Test fun anUntouchedMedicationStoredWithSpacesAroundTheTextSaveTrimsChangesNothing() {
        val padded = fullMedication.copy(
            name = " Amoxicillin ", brand = "Amoxil ", source_url = " https://example.org/amoxicillin",
            storage = " Keep cool ", route = "oral ", prescriber = " Dr Shah",
        )
        assertEquals(JsonObject(), untouchedChange(padded))
    }

    /** Save sends the form, food timing and notes as typed, trailing space and all, so the record
     *  they are compared with keeps it too. Trimmed there, an untouched Save would send them back as a
     *  change. */
    @Test fun anUntouchedMedicationKeepsTheSpacesSaveKeepsInItsFormFoodTimingAndNotes() {
        val spaced = fullMedication.copy(form = "capsule ", intake_timing = "with_food ", notes = "Finish the course ")
        assertEquals(JsonObject(), untouchedChange(spaced))
    }

    // --- Medication supply: the Inbox's editors carry no supply -------------------

    /** Tracked, with a stored count a person could not type (a count plus refills) and a synthetic
     *  per-dose the section's own check would refuse: neither may gate a draft host's Save. */
    private val trackedMedication = fullMedication.copy(
        supply = com.dossiermd.data.SupplyOut(
            unit = "capsule", per_dose = 1500.0, pack_size = 30.0, warn_days = 7, warn_left = 5.0,
            on_hand = 250000.0, status = "ok", as_of = "2026-10-02", days_left = 40,
        ),
    )

    @Test fun anUntouchedTrackedMedicationChangeChangesNothing() {
        // supplementAsEdited keeps the record's own supply; the draft body never carries one.
        assertEquals(JsonObject(), untouchedChange(trackedMedication))
    }

    @Test fun aMedicationChangeDraftHidesTrackSupplyNeverGatesSaveAndSendsNoSupply() {
        var drafted: JsonObject? = null
        compose.renderScreen {
            EditSupplementDialog(
                supplement = trackedMedication, owner = "Robert Ellison", busy = false,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit medication")
        compose.onNodeWithText(SUPPLY_COPY.section_title).assertDoesNotExist()
        compose.onNode(hasSetTextAction() and hasText("Dose")).performTextReplacement("1000")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()
        val patch = requireNotNull(drafted) { "a hidden Track supply section must not hold Save" }
        assertFalse("a draft never carries supply: $patch", patch.has("supply"))
        assertEquals(JsonObject().apply { addProperty("dose", 1000.0) }, medicationChanges(trackedMedication, patch))
    }

    @Test fun aNewMedicationDraftHasNoTrackSupply() {
        var drafted: SupplementCreate? = null
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo = repo, familyId = FAMILY_ID, memberId = "mem-1", members = members, onMemberChange = {},
                kind = "medication", defaultPrivate = false, onAuthorizationError = { false },
                onDismiss = {}, onSaved = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Add medication")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name")).performTextInput("Metformin")
        compose.toggleDoseNotKnown()
        compose.onNodeWithText(SUPPLY_COPY.section_title).assertDoesNotExist()
        compose.clickRegimenAdd()
        compose.waitForIdle()
        assertNull(requireNotNull(drafted).supply)
        assertTrue(api.requests.isEmpty())
    }

    @Test fun outsideDraftModeTheMedicationEditorsOfferTrackSupply() {
        compose.renderScreen {
            EditSupplementDialog(supplement = trackedMedication, owner = "Robert Ellison", busy = false, onDismiss = {}, onSave = {})
        }
        compose.awaitText("Edit medication")
        // A tracked item opens the section, on its stored unit.
        compose.onNodeWithText(SUPPLY_COPY.section_title).performScrollTo().assertExists()
        compose.onNodeWithContentDescription(SUPPLY_COPY.switch_label).performScrollTo().assertIsOn()
    }

    /** …but Save sends one of them that is only whitespace as null. */
    @Test fun anUntouchedMedicationWithAWhitespaceOnlyFormUnitFoodTimingOrNotesChangesNothing() {
        val blank = fullMedication.copy(form = "   ", dose_unit = "  ", intake_timing = " ", notes = "\n ")
        assertEquals(JsonObject(), untouchedChange(blank))
    }

}

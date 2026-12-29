package com.dossiermd

import com.dossiermd.data.AppGson
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.data.ApiService
import com.dossiermd.ui.clickRegimenAdd
import com.dossiermd.ui.settleFakeApi
import com.dossiermd.data.EventCreate
import com.dossiermd.data.InboxFileAppointment
import com.dossiermd.data.InboxFileNewAppointment
import com.dossiermd.data.InboxFilePart
import com.dossiermd.data.InboxFileRequest
import com.dossiermd.data.InboxPartOut
import com.dossiermd.data.InboxProposalOut
import com.dossiermd.data.InsuranceClaimCreate
import com.dossiermd.data.InsuranceClaimOut
import com.dossiermd.data.MedicalExpenseCreate
import com.dossiermd.data.MedicalExpenseOut
import com.dossiermd.data.SupplementCreate
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.DateFormatPrefs
import com.dossiermd.ui.KEEP_FILE_LABEL
import com.dossiermd.ui.LINKED_FILE_LABEL
import com.dossiermd.ui.NO_FILE
import com.dossiermd.ui.PRIVATE_RECORDS_NOTE
import com.dossiermd.ui.ProposalChoice
import com.dossiermd.ui.RECORDS_HEADING
import com.dossiermd.ui.RECORD_OTHER_PERSON
import com.dossiermd.ui.RecordDraft
import com.dossiermd.ui.claimChanges
import com.dossiermd.ui.draftCanBeFiled
import com.dossiermd.ui.draftChangesNothing
import com.dossiermd.ui.draftEditLabel
import com.dossiermd.ui.draftFits
import com.dossiermd.ui.expenseChanges
import com.dossiermd.ui.pickableMedications
import com.dossiermd.ui.privateMedicationsLeftOut
import com.dossiermd.ui.draftRemoveLabel
import com.dossiermd.ui.hasCurrentFile
import com.dossiermd.ui.noFileLabel
import com.dossiermd.ui.applyEventEdit
import com.dossiermd.ui.buildFileRequest
import com.dossiermd.ui.canFile
import com.dossiermd.ui.currentChoice
import com.dossiermd.ui.draftFor
import com.dossiermd.ui.fmtDate
import com.dossiermd.ui.fmtTime
import com.dossiermd.ui.formatMoney
import com.dossiermd.ui.inboxEmailDate
import com.dossiermd.ui.isoToEpochMs
import com.dossiermd.ui.overlaid
import com.dossiermd.ui.recordDraftSummary
import com.dossiermd.ui.withAction
import com.dossiermd.ui.withFile
import com.google.gson.JsonNull
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.time.LocalTime
import java.time.ZoneId
import okio.Buffer
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import androidx.compose.ui.test.*
import com.dossiermd.ui.renderScreen
import com.dossiermd.ui.toggleDoseNotKnown
import com.dossiermd.ui.advanceVirtualTime
import com.dossiermd.ui.awaitText
import com.dossiermd.ui.awaitUiWithFrames
import com.dossiermd.ui.clearSessionStore
import com.dossiermd.ui.waitForSessionCondition
import com.dossiermd.ui.countOf
import org.junit.Test
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import com.dossiermd.ui.isEmail

// TWIN: web lib/inbox.test.ts "a filing's duplicate reviews" ↔ iOS RegimenDuplicateReviewTests, the same filing.
private fun duplicateRefusal(
    medication: String, version: String, candidates: String = """[{"id":"s1","member_id":"m1","kind":"medication","name":"Amoxicillin","dose":250.0,"dose_unit":"mg"}]""",
    code: String = "regimen_duplicate_review_required", member: String = "m1",
) = """{"detail":{"code":"$code","message":"Review","member_id":"$member","kind":"medication","candidates":$candidates,"review_version":"$version"$medication}}"""
private fun conflict(body: String) = retrofit2.HttpException(retrofit2.Response.error<Any>(409, body.toResponseBody("application/json".toMediaType())))

/** The Inbox item screen's Android-local filing rules (plan Contract → "Filing semantics"). The twin
 *  helpers they build on (proposalActions, inboxAttentionCount, …) are pinned in TwinLogicTest. */
class InboxFilingTest {
    private fun part(
        id: String,
        kind: String = "attachment",
        infected: Boolean = false,
        suggested: String? = null,
    ) = InboxPartOut(
        part_id = id,
        filename = "$id.pdf",
        content_type = "application/pdf",
        size = 10,
        kind = kind,
        infected = infected,
        suggested_type = suggested,
    )

    private fun proposal(id: String, kind: String, match: String? = null) = InboxProposalOut(
        proposal_id = id,
        kind = kind,
        date = "2026-10-14",
        time = "10:40",
        title = "Dr Patel",
        location = "Outpatients B",
        confidence = 0.9,
        source = "text",
        match_event_id = match,
    )

    @Test fun `private filing skips every proposal without losing previous choices`() {
        val proposals = listOf(proposal("a", "new"), proposal("b", "reschedule", "e1"), proposal("c", "cancel", "e2"))
        val choices = mapOf("a" to ProposalChoice("skip"), "b" to ProposalChoice("add", title = "Edited"))
        val privateRequest = buildFileRequest("m1", false, true, emptyList(), emptySet(), emptyMap(), proposals, choices)
        assertEquals(listOf("skip", "skip", "skip"), privateRequest.appointments.map { it.action })
        assertFalse(canFile(privateRequest))
        val restored = buildFileRequest("m1", false, false, emptyList(), emptySet(), emptyMap(), proposals, choices)
        assertEquals(listOf("skip", "add", "cancel"), restored.appointments.map { it.action })
        assertEquals("Edited", restored.appointments[1].title)
    }

    @Test
    fun `new proposals default to add, matched changes update or cancel, an unmatched cancel skips`() {
        assertEquals(ProposalChoice("add"), currentChoice(proposal("a", "new"), null))
        assertEquals(ProposalChoice("update", "ev-1"), currentChoice(proposal("b", "reschedule", "ev-1"), null))
        assertEquals(ProposalChoice("add"), currentChoice(proposal("c", "reschedule"), null))
        assertEquals(ProposalChoice("cancel", "ev-2"), currentChoice(proposal("d", "cancel", "ev-2"), null))
        assertEquals(ProposalChoice("skip"), currentChoice(proposal("e", "cancel"), null))
        val series = proposal("f", "cancel_series", "ev-3")
        assertEquals(ProposalChoice("cancel_series", "ev-3"), currentChoice(series, null))
        assertEquals(ProposalChoice("cancel", "ev-3"), withAction(series, null, "cancel"))
        assertEquals(ProposalChoice("skip"), withAction(series, null, "skip"))
        // Read again: the event is the one on screen, and an action no longer offered is dropped.
        val chosen = withAction(series, null, "cancel")
        assertEquals(ProposalChoice("cancel", "ev-4"), currentChoice(series.copy(match_event_id = "ev-4"), chosen))
        assertEquals(ProposalChoice("skip"), currentChoice(series.copy(match_event_id = null), chosen))
    }

    @Test
    fun `switching action keeps edits and only update or cancel carry the matched event`() {
        val p = proposal("b", "reschedule", "ev-1")
        val edited = ProposalChoice("update", "ev-1", date = "2026-10-15", time = "11:00", title = "X", location = "Y")
        val asNew = withAction(p, edited, "add")
        assertEquals(ProposalChoice("add", null, "2026-10-15", "11:00", "X", "Y"), asNew)
        assertEquals("ev-1", withAction(p, asNew, "update").eventId)
        assertEquals(ProposalChoice("skip"), withAction(p, null, "skip"))
    }

    @Test
    fun `the event form is seeded from the proposal, then from the user's edits`() {
        val p = proposal("a", "new")
        assertEquals(
            EventCreate(
                member_id = "m1",
                event_type = "appointment",
                scheduled_for = "2026-10-14",
                scheduled_time = "10:40",
                title = "Dr Patel",
                location = "Outpatients B",
            ),
            draftFor(p, "m1", null),
        )
        val body = EventCreate(member_id = "m1", scheduled_for = "2026-10-16", scheduled_time = null, title = "Dr P", location = null)
        val edited = applyEventEdit(ProposalChoice("add"), body)
        assertEquals(ProposalChoice("add", null, "2026-10-16", null, "Dr P", null), edited)
        assertEquals("2026-10-16", draftFor(p, "m1", edited).scheduled_for)
        assertEquals("Dr P", draftFor(p, "m1", edited).title)
    }

    @Test
    fun `file request files every readable attachment unless excluded, with the chosen type`() {
        val parts = listOf(
            part("1", suggested = "lab_report"),
            part("2"),
            part("3", kind = "ics"),
            part("4", kind = "dropped"),
            part("5", infected = true),
        )
        val proposals = listOf(proposal("txt:0", "new"), proposal("txt:1", "reschedule", "ev-1"), proposal("txt:2", "cancel"))
        val req = buildFileRequest(
            memberId = "m1",
            keepEmail = true,
            keepPrivate = false,
            parts = parts,
            excluded = setOf("2"),
            types = mapOf("1" to "letter"),
            proposals = proposals,
            choices = emptyMap(),
        )
        assertEquals("m1", req.member_id)
        assertTrue(req.keep_email)
        assertEquals(false, req.`private`)
        assertEquals(listOf(InboxFilePart("1", true, "letter"), InboxFilePart("2", false, "letter")), req.parts)
        assertEquals(
            listOf(
                InboxFileAppointment("txt:0", "add"),
                InboxFileAppointment("txt:1", "update", event_id = "ev-1"),
                InboxFileAppointment("txt:2", "skip"),
            ),
            req.appointments,
        )
        // Without a chosen type the server's suggestion wins, then "letter".
        val plain = buildFileRequest("m1", true, false, parts, emptySet(), emptyMap(), emptyList(), emptyMap())
        assertEquals(listOf("lab_report", "letter"), plain.parts.map { it.document_type })
    }

    @Test
    fun `nothing to file once the email, every attachment and every appointment are dropped`() {
        val parts = listOf(part("1"))
        val skip = mapOf("txt:0" to ProposalChoice("skip"))
        val proposals = listOf(proposal("txt:0", "new"))
        assertFalse(canFile(buildFileRequest("m1", false, false, parts, setOf("1"), emptyMap(), proposals, skip)))
        assertTrue(canFile(buildFileRequest("m1", true, false, parts, setOf("1"), emptyMap(), proposals, skip)))
        assertTrue(canFile(buildFileRequest("m1", false, false, parts, emptySet(), emptyMap(), proposals, skip)))
        assertTrue(canFile(buildFileRequest("m1", false, false, parts, setOf("1"), emptyMap(), proposals, emptyMap())))
    }

    @Test
    fun `server timestamps parse with Z, an offset, or no zone (SQLite)`() {
        val z = isoToEpochMs("2026-10-14T09:30:00Z")
        assertNotNull(z)
        assertEquals(java.time.Instant.parse("2026-10-14T09:30:00Z").toEpochMilli(), z)
        assertEquals(z, isoToEpochMs("2026-10-14T10:30:00+01:00"))
        assertEquals(z, isoToEpochMs("2026-10-14T09:30:00"))
        assertNull(isoToEpochMs("not a date"))
        assertNull(isoToEpochMs(null))
    }
    @Test
    fun `cleared edits remain cleared when reopened and in the actual wire body`() {
        val p = proposal("p", "new")
        val edited = applyEventEdit(ProposalChoice("add"), EventCreate(
            member_id = "m1", scheduled_for = "2026-10-16", title = "Edited", scheduled_time = null, location = null,
        ))
        assertNull(draftFor(p, "m1", edited).scheduled_time)
        assertNull(draftFor(p, "m1", edited).location)
        val req = buildFileRequest("m1", true, false, emptyList(), emptySet(), emptyMap(), listOf(p), mapOf("p" to edited))
        val json = com.google.gson.JsonParser.parseString(com.google.gson.Gson().toJson(req)).asJsonObject
        val appt = json["appointments"].asJsonArray[0].asJsonObject
        assertTrue(appt.has("time"))
        assertTrue(appt["time"].isJsonNull)
        assertTrue(appt.has("location"))
        assertTrue(appt["location"].isJsonNull)
        assertEquals("2026-10-16", appt["date"].asString)
        assertFalse(appt.has("event_id"))
        val unedited = buildFileRequest("m1", true, false, emptyList(), emptySet(), emptyMap(), listOf(p), emptyMap())
        val untouched = com.google.gson.JsonParser.parseString(com.google.gson.Gson().toJson(unedited)).asJsonObject["appointments"].asJsonArray[0].asJsonObject
        assertFalse(untouched.has("time"))
        assertFalse(untouched.has("location"))
        assertFalse(untouched.has("date"))
    }

    @Test
    fun `attachment passwords are carried only for included parts`() {
        val req = buildFileRequest("m1", true, false, listOf(part("1"), part("2")), setOf("2"), emptyMap(), emptyList(), emptyMap(),
            passwords = mapOf("1" to "fake-password", "2" to "excluded-password"))
        assertEquals("fake-password", req.parts[0].password)
        assertNull(req.parts[1].password)
        val json = com.google.gson.JsonParser.parseString(com.google.gson.Gson().toJson(req)).asJsonObject
        assertTrue(json["private"].isJsonPrimitive)
        assertFalse(json["parts"].asJsonArray[1].asJsonObject.has("password"))
    }

    @Test
    fun `email uses the canonical kind and precedes other in the filter`() {
        val doc = com.dossiermd.data.DocumentOut(id = "d", member_id = "m", filename = "forward.EML", content_type = "message/rfc822", document_type = "email", scan_status = "clean")
        assertEquals("Email", com.dossiermd.ui.documentKind(doc).label)
        assertTrue(doc.isEmail())
        val keys = com.dossiermd.ui.DOCUMENT_TYPE_FILTERS.map { it.first }
        assertEquals("email", keys[keys.indexOf("other") - 1])
    }

    // --- "Add to your records": the request the drafts make.

    private val claim = InsuranceClaimCreate(provider = "City Hospital", status = "submitted", billed_amount = 240.0)
    private val expense = MedicalExpenseCreate(expense_date = "2026-10-01", category = "prescription", amount = 12.5, paid_to = "High Street Pharmacy")
    private val medication = SupplementCreate(member_id = "m1", kind = "medication", name = "Metformin", dose = 500.0, dose_unit = "mg")
    private val appointment = InboxFileNewAppointment(date = "2026-10-20", time = "09:30", title = "Dr Shah")
    private val claimOut = InsuranceClaimOut(id = "c1", member_id = "m1", provider = "City Hospital", status = "submitted", billed_amount = 240.0)
    private val expenseOut = MedicalExpenseOut(id = "x1", expense_date = "2026-09-01", category = "copay", amount = 20.0, reimbursable = false)
    private val medicationOut = SupplementOut(id = "s1", member_id = "m1", kind = "medication", name = "Metformin", dose = 500.0, dose_unit = "mg")

    /** A change set (`changedFields`) as JSON. */
    private fun changes(json: String) = JsonParser.parseString(json).asJsonObject

    private fun everyKind(): List<RecordDraft> = listOf(
        RecordDraft.NewAppointment("a", appointment),
        RecordDraft.NewClaim("b", claim),
        RecordDraft.ClaimUpdate("c", claimOut, changes("""{"status":"paid"}""")),
        RecordDraft.NewExpense("d", expense),
        RecordDraft.ExpenseUpdate("e", expenseOut, changes("""{"amount":25.0}""")),
        RecordDraft.NewMedication("f", medication),
        RecordDraft.MedicationChange("g", medicationOut, changes("""{"dose":1000.0}""")),
    )

    private fun request(
        records: List<RecordDraft>,
        memberId: String = "m1",
        keepEmail: Boolean = true,
        keepPrivate: Boolean = false,
        excluded: Set<String> = emptySet(),
    ) = buildFileRequest(memberId, keepEmail, keepPrivate, listOf(part("1"), part("2")), excluded, emptyMap(),
        emptyList(), emptyMap(), records = records)

    /** The request through `ApiService.fileInboxItem`'s DECLARED @Body type and the app's converter
     *  (Network.kt: `GsonConverterFactory.create(AppGson)`), as QuickDoseRowsTest does for the PATCH: the
     *  tree in memory proves nothing, because a default writer drops a JsonNull member. */
    private fun sent(req: InboxFileRequest): String {
        val bodyType = ApiService::class.java.methods.first { it.name == "fileInboxItem" }.genericParameterTypes[2]
        val retrofit = Retrofit.Builder()
            .baseUrl("http://localhost/")
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
        val body = retrofit.requestBodyConverter<Any>(bodyType, emptyArray(), emptyArray()).convert(req)!!
        return Buffer().also { body.writeTo(it) }.readUtf8()
    }

    @Test fun `a private filing sends every record list empty and the drafts come back when it is not`() {
        val drafts = everyKind()
        val private = request(drafts, keepPrivate = true)
        val wire = JsonParser.parseString(sent(private)).asJsonObject
        for (list in listOf("new_appointments", "claims", "expenses", "medications")) {
            assertEquals(list, 0, wire[list].asJsonArray.size())
        }
        val open = request(drafts)
        assertEquals(listOf(appointment), open.new_appointments)
        assertEquals(2, open.claims.size)
        assertEquals(2, open.expenses.size)
        assertEquals(2, open.medications.size)
    }

    @Test fun `each record goes in its own list and an update names the record it changes`() {
        val req = request(everyKind())
        assertEquals(listOf(null, "c1"), req.claims.map { it.claim_id })
        assertEquals("City Hospital", req.claims[0].create?.provider)
        assertNull(req.claims[0].update)
        assertEquals("paid", req.claims[1].update!!["status"].asString)
        assertNull(req.claims[1].create)
        assertEquals(listOf(null, "x1"), req.expenses.map { it.expense_id })
        assertEquals(25.0, req.expenses[1].update!!["amount"].asDouble, 0.0)
        assertEquals(listOf(null, "s1"), req.medications.map { it.supplement_id })
        assertEquals(1000.0, req.medications[1].update!!["dose"].asDouble, 0.0)
    }

    @Test fun `a linked file that is no longer filed falls back instead of going on the wire`() {
        val chosen = listOf(RecordDraft.NewClaim("b", claim, file = "2"), RecordDraft.NewExpense("d", expense, file = "email"))
        request(chosen).let {
            assertEquals("2", it.claims.single().file)
            assertEquals("email", it.expenses.single().file)
        }
        // "2" un-ticked and the email no longer kept: both link the first attachment still filed.
        request(chosen, keepEmail = false, excluded = setOf("2")).let {
            assertEquals("1", it.claims.single().file)
            assertEquals("1", it.expenses.single().file)
        }
        // Nothing left to link to.
        request(chosen, keepEmail = false, excluded = setOf("1", "2")).let {
            assertNull(it.claims.single().file)
            assertNull(it.expenses.single().file)
        }
        // No choice yet: the first included attachment. An explicit "No file" stays none.
        assertEquals("1", request(listOf(RecordDraft.NewClaim("b", claim))).claims.single().file)
        assertNull(request(listOf(RecordDraft.NewClaim("b", claim, file = NO_FILE))).claims.single().file)
        assertEquals("email", request(listOf(RecordDraft.NewClaim("b", claim).withFile("email"))).claims.single().file)
    }

    @Test fun `a new medication is stamped with the person it is filed to when the request is built`() {
        // Drafted while "File to" was m1, filed after switching it to m2.
        val draft = RecordDraft.NewMedication("f", medication.copy(member_id = "m1", kind = "supplement"))
        val create = request(listOf(draft), memberId = "m2").medications.single().create
        assertEquals("m2", create?.member_id)
        assertEquals("medication", create?.kind)
    }

    @Test fun `a claim or expense names neither a person nor a document on the wire`() {
        // An update's change set comes from the editor's body, which may name both: neither goes.
        val drafts = listOf(
            RecordDraft.NewClaim("b", claim.copy(member_id = "m1", document_id = "doc-1")),
            RecordDraft.ClaimUpdate("c", claimOut, claimChanges(claimOut, claim.copy(member_id = "m1", document_id = "doc-1", status = "paid"))),
            RecordDraft.NewExpense("d", expense.copy(member_id = "m1", document_id = "doc-1")),
            RecordDraft.ExpenseUpdate(
                "e", expenseOut,
                expenseChanges(expenseOut, expense.copy(member_id = "m1", document_id = "doc-1", amount = 25.0)),
            ),
        )
        val wire = JsonParser.parseString(sent(request(drafts))).asJsonObject
        for (list in listOf("claims", "expenses")) {
            assertEquals(list, 2, wire[list].asJsonArray.size())
            wire[list].asJsonArray.forEach { entry ->
                val body = entry.asJsonObject.let { it["create"] ?: it["update"] }.asJsonObject
                assertFalse("$list $body", body.has("member_id"))
                assertFalse("$list $body", body.has("document_id"))
            }
        }
    }

    @Test fun `a medication change keeps its clears on the wire and nothing else gains a null`() {
        val patch = JsonObject().apply {
            addProperty("name", "Metformin")
            addProperty("dose", 1000.0)
            add("brand", JsonNull.INSTANCE)
        }
        val req = request(listOf(
            RecordDraft.MedicationChange("g", medicationOut, patch),
            RecordDraft.NewMedication("f", medication),
            RecordDraft.NewClaim("b", claim, file = NO_FILE),
        ))
        val wire = sent(req)
        assertTrue(wire, wire.contains("""{"supplement_id":"s1","update":{"name":"Metformin","dose":1000.0,"brand":null}}"""))
        val json = JsonParser.parseString(wire).asJsonObject
        val created = json["medications"].asJsonArray[1].asJsonObject
        assertFalse(created.has("supplement_id"))
        assertFalse(created["create"].asJsonObject.has("brand"))
        val claimEntry = json["claims"].asJsonArray.single().asJsonObject
        assertFalse(claimEntry.has("claim_id"))
        assertFalse(claimEntry.has("file"))
        assertFalse(json["parts"].asJsonArray[0].asJsonObject.has("password"))
    }

    @Test fun `records alone can be filed, but not once the filing is private`() {
        val parts = listOf(part("1"))
        val skip = mapOf("txt:0" to ProposalChoice("skip"))
        val proposals = listOf(proposal("txt:0", "new"))
        fun nothingElse(records: List<RecordDraft>, private: Boolean = false) =
            buildFileRequest("m1", false, private, parts, setOf("1"), emptyMap(), proposals, skip, records = records)
        assertFalse(canFile(nothingElse(emptyList())))
        for (draft in everyKind()) assertTrue(draft.toString(), canFile(nothingElse(listOf(draft))))
        assertFalse(canFile(nothingElse(everyKind(), private = true)))
    }

    @Test fun `a new expense is dated on the email's day in the account zone`() {
        val auckland = ZoneId.of("Pacific/Auckland")
        assertEquals("2026-10-02", inboxEmailDate("2026-10-01T23:30:00Z", "2026-10-03T09:00:00Z", auckland))
        assertEquals("2026-10-01", inboxEmailDate("2026-10-01T23:30:00Z", null, ZoneId.of("America/New_York")))
        assertEquals("2026-10-03", inboxEmailDate(null, "2026-10-03T09:00:00Z", auckland))
        assertEquals("2026-10-03", inboxEmailDate("not a date", "2026-10-03T09:00:00Z", auckland))
        assertEquals("2026-10-02", inboxEmailDate("2026-10-01T23:30:00", null, auckland)) // zoneless = UTC
        assertNull(inboxEmailDate(null, null, auckland))
    }

    @Test fun `an update draft reopens on the record with the saved change laid over it`() {
        val target = claimOut.copy(notes = "Old note", claim_number = "A-1")
        // A field the change leaves out keeps the record's value; a cleared one (null) empties.
        assertEquals(target.copy(status = "paid", notes = null), overlaid(target, changes("""{"status":"paid","notes":null}""")))
        assertEquals(
            expenseOut.copy(paid_to = "High Street Pharmacy", amount = 25.0),
            overlaid(expenseOut, changes("""{"paid_to":"High Street Pharmacy","amount":25.0}""")),
        )
        val med = medicationOut.copy(brand = "Glucophage")
        val patch = JsonObject().apply {
            addProperty("dose", 1000.0)
            add("brand", JsonNull.INSTANCE)
        }
        assertEquals(med.copy(dose = 1000.0, brand = null), overlaid(med, patch))
    }

    @Test fun `a draft card sums the record up and an update leads with the record it changes`() {
        val previousDate = DateFormatPrefs.dateStyle
        val previousTime = DateFormatPrefs.timeStyle
        try {
            DateFormatPrefs.dateStyle = "ymd"
            DateFormatPrefs.timeStyle = "h24"
            assertEquals(
                "${fmtDate("2026-10-20")} · ${fmtTime(LocalTime.of(9, 30))} · Dr Shah",
                recordDraftSummary(RecordDraft.NewAppointment("a", appointment)),
            )
            assertEquals(
                "City Hospital · Submitted · ${formatMoney(240.0, null)}",
                recordDraftSummary(RecordDraft.NewClaim("b", claim)),
            )
            assertEquals("Submitted", recordDraftSummary(RecordDraft.NewClaim("b", InsuranceClaimCreate(status = "submitted"))))
            assertEquals(
                "High Street Pharmacy · Prescription · ${formatMoney(12.5, null)}",
                recordDraftSummary(RecordDraft.NewExpense("d", expense)),
            )
            assertEquals("Metformin · 500 mg", recordDraftSummary(RecordDraft.NewMedication("f", medication)))
            // An update: the record's own label, then only what changes.
            assertEquals(
                "City Hospital · Paid",
                recordDraftSummary(RecordDraft.ClaimUpdate("c", claimOut, changes("""{"status":"paid"}"""))),
            )
            assertEquals(
                "${formatMoney(20.0, null)} · ${formatMoney(25.0, null)}",
                recordDraftSummary(RecordDraft.ExpenseUpdate("e", expenseOut, changes("""{"amount":25.0}"""))),
            )
            assertEquals(
                "Metformin · 1000 mg",
                recordDraftSummary(RecordDraft.MedicationChange("g", medicationOut, changes("""{"dose":1000.0}"""))),
            )
            assertEquals(
                "Metformin",
                recordDraftSummary(RecordDraft.MedicationChange("g", medicationOut, changes("""{"notes":"With food"}"""))),
            )
        } finally {
            DateFormatPrefs.dateStyle = previousDate
            DateFormatPrefs.timeStyle = previousTime
        }
    }

    // --- Filing polish ---------------------------------------------------------------------------

    @Test fun `a renamed medication shows its new name after the old one, then the changed dose`() {
        val renamed = JsonObject().apply {
            addProperty("name", "Metformin XR")
            addProperty("dose", 1000.0)
        }
        assertEquals("Metformin · Metformin XR · 1000 mg", recordDraftSummary(RecordDraft.MedicationChange("g", medicationOut, renamed)))
        val nameOnly = JsonObject().apply { addProperty("name", "Metformin XR") }
        assertEquals("Metformin · Metformin XR", recordDraftSummary(RecordDraft.MedicationChange("g", medicationOut, nameOnly)))
        // The edit dialog sends the name every time: an unchanged one is not repeated.
        val sameName = JsonObject().apply {
            addProperty("name", "Metformin")
            addProperty("dose", 1000.0)
        }
        assertEquals("Metformin · 1000 mg", recordDraftSummary(RecordDraft.MedicationChange("g", medicationOut, sameName)))
    }

    @Test fun `an update fits the person it is filed to only when its record is theirs or the family's`() {
        val familyClaim = claimOut.copy(member_id = null)
        val familyExpense = expenseOut.copy(member_id = null)
        val ownExpense = expenseOut.copy(member_id = "m1")
        val noChange = changes("""{"status":"paid"}""")
        val expenseChange = changes("""{"amount":25.0}""")
        val doseChange = changes("""{"dose":1000.0}""")
        // A new record is made for whoever "File to" names when it is filed.
        for (draft in everyKind().filter { it.op == com.dossiermd.ui.RecordOp.CREATE }) {
            assertTrue(draft.toString(), draftFits(draft, "m2"))
        }
        assertTrue(draftFits(RecordDraft.ClaimUpdate("c", claimOut, noChange), "m1"))
        assertFalse(draftFits(RecordDraft.ClaimUpdate("c", claimOut, noChange), "m2"))
        assertTrue(draftFits(RecordDraft.ClaimUpdate("c", familyClaim, noChange), "m2"))
        assertTrue(draftFits(RecordDraft.ExpenseUpdate("e", ownExpense, expenseChange), "m1"))
        assertFalse(draftFits(RecordDraft.ExpenseUpdate("e", ownExpense, expenseChange), "m2"))
        assertTrue(draftFits(RecordDraft.ExpenseUpdate("e", familyExpense, expenseChange), "m2"))
        assertTrue(draftFits(RecordDraft.MedicationChange("g", medicationOut, doseChange), "m1"))
        assertFalse(draftFits(RecordDraft.MedicationChange("g", medicationOut, doseChange), "m2"))
    }

    @Test fun `no new file on an update of a linked record keeps its file, and says so`() {
        val linkedClaim = claimOut.copy(document_id = "doc-1")
        val linkedExpense = expenseOut.copy(document_id = "doc-2")
        fun label(d: RecordDraft) = noFileLabel(d.op == com.dossiermd.ui.RecordOp.UPDATE, d.hasCurrentFile)
        val paid = changes("""{"status":"paid"}""")
        val amount = changes("""{"amount":25.0}""")
        assertEquals("Keep current file", label(RecordDraft.ClaimUpdate("c", linkedClaim, paid)))
        assertEquals("Keep current file", label(RecordDraft.ExpenseUpdate("e", linkedExpense, amount)))
        assertEquals("No file", label(RecordDraft.ClaimUpdate("c", claimOut, paid)))
        assertEquals("No file", label(RecordDraft.ExpenseUpdate("e", expenseOut.copy(document_id = ""), amount)))
        assertEquals("No file", label(RecordDraft.NewClaim("b", claim.copy(document_id = "doc-1"))))
        assertEquals("No file", label(RecordDraft.NewExpense("d", expense)))
        // And "no new file" on an update is null on the wire: the server keeps the link.
        val kept = request(listOf(RecordDraft.ClaimUpdate("c", linkedClaim, paid, file = NO_FILE)))
        assertNull(kept.claims.single().file)
    }

    // --- Regressions ------------------------------------------------------------------------

    @Test fun `an update sends only what changed, and a cleared field goes as an explicit null`() {
        val claim = claimOut.copy(policy_id = "p1", currency = "USD", notes = "Old note")
        // The claim editor's body after Paid was picked and Billed and Notes were emptied: its other
        // fields are as the claim had them, so they don't go.
        val claimChange = claimChanges(
            claim,
            InsuranceClaimCreate(policy_id = "p1", provider = "City Hospital", status = "paid", currency = "USD", notes = ""),
        )
        assertEquals(changes("""{"status":"paid","billed_amount":null,"notes":null}"""), claimChange)
        val expense = expenseOut.copy(paid_to = "Path lab", notes = "Fasting")
        val expenseChange = expenseChanges(
            expense,
            MedicalExpenseCreate(expense_date = "2026-09-01", category = "copay", amount = 20.0, reimbursable = false, currency = "EUR", paid_to = ""),
        )
        assertEquals(changes("""{"currency":"EUR","paid_to":null,"notes":null}"""), expenseChange)
        val wire = JsonParser.parseString(sent(request(listOf(
            RecordDraft.ClaimUpdate("c", claim, claimChange),
            RecordDraft.ExpenseUpdate("e", expense, expenseChange),
        )))).asJsonObject
        val claimUpdate = wire["claims"].asJsonArray.single().asJsonObject["update"].asJsonObject
        assertEquals(setOf("status", "billed_amount", "notes"), claimUpdate.keySet())
        assertTrue("a cleared amount reaches the server as a null: $claimUpdate", claimUpdate["billed_amount"].isJsonNull)
        assertTrue(claimUpdate["notes"].isJsonNull)
        val expenseUpdate = wire["expenses"].asJsonArray.single().asJsonObject["update"].asJsonObject
        assertEquals(setOf("currency", "paid_to", "notes"), expenseUpdate.keySet())
        assertTrue(expenseUpdate["paid_to"].isJsonNull)
        // A create still leaves its nulls out.
        val created = JsonParser.parseString(sent(request(listOf(RecordDraft.NewClaim("b", InsuranceClaimCreate(provider = "City Hospital")))))).asJsonObject
        assertFalse(created["claims"].asJsonArray.single().asJsonObject["create"].asJsonObject.has("notes"))
    }

    @Test fun `an update card shows a currency-only change and its money with its currency`() {
        val usd = claimOut.copy(currency = "USD")
        assertEquals(
            "City Hospital · ${formatMoney(240.0, "EUR")}",
            recordDraftSummary(RecordDraft.ClaimUpdate("c", usd, changes("""{"currency":"EUR"}"""))),
        )
        val expense = expenseOut.copy(currency = "USD")
        assertEquals(
            "${formatMoney(20.0, "USD")} · ${formatMoney(20.0, "EUR")}",
            recordDraftSummary(RecordDraft.ExpenseUpdate("e", expense, changes("""{"currency":"EUR"}"""))),
        )
        // Nothing to show for an amount cleared; a changed one shows in the record's currency.
        assertEquals("City Hospital", recordDraftSummary(RecordDraft.ClaimUpdate("c", usd, changes("""{"billed_amount":null}"""))))
        assertEquals(
            "City Hospital · Paid · ${formatMoney(300.0, "USD")}",
            recordDraftSummary(RecordDraft.ClaimUpdate("c", usd, changes("""{"status":"paid","billed_amount":300}"""))),
        )
    }

    @Test fun `an update that changes nothing and links nothing cannot be filed`() {
        val nothing = JsonObject()
        val claimUpdate = RecordDraft.ClaimUpdate("c", claimOut, nothing)
        assertTrue(draftChangesNothing(claimUpdate, null))
        assertFalse("a new file is something to change", draftChangesNothing(claimUpdate, "email"))
        assertFalse(draftCanBeFiled(claimUpdate, "m1", null))
        assertTrue(draftCanBeFiled(claimUpdate, "m1", "email"))
        assertTrue(draftCanBeFiled(claimUpdate.copy(changes = changes("""{"status":"paid"}""")), "m1", null))
        assertFalse("someone else's record", draftCanBeFiled(claimUpdate.copy(changes = changes("""{"status":"paid"}""")), "m2", null))
        assertTrue(draftChangesNothing(RecordDraft.ExpenseUpdate("e", expenseOut, nothing), null))
        // A medication links no file, so a file chosen elsewhere never counts for it.
        assertTrue(draftChangesNothing(RecordDraft.MedicationChange("g", medicationOut, nothing), "email"))
        assertTrue(draftCanBeFiled(RecordDraft.MedicationChange("g", medicationOut, changes("""{"dose":2}""")), "m1", null))
        for (create in everyKind().filter { it.op == com.dossiermd.ui.RecordOp.CREATE }) {
            assertFalse(create.toString(), draftChangesNothing(create, null))
            assertTrue(create.toString(), draftCanBeFiled(create, "m2", null))
        }
    }

    @Test fun `a refused filing names the medication to review and nothing for another refusal`() {
        val refused = com.dossiermd.ui.reviewedMedication(conflict(duplicateRefusal(""","medication":1""", "v1")), "m1")!!
        assertEquals(1 to "v1", refused.position to refused.review.review_version)
        assertNull(com.dossiermd.ui.reviewedMedication(conflict(duplicateRefusal("", "v1")), "m1"))
        assertNull(com.dossiermd.ui.reviewedMedication(conflict(duplicateRefusal(""","medication":1""", "v1")), "m2"))
        assertNull(com.dossiermd.ui.reviewedMedication(conflict("""{"detail":"That medication no longer exists"}"""), "m1"))
    }

    @Test fun `each reviewed medication alone is confirmed and a confirmation with no entry left is dropped`() = kotlinx.coroutines.runBlocking {
        val req = request(listOf(
            RecordDraft.NewMedication("a", medication.copy(name = "Ibuprofen")),
            RecordDraft.NewMedication("b", medication.copy(name = "Amoxicillin")),
            RecordDraft.MedicationChange("c", medicationOut, changes("""{"ended_on":"2027-01-03","notes":null}""")),
        ), memberId = "m1")
        fun review(position: Int, version: String) =
            position to com.dossiermd.ui.reviewedMedication(conflict(duplicateRefusal(""","medication":$position""", version)), "m1")!!.review
        val reviews = mapOf(review(1, "v1"), review(2, "v3"))
        val bodies = mutableListOf<InboxFileRequest>()
        val gone = conflict(duplicateRefusal(""","medication":1""", "v2", "[]", "regimen_duplicate_review_changed"))
        assertEquals("filed", com.dossiermd.ui.sendFiling(req, reviews) { bodies += it; if (bodies.size == 1) throw gone; "filed" })
        val changed = JsonParser.parseString("""{"ended_on":"2027-01-03","notes":null,"confirm_duplicate":true,"review_version":"v3"}""")
        assertEquals(2, bodies.size)
        for (body in bodies) {
            assertNull(body.medications[0].create!!.confirm_duplicate)
            assertEquals(changed, body.medications[2].update)
        }
        assertEquals(true to "v1", bodies[0].medications[1].create!!.let { it.confirm_duplicate to it.review_version })
        assertEquals(req.medications[1], bodies[1].medications[1])

        val other = conflict(duplicateRefusal(""","medication":1""", "v2", code = "regimen_duplicate_review_changed"))
        org.junit.Assert.assertSame(other, runCatching { com.dossiermd.ui.sendFiling(req, reviews) { throw other } }.exceptionOrNull())
    }

    @Test fun `the medication picker lists the person's medications that are not private`() {
        val mine = medicationOut.copy(id = "s1", active = true)
        val privateMine = mine.copy(id = "s2", exclude_from_processing = true)
        val stopped = mine.copy(id = "s3", active = false)
        val theirsPrivate = mine.copy(id = "s4", member_id = "m2", exclude_from_processing = true)
        val all = listOf(mine, privateMine, stopped, theirsPrivate)
        assertEquals(listOf(mine), pickableMedications(all, "m1"))
        assertTrue(privateMedicationsLeftOut(all, "m1"))
        // Someone else's private medication was never the person's to list.
        assertFalse(privateMedicationsLeftOut(listOf(mine, theirsPrivate), "m1"))
        // Every one private: an empty list, and the note says why.
        assertEquals(emptyList<SupplementOut>(), pickableMedications(listOf(privateMine), "m1"))
        assertTrue(privateMedicationsLeftOut(listOf(privateMine), "m1"))
    }

}

@org.junit.runner.RunWith(org.robolectric.RobolectricTestRunner::class)
@org.robolectric.annotation.Config(sdk = [36], application = android.app.Application::class)
@org.robolectric.annotation.GraphicsMode(org.robolectric.annotation.GraphicsMode.Mode.NATIVE)
class EmailViewerTest {
    @get:org.junit.Rule val compose = androidx.compose.ui.test.junit4.v2.createComposeRule()
    private lateinit var api: com.dossiermd.ui.FakeApi
    private val base = "families/${com.dossiermd.ui.FAMILY_ID}"
    private val path = "$base/documents/email-1/content"
    private val doc = com.dossiermd.data.DocumentOut(id = "email-1", member_id = "mem-1", filename = "forward.eml", content_type = "message/rfc822", document_type = "email", scan_status = "clean")

    @org.junit.Before fun setup() { com.dossiermd.ui.OfflineState.markOnline(); api = com.dossiermd.ui.FakeApi().strict() }
    @org.junit.After fun cleanup() { com.dossiermd.ui.OfflineState.markOnline(); api.stop() }

    @Test fun `document detail opens the shared email viewer`() {
        api.on("$base/documents/email-1", com.google.gson.Gson().toJson(doc))
            .on("$base/members", "[]").on("$base/records", "[]").on("$base/lab-panels", "[]")
            .on(path, "Subject: Fixture\n\nFixture email body")
        val repo = api.repository()
        compose.renderScreen { com.dossiermd.ui.DocumentDetailScreen(repo, com.dossiermd.ui.testSession(), doc.id, {}) }
        compose.awaitText("Open")
        compose.onNodeWithText("Open", substring = false).performClick()
        compose.awaitText("Subject: Fixture\n\nFixture email body")
        compose.onNodeWithText("Close").assertExists()
        api.assertNoUnmatchedRequests()
    }

    @Test fun `failed reads keep the viewer open and retry without unsupported fallback`() {
        val repo = api.repository()
        var unsupported = 0
        var failures = 0
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun documentContent(familyId: String, documentId: String): okhttp3.ResponseBody =
                throw java.io.IOException("fixture outage")
        })
        compose.renderScreen { com.dossiermd.ui.EmailViewer(repo, com.dossiermd.ui.FAMILY_ID, doc, {}, { unsupported++ }, onReadFailure = { failures++ }) }
        compose.awaitText("Couldn't load this document.")
        assertEquals(0, unsupported)
        assertEquals(1, failures)
        api.on(path, "Subject: Recovered\n\nRecovered body")
        repo.rebindApi(api.service())
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText("Subject: Recovered\n\nRecovered body")
        assertEquals(0, unsupported)
    }

    @Test fun `a successfully read empty email uses unsupported fallback`() {
        api.on(path, "")
        var unsupported = 0
        val repo = api.repository()
        compose.renderScreen { com.dossiermd.ui.EmailViewer(repo, com.dossiermd.ui.FAMILY_ID, doc, {}, { unsupported++ }, fallbackError = "Fixture open failure") }
        compose.awaitText(com.dossiermd.ui.UNSUPPORTED_PREVIEW_COPY)
        compose.onNodeWithText("Fixture open failure").assertExists()
        compose.onNodeWithText("Close").assertExists()
        assertEquals(0, unsupported)
        compose.onNodeWithText("Save or share original").performClick()
        assertEquals(1, unsupported)
    }

    @Test fun `changing accounts cannot reuse the prior email preview`() {
        val repo = api.repository()
        val account = androidx.compose.runtime.mutableStateOf("owner-1")
        api.on(path, "Subject: Old fixture\n\nPrior preview")
        compose.renderScreen { com.dossiermd.ui.EmailViewer(repo, com.dossiermd.ui.FAMILY_ID, doc, {}, {}, accountId = account.value) }
        compose.awaitText("Subject: Old fixture\n\nPrior preview")
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun documentContent(familyId: String, documentId: String): okhttp3.ResponseBody =
                throw java.io.IOException("fixture outage")
        })
        compose.runOnIdle { account.value = "owner-2" }
        compose.awaitText("Couldn't load this document.")
        compose.onNodeWithText("Subject: Old fixture\n\nPrior preview").assertDoesNotExist()
    }

    @Test fun `Retrofit filing preserves explicit null overrides and attachment passwords`() = kotlinx.coroutines.runBlocking {
        api.onMethod("$base/inbox/item-1/file", "POST", """{"collection_id":null,"document_ids":[],"event_ids":[]}""")
        val p = com.dossiermd.data.InboxProposalOut("proposal-1", "new", "2026-10-14")
        val edit = applyEventEdit(ProposalChoice("add"), EventCreate(member_id = "mem-1", title = "Fixture", scheduled_for = "2026-10-15"))
        val part = com.dossiermd.data.InboxPartOut("part-1", "fixture.pdf", "application/pdf", kind = "attachment", password_needed = true)
        val req = buildFileRequest("mem-1", true, false, listOf(part), emptySet(), emptyMap(), listOf(p), mapOf(p.proposal_id to edit), passwords = mapOf("part-1" to "fake-password"))
        api.service().fileInboxItem(com.dossiermd.ui.FAMILY_ID, "item-1", req)
        val body = com.google.gson.JsonParser.parseString(api.requestBodies.single().third).asJsonObject
        val appointment = body["appointments"].asJsonArray.single().asJsonObject
        assertTrue(appointment["time"].isJsonNull)
        assertTrue(appointment["location"].isJsonNull)
        assertFalse(appointment.has("event_id"))
        assertFalse(appointment.has("edited"))
        assertEquals("fake-password", body["parts"].asJsonArray.single().asJsonObject["password"].asString)
        api.assertNoUnmatchedRequests()
    }

    @Test fun `disposing an email cancels its read without a stale failure or fallback`() {
        val repo = api.repository()
        val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
        val cancelled = kotlinx.coroutines.CompletableDeferred<Unit>()
        val mounted = androidx.compose.runtime.mutableStateOf(true)
        var unsupported = 0
        var failures = 0
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun documentContent(familyId: String, documentId: String): okhttp3.ResponseBody {
                entered.complete(Unit)
                try { kotlinx.coroutines.awaitCancellation() }
                finally { cancelled.complete(Unit) }
            }
        })
        compose.renderScreen {
            if (mounted.value) com.dossiermd.ui.EmailViewer(repo, com.dossiermd.ui.FAMILY_ID, doc, {}, { unsupported++ }, onReadFailure = { failures++ })
            else androidx.compose.material3.Text("Replacement")
        }
        compose.waitUntil(5_000) { entered.isCompleted }
        compose.runOnIdle { mounted.value = false }
        compose.awaitText("Replacement")
        compose.waitUntil(5_000) { cancelled.isCompleted }
        assertEquals(0, failures)
        assertEquals(0, unsupported)
    }
}

@org.junit.runner.RunWith(org.robolectric.RobolectricTestRunner::class)
@org.robolectric.annotation.Config(sdk = [36], application = android.app.Application::class)
@org.robolectric.annotation.GraphicsMode(org.robolectric.annotation.GraphicsMode.Mode.NATIVE)
class InboxScreenTest {
    @get:org.junit.Rule val compose = androidx.compose.ui.test.junit4.v2.createComposeRule()
    @get:org.junit.Rule val tmp = org.junit.rules.TemporaryFolder()
    // The part dialog's "Save or share original" resolves a FileProvider uri.
    @get:org.junit.Rule val fileProviderRoots = com.dossiermd.ui.FileProviderRootsRule()
    private lateinit var api: com.dossiermd.ui.FakeApi
    private val base = "families/${com.dossiermd.ui.FAMILY_ID}"
    private val path = "$base/inbox/item-1"
    private fun session(role: String = "owner") = com.dossiermd.ui.testSession(role = role).copy(featureFlags = com.dossiermd.ui.TEST_FEATURE_FLAGS + ("email_in" to true))
    private fun detail(status: String = "ready", private: Boolean = false, parts: String = "[]", proposals: String = "[]", canAdd: String? = null) =
        """{"id":"item-1","status":"$status","is_private":$private,"sender_trust":"unknown","subject":"Fixture","received_at":"2026-10-01T09:00:00Z","expires_at":"2026-10-31T09:00:00Z","body_text":"Fixture body","parts":$parts,"proposals":$proposals${canAdd?.let { ""","can_add":$it""" }.orEmpty()}}"""
    private fun setupDetail(body: String = detail()) {
        api.on(path, body)
            .on("$base/members", """[{"id":"mem-1","display_name":"Fixture person","user_id":"user-1"}]""")
            .on("$base/usage", """{"default_private":false}""")
    }
    @org.junit.Before fun setup() { com.dossiermd.ui.OfflineState.markOnline(); api = com.dossiermd.ui.FakeApi().strict() }
    @org.junit.After fun cleanup() { api.stop(); com.dossiermd.ui.OfflineState.markOnline() }
    private fun render(role: String = "owner", done: () -> Unit = {}) {
        val repo = api.repository()
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(role), "item-1", done) }
    }

    @Test fun pausedHistoryStaysReadableWithoutReceivingAndCanBeDiscardedWithoutPolling() {
        setupDetail(detail(status = "policy_paused"))
        api.onMethod("$path/discard", "POST", "", statusCode = 204)
        val repo = api.repository()
        var done = false
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session().copy(featureFlags = emptyMap()), "item-1", { done = true }) }
        compose.awaitText(com.dossiermd.ui.EMAIL_IN_PROCESSING_PAUSED_NOTE)
        compose.onNodeWithText("Reading this email…").assertDoesNotExist()
        listOf("Accept", "Always accept from this sender", "Try again", "File").forEach { compose.onNodeWithText(it).assertDoesNotExist() }
        val reads = api.requests.count { it == "GET $path" }
        compose.advanceVirtualTime(6_000)
        assertEquals(reads, api.requests.count { it == "GET $path" })
        compose.onNodeWithText("Discard").performScrollTo().performClick()
        compose.onAllNodesWithText("Discard").onLast().performClick()
        compose.waitUntil(5_000) { done }
        api.assertNoUnmatchedRequests()
    }

    @Test fun `failed list reads are retryable and never empty`() {
        api.on("$base/inbox", """{"detail":"fixture outage"}""", 503)
        val repo = api.repository()
        compose.renderScreen { com.dossiermd.ui.InboxScreen(repo, session(), {}, {}) }
        compose.awaitText("Couldn't load — pull again later.")
        compose.onNodeWithText("Nothing to file").assertDoesNotExist()
        api.on("$base/inbox", "[]").on("me/inbound-address", com.dossiermd.ui.emailInFixture(enabled = true, address = "fixture@inbound.example.test"))
            .on("me/trusted-senders", "[]")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Nothing to file")
        api.assertNoUnmatchedRequests()
    }

    @Test fun `an empty inbox turns email in on in place instead of sending you to settings`() {
        val on = com.dossiermd.ui.emailInFixture(enabled = true, address = "fixture@inbound.example.test")
        api.on("$base/inbox", "[]").on("me/inbound-address", com.dossiermd.ui.emailInFixture())
            .onMethod("me/inbound-address", "POST", on).on("me/trusted-senders", "[]")
        var helpOpened = false
        val repo = api.repository()
        // The card's writes are fenced to a signed-in session (as in EmailInSettingsTest).
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("fake-access", "fake-refresh")) }
        try {
            compose.renderScreen { com.dossiermd.ui.InboxScreen(repo, session(), {}, { helpOpened = true }) }
            compose.awaitText("Nothing to file")
            compose.onNodeWithText("Set up email in").assertDoesNotExist()
            // The Inbox is a lazy list: bring the Email in card (its second item) into composition.
            compose.onNode(hasScrollAction()).performScrollToNode(hasText("Email in"))
            compose.awaitText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL)
            compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_CONSENT_LABEL).performScrollTo().performClick()
            compose.onNodeWithText(com.dossiermd.ui.EMAIL_IN_ENABLE_LABEL).performScrollTo().performClick()
            compose.awaitText("fixture@inbound.example.test")
            assertTrue(api.requests.contains("POST me/inbound-address"))
            assertFalse(helpOpened)
        } finally {
            compose.clearSessionStore(repo.tokens)
        }
    }

    @Test fun `ready mail does not show held trust copy and defaults to fetched user person`() {
        setupDetail()
        api.onMethod("$path/file", "POST", """{"document_ids":[],"event_ids":[]}""")
        var done = false
        render(done = { done = true })
        compose.awaitText("File")
        compose.onNodeWithText("From an unknown sender. We haven't opened it.").assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val req = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        assertEquals("mem-1", req["member_id"].asString)
        api.assertNoUnmatchedRequests()
    }

    @Test fun `private toggle skips and disables proposals then restores prior action`() {
        setupDetail(detail(proposals = """[{"proposal_id":"p1","kind":"reschedule","date":"2026-10-14","title":"Fixture appointment","match_event_id":"e1"}]"""))
        render()
        compose.awaitText("Add as new")
        compose.onNodeWithText("Add as new").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("Skip", substring = false).assertIsSelected().assertIsNotEnabled()
        compose.onNodeWithText("Add as new").assertIsNotEnabled()
        compose.onNodeWithText("Edit", substring = false).assertDoesNotExist()
        compose.onNodeWithText("A private item doesn't add appointments to the calendar. Add one yourself if you need it.").assertExists()
        compose.onNodeWithContentDescription("Keep private").performClick()
        compose.onNodeWithText("Add as new").assertIsSelected().assertIsEnabled()
        compose.onNodeWithText("Edit", substring = false).assertExists()
    }

    @Test fun `private calendar attachment can be filed alone and private toggle is locked`() {
        setupDetail(detail(private = true, parts = """[{"part_id":"ics-1","filename":"fixture.ics","content_type":"text/calendar","kind":"ics","size":10}]"""))
        api.onMethod("$path/file", "POST", """{"document_ids":[],"event_ids":[]}""")
        var done = false
        render(done = { done = true })
        compose.awaitText("Keep private")
        compose.onNodeWithContentDescription("Keep private").assertIsOn().assertIsNotEnabled()
        compose.onNodeWithContentDescription("Keep the email itself").performClick()
        compose.onNodeWithContentDescription("Include fixture.ics").assertIsOn()
        compose.onNodeWithText("fixture.ics", substring = false).assertHasNoClickAction()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsEnabled().performClick()
        compose.waitUntil(5_000) { done }
        val req = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        assertTrue(req["private"].asBoolean)
        assertFalse(req["keep_email"].asBoolean)
        assertEquals("ics-1", req["parts"].asJsonArray.single().asJsonObject["part_id"].asString)
    }

    @Test fun `incorrect attachment password keeps input and filing form open`() {
        setupDetail(detail(parts = """[{"part_id":"part-1","filename":"fixture.pdf","content_type":"application/pdf","kind":"attachment","password_needed":true,"size":10}]"""))
        api.onMethod("$path/file", "POST", """{"detail":"password_incorrect"}""", statusCode = 422)
        var done = false
        render(done = { done = true })
        compose.awaitText("Password")
        compose.onNode(hasSetTextAction() and hasText("Password")).performTextInput("fake-password")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.awaitText("Incorrect password — please try again.")
        assertFalse(done)
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
        val req = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        assertEquals("fake-password", req["parts"].asJsonArray.single().asJsonObject["password"].asString)
    }

    @Test fun `a refusal shows the family's setting when it was turned on meanwhile`() {
        setupDetail()
        api.onMethod("$path/file", "POST", """{"detail":"A private item can't add or change appointments."}""", statusCode = 422)
        render(done = {})
        compose.awaitText("File")
        api.on("$base/usage", """{"default_private":true}""")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasContentDescription("Keep private") and isOn()).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun filingFailure(status: Int, body: String, expected: String) {
        setupDetail()
        api.onMethod("$path/file", "POST", body, statusCode = status)
        var done = false
        render(done = { done = true })
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.awaitText(expected)
        assertFalse(done)
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
    }

    @Test fun `filing waits beyond the form deadline for the canonical scanner refusal`() {
        setupDetail()
        val repo = api.repository()
        var started = false
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun fileInboxItem(familyId: String, itemId: String, body: com.dossiermd.data.InboxFileRequest): com.dossiermd.data.InboxFileResult {
                started = true
                kotlinx.coroutines.delay(30_000)
                throw retrofit2.HttpException(retrofit2.Response.error<com.dossiermd.data.InboxFileResult>(503,
                    """{"detail":"malware_scanner_unavailable"}""".toResponseBody("application/json".toMediaType())))
            }
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { started }
        compose.advanceVirtualTime(25_000)
        compose.onNodeWithText("File", substring = false).assertIsNotEnabled()
        compose.onNodeWithText(com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE).assertDoesNotExist()
        compose.advanceVirtualTime(7_000)
        compose.awaitText("Couldn't scan the file for malware — please try again shortly.")
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
    }

    @Test fun `filing stays busy until the long deadline then keeps the unknown outcome copy`() {
        setupDetail()
        val repo = api.repository()
        var started = false
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun fileInboxItem(familyId: String, itemId: String, body: com.dossiermd.data.InboxFileRequest): com.dossiermd.data.InboxFileResult {
                started = true
                kotlinx.coroutines.awaitCancellation()
            }
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { started }
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.LONG_REQUEST_DEADLINE_MS - 2_000)
        compose.onNodeWithText("File", substring = false).assertIsNotEnabled()
        compose.onNodeWithText(com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE).assertDoesNotExist()
        compose.advanceVirtualTime(4_000)
        compose.awaitText(com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
    }

    @Test fun `scanner unavailable refuses filing with canonical scan copy`() = filingFailure(
        503, """{"detail":"malware_scanner_unavailable"}""", "Couldn't scan the file for malware — please try again shortly.",
    )

    @Test fun `malware detected refuses filing with canonical scan copy`() = filingFailure(
        422, """{"detail":"malware_detected: FixtureSignature"}""", "This file failed a malware scan and was not saved.",
    )

    @Test fun `scanner unavailable detail wins over an infected debug token`() = filingFailure(
        503, """{"detail":"malware_scanner_unavailable","debug":"malware_detected"}""", "Couldn't scan the file for malware — please try again shortly.",
    )

    @Test fun `infected detail wins over an unavailable debug token`() = filingFailure(
        422, """{"detail":"malware_detected: FixtureSignature","debug":"malware_scanner_unavailable"}""", "This file failed a malware scan and was not saved.",
    )

    @Test fun `oversized JSON refuses recognition and preserves the original body`() {
        val body = """{"detail":"malware_scanner_unavailable","padding":"${"x".repeat(8192)}"}"""
        filingFailureWithBody(body, com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE)
    }

    @Test fun `empty JSON body refuses recognition and stays readable`() =
        filingFailureWithBody("", com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE)

    @Test fun `normal scan refusal preserves the body for later mapping`() =
        filingFailureWithBody("""{"detail":"malware_scanner_unavailable"}""", "Couldn't scan the file for malware — please try again shortly.")

    private fun filingFailureWithBody(text: String, expected: String) {
        setupDetail()
        val body = text.toResponseBody("application/json".toMediaType())
        val repo = api.repository()
        val rawApi = repo.rawApi
        repo.rebindApi(object : com.dossiermd.data.ApiService by rawApi {
            override suspend fun fileInboxItem(familyId: String, itemId: String, body: com.dossiermd.data.InboxFileRequest): com.dossiermd.data.InboxFileResult =
                throw retrofit2.HttpException(retrofit2.Response.error<com.dossiermd.data.InboxFileResult>(503, bodyForFailure))
            private val bodyForFailure = body
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.awaitText(expected)
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
        assertEquals(text, body.string())
    }

    @Test fun `scanner token with suffix is still an unknown filing outcome`() = filingFailure(
        503, """{"detail":"malware_scanner_unavailable_extra"}""", com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE,
    )

    @Test fun `malware refusal token at wrong status is an unknown filing outcome`() = filingFailure(
        503, """{"detail":"malware_detected: FixtureSignature"}""", com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE,
    )

    @Test fun `scanner token outside detail is an unknown filing outcome`() = filingFailure(
        503, """{"detail":"Fixture outage","debug":"malware_scanner_unavailable"}""", com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE,
    )

    @Test fun `malformed JSON with scanner token is an unknown filing outcome`() = filingFailure(
        503, """{"detail":"malware_scanner_unavailable"""", com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE,
    )

    @Test fun `non JSON with scanner token is an unknown filing outcome`() = filingFailure(
        503, "malware_scanner_unavailable", com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE,
    )

    @Test fun `scanner refusal token at wrong status is an unknown filing outcome`() = filingFailure(
        502, """{"detail":"malware_scanner_unavailable"}""", com.dossiermd.ui.UNCONFIRMED_WRITE_MESSAGE,
    )

    @Test fun `lost filing reply uses unconfirmed copy and retains the form`() {
        setupDetail()
        api.onMethod("$path/file", "POST", """{"detail":"fixture outage"}""", statusCode = 503)
        render()
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.awaitText("DossierMD didn't answer in time, so we can't tell whether this went through. Check before trying again.")
        compose.onNodeWithText("File", substring = false).assertExists()
    }

    @Test fun `failed roster read cannot enable filing as an empty roster`() {
        setupDetail()
        api.on("$base/members", """{"detail":"fixture outage"}""", 503)
        render()
        compose.awaitText("Couldn't load — pull again later.")
        compose.onNodeWithText("File", substring = false).assertDoesNotExist()
    }

    @Test fun `viewer has no filing or discard affordances`() {
        setupDetail()
        render("viewer")
        compose.awaitText("Fixture body")
        compose.onNodeWithText("File", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Discard", substring = false).assertDoesNotExist()
    }


    @Test fun `only typed missing item response is absence`() {
        api.on(path, """{"detail":"Not found"}""", 404)
            .on("$base/members", "[]").on("$base/usage", "{}")
        render()
        compose.awaitText("This email is no longer in your Inbox.")
        compose.onNodeWithText("Nothing to file").assertDoesNotExist()
    }

    @Test fun `held items accept explicitly without reading the body`() {
        setupDetail(detail(status = "held"))
        api.onMethod("$path/accept", "POST", detail(status = "processing"))
        render()
        compose.awaitText("From an unknown sender. We haven't opened it.")
        compose.onNodeWithText("Fixture body").assertDoesNotExist()
        api.on(path, detail(status = "processing"))
        compose.onNodeWithText("Always accept from this sender").performScrollTo().performClick()
        compose.awaitText("Reading this email…")
        val req = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        assertTrue(req["always_trust"].asBoolean)
    }

    @Test fun `accepted mail adopts the final processing suggestion before filing`() {
        setupDetail(detail(status = "held"))
        api.on("$base/members", """[{"id":"mem-1","display_name":"Owner fixture","user_id":"user-1"},{"id":"mem-2","display_name":"Suggested fixture","user_id":"user-2"}]""")
            .onMethod("$path/accept", "POST", detail(status = "processing"))
            .onMethod("$path/file", "POST", """{"document_ids":[],"event_ids":[]}""")
        var done = false
        render(done = { done = true })
        compose.awaitText("Accept")
        api.on(path, detail().replace("\"body_text\":", "\"suggested_member_id\":\"mem-2\",\"body_text\":"))
        compose.onNodeWithText("Accept", substring = false).performClick()
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val req = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.second == "$path/file" }.third).asJsonObject
        assertEquals("mem-2", req["member_id"].asString)
    }

    @Test fun `a different users is self marker never supplies the filing default`() {
        setupDetail()
        api.on("$base/members", """[{"id":"mem-2","display_name":"Other fixture","user_id":"user-2","is_self":true}]""")
        render()
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Other fixture").performClick()
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
    }

    @Test fun `unit privacy default is loaded before filing`() {
        setupDetail()
        api.on("$base/usage", """{"default_private":true}""")
        render()
        compose.awaitText("File")
        compose.onNodeWithContentDescription("Keep private").assertIsOn().assertIsEnabled()
    }

    @Test fun finalWaveDeviceZoneLabelsTheProposalCardAndDraftTime() {
        val previous = DateFormatPrefs.timeZone
        val previousTimeStyle = DateFormatPrefs.timeStyle
        try {
            DateFormatPrefs.timeZone = null
            DateFormatPrefs.timeStyle = "h24"
            setupDetail(detail(proposals = """[{"proposal_id":"proposal-1","kind":"new","date":"2026-10-14","time":"09:00","tz":"America/New_York","title":"Fixture appointment"}]"""))
            val repo = api.repository()
            val current = session()
            compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, current.copy(me = current.me.copy(timezone = null)), "item-1", {}) }
            compose.waitUntil(5_000) { compose.onAllNodesWithText("New York time", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("Edit", substring = false).performScrollTo().performClick()
            compose.awaitText("Edit event")
            compose.onNode(hasText("New York time") and hasAnyAncestor(isDialog())).assertExists()
            // TimeField is a read-only formatted field backed by the canonical time picker.
            compose.onNode(hasText("09:00") and hasAnyAncestor(isDialog())).assertExists()
        } finally {
            DateFormatPrefs.timeZone = previous
            DateFormatPrefs.timeStyle = previousTimeStyle
        }
    }

    @Test fun finalWaveEffectiveDisplayZoneSuppressesAMatchingProposalNote() {
        val previous = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "America/New_York"
            setupDetail(detail(proposals = """[{"proposal_id":"proposal-1","kind":"new","date":"2026-10-14","time":"09:00","tz":"America/New_York","title":"Fixture appointment"}]"""))
            render()
            compose.awaitText("Edit")
            compose.onNodeWithText("New York time", substring = true).assertDoesNotExist()
            compose.onNodeWithText("Edit", substring = false).performScrollTo().performClick()
            compose.awaitText("Edit event")
            compose.onNode(hasText("New York time") and hasAnyAncestor(isDialog())).assertDoesNotExist()
        } finally {
            DateFormatPrefs.timeZone = previous
        }
    }

    @Test fun finalWaveReceivedEmailCanBeDiscardedWithConfirmation() = discardPendingEmail("received")

    @Test fun finalWaveProcessingEmailCanBeDiscardedWithConfirmation() = discardPendingEmail("processing")

    private fun discardPendingEmail(status: String) {
        setupDetail(detail(status = status))
        api.onMethod("$path/discard", "POST", "", 204)
        var done = false
        render(done = { done = true })
        compose.awaitText("Reading this email…")
        compose.onNodeWithText("Discard", substring = false).assertExists().performScrollTo().performClick()
        compose.awaitText("Discard this email?")
        compose.onNodeWithText("It will be deleted from DossierMD. The original stays in your mailbox.").assertExists()
        assertFalse(api.requests.any { it.startsWith("POST ") })
        compose.onNode(hasText("Discard") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(5_000) { done }
        assertEquals(1, api.requests.count { it == "POST $path/discard" })
        api.assertNoUnmatchedRequests()
    }

    @Test fun finalWaveProcessingViewerCannotDiscard() {
        setupDetail(detail(status = "processing"))
        render("viewer")
        compose.awaitText("Reading this email…")
        compose.onNodeWithText("Discard", substring = false).assertDoesNotExist()
        assertFalse(api.requests.any { it.startsWith("POST ") })
    }

    @Test fun `proposal time includes original zone and cleared location stays cleared on screen and wire`() {
        val proposals = """[{"proposal_id":"proposal-1","kind":"new","date":"2026-10-14","time":"09:00","tz":"America/New_York","title":"Fixture appointment","location":"Original fixture room","confidence":0.9,"source":"ics"}]"""
        setupDetail(detail(proposals = proposals))
        api.onMethod("$path/file", "POST", """{"document_ids":[],"event_ids":[]}""")
        val repo = api.repository()
        val current = session()
        var done = false
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, current.copy(me = current.me.copy(timezone = "Europe/London")), "item-1", { done = true }) }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("New York time", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Edit", substring = false).performScrollTo().performClick()
        compose.awaitText("Edit event")
        compose.onNode(hasSetTextAction() and hasText("Location (optional)")).performTextClearance()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.onNodeWithText("Original fixture room", substring = true).assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val req = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        val appt = req["appointments"].asJsonArray.single().asJsonObject
        assertTrue(appt["location"].isJsonNull)
        assertEquals("09:00", appt["time"].asString)
    }

    @Test fun `changing account clears prior Inbox body even when replacement read fails`() {
        setupDetail()
        val repo = api.repository()
        val current = androidx.compose.runtime.mutableStateOf(session())
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, current.value, "item-1", {}) }
        compose.awaitText("Fixture body")
        api.on(path, """{"detail":"fixture outage"}""", 503)
        compose.runOnIdle { current.value = current.value.copy(me = current.value.me.copy(id = "user-2")) }
        compose.awaitText("Couldn't load — pull again later.")
        compose.onNodeWithText("Fixture body").assertDoesNotExist()
    }

    @Test fun `disabling receiving retires in flight effects then reloads owned history`() {
        setupDetail()
        val repo = api.repository()
        val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
        val cancelled = kotlinx.coroutines.CompletableDeferred<Unit>()
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun fileInboxItem(familyId: String, itemId: String, body: com.dossiermd.data.InboxFileRequest): com.dossiermd.data.InboxFileResult {
                entered.complete(Unit)
                try { kotlinx.coroutines.awaitCancellation() }
                finally { cancelled.complete(Unit) }
            }
        })
        val current = androidx.compose.runtime.mutableStateOf(session())
        var done = false
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, current.value, "item-1", { done = true }) }
        compose.awaitText("File")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        val reads = api.requests.count { it == "GET $path" }
        api.on(path, detail().replace("Fixture body", "Reloaded owned history"))
        compose.runOnIdle { current.value = current.value.copy(featureFlags = emptyMap()) }
        // Apply the changed composition key and dispose its write scope before polling a
        // non-Compose flag; waitUntil alone does not idle Robolectric's main looper.
        compose.waitForIdle()
        compose.waitUntil(5_000) { cancelled.isCompleted }
        compose.awaitText("Reloaded owned history")
        compose.onNodeWithText("Fixture body").assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
        assertTrue(api.requests.count { it == "GET $path" } >= reads + 1)
        assertFalse(done)
        api.assertNoUnmatchedRequests()
    }

    @Test fun `Documents banner opens Inbox and filing refresh reloads documents and collections`() {
        api.on("$base/members", "[]").on("$base/records", "[]")
            .on("$base/documents", "[]").on("$base/collections", "[]")
            .on("$base/inbox/counts", """{"ready":1,"held":0,"failed":0,"processing":0}""")
        val vm = com.dossiermd.ui.testViewModel(api.repository())
        var opened = false
        compose.renderScreen { com.dossiermd.ui.DocumentsScreen(vm, session(), {}, onOpenInbox = { opened = true }) }
        compose.awaitText("1 forwarded email to file")
        compose.onNodeWithText("1 forwarded email to file").performClick()
        assertTrue(opened)
        compose.waitUntil(5_000) { api.requests.count { it == "GET $base/documents" } == 1 && api.requests.count { it == "GET $base/collections" } == 1 }
        api.on("$base/inbox/counts", """{"ready":0,"held":0,"failed":0,"processing":0}""")
            .on("$base/documents", com.google.gson.Gson().toJson(listOf(com.dossiermd.data.DocumentOut(
                id = "doc-1", member_id = "mem-1", filename = "filed-fixture.pdf", content_type = "application/pdf", document_type = "letter"))))
            .on("$base/collections", com.google.gson.Gson().toJson(listOf(com.dossiermd.data.CollectionOut(
                id = "collection-1", member_id = "mem-1", name = "Filed fixture collection", document_type = "letter", document_count = 1))))
        compose.runOnIdle {
            com.dossiermd.ui.InboxRefresh.bump()
            com.dossiermd.ui.DocumentsRefresh.bump()
        }
        compose.awaitText("Filed fixture collection")
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Filed fixture", substring = false).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("1 forwarded email to file").assertDoesNotExist()
        api.assertNoUnmatchedRequests()
    }

    @Test fun `Documents count failure stays visible instead of an empty count`() {
        api.on("$base/members", "[]").on("$base/records", "[]")
            .on("$base/documents", "[]").on("$base/collections", "[]")
            .on("$base/inbox/counts", """{"detail":"fixture outage"}""", 503)
        // The repository wraps its API in the known-offline short-circuit only when it has a vault.
        val vault = com.dossiermd.data.offline.OfflineVault(tmp.root) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val vm = com.dossiermd.ui.testViewModel(api.repository(vault = vault))
        // This standalone screen uses a tokenless VM. Finish its startup cleanup before
        // mounting reads or forcing offline; startup owns connectivity and session teardown.
        compose.waitForSessionCondition { vm.auth is com.dossiermd.ui.AuthState.LoggedOut }
        compose.renderScreen { com.dossiermd.ui.DocumentsScreen(vm, session(), {}) }
        compose.awaitText("Nothing filed yet")
        compose.awaitText("Couldn't load — pull again later.")
        // A read still on its way would answer after the page is put offline, and bring it back online.
        compose.settleFakeApi()
        // Whatever latched known-offline meanwhile (the connectivity monitor, a session restore), the
        // user's own Try again must reach the network rather than be answered by the short-circuit.
        // The dwell clock is frozen, so the recovery loop alone can never end the episode and stand in
        // for the tap.
        val frozen = System.currentTimeMillis()
        com.dossiermd.ui.OfflineState.nowMs = { frozen }
        try {
            compose.runOnIdle { com.dossiermd.ui.OfflineState.markOffline(null) }
            // The library has settled successfully; only the Inbox count is unavailable.
            compose.waitForIdle()
            compose.onNodeWithText("Couldn't load — pull again later.").assertIsDisplayed()
            compose.onNodeWithText("1 forwarded email to file").assertDoesNotExist()
            fun retryCounts() {
                val retry = compose.onNode(hasText("Try again") and hasClickAction() and
                    hasAnySibling(hasText("Couldn't load — pull again later.")))
                retry.performScrollTo().assertIsDisplayed().assertIsEnabled()
                val before = api.requests.count { it == "GET $base/inbox/counts" }
                val tapAt = api.requests.size
                retry.performClick()
                try {
                    compose.waitForSessionCondition {
                        // Pump paused Main as well as Compose before polling the HTTP log.
                        compose.waitForIdle()
                        api.requests.count { it == "GET $base/inbox/counts" } >= before + 1
                    }
                } catch (e: androidx.compose.ui.test.ComposeTimeoutException) {
                    throw AssertionError("Try again sent no GET /inbox/counts; requests after the tap: ${api.requests.drop(tapAt)}", e)
                }
            }
            // A retry that also fails must still show failure, never an empty Inbox.
            retryCounts()
            compose.awaitText("Couldn't load — pull again later.")
            compose.onNodeWithText("Couldn't load — pull again later.").assertIsDisplayed()
            compose.onNodeWithText("1 forwarded email to file").assertDoesNotExist()
            compose.runOnIdle { assertTrue(com.dossiermd.ui.OfflineState.offline) }

            api.on("$base/inbox/counts", """{"ready":1,"held":0,"failed":0,"processing":0}""")
            retryCounts()
            compose.awaitText("1 forwarded email to file")
            compose.onNodeWithText("Couldn't load — pull again later.").assertDoesNotExist()
            api.assertNoUnmatchedRequests()
        } finally {
            com.dossiermd.ui.OfflineState.nowMs = System::currentTimeMillis
        }
    }

    @Test fun `non private calendar parts are proposals and have no attachment or preview row`() {
        setupDetail(detail(parts = """[{"part_id":"ics-1","filename":"fixture.ics","content_type":"text/calendar","kind":"ics","size":10}]"""))
        render()
        compose.awaitText("File")
        compose.onNodeWithText("fixture.ics", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Include fixture.ics").assertDoesNotExist()
    }

    @Test fun `proposal draft can be edited before a filing person is selected`() {
        var saved: EventCreate? = null
        compose.renderScreen {
            com.dossiermd.ui.AddEventDialog(emptyList(), null, {}, { saved = it },
                draft = EventCreate(member_id = "", scheduled_for = "2026-10-14", title = "Fixture"))
        }
        compose.awaitText("Edit event")
        compose.onNodeWithText("Save", substring = false).assertIsEnabled().performClick()
        assertEquals("Fixture", saved?.title)
        assertEquals("", saved?.member_id)
    }

    @Test fun `event draft shows only filing fields and returns cleared values`() {
        var saved: EventCreate? = null
        compose.renderScreen {
            com.dossiermd.ui.AddEventDialog(emptyList(), "mem-1", {}, { saved = it },
                draft = EventCreate(member_id = "mem-1", scheduled_for = "2026-10-14", title = "Fixture", scheduled_time = "09:00", location = "Fixture room"))
        }
        compose.awaitText("Edit event")
        listOf("Person", "Type", "Notes (optional)", "Repeat (optional)", "Remind days before").forEach {
            compose.onNodeWithText(it).assertDoesNotExist()
        }
        compose.onNode(hasSetTextAction() and hasText("Location (optional)")).performTextClearance()
        compose.onNodeWithText("Save", substring = false).performClick()
        assertNull(saved?.location)
        assertEquals("09:00", saved?.scheduled_time)
        assertEquals("2026-10-14", saved?.scheduled_for)
        assertTrue(api.requestBodies.isEmpty())
    }

    // A part opens the in-app dialog; its "Save or share original" hands the real
    // chooser a FileProvider file typed by the RESPONSE, never by the email's own claim, and an
    // unsafe type leaves as an opaque `<uuid>.bin`, never `.html`.
    @Test fun fixRoundPreviewUsesResponseMimeAndFallsBackToBinary() {
        setupDetail(detail(parts = """[{"part_id":"part-1","filename":"fixture.html","content_type":"text/html","kind":"attachment","size":10},""" +
            """{"part_id":"part-2","filename":"fixture.pdf","content_type":"application/pdf","kind":"attachment","size":10}]"""))
        val repo = api.repository()
        val pdf = "%PDF-1.7\nfixture".toByteArray()
        var responseType: okhttp3.MediaType? = null
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun inboxPart(familyId: String, itemId: String, partId: String): okhttp3.ResponseBody =
                (if (partId == "part-2") pdf else "<p>fixture</p>".toByteArray()).toResponseBody(responseType)
        })
        // The host-side page seam (DocumentDetailOfflineStateTest): a page only from the fixture's bytes.
        val renderer: (java.io.File, Int, Boolean) -> com.dossiermd.ui.RenderedDocumentPage = { file, _, _ ->
            check(file.readBytes().contentEquals(pdf)) { "not the fixture PDF" }
            com.dossiermd.ui.RenderedDocumentPage(android.graphics.Bitmap.createBitmap(8, 8, android.graphics.Bitmap.Config.ARGB_8888), 1)
        }
        compose.renderScreen {
            androidx.compose.runtime.CompositionLocalProvider(com.dossiermd.ui.LocalDocumentPageRenderer provides renderer) {
                com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {})
            }
        }
        compose.awaitText("fixture.pdf")
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        val shadow = org.robolectric.Shadows.shadowOf(app)
        fun share(part: String, mime: String?, preview: String, type: String, suffix: String) {
            val case = "$part served as $mime"
            responseType = mime?.toMediaType()
            compose.onNodeWithText(part, substring = false).performScrollTo().performClick()
            // The dialog is its own window: pump its frames, or its preview read never lands.
            compose.awaitUiWithFrames { compose.countOf(preview) > 0 }
            compose.onNodeWithText("Save or share original").performClick()
            compose.awaitUiWithFrames { shadow.peekNextStartedActivity() != null }
            val chooser = shadow.nextStartedActivity
            assertNull(case, shadow.peekNextStartedActivity())
            assertEquals(case, android.content.Intent.ACTION_CHOOSER, chooser.action)
            val send = chooser.getParcelableExtra(android.content.Intent.EXTRA_INTENT, android.content.Intent::class.java)
            assertNotNull(case, send)
            assertEquals(case, android.content.Intent.ACTION_SEND, send!!.action)
            assertEquals(case, type, send.type)
            val uri = send.getParcelableExtra(android.content.Intent.EXTRA_STREAM, android.net.Uri::class.java)
            assertNotNull(case, uri)
            val name = app.contentResolver.query(uri!!, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)!!.use {
                assertTrue(case, it.moveToFirst()); it.getString(0)
            }
            assertTrue("$case shared as $name", Regex("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\\.$suffix").matches(name))
            compose.onNodeWithText("Close", substring = false).performClick()
            compose.awaitUiWithFrames { compose.countOf("Save or share original") == 0 }
        }
        // The email calls the part text/html, which no response type can make safe, a missing one included.
        listOf("application/octet-stream", null, "application/pdf; charset=utf-8", "text/html").forEach {
            share("fixture.html", it, com.dossiermd.ui.UNSUPPORTED_PREVIEW_COPY, "application/octet-stream", "bin")
        }
        // The same %PDF- bytes under the same application/pdf claim: the response type decides.
        share("fixture.pdf", "text/html", "Preview unavailable", "application/octet-stream", "bin")
        share("fixture.pdf", "application/pdf", "Page 1 of 1", "application/pdf", "pdf")
    }

    private fun openProposalDraft() {
        setupDetail(detail(proposals = """[{"proposal_id":"proposal-1","kind":"new","date":"2026-10-14","time":"09:00","title":"Fixture appointment","location":"Original fixture room","confidence":0.9,"source":"text"}]"""))
        render()
        compose.awaitText("Edit")
        compose.onNodeWithContentDescription("Keep the email itself").performClick()
        compose.onNodeWithText("Edit", substring = false).performScrollTo().performClick()
        compose.awaitText("Edit event")
        compose.onNode(hasSetTextAction() and hasText("Title")).performTextReplacement("Retained fixture draft")
    }

    @Test fun fixRoundRealtime404UnmountsEditorAndClearsRetainedChoices() {
        openProposalDraft()
        api.on(path, """{"detail":"Not found"}""", 404)
        compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
        compose.awaitText("This email is no longer in your Inbox.")
        compose.onNodeWithText("Edit event").assertDoesNotExist()
        compose.onNodeWithText("Retained fixture draft").assertDoesNotExist()
        compose.onNodeWithText("Original fixture room").assertDoesNotExist()
        // A later re-read is a new form; neither the proposal draft nor the keep-email choice survives.
        setupDetail()
        compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
        compose.awaitText("File")
        compose.onNodeWithContentDescription("Keep the email itself").assertIsOn()
        compose.onNodeWithText("Edit event").assertDoesNotExist()
    }

    @Test fun fixRoundRealtime404UnmountsDiscardWithoutSubmitting() {
        setupDetail()
        render()
        compose.awaitText("Discard")
        compose.onNodeWithText("Discard", substring = false).performScrollTo().performClick()
        compose.awaitText("Discard this email?")
        api.on(path, """{"detail":"Not found"}""", 404)
        compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
        compose.awaitText("This email is no longer in your Inbox.")
        compose.onNodeWithText("Discard this email?").assertDoesNotExist()
        compose.onNodeWithText("Discard", substring = false).assertDoesNotExist()
        assertFalse(api.requests.any { it.startsWith("POST ") })
    }

    @Test fun turningThePhoneKeepsAnOpenAttachment() {
        setupDetail(detail(parts = """[{"part_id":"part-1","filename":"fixture.pdf","content_type":"application/pdf","kind":"attachment","size":10}]"""))
        val repo = api.repository()
        val reads = java.util.concurrent.atomic.AtomicInteger()
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun inboxPart(familyId: String, itemId: String, partId: String): okhttp3.ResponseBody {
                reads.incrementAndGet()
                return "<p>fixture</p>".toByteArray().toResponseBody("text/html".toMediaType())
            }
        })
        val restoration = androidx.compose.ui.test.junit4.StateRestorationTester(compose)
        restoration.setContent { com.dossiermd.ui.theme.DossierMDTheme { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) } }
        compose.awaitText("fixture.pdf")
        compose.onNodeWithText("fixture.pdf", substring = false).performScrollTo().performClick()
        compose.awaitUiWithFrames { compose.countOf("Retry preview") > 0 }

        restoration.emulateSavedInstanceStateRestore()
        compose.awaitUiWithFrames { reads.get() == 2 && compose.countOf("Save or share original") > 0 }
        // A failed refresh of the item leaves it open, as it does before a turn.
        api.on(path, """{"detail":"fixture outage"}""", 503)
        compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
        compose.awaitText("Couldn't load — pull again later.")
        compose.onNodeWithText("Save or share original").assertExists()
        compose.onNodeWithText("Close", substring = false).performClick()
        compose.awaitUiWithFrames { compose.countOf("Save or share original") == 0 }
    }

    @Test fun fixRoundRealtime404CancelsPendingPreview() {
        setupDetail(detail(parts = """[{"part_id":"part-1","filename":"fixture.pdf","content_type":"application/pdf","kind":"attachment","size":10}]"""))
        val repo = api.repository()
        val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
        val cancelled = kotlinx.coroutines.CompletableDeferred<Unit>()
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun inboxPart(familyId: String, itemId: String, partId: String): okhttp3.ResponseBody {
                entered.complete(Unit)
                try { kotlinx.coroutines.awaitCancellation() }
                finally { cancelled.complete(Unit) }
            }
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText("fixture.pdf")
        compose.onNodeWithText("fixture.pdf", substring = false).performScrollTo().performClick()
        // The PDF preview loads inside the dialog's own window: pump its frames, or its read never starts.
        compose.awaitUiWithFrames { entered.isCompleted }
        api.on(path, """{"detail":"Not found"}""", 404)
        compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
        compose.awaitText("This email is no longer in your Inbox.")
        compose.waitUntil(5_000) { cancelled.isCompleted }
        val shadow = org.robolectric.Shadows.shadowOf(org.robolectric.RuntimeEnvironment.getApplication())
        assertNull(shadow.nextStartedActivity)
    }

    @Test fun fixRoundTransientRefreshKeepsOpenProposalDraft() {
        openProposalDraft()
        api.on(path, """{"detail":"fixture outage"}""", 503)
        compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
        compose.awaitText("Couldn't load — pull again later.")
        compose.onNodeWithText("Edit event").assertExists()
        compose.onNode(hasSetTextAction() and hasText("Retained fixture draft")).assertExists()
        compose.onNode(hasSetTextAction() and hasText("Original fixture room")).assertExists()
    }

    @Test fun fixRoundUntrusted404KeepsDraftAndOffersReadRetry() {
        setupDetail(detail(proposals = """[{"proposal_id":"proposal-1","kind":"new","date":"2026-10-14","title":"Fixture appointment","confidence":0.9,"source":"text"}]"""))
        val repo = api.repository()
        var missing = false
        val rawApi = repo.rawApi
        repo.rebindApi(object : com.dossiermd.data.ApiService by rawApi {
            override suspend fun inboxItem(familyId: String, itemId: String): com.dossiermd.data.InboxItemDetailOut {
                if (missing) throw retrofit2.HttpException(retrofit2.Response.error<com.dossiermd.data.InboxItemDetailOut>(
                    404, "fixture proxy error".toResponseBody("text/html".toMediaType())))
                return rawApi.inboxItem(familyId, itemId)
            }
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText("Edit")
        compose.onNodeWithText("Edit", substring = false).performScrollTo().performClick()
        compose.awaitText("Edit event")
        compose.onNode(hasSetTextAction() and hasText("Title")).performTextReplacement("Retained fixture draft")
        missing = true
        compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
        compose.awaitText("Couldn't load — pull again later.")
        compose.onNodeWithText("This email is no longer in your Inbox.").assertDoesNotExist()
        compose.onNodeWithText("Edit event").assertExists()
        compose.onNode(hasSetTextAction() and hasText("Retained fixture draft")).assertExists()
    }

    // --- "Add to your records": the section, its editors and its pickers ---------

    private val allRecords = """["appointment","claim","expense","medication"]"""
    private val bill = """[{"part_id":"part-1","filename":"fixture-bill.pdf","content_type":"application/pdf","kind":"attachment","size":10}]"""
    private val filedOk = """{"document_ids":[],"event_ids":[]}"""

    private fun renderWith(flags: Map<String, Boolean> = emptyMap(), done: () -> Unit = {}) {
        val repo = api.repository()
        val current = session().let { it.copy(featureFlags = it.featureFlags + flags) }
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, current, "item-1", done) }
    }

    /** Choose [label] from the section's Add menu. */
    private fun addRecord(label: String) {
        compose.onNodeWithContentDescription(RECORDS_HEADING).performScrollTo().performClick()
        compose.onNode(hasText(label) and hasAnyAncestor(isPopup())).performClick()
    }

    /** A new appointment typed into the canonical event form, saved as a draft card. */
    private fun addAppointment(title: String) {
        addRecord("New appointment")
        compose.awaitText("Edit event")
        compose.onNode(hasSetTextAction() and hasText("Title")).performTextInput(title)
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(title)
    }

    /** The POST …/file body exactly as the server received it. */
    private fun filedBody() = JsonParser.parseString(
        api.requestBodies.first { it.first == "POST" && it.second == "$path/file" }.third,
    ).asJsonObject

    private fun recordReads() = api.requests.filter { "insurance-" in it || "medical-expenses" in it || "/supplements" in it }

    @Test fun `without can_add from the server there is no records section`() {
        setupDetail()
        render()
        compose.awaitText("File")
        compose.onNodeWithText(RECORDS_HEADING).assertDoesNotExist()
        compose.onNodeWithContentDescription(RECORDS_HEADING).assertDoesNotExist()
        api.assertNoUnmatchedRequests()
    }

    @Test fun `with every advertised feature off there is no records section`() {
        setupDetail(detail(canAdd = """["claim","expense","medication"]"""))
        renderWith(mapOf("insurance" to false, "medications" to false))
        compose.awaitText("File")
        compose.onNodeWithText(RECORDS_HEADING).assertDoesNotExist()
        compose.onNodeWithContentDescription(RECORDS_HEADING).assertDoesNotExist()
    }

    @Test fun `an advertised record whose feature is off is left out of the menu`() {
        setupDetail(detail(canAdd = """["appointment","claim","medication"]"""))
        renderWith(mapOf("insurance" to false))
        compose.awaitText(RECORDS_HEADING)
        compose.onNodeWithText(com.dossiermd.ui.RECORDS_HINT).assertExists()
        compose.onNodeWithContentDescription(RECORDS_HEADING).performScrollTo().performClick()
        listOf("New appointment", "New medication", "Change a medication").forEach {
            compose.onNode(hasText(it) and hasAnyAncestor(isPopup())).assertExists()
        }
        listOf("New insurance claim", "Update an insurance claim", "New expense", "Update an expense").forEach {
            compose.onNodeWithText(it).assertDoesNotExist()
        }
        assertTrue(recordReads().isEmpty())
    }

    @Test fun `a new claim is confirmed in the claim editor and filed linked to the first attachment`() {
        setupDetail(detail(parts = bill, canAdd = allRecords))
        api.on("$base/insurance-policies", """[{"id":"pol-1","insurer":"Fixture Health"}]""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        assertTrue("nothing is read before a record is chosen: ${recordReads()}", recordReads().isEmpty())
        addRecord("New insurance claim")
        compose.awaitText("Add a claim")
        compose.onNode(hasSetTextAction() and hasText("Provider (who billed)")).performTextInput("Fixture Hospital")
        compose.onNodeWithText("Fixture Health").performScrollTo().performClick()
        compose.onNodeWithText("Add claim").performClick()
        compose.awaitText("Fixture Hospital · Submitted")
        compose.onNodeWithContentDescription(draftEditLabel("New insurance claim")).assertExists()
        compose.onNodeWithContentDescription(draftRemoveLabel("New insurance claim")).assertExists()
        compose.onNodeWithText("$LINKED_FILE_LABEL: fixture-bill.pdf").assertExists()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val claim = filedBody()["claims"].asJsonArray.single().asJsonObject
        assertEquals("part-1", claim["file"].asString)
        assertFalse(claim.has("claim_id"))
        val create = claim["create"].asJsonObject
        assertEquals("Fixture Hospital", create["provider"].asString)
        assertEquals("pol-1", create["policy_id"].asString)
        assertFalse(create.has("member_id"))
        assertFalse(create.has("document_id"))
        api.assertNoUnmatchedRequests()
    }

    @Test fun `a possible duplicate is reviewed and then the same email is filed with the confirmation`() {
        setupDetail(detail(canAdd = allRecords))
        var n = 0
        api.on("$base/supplement-catalog", "[]").onMethodResponse("$path/file", "POST") {
            val body = if (n++ < 2) duplicateRefusal(""","medication":0""", "v$n", member = "mem-1") else filedOk
            okhttp3.mockwebserver.MockResponse().setResponseCode(if (n <= 2) 409 else 200).setHeader("Content-Type", "application/json").setBody(body)
        }
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        addRecord("New medication")
        compose.awaitText("Custom")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name", substring = false)).performTextInput("Amoxicillin")
        compose.onNodeWithContentDescription(com.dossiermd.ui.DOSE_NOT_KNOWN).performScrollTo().performClick()
        compose.onNode(hasText("Add medication", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Amoxicillin")
        val title = "You already have Amoxicillin 250 mg. Add another?"
        fun file() = compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        file()
        compose.awaitText(title)
        // Following a link would lose the filing form.
        compose.onNodeWithText("View existing").assertDoesNotExist()
        compose.onNodeWithText("Go back").performClick()
        compose.onNodeWithText(title).assertDoesNotExist()
        file()
        compose.awaitText("For Fixture person")
        assertFalse(done)
        compose.onNodeWithText("Add another").performClick()
        compose.waitUntil(5_000) { done }
        val sent = api.requestBodies.filter { it.second == "$path/file" }.map { JsonParser.parseString(it.third).asJsonObject }
        assertEquals(3, sent.size)
        assertEquals(sent[0], sent[1])
        val create = sent[2]["medications"].asJsonArray.single().asJsonObject["create"].asJsonObject
        assertTrue(create.remove("confirm_duplicate").asBoolean)
        assertEquals("v2", create.remove("review_version").asString)
        assertEquals(sent[0], sent[2])
    }

    @Test fun `a new expense is dated on the email's day and can link the email instead`() {
        val previousZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Pacific/Auckland"
            setupDetail(detail(parts = bill, canAdd = allRecords)
                .replace("\"body_text\":", "\"sent_at\":\"2026-10-01T23:30:00Z\",\"body_text\":"))
            api.on("$base/insurance-policies", "[]").on("$base/insurance-claims", "[]")
                .onMethod("$path/file", "POST", filedOk)
            var done = false
            renderWith(done = { done = true })
            compose.awaitText(RECORDS_HEADING)
            addRecord("New expense")
            compose.awaitText("Add an expense")
            compose.onNode(hasSetTextAction() and hasText("Amount")).performTextInput("45")
            compose.onNodeWithText("Add expense").performClick()
            compose.awaitText("$LINKED_FILE_LABEL: fixture-bill.pdf")
            compose.onNodeWithText("$LINKED_FILE_LABEL: fixture-bill.pdf").performScrollTo().performClick()
            compose.onNode(hasText(com.dossiermd.ui.EMAIL_FILE_LABEL) and hasAnyAncestor(isPopup())).performClick()
            compose.onNodeWithText("$LINKED_FILE_LABEL: ${com.dossiermd.ui.EMAIL_FILE_LABEL}").assertExists()
            compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
            compose.waitUntil(5_000) { done }
            val expense = filedBody()["expenses"].asJsonArray.single().asJsonObject
            assertEquals("email", expense["file"].asString)
            val create = expense["create"].asJsonObject
            // 23:30 UTC on 1 October is already 2 October in the account's zone.
            assertEquals("2026-10-02", create["expense_date"].asString)
            assertEquals(45.0, create["amount"].asDouble, 0.0)
            assertFalse(create.has("member_id"))
            api.assertNoUnmatchedRequests()
        } finally {
            DateFormatPrefs.timeZone = previousZone
        }
    }

    @Test fun `a private filing shows the note, keeps the drafts disabled and files none of them`() {
        setupDetail(detail(canAdd = allRecords))
        api.onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        addAppointment("Fixture review")
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText(PRIVATE_RECORDS_NOTE).assertExists()
        compose.onNodeWithContentDescription(RECORDS_HEADING).assertIsNotEnabled()
        compose.onNodeWithContentDescription(draftEditLabel("New appointment")).assertIsNotEnabled()
        compose.onNodeWithContentDescription(draftRemoveLabel("New appointment")).assertIsNotEnabled()
        // Back off: the draft was kept and works again.
        compose.onNodeWithContentDescription("Keep private").performClick()
        compose.onNodeWithText(PRIVATE_RECORDS_NOTE).assertDoesNotExist()
        compose.onNodeWithContentDescription(draftEditLabel("New appointment")).assertIsEnabled()
        compose.onNodeWithContentDescription("Keep private").performClick()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val body = filedBody()
        assertTrue(body["private"].asBoolean)
        for (list in listOf("new_appointments", "claims", "expenses", "medications")) {
            assertEquals(list, 0, body[list].asJsonArray.size())
        }
        // Filing reloads the item (InboxRefresh); the kept draft is back once the reload settles.
        compose.awaitText("Fixture review")
        compose.onNodeWithText("Fixture review", substring = true).assertExists()
    }

    @Test fun `an update picker reads only once opened and lists the person's and the family's claims`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", """[
                {"id":"c1","member_id":"mem-1","provider":"Fixture Hospital","status":"in_review"},
                {"id":"c2","member_id":null,"provider":"Family fixture pharmacy","status":"submitted"},
                {"id":"c3","member_id":"mem-2","provider":"Another person's fixture clinic","status":"paid"}
            ]""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        compose.onNodeWithContentDescription(RECORDS_HEADING).performScrollTo().performClick()
        compose.onNode(hasText("Update an insurance claim") and hasAnyAncestor(isPopup())).assertExists()
        assertTrue("opening the menu reads nothing: ${recordReads()}", recordReads().isEmpty())
        compose.onNode(hasText("Update an insurance claim") and hasAnyAncestor(isPopup())).performClick()
        compose.awaitText("Which claim?")
        compose.awaitText("Family fixture pharmacy")
        assertTrue(api.requests.contains("GET $base/insurance-claims"))
        compose.onNodeWithText("Another person's fixture clinic").assertDoesNotExist()
        compose.onNodeWithText("Fixture Hospital").performClick()
        compose.awaitText("Edit claim")
        compose.onNodeWithText("Paid").performScrollTo().performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Fixture Hospital · Paid")
        compose.onNodeWithContentDescription(draftEditLabel("Insurance claim update")).assertExists()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val claim = filedBody()["claims"].asJsonArray.single().asJsonObject
        assertEquals("c1", claim["claim_id"].asString)
        assertEquals("email", claim["file"].asString) // no attachment, so the email itself
        assertFalse(claim.has("create"))
        val update = claim["update"].asJsonObject
        assertEquals("paid", update["status"].asString)
        assertFalse(update.has("member_id"))
        assertFalse(update.has("document_id"))
        api.assertNoUnmatchedRequests()
    }

    @Test fun `a failed picker read says so, offers a retry and never blocks filing`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", """{"detail":"fixture outage"}""", 503)
        renderWith()
        compose.awaitText(RECORDS_HEADING)
        addRecord("Update an insurance claim")
        compose.awaitText("We can't tell you about claims for Fixture person yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
        api.on("$base/insurance-claims", """[{"id":"c1","member_id":"mem-1","provider":"Fixture Hospital","status":"in_review"}]""")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Fixture Hospital")
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Which claim?").assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
    }

    @Test fun `a medication change files the fields it empties as explicit nulls`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/supplements", """[{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Fixture med","brand":"Fixture brand","dose":500,"dose_unit":"mg","frequency":"daily","schedule":null,"started_on":"2026-09-01","ended_on":null}]""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        addRecord("Change a medication")
        compose.awaitText("Which medication?")
        compose.awaitText("Fixture med")
        compose.onNodeWithText("Fixture med").performClick()
        compose.awaitText("Edit medication")
        compose.onNode(hasSetTextAction() and hasText("Dose")).performTextReplacement("1000")
        compose.onNodeWithText("More details (optional)").performScrollTo().performClick()
        compose.onNode(hasSetTextAction() and hasText("Brand")).performScrollTo().performTextClearance()
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Fixture med · 1000 mg")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        // The person's own medications, and only those.
        assertTrue(api.requestUrls.toString(), api.requestUrls.any {
            "/supplements?" in it && "member_id=mem-1" in it && "kind=medication" in it
        })
        val medication = filedBody()["medications"].asJsonArray.single().asJsonObject
        assertEquals("s1", medication["supplement_id"].asString)
        val update = medication["update"].asJsonObject
        assertEquals(1000.0, update["dose"].asDouble, 0.0)
        assertTrue("the emptied brand reaches the server as a null: $update", update.has("brand") && update["brand"].isJsonNull)
        api.assertNoUnmatchedRequests()
    }

    @Test fun `a new medication goes to whoever the email is filed to when it is filed`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/members", """[{"id":"mem-1","display_name":"Fixture person","user_id":"user-1"},{"id":"mem-2","display_name":"Second fixture","user_id":"user-2"}]""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        addRecord("New medication")
        compose.awaitText("Add medication")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name")).performTextInput("Fixture med")
        compose.toggleDoseNotKnown()
        compose.clickRegimenAdd()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithContentDescription(draftEditLabel("New medication")).fetchSemanticsNodes().isNotEmpty()
        }
        // "File to" changes after the draft was made: the medication follows it.
        compose.onNodeWithText("Second fixture").performScrollTo().performClick()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val body = filedBody()
        assertEquals("mem-2", body["member_id"].asString)
        val create = body["medications"].asJsonArray.single().asJsonObject["create"].asJsonObject
        assertEquals("mem-2", create["member_id"].asString)
        assertEquals("medication", create["kind"].asString)
        assertEquals("Fixture med", create["name"].asString)
        assertFalse(create["exclude_from_processing"].asBoolean)
        api.assertNoUnmatchedRequests()
    }

    @Test fun `a draft card reopens its editor on what was saved and can be removed`() {
        setupDetail(detail(canAdd = allRecords))
        renderWith()
        compose.awaitText(RECORDS_HEADING)
        addAppointment("Fixture review")
        compose.onNodeWithContentDescription(draftEditLabel("New appointment")).performScrollTo().performClick()
        compose.awaitText("Edit event")
        compose.onNode(hasSetTextAction() and hasText("Fixture review")).performTextReplacement("Fixture follow-up")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Fixture follow-up")
        compose.onNodeWithText("Fixture review", substring = true).assertDoesNotExist()
        compose.onNodeWithContentDescription(draftRemoveLabel("New appointment")).performScrollTo().performClick()
        compose.onNodeWithText("Fixture follow-up", substring = true).assertDoesNotExist()
        compose.onNodeWithContentDescription(draftEditLabel("New appointment")).assertDoesNotExist()
        // Drafts are the form's own: nothing was written.
        assertFalse(api.requests.toString(), api.requests.any { it.startsWith("POST ") })
    }

    @Test fun `a refused filing shows the server's reason and keeps the drafts`() {
        setupDetail(detail(canAdd = allRecords))
        api.onMethod("$path/file", "POST", """{"detail":"That claim no longer exists"}""", statusCode = 409)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        addAppointment("Fixture review")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.awaitText("That claim no longer exists")
        assertFalse(done)
        compose.onNodeWithText("Fixture review", substring = true).assertExists()
        compose.onNodeWithText("File", substring = false).assertIsEnabled()
        assertEquals(1, filedBody()["new_appointments"].asJsonArray.size())
    }

    // --- Filing polish, continued --------------------------------------------------------------

    /** Save a claim update picked from "Which claim?", marked Paid. */
    private fun updateClaimToPaid(provider: String) {
        addRecord("Update an insurance claim")
        compose.awaitText("Which claim?")
        compose.awaitText(provider)
        compose.onNodeWithText(provider).performClick()
        compose.awaitText("Edit claim")
        compose.onNodeWithText("Paid").performScrollTo().performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("$provider · Paid")
    }

    @Test fun `an open claim editor keeps its lists and what was typed when a re-read fails`() {
        setupDetail(detail(parts = bill, canAdd = allRecords))
        api.on("$base/insurance-policies", """[{"id":"pol-1","insurer":"Fixture Health"}]""")
        val repo = api.repository()
        val raw = repo.rawApi
        var policyReads = 0
        // The first read answers; every later one fails at once (no I/O thread), so waitForIdle
        // settles the failed re-read deterministically.
        repo.rebindApi(object : com.dossiermd.data.ApiService by raw {
            override suspend fun insurancePolicies(familyId: String, memberId: String?, limit: Int, cursor: String?): retrofit2.Response<List<com.dossiermd.data.InsurancePolicyOut>> {
                policyReads++
                if (policyReads > 1) throw java.io.IOException("fixture outage")
                return raw.insurancePolicies(familyId, memberId, limit, cursor)
            }
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText(RECORDS_HEADING)
        addRecord("New insurance claim")
        compose.awaitText("Add a claim")
        compose.onNode(hasSetTextAction() and hasText("Provider (who billed)")).performTextInput("Fixture Hospital")
        // Back online: every mounted read is swept again, and this time the policies don't load.
        compose.runOnIdle {
            com.dossiermd.ui.OfflineState.markOffline(null)
            com.dossiermd.ui.OfflineState.markOnline()
        }
        compose.waitForIdle()
        assertEquals("the sweep re-read the policies", 2, policyReads)
        compose.onNodeWithText("We can't tell you about your insurance policies", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Add a claim").assertExists()
        compose.onNode(hasSetTextAction() and hasText("Fixture Hospital")).assertExists()
        compose.onNodeWithText("Fixture Health").assertExists()
    }

    @Test fun `an update whose record is not the File-to person's says so and holds File until it fits`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/members", """[{"id":"mem-1","display_name":"Alex","user_id":"user-1"},{"id":"mem-2","display_name":"Sam","user_id":"user-2"}]""")
            .on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", """[
                {"id":"c1","member_id":"mem-1","provider":"Alex's fixture clinic","status":"in_review"},
                {"id":"c2","member_id":null,"provider":"Family fixture pharmacy","status":"submitted"}
            ]""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        updateClaimToPaid("Alex's fixture clinic")
        updateClaimToPaid("Family fixture pharmacy")
        compose.onNodeWithText(RECORD_OTHER_PERSON).assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsEnabled()
        // "File to" moves to Sam: Alex's claim is someone else's now, the family's still fits.
        compose.onNodeWithText("Sam").performScrollTo().performClick()
        compose.onAllNodesWithText(RECORD_OTHER_PERSON).assertCountEquals(1)
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsNotEnabled()
        // A private filing sends no records, so a card never holds it up.
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsEnabled()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsNotEnabled()
        // Nothing was dropped: back to Alex, and both updates go.
        compose.onNodeWithText("Alex").performScrollTo().performClick()
        compose.onNodeWithText(RECORD_OTHER_PERSON).assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        assertEquals(listOf("c1", "c2"), filedBody()["claims"].asJsonArray.map { it.asJsonObject["claim_id"].asString })
        api.assertNoUnmatchedRequests()
    }

    @Test fun `no new file on an update of a linked record keeps it, and anything else says No file`() {
        setupDetail(detail(parts = bill, canAdd = allRecords))
        api.on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", """[{"id":"c1","member_id":"mem-1","provider":"Fixture Hospital","status":"in_review","document_id":"doc-1"}]""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        addRecord("New insurance claim")
        compose.awaitText("Add a claim")
        compose.onNode(hasSetTextAction() and hasText("Provider (who billed)")).performTextInput("New fixture clinic")
        compose.onNodeWithText("Add claim").performClick()
        compose.awaitText("New fixture clinic · Submitted")
        updateClaimToPaid("Fixture Hospital")
        val linked = "$LINKED_FILE_LABEL: fixture-bill.pdf"
        // The new claim: no file means none.
        compose.onAllNodesWithText(linked)[0].performScrollTo().performClick()
        compose.onNode(hasText(com.dossiermd.ui.NO_FILE_LABEL) and hasAnyAncestor(isPopup())).assertExists()
        compose.onNode(hasText(KEEP_FILE_LABEL) and hasAnyAncestor(isPopup())).assertDoesNotExist()
        compose.onNode(hasText("fixture-bill.pdf") and hasAnyAncestor(isPopup())).performClick()
        // The update of a claim that links a file already: no NEW file keeps that one.
        compose.onAllNodesWithText(linked)[1].performScrollTo().performClick()
        compose.onNode(hasText(com.dossiermd.ui.NO_FILE_LABEL) and hasAnyAncestor(isPopup())).assertDoesNotExist()
        compose.onNode(hasText(KEEP_FILE_LABEL) and hasAnyAncestor(isPopup())).performClick()
        compose.onNodeWithText("$LINKED_FILE_LABEL: $KEEP_FILE_LABEL").assertExists()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        assertFalse("an \"off\" nobody chose is left to the server", filedBody().has("private"))
        val claims = filedBody()["claims"].asJsonArray.map { it.asJsonObject }
        assertEquals("part-1", claims[0]["file"].asString)
        assertEquals("c1", claims[1]["claim_id"].asString)
        assertFalse("kept: the update names no new file: ${claims[1]}", claims[1].has("file"))
    }

    @Test fun `a fresh new medication is never private, whatever the family's default`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/usage", """{"default_private":true}""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        // The family files privately by default; this email is filed openly, so its records go.
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        addRecord("New medication")
        compose.awaitText("Add medication")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNode(hasSetTextAction() and hasText("Name")).performTextInput("Fixture med")
        compose.toggleDoseNotKnown()
        compose.clickRegimenAdd()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithContentDescription(draftEditLabel("New medication")).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val body = filedBody()
        assertFalse(body["private"].asBoolean)
        val create = body["medications"].asJsonArray.single().asJsonObject["create"].asJsonObject
        assertFalse("one Keep private per filing: $create", create["exclude_from_processing"].asBoolean)
        api.assertNoUnmatchedRequests()
    }

    @Test fun `a reopened claim update shows its first change and files the second`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", """[{"id":"c1","member_id":"mem-1","provider":"Fixture Hospital","status":"in_review"}]""")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        updateClaimToPaid("Fixture Hospital")
        compose.onNodeWithContentDescription(draftEditLabel("Insurance claim update")).performScrollTo().performClick()
        compose.awaitText("Edit claim")
        compose.onNodeWithText("Paid").performScrollTo().assertIsSelected()
        compose.onNode(hasSetTextAction() and hasText("Claim # (optional)")).performScrollTo().performTextInput("CLM-7")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Edit claim").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val claim = filedBody()["claims"].asJsonArray.single().asJsonObject
        assertEquals("c1", claim["claim_id"].asString)
        val update = claim["update"].asJsonObject
        assertEquals("paid", update["status"].asString)
        assertEquals("CLM-7", update["claim_number"].asString)
        api.assertNoUnmatchedRequests()
    }

    @Test fun `while a filing is in flight the records section holds still`() {
        setupDetail(detail(parts = bill, canAdd = allRecords))
        api.on("$base/insurance-policies", "[]")
        val repo = api.repository()
        val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun fileInboxItem(familyId: String, itemId: String, body: com.dossiermd.data.InboxFileRequest): com.dossiermd.data.InboxFileResult {
                entered.complete(Unit)
                kotlinx.coroutines.awaitCancellation()
            }
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText(RECORDS_HEADING)
        addRecord("New insurance claim")
        compose.awaitText("Add a claim")
        compose.onNode(hasSetTextAction() and hasText("Provider (who billed)")).performTextInput("Fixture Hospital")
        compose.onNodeWithText("Add claim").performClick()
        compose.awaitText("Fixture Hospital · Submitted")
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        compose.onNodeWithContentDescription(RECORDS_HEADING).assertIsNotEnabled()
        compose.onNodeWithContentDescription(draftEditLabel("New insurance claim")).assertIsNotEnabled()
        compose.onNodeWithContentDescription(draftRemoveLabel("New insurance claim")).assertIsNotEnabled()
        compose.onNodeWithText("$LINKED_FILE_LABEL: fixture-bill.pdf").assertIsNotEnabled()
    }

    // --- Minors: a filing turned private closes its editors, as iOS closeEditorsIfPrivate does ---

    @Test fun `turning the filing private closes an open record picker, and turning it back opens nothing`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", """[{"id":"c1","member_id":"mem-1","provider":"Fixture Hospital","status":"in_review"}]""")
        renderWith()
        compose.awaitText(RECORDS_HEADING)
        addRecord("Update an insurance claim")
        compose.awaitText("Which claim?")
        compose.awaitText("Fixture Hospital")
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("Which claim?").assertDoesNotExist()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Keep private").assertIsOff()
        compose.onNodeWithText("Which claim?").assertDoesNotExist()
    }

    @Test fun `turning the filing private closes an open proposal editor, and turning it back opens nothing`() {
        openProposalDraft()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("Edit event").assertDoesNotExist()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Keep private").assertIsOff()
        compose.onNodeWithText("Edit event").assertDoesNotExist()
    }

    @Test fun `the family's default turning private under an open picker closes it, and back again opens nothing`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", """[{"id":"c1","member_id":"mem-1","provider":"Fixture Hospital","status":"in_review"}]""")
        val repo = api.repository()
        var familyPrivate = false
        // Answered at once (no I/O thread), so waitForIdle settles each re-read deterministically.
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun usage(familyId: String) = com.dossiermd.data.UsageOut(default_private = familyPrivate)
        })
        compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
        compose.awaitText(RECORDS_HEADING)
        addRecord("Update an insurance claim")
        compose.awaitText("Fixture Hospital")
        // Not the toggle: the family's default changes and a recovery sweep re-reads it.
        fun sweep(private: Boolean) {
            familyPrivate = private
            compose.runOnIdle {
                com.dossiermd.ui.OfflineState.markOffline(null)
                com.dossiermd.ui.OfflineState.markOnline()
            }
            compose.waitForIdle()
        }
        sweep(true)
        compose.onNodeWithContentDescription("Keep private").assertIsOn()
        compose.onNodeWithText("Which claim?").assertDoesNotExist()
        sweep(false)
        compose.onNodeWithContentDescription("Keep private").assertIsOff()
        compose.onNodeWithText("Which claim?").assertDoesNotExist()
    }


    // --- Regressions ---------------------------------------------------------------------------------

    /** A claim with every field the claim editor manages set, and the ones it doesn't. */
    private val fullClaim = """{"id":"c1","member_id":"mem-1","policy_id":"pol-1","provider":"Fixture Hospital","status":"in_review","service_date":"2026-09-30","claim_number":"CLM-7","billed_amount":820.5,"allowed_amount":700,"insurer_paid":560.25,"patient_owes":140,"currency":"GBP","description":"Fixture scan","notes":"Fixture note","created_at":"2026-10-01T09:00:00Z"}"""

    @Test fun `an update that changes nothing and links no file says so and holds File, and only a change goes`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/insurance-policies", """[{"id":"pol-1","insurer":"Fixture Health"}]""")
            .on("$base/insurance-claims", "[$fullClaim]")
            .onMethod("$path/file", "POST", filedOk)
        var done = false
        renderWith(done = { done = true })
        compose.awaitText(RECORDS_HEADING)
        addRecord("Update an insurance claim")
        compose.awaitText("Which claim?")
        compose.awaitText("Fixture Hospital")
        compose.onNodeWithText("Fixture Hospital").performClick()
        compose.awaitText("Edit claim")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Edit claim").fetchSemanticsNodes().isEmpty() }
        // Saved untouched, it still links this email (there is no attachment): something to file.
        compose.onNodeWithText(com.dossiermd.ui.NOTHING_TO_CHANGE).assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsEnabled()
        // With no new file it would set nothing, and the server would refuse the whole filing.
        compose.onNodeWithText("$LINKED_FILE_LABEL: ${com.dossiermd.ui.EMAIL_FILE_LABEL}").performScrollTo().performClick()
        compose.onNode(hasText(com.dossiermd.ui.NO_FILE_LABEL) and hasAnyAncestor(isPopup())).performClick()
        compose.onNodeWithText(com.dossiermd.ui.NOTHING_TO_CHANGE).assertExists()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsNotEnabled()
        // A private filing sends no records, so the card never holds it up.
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsEnabled()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsNotEnabled()
        // A change makes it fileable, and only the change goes.
        compose.onNodeWithContentDescription(draftEditLabel("Insurance claim update")).performScrollTo().performClick()
        compose.awaitText("Edit claim")
        compose.onNodeWithText("Paid").performScrollTo().performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Edit claim").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(com.dossiermd.ui.NOTHING_TO_CHANGE).assertDoesNotExist()
        compose.onNodeWithText("File", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { done }
        val claim = filedBody()["claims"].asJsonArray.single().asJsonObject
        assertEquals("c1", claim["claim_id"].asString)
        assertFalse("no new file: $claim", claim.has("file"))
        assertEquals(JsonParser.parseString("""{"status":"paid"}"""), claim["update"])
        api.assertNoUnmatchedRequests()
    }

    @Test fun `the medication picker leaves private medications out and says so, and an untouched change holds File`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/supplements", """[
            {"id":"s1","member_id":"mem-1","kind":"medication","active":true,"frequency":"daily","is_course":false,"course_complete":false,"days_remaining":null,"started_on":"2026-09-01","ended_on":null,"spans":[{"started_on":"2026-09-01","ended_on":null}],"name":"Fixture med","brand":null,"dose":500,"dose_unit":"mg","form":null,"timing":null,"intake_timing":null,"route":null,"prescriber":null,"source_url":null,"reminder_times":["08:00"],"notes":null,"storage":null,"taken_today":false,"doses_today":0,"target_per_day":1,"adherence_30d":null,"reminder_event_id":null,"nutrients":{},"supplement_class":"other","code_system":null,"unii_code":null,"unii_display":null,"exclude_from_processing":false,"schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"due_today":true},
            {"id":"s2","member_id":"mem-1","kind":"medication","active":true,"name":"Private fixture med","exclude_from_processing":true,"frequency":"daily","started_on":"2026-09-01"}
        ]""")
        renderWith()
        compose.awaitText(RECORDS_HEADING)
        addRecord("Change a medication")
        compose.awaitText("Which medication?")
        compose.awaitText("Fixture med")
        compose.onNodeWithText("Private fixture med").assertDoesNotExist()
        compose.onNodeWithText(com.dossiermd.ui.PRIVATE_MEDICATIONS_NOTE).assertExists()
        compose.onNodeWithText("Fixture med").performClick()
        compose.awaitText("Edit medication")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Edit medication").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(com.dossiermd.ui.NOTHING_TO_CHANGE).assertExists()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsNotEnabled()
        // The same rule keeps a private filing fileable.
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithText("File", substring = false).performScrollTo().assertIsEnabled()
    }

    @Test fun `with only private medications the picker is empty and says why`() {
        setupDetail(detail(canAdd = allRecords))
        api.on("$base/supplements", """[{"id":"s2","member_id":"mem-1","kind":"medication","active":true,"name":"Private fixture med","exclude_from_processing":true}]""")
        renderWith()
        compose.awaitText(RECORDS_HEADING)
        addRecord("Change a medication")
        compose.awaitText("Which medication?")
        compose.awaitText("No medications for Fixture person.")
        compose.onNodeWithText(com.dossiermd.ui.PRIVATE_MEDICATIONS_NOTE).assertExists()
        compose.onNodeWithText("Private fixture med").assertDoesNotExist()
    }


    @Test fun `a new expense opens on the email's day even when the item fails to reload before its editor opens`() {
        val previousZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Pacific/Auckland"
            setupDetail(detail(canAdd = allRecords)
                .replace("\"body_text\":", "\"sent_at\":\"2026-10-01T23:30:00Z\",\"body_text\":"))
            api.on("$base/insurance-policies", "[]").on("$base/insurance-claims", "[]")
            val repo = api.repository()
            val raw = repo.rawApi
            val claimsGate = kotlinx.coroutines.CompletableDeferred<Unit>()
            var detailReads = 0
            repo.rebindApi(object : ApiService by raw {
                override suspend fun insuranceClaims(familyId: String, memberId: String?, policyId: String?, limit: Int, cursor: String?): retrofit2.Response<List<InsuranceClaimOut>> {
                    claimsGate.await()
                    return raw.insuranceClaims(familyId, memberId, policyId, limit, cursor)
                }
                override suspend fun inboxItem(familyId: String, itemId: String): com.dossiermd.data.InboxItemDetailOut {
                    detailReads++
                    if (detailReads > 1) throw java.io.IOException("fixture outage")
                    return raw.inboxItem(familyId, itemId)
                }
            })
            compose.renderScreen { com.dossiermd.ui.InboxItemScreen(repo, session(), "item-1", {}) }
            compose.awaitText(RECORDS_HEADING)
            addRecord("New expense")
            // The item is re-read (a realtime inbox event) and the read fails, all before the
            // editor's lists are known: the detail the form held is gone when the editor opens.
            compose.runOnIdle { com.dossiermd.ui.InboxRefresh.bump() }
            compose.awaitText("Couldn't load — pull again later.")
            compose.runOnIdle { claimsGate.complete(Unit) }
            compose.awaitText("Add an expense")
            // 23:30 UTC on 1 October is already 2 October in the account's zone.
            compose.onNodeWithText(fmtDate("2026-10-02")).assertExists()
        } finally {
            DateFormatPrefs.timeZone = previousZone
        }
    }

}

package com.dossiermd.data

import com.google.gson.JsonParseException
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Every keyed form create puts its key on the wire as `Idempotency-Key`, and an unkeyed call sends
 * no header at all.
 *
 * The server replays a create only when it sees the header, so a Retrofit mapping that dropped it
 * would leave every screen's retry filing a second person, record or reminder while the screen code
 * looked correct. The key rides LAST so the many positional `(familyId, body)` callers still
 * compile; this pins that the parameter is a header, not a query or body field.
 */
class CreateIdempotencyHeaderTest {
    private val server = MockWebServer()
    private val key = "k-form-0123456789"

    private fun api(): ApiService = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()
        .create(ApiService::class.java)

    @After fun stop() = server.shutdown()

    /** Sends [call] once with the key and once without, and returns the two recorded headers.
     *  [answer] is the 201 body, shaped for the call's return type. */
    private fun headers(
        path: String,
        answer: String,
        call: suspend ApiService.(String?) -> Unit,
    ): Pair<String?, String?> =
        runBlocking {
            server.enqueue(MockResponse().setResponseCode(201).setBody(answer))
            server.enqueue(MockResponse().setResponseCode(201).setBody(answer))
            val api = api()
            // Only the request matters here, so an answer too bare to read is fine.
            for (k in listOf(key, null)) {
                try {
                    api.call(k)
                } catch (_: JsonParseException) {
                }
            }
            val keyed = server.takeRequest()
            val unkeyed = server.takeRequest()
            assertEquals("POST", keyed.method)
            assertEquals(path, keyed.path)
            keyed.getHeader("Idempotency-Key") to unkeyed.getHeader("Idempotency-Key")
        }

    private fun assertKeyed(
        path: String,
        answer: String = """{"id":"x"}""",
        call: suspend ApiService.(String?) -> Unit,
    ) {
        val (keyed, unkeyed) = headers(path, answer, call)
        assertEquals("the key must reach the wire on $path", key, keyed)
        assertNull("an unkeyed $path must send no Idempotency-Key", unkeyed)
    }

    @Test fun createMember() = assertKeyed("/families/fam-1/members") {
        createMember("fam-1", FamilyMemberCreate(display_name = "Iris"), it)
    }

    @Test fun createAssessment() = assertKeyed("/families/fam-1/assessments") {
        createAssessment("fam-1", AssessmentCreate(member_id = "m1", questionnaire_key = "mrc",
            taken_on = "2026-10-13", answers = mapOf("q1" to 2)), it)
    }

    @Test fun createRelationship() = assertKeyed("/families/fam-1/relationships") {
        createRelationship("fam-1", RelationshipCreate("m1", "m2", "parent"), it)
    }

    @Test fun createRecord() = assertKeyed("/families/fam-1/records") {
        createRecord("fam-1", RecordCreate(member_id = "m1", record_type = "condition", title = "Asthma"), it)
    }

    @Test fun addSupplement() = assertKeyed("/families/fam-1/supplements") {
        addSupplement("fam-1", SupplementCreate(member_id = "m1", name = "Iron"), it)
    }

    @Test fun createEvent() = assertKeyed("/families/fam-1/events") {
        createEvent("fam-1", EventCreate(member_id = "m1", scheduled_for = "2026-09-24", title = "Review"), it)
    }

    @Test fun resolveEvent() = assertKeyed("/families/fam-1/events/e1/resolve") {
        resolveEvent("fam-1", "e1", EventResolve("completed", "2026-09-01"), it)
    }

    @Test fun createTreatmentCycle() = assertKeyed("/families/fam-1/treatment-cycles") {
        createTreatmentCycle("fam-1", TreatmentCycleCreate("m1", "FOLFOX", "2026-09-24", 14), it)
    }

    @Test fun createLabPanel() = assertKeyed("/families/fam-1/lab-panels") {
        createLabPanel("fam-1", LabPanelCreate("m1", "cbc", "Full blood count", "2026-09-24"), it)
    }

    @Test fun createImmunization() = assertKeyed("/families/fam-1/immunizations") {
        createImmunization("fam-1", ImmunizationCreate(member_id = "m1", vaccine_code = "yf"), it)
    }

    @Test fun inviteMember() = assertKeyed("/units/fam-1/invitations") {
        inviteMember("fam-1", InvitationCreate(email = "iris@example.com"), it)
    }

    @Test fun submitIntake() = assertKeyed("/families/fam-1/members/m1/intake-submissions") {
        submitIntake("fam-1", "m1", IntakeSubmissionCreate(IntakeAnswers()), it)
    }

    @Test fun voiceIntentApply() = assertKeyed("/families/fam-1/voice-intent/apply") {
        voiceIntentApply("fam-1", VoiceApplyRequest(kind = "measurement", member_id = "m1"), it)
    }

    /** A multipart create: the key must ride as a header, never as a form part. */
    @Test fun uploadDocument() = assertKeyed("/families/fam-1/documents", answer = """[{"id":"x"}]""") {
        val text = "text/plain".toMediaType()
        uploadDocument(
            "fam-1",
            "m1".toRequestBody(text),
            "letter".toRequestBody(text),
            null,
            null,
            MultipartBody.Part.createFormData("file", "letter.pdf", "%PDF".toRequestBody("application/pdf".toMediaType())),
            it,
        )
    }
    @Test fun w2b_createCareProvider() = assertKeyed("/families/fam-1/care-providers") {
        createCareProvider("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","name":"W2B GP"}""", CareProviderCreate::class.java), it)
    }

    @Test fun w2b_createInsurancePolicy() = assertKeyed("/families/fam-1/insurance-policies") {
        createInsurancePolicy("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","insurer":"W2B cover"}""", InsurancePolicyCreate::class.java), it)
    }

    @Test fun w2b_createInsuranceClaim() = assertKeyed("/families/fam-1/insurance-claims") {
        createInsuranceClaim("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","description":"W2B claim","service_date":"2026-10-16"}""", InsuranceClaimCreate::class.java), it)
    }

    @Test fun w2b_createMedicalExpense() = assertKeyed("/families/fam-1/medical-expenses") {
        createMedicalExpense("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","expense_date":"2026-10-16","amount":12.5,"paid_to":"W2B clinic"}""", MedicalExpenseCreate::class.java), it)
    }

    @Test fun w2b_createGeneticVariant() = assertKeyed("/families/fam-1/genetic-variants") {
        createGeneticVariant("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","gene":"HFE"}""", GeneticVariantCreate::class.java), it)
    }

    @Test fun w2b_createPregnancy() = assertKeyed("/families/fam-1/pregnancies") {
        createPregnancy("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","due_date":"2027-05-01"}""", PregnancyCreate::class.java), it)
    }

    @Test fun w2b_createAnnotation() = assertKeyed("/families/fam-1/measurement-annotations") {
        createAnnotation("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","metric_type":"weight","at":"2026-10-16T08:15:00Z","note":"Fictional"}""", MeasurementAnnotationCreate::class.java), it)
    }

    @Test fun w2b_createFood() = assertKeyed("/families/fam-1/food-catalog") {
        createFood("fam-1", com.google.gson.Gson().fromJson("""{"name":"W2B food","calories":100}""", FoodCatalogCreate::class.java), it)
    }

    @Test fun w2b_createMealPreset() = assertKeyed("/families/fam-1/meal-presets") {
        createMealPreset("fam-1", com.google.gson.Gson().fromJson("""{"name":"W2B meal","nutrients":{}}""", MealPresetCreate::class.java), it)
    }

    @Test fun w2b_createExercise() = assertKeyed("/families/fam-1/exercise-catalog") {
        createExercise("fam-1", com.google.gson.Gson().fromJson("""{"id":"x","name":"W2B exercise","measurement_type":"duration"}""", ExerciseCatalogItemOut::class.java), it)
    }

    @Test fun w2b_createRoutine() = assertKeyed("/families/fam-1/workout-routines") {
        createRoutine("fam-1", com.google.gson.Gson().fromJson("""{"name":"W2B routine","exercises":[]}""", RoutineCreate::class.java), it)
    }

    @Test fun w2b_createWorkoutPlan() = assertKeyed("/families/fam-1/workout-plans") {
        createWorkoutPlan("fam-1", com.google.gson.Gson().fromJson("""{"name":"W2B plan","days":[]}""", WorkoutPlanCreate::class.java), it)
    }

    @Test fun w2b_createSupplementCatalog() = assertKeyed("/families/fam-1/supplement-catalog") {
        createSupplementCatalog("fam-1", com.google.gson.Gson().fromJson("""{"name":"W2B supplement","kind":"supplement"}""", SupplementCatalogCreate::class.java), it)
    }

    @Test fun w2b_createReportTemplate() = assertKeyed("/families/fam-1/report-templates") {
        createReportTemplate("fam-1", com.google.gson.Gson().fromJson("""{"member_id":"m","name":"W2B report","sections":[]}""", ReportTemplateCreate::class.java), it)
    }

    @Test fun w2b_copyRoutine() = assertKeyed("/connections/conn-1/copy-routine?family_id=fam-1") {
        copyRoutine("conn-1", "fam-1", com.google.gson.Gson().fromJson("""{"routine_id":"r"}""", RoutineCopy::class.java), it)
    }

}

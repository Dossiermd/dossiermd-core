package com.dossiermd.ui
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.MediaType.Companion.toMediaType
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.*
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.StepUpOut
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.data.StepUpRequest
import com.dossiermd.data.ExportJobOut
import com.dossiermd.data.TwoFAStatus
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.launch
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36],application=android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RecentAuthDialogTest {
    @get:Rule val compose=createComposeRule()
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    // allPlanControls shares real exports through the FileProvider.
    @get:Rule val fileProviderRoots = FileProviderRootsRule()
    private lateinit var api:FakeApi
    @Before fun setup(){
        // Control scroll/focus transitions explicitly; the standalone ready-dialog test also
        // exercises rendering with auto-advance on, so a layout loop cannot hide behind this.
        compose.mainClock.autoAdvance=false
        api=FakeApi().on("auth/2fa/status","""{"enabled":true}""").on("families/$FAMILY_ID/exports","[]").onMethod("auth/step-up","POST","""{"detail":{"code":"reauth_failed","message":"Could not confirm it's you. Try again."}}""",400)
    }
    @After fun stop(){api.stop()}
    private fun awaitText(text:String){compose.awaitUiWithFrames{compose.countOf(text)>0}}
    private fun awaitPasswordFocus(){compose.awaitUiWithFrames{
        try{compose.onNodeWithContentDescription("Current password").assertIsFocused();true}catch(_:AssertionError){false}
    }}
    private fun awaitProofReady(){
        awaitText(RECENT_AUTH_TITLE)
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Authenticator or recovery code").assertIsEnabled()}.isSuccess}
        awaitPasswordFocus()
    }
    private fun open(large:Boolean=false,repo:DossierMDRepository=api.repository()){
        // BackgroundExports is a section of the real scrolling Your data screen.
        compose.renderScreen(fontScale=if(large)2f else 1f,widthDp=320){ScreenColumn("Your data"){BackgroundExports(repo,FAMILY_ID,"user-1",true,{})}}
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithText("Prepare archive").assertIsEnabled()}.isSuccess}
        compose.onNodeWithText("Prepare archive").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitProofReady()
    }
    private fun fillProof(){
        compose.onNodeWithContentDescription("Current password").scrollIntoViewWithFrames(compose).performScrollTo().performTextInput("secret")
        compose.onNodeWithContentDescription("Authenticator or recovery code").scrollIntoViewWithFrames(compose).performScrollTo().performTextInput("123456")
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Confirm").assertIsEnabled()}.isSuccess}
    }
    private fun cancelledAnnouncement()=compose.onNode(hasText(RECENT_AUTH_ACTION_CANCELLED) and SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion,LiveRegionMode.Polite))
    @Test fun all_controls_have_talkback_names(){open();for(name in listOf("Current password","Authenticator or recovery code","Show password","Confirm","Use a passkey","Cancel"))compose.onNodeWithContentDescription(name).assertExists();compose.onNode(SemanticsMatcher.expectValue(SemanticsProperties.PaneTitle,RECENT_AUTH_TITLE)).assertExists()}
    @Test fun focus_enters_dialog_and_returns_to_trigger(){
        val repo=api.repository();val raw=repo.api
        val reread=CompletableDeferred<Unit>();val release=CompletableDeferred<Unit>()
        open(repo=repo)
        repo.rebindApi(object:ApiService by raw{
            override suspend fun listExports(familyId:String):List<ExportJobOut>{reread.complete(Unit);release.await();return raw.listExports(familyId)}
        })
        try{
            awaitPasswordFocus()
            compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
            compose.awaitUiWithFrames{reread.isCompleted && compose.countOf(RECENT_AUTH_TITLE)==0}
            compose.onNodeWithText("Prepare archive").assertIsNotEnabled().assert(isFocused().not())
            release.complete(Unit)
            compose.awaitUiWithFrames{runCatching{compose.onNodeWithText("Prepare archive").assertIsFocused()}.isSuccess}
            cancelledAnnouncement().assertExists()
            compose.onAllNodesWithText(RECENT_AUTH_ACTION_CANCELLED).assertCountEquals(1)
            assertFalse(api.requests.any{it=="POST families/$FAMILY_ID/exports"})
        }finally{release.complete(Unit)}
    }
    @Test fun proof_errors_and_cancellation_have_live_regions(){
        open();fillProof()
        compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitText(RECENT_AUTH_FAILED)
        awaitPasswordFocus()
        compose.onNodeWithText(RECENT_AUTH_FAILED).assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion,LiveRegionMode.Polite))
        compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        compose.awaitUiWithFrames{compose.countOf(RECENT_AUTH_TITLE)==0 && runCatching{compose.onNodeWithText("Prepare archive").assertIsEnabled()}.isSuccess}
        cancelledAnnouncement().assertExists()
        compose.onAllNodesWithText(RECENT_AUTH_ACTION_CANCELLED).assertCountEquals(1)
    }

    private fun admissionRefusalRetainsCredentials(status:Int) {
        api.onMethod("auth/step-up","POST",if(status==429)
            """{"detail":{"code":"rate_limited","retry_after_seconds":120}}"""
            else """{"detail":{"code":"security_store_unavailable","retry_after_seconds":120}}""",status)
        open();fillProof()
        compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitText(if(status==429)"Too many attempts. Try again in 2 minutes." else SECURITY_STORE_UNAVAILABLE)
        compose.onNodeWithContentDescription("Current password").assert(SemanticsMatcher.expectValue(SemanticsProperties.InputText,androidx.compose.ui.text.AnnotatedString("secret")))
        compose.onNodeWithContentDescription("Authenticator or recovery code").assertTextContains("123456")
        compose.onNodeWithContentDescription("Confirm").assertIsNotEnabled()
        assertEquals(1,api.requests.count{it=="POST auth/step-up"})
        compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        compose.awaitUiWithFrames{compose.countOf(RECENT_AUTH_TITLE)==0 && runCatching{compose.onNodeWithText("Prepare archive").assertIsEnabled()}.isSuccess}
        compose.onNodeWithText("Prepare archive").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitProofReady()
        for(label in listOf("Current password","Authenticator or recovery code"))
            compose.onNodeWithContentDescription(label).assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText,androidx.compose.ui.text.AnnotatedString("")))
        assertEquals(1,api.requests.count{it=="POST auth/step-up"})
    }

    @Test fun throttledPasswordProofRetainsCredentialsUntilCancellation() = admissionRefusalRetainsCredentials(429)
    @Test fun unavailablePasswordProofRetainsCredentialsUntilCancellation() = admissionRefusalRetainsCredentials(503)

    @Test fun refusedPasskeySubmissionRetainsPasswordAndFactorForExplicitRetry() {
        var submissions=0
        var lastCode:String?=null
        compose.renderScreen {
            var error by remember{mutableStateOf<String?>(null)}
            RecentAuthDialog(true,false,error,onPassword={_,_->},onPasskey={
                submissions++;lastCode=it;error="Sign-in checks are temporarily unavailable. Try again in 5 seconds."
            },onCancel={})
        }
        awaitProofReady();fillProof()
        compose.onNodeWithContentDescription("Use a passkey").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitText("Sign-in checks are temporarily unavailable. Try again in 5 seconds.")
        compose.onNodeWithContentDescription("Current password").assert(SemanticsMatcher.expectValue(SemanticsProperties.InputText,androidx.compose.ui.text.AnnotatedString("secret")))
        compose.onNodeWithContentDescription("Authenticator or recovery code").assertTextContains("123456")
        assertEquals("123456",lastCode);assertEquals(1,submissions)
        compose.onNodeWithContentDescription("Use a passkey").performClick()
        assertEquals("123456",lastCode);assertEquals(2,submissions)
    }

    @Test fun exchangedOwnerCodeEnablesThePasswordAndNotThePasskeyDuringAWait() {
        api.on("me","""{"id":"owner","email":"owner@example.test","display_name":"Owner","units":[]}""")
            .on("auth/signin-link/exchange","""{"attempt_grant":"owner-grant","expires_in":300}""")
        val repo=api.repository()
        lateinit var state:RecentAuthState
        compose.renderScreen {
            val scope=rememberCoroutineScope()
            state=rememberRecentAuth(repo,FAMILY_ID)
            androidx.compose.material3.Button(onClick={scope.launch{
                try{state.run(RecentAuthAction.Backup(FAMILY_ID)){_,_,_->fail("exchange alone must not admit")}}catch(_:RecentAuthCancelled){}
            }}){androidx.compose.material3.Text("Download")}
        }
        compose.onNodeWithText("Download").performClick();awaitProofReady();fillProof()
        compose.runOnIdle{for(method in listOf("password","passkey"))state.retry.recordRetry(method,AuthRetry(120,System.currentTimeMillis()/1_000.0+120,false))}
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Use a passkey").assertIsNotEnabled()}.isSuccess}
        awaitText("Enter sign-in code")
        compose.onNodeWithText("Enter sign-in code").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        // The manual clock must compose the newly opened code step before its field can be scrolled.
        awaitText("Sign-in code")
        compose.onNodeWithText("Sign-in code",substring=false).scrollIntoViewWithFrames(compose).performScrollTo().performTextInput("00000000000000000000000001")
        compose.onNodeWithText("Continue",substring=false).scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitText("Sign-in code accepted. Enter your password to continue.")
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Confirm").assertIsEnabled()}.isSuccess}
        compose.onNodeWithContentDescription("Use a passkey").assertIsNotEnabled()
        assertFalse(api.requests.any{it=="POST auth/step-up" || it=="POST auth/step-up/passkey/begin"})
        compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
    }
    /** The status said no passkey, but one was added elsewhere: the button stays once it is asked for. */
    @Test fun aPasskeyAskedForLaterStaysOffered(){
        api.on("auth/2fa/status","""{"enabled":false,"has_passkey":false}""")
            .onMethod("auth/step-up","POST","""{"detail":{"code":"passkey_required","message":"x"}}""",400)
            .on("auth/step-up/passkey/begin","""{"handle":"h","options":{"challenge":"c"}}""")
        val repo=api.repository()
        compose.renderScreen {
            val scope=rememberCoroutineScope()
            val state=rememberSharingAuth(repo,FAMILY_ID,StepUpPasskeys{null})
            androidx.compose.material3.Button(onClick={scope.launch{runCatching{state.runSharing{
                throw retrofit2.HttpException(retrofit2.Response.error<Any>(428,"""{"detail":{"code":"recent_auth_required","purpose":"sharing"}}""".toResponseBody("application/json".toMediaType())))
            }}}}){androidx.compose.material3.Text("Share")}
        }
        compose.onNodeWithText("Share").performClick()
        awaitText(RECENT_AUTH_TITLE);awaitPasswordFocus()
        compose.onNodeWithContentDescription("Use a passkey").assertDoesNotExist()
        compose.onNodeWithText("Enter sign-in code").assertDoesNotExist()
        compose.onNodeWithContentDescription("Current password").performTextInput("secret")
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Confirm").assertIsEnabled()}.isSuccess}
        compose.onNodeWithContentDescription("Confirm").performClick()
        awaitText(PASSKEY_REQUIRED)
        compose.onNodeWithContentDescription("Use a passkey").performClick()
        awaitText(RECENT_AUTH_CANCELLED)
        compose.onNodeWithContentDescription("Use a passkey").assertExists()
    }
    @Test fun two_hundred_percent_actions_are_reachable(){
        open(true)
        for(name in listOf("Confirm","Use a passkey","Cancel")){
            val node=compose.onNodeWithContentDescription(name)
            node.scrollIntoViewWithFrames(compose).performScrollTo().assertIsDisplayed()
            val box=node.fetchSemanticsNode().boundsInWindow
            val pane=compose.onNode(SemanticsMatcher.expectValue(SemanticsProperties.PaneTitle,RECENT_AUTH_TITLE)).fetchSemanticsNode().boundsInWindow
            assertTrue(box.left>=pane.left);assertTrue(box.right<=pane.right);assertTrue(box.top>=pane.top);assertTrue(box.bottom<=pane.bottom)
        }
        awaitPasswordFocus()
        // Finish the real focus/label animation before comparing pixels on the manual clock.
        compose.mainClock.advanceTimeBy(1_000)
        val label=compose.onNodeWithText("Current password",useUnmergedTree=true)
        val dialog=compose.onNode(isDialog())
        var bounds=label.getUnclippedBoundsInRoot() to dialog.getUnclippedBoundsInRoot()
        compose.awaitUiWithFrames{
            val current=label.getUnclippedBoundsInRoot() to dialog.getUnclippedBoundsInRoot()
            val stable=current==bounds
            bounds=current
            stable
        }
        compose.onNodeWithContentDescription("Current password").assertIsFocused()
        compose.captureDialog("recent-auth-large")
    }

    @Test fun background_job_cancel_keeps_job_and_sends_no_download(){
        api.on("families/$FAMILY_ID/exports","""[{"id":"job","kind":"archive","status":"ready","created_at":"2026-01-01T00:00:00Z","filename":"archive.zip"}]""")
        val repo=api.repository();compose.renderScreen{ScreenColumn("Your data"){BackgroundExports(repo,FAMILY_ID,"user-1",true,{})}}
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Download export").assertExists()}.isSuccess}
        compose.onNodeWithContentDescription("Download export").scrollIntoViewWithFrames(compose).performScrollTo().performClick();awaitProofReady()
        compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Download export").assertIsFocused()}.isSuccess}
        cancelledAnnouncement().assertExists()
        compose.onAllNodesWithText(RECENT_AUTH_ACTION_CANCELLED).assertCountEquals(1)
        assertFalse(api.requests.any{it.contains("/download")})
    }
    @Test fun sync_archive_cancel_keeps_acknowledgement_and_passphrase(){
        val repo=api.repository();val vm=testViewModel(repo)
        compose.renderScreen{DataExportScreen(vm,testSession(role="member"))}
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithContentDescription("Protect with a passphrase").assertExists()}.isSuccess}
        compose.onNodeWithContentDescription("Protect with a passphrase").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        val acknowledgement=compose.onNode(hasText("I'll keep the file and its passphrase safe.") and isToggleable())
        compose.awaitUiWithFrames{runCatching{acknowledgement.assertExists()}.isSuccess}
        acknowledgement.scrollIntoViewWithFrames(compose).performScrollTo().assertIsOff().performClick()
        compose.awaitUiWithFrames{runCatching{acknowledgement.assertIsOn()}.isSuccess}
        compose.onNodeWithText("Archive passphrase").scrollIntoViewWithFrames(compose).performScrollTo().performTextInput("archive-secret")
        compose.awaitUiWithFrames{runCatching{compose.onNodeWithText("Download my archive").assertIsEnabled()}.isSuccess}
        compose.onNodeWithText("Download my archive").scrollIntoViewWithFrames(compose).performScrollTo().performClick();awaitProofReady()
        compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        compose.awaitUiWithFrames{compose.countOf(RECENT_AUTH_TITLE)==0 && runCatching{compose.onNodeWithText("Download my archive").assertIsEnabled()}.isSuccess}
        acknowledgement.assertIsOn()
        compose.onNodeWithText("archive-secret").assertExists()
        compose.onNodeWithText("Download my archive").assertIsEnabled()
        assertFalse(api.requests.any{it=="GET families/$FAMILY_ID/archive"})
    }

    @Test fun exact_428_is_polite(){
        api.onMethod("auth/step-up","POST","""{"detail":{"code":"recent_auth_required","purpose":"bulk_egress","message":"Confirm it's you before downloading your data."}}""",428)
        open();fillProof()
        compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitText(RECENT_AUTH_REQUIRED)
        awaitPasswordFocus()
        compose.onNodeWithText(RECENT_AUTH_REQUIRED).assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion,LiveRegionMode.Polite))
        compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
    }
    @Test fun busy_proof_keeps_cancel_reachable(){
        val repo=api.repository();val raw=repo.api
        val entered=CompletableDeferred<Unit>();val returned=CompletableDeferred<Unit>();val proof=CompletableDeferred<StepUpOut>()
        repo.rebindApi(object:ApiService by raw{
            override suspend fun stepUp(body:StepUpRequest):StepUpOut{entered.complete(Unit);val response=proof.await();returned.complete(Unit);return response}
        })
        try{
            open(true,repo);fillProof()
            val confirm=compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo()
            confirm.assertIsDisplayed()
            confirm.assertIsEnabled()
            // Establish the held proof through the real accessible action, then check the busy UI.
            confirm.performSemanticsAction(SemanticsActions.OnClick){assertTrue(it())}
            compose.awaitUiWithFrames{entered.isCompleted}
            confirm.assertIsNotEnabled()
            compose.onNodeWithContentDescription("Use a passkey").assertIsNotEnabled()
            assertFalse(proof.isCompleted);assertFalse(returned.isCompleted)
            val cancel=compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo()
            cancel.assertIsDisplayed()
            cancel.assertIsEnabled()
            // Use the actual accessibility action with the manual clock, as for Confirm above.
            // A synthetic touch returning does not prove onCancel ran; keep the 200% scroll and
            // visibility checks, then distinguish dismissal from the export-list reread.
            cancel.performSemanticsAction(SemanticsActions.OnClick){assertTrue(it())}
            compose.awaitUiWithFrames{compose.countOf(RECENT_AUTH_TITLE)==0}
            cancelledAnnouncement().assertExists()
            compose.awaitUiWithFrames{runCatching{compose.onNodeWithText("Prepare archive").assertIsEnabled()}.isSuccess}
            assertFalse(proof.isCompleted);assertFalse(returned.isCompleted)
            assertFalse(api.requests.any{it=="POST families/$FAMILY_ID/exports"})
            proof.complete(StepUpOut("late","2099-01-01T00:00:00Z"))
            compose.awaitUiWithFrames{returned.isCompleted && runCatching{compose.onNodeWithText("Prepare archive").assertIsEnabled()}.isSuccess}
            assertFalse(api.requests.any{it=="POST families/$FAMILY_ID/exports"})
        }finally{proof.cancel()}
    }

    @Test fun passkey_cancellation_copy_has_polite_live_region(){
        // Rendering an already-ready dialog must settle with the normal test clock too.
        compose.mainClock.autoAdvance=true
        compose.renderScreen{
            var error by remember{mutableStateOf<String?>(null)}
            RecentAuthDialog(false,false,error,onPassword={_,_->},onPasskey={error=RECENT_AUTH_CANCELLED},onCancel={})
        }
        compose.mainClock.autoAdvance=false
        awaitText(RECENT_AUTH_TITLE)
        awaitPasswordFocus()
        compose.onNodeWithContentDescription("Use a passkey").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        awaitText(RECENT_AUTH_CANCELLED)
        compose.onNodeWithText(RECENT_AUTH_CANCELLED).assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion,LiveRegionMode.Polite))
    }

    @Test fun password_focus_waits_for_factor_status(){
        val repo=api.repository();val raw=repo.api
        val entered=CompletableDeferred<Unit>();val status=CompletableDeferred<TwoFAStatus>()
        repo.rebindApi(object:ApiService by raw{
            override suspend fun twofaStatus():TwoFAStatus{entered.complete(Unit);return status.await()}
        })
        try{
            compose.renderScreen(widthDp=320){ScreenColumn("Your data"){BackgroundExports(repo,FAMILY_ID,"user-1",true,{})}}
            compose.awaitUiWithFrames{runCatching{compose.onNodeWithText("Prepare archive").assertIsEnabled()}.isSuccess}
            compose.onNodeWithText("Prepare archive").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
            compose.awaitUiWithFrames{entered.isCompleted && compose.countOf(RECENT_AUTH_TITLE)>0}
            compose.onNodeWithContentDescription("Current password").assertIsNotEnabled().assert(isFocused().not())
            status.complete(TwoFAStatus(enabled=true))
            awaitProofReady()
            awaitPasswordFocus()
        }finally{status.cancel()}
    }
    @Test fun earlyAccessKeepsEveryBulkControl() = allPlanControls(0)
    @Test fun freePlanKeepsEveryBulkControl() = allPlanControls(1)
    @Test fun paidPlanKeepsEveryBulkControl() = allPlanControls(2)
    @Test fun downgradeOverZeroQuotasKeepsEveryBulkControl() = allPlanControls(3)
    private fun clickBulkControl(trigger: SemanticsNodeInteraction) {
        val autoAdvance = compose.mainClock.autoAdvance
        try {
            // Visibility alone can precede the end of ScrollBy's animation. A touch then
            // stops the scroll instead of clicking; settle the real mount/scroll first.
            compose.mainClock.autoAdvance = true
            trigger.performScrollTo().assertIsDisplayed().assertIsEnabled()
            compose.waitForIdle()
        } finally { compose.mainClock.autoAdvance = autoAdvance }
        // Keep the dialog's focus/proof transitions on the existing manual clock.
        trigger.performClick()
    }
    private fun allPlanControls(index: Int) {
        val context = org.robolectric.RuntimeEnvironment.getApplication()
        val journal = com.google.gson.JsonParser.parseString(java.io.File("../../tests/fixtures/archive_journal_v1.json").readText()).asJsonObject
        val journalZip = java.util.Base64.getDecoder().decode(journal["zip"].asString)
        val session = testSession(role = "owner", usage = portabilityUsageStates()[index]).let { it.copy(me = it.me.copy(id = journal["user_id"].asString)) }
        // Tokenless restore clears export files; finish it before mounting a signed-in screen.
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        val files = LocalPhi.cacheDir(context, "exports")
        val initialFiles = files.listFiles().orEmpty().toSet()
        val controls = listOf("archive", "backup", "prepare-archive", "prepare-backup", "job-archive", "job-backup")
        // Ready jobs carry real UUIDs: the saved file is named by the job id (safeFileName).
        val readyId = mapOf("archive" to "00000000-0000-4000-8000-0000000000a1", "backup" to "00000000-0000-4000-8000-0000000000b1")
        val current = mutableStateOf(0)
        // onMethod keeps an earlier status when it is omitted; replace setup's HTTP400 too.
        api.onMethod("auth/step-up", "POST", """{"step_up_token":"receipt-sentinel","expires_at":"2099-01-01T00:00:00Z"}""", statusCode = 200)
        for (path in listOf("archive", "backup", "exports/${readyId["archive"]}/download", "exports/${readyId["backup"]}/download")) {
            api.onMethodResponse("families/$FAMILY_ID/$path", "GET") { request ->
                assertEquals("receipt-sentinel", request.getHeader("X-Step-Up-Token"))
                assertEquals("the passphrase stays on the phone", null, request.getHeader("X-Archive-Passphrase"))
                okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/zip").setBody(okio.Buffer().write(journalZip))
            }
        }
        api.onMethodResponse("families/$FAMILY_ID/exports", "POST") { request ->
            assertEquals("receipt-sentinel", request.getHeader("X-Step-Up-Token"))
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody("""{"id":"prepared","kind":"archive","status":"pending","created_at":"2026-10-20T12:00:00Z"}""")
        }
        com.dossiermd.security.VaultCustody.storeJournalKey(session.me.id, java.util.Base64.getDecoder().decode(journal["vk_journal"].asString))
        compose.renderScreen {
            key(current.value) { DataExportScreen(vm, session) }
        }
        var activeControl = "mount"
        var phase = "mount"
        try {
            for ((ordinal, control) in controls.withIndex()) {
                activeControl = control
                phase = "mount"
                val kind = if (control.endsWith("backup")) "backup" else "archive"
                api.on("families/$FAMILY_ID/exports", if (control.startsWith("job")) """[{"id":"${readyId.getValue(kind)}","kind":"$kind","status":"ready","created_at":"2026-10-20T12:00:00Z","filename":"$kind.zip"}]""" else "[]")
                if (ordinal > 0) compose.runOnIdle { current.value = ordinal }
                val trigger = compose.onNode(when {
                    control.startsWith("job") -> hasContentDescription("Download export")
                    control.startsWith("prepare") -> hasText("Prepare $kind")
                    control == "archive" -> hasText("Download my archive")
                    else -> hasText("Download encrypted backup")
                } and hasClickAction())
                if (control == "archive") {
                    clickBulkControl(compose.onNodeWithContentDescription("Protect with a passphrase"))
                    val acknowledgement = compose.onNode(hasText("I'll keep the file and its passphrase safe.") and isToggleable())
                    compose.awaitUiWithFrames { runCatching { acknowledgement.assertIsOff() }.isSuccess }
                    clickBulkControl(acknowledgement)
                    compose.awaitUiWithFrames { runCatching { acknowledgement.assertIsOn() }.isSuccess }
                    compose.onNodeWithText("Archive passphrase").scrollIntoViewWithFrames(compose).performScrollTo().performTextInput("captured-secret")
                }
                compose.awaitUiWithFrames { runCatching { trigger.assertIsEnabled() }.isSuccess }
                val beforeFiles = files.listFiles().orEmpty().toSet()
                val operation = when { control.startsWith("prepare") -> "POST families/$FAMILY_ID/exports"; control.startsWith("job") -> "GET families/$FAMILY_ID/exports/${readyId.getValue(kind)}/download"; else -> "GET families/$FAMILY_ID/$kind" }
                val beforeCalls = api.requests.count { it == operation }
                val beforeProofs = api.requests.count { it == "POST auth/step-up" }
                phase = "open for cancellation"
                clickBulkControl(trigger); awaitProofReady()
                compose.onNodeWithContentDescription("Cancel").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
                compose.awaitUiWithFrames { compose.countOf(RECENT_AUTH_TITLE) == 0 && runCatching { trigger.assertIsEnabled() }.isSuccess }
                assertEquals(beforeCalls, api.requests.count { it == operation }); assertEquals(beforeFiles, files.listFiles().orEmpty().toSet())
                assertEquals("$control cancellation must not submit proof", beforeProofs, api.requests.count { it == "POST auth/step-up" })
                phase = "open for confirmation"
                clickBulkControl(trigger); awaitProofReady(); fillProof()
                compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
                compose.awaitUiWithFrames { api.requests.count { it == operation } == beforeCalls + 1 && compose.countOf(RECENT_AUTH_TITLE) == 0 }
                assertEquals("$control must complete one fresh proof", beforeProofs + 1, api.requests.count { it == "POST auth/step-up" })
                if (control.startsWith("prepare")) {
                    phase = "prepare completion"
                    // Wait for the response and list refresh before disposing this screen.
                    compose.awaitUiWithFrames { runCatching { trigger.assertIsEnabled() }.isSuccess }
                    assertEquals(beforeFiles, files.listFiles().orEmpty().toSet())
                } else {
                    phase = "file publication"
                    compose.awaitUiWithFrames {
                        val added = files.listFiles().orEmpty().toSet().minus(beforeFiles)
                        // downloadZip writes a .partial on IO before fenced publication on Main.
                        added.size == 1 && ".partial" !in added.single().name
                    }
                    val published = files.listFiles().orEmpty().toSet().minus(beforeFiles).single()
                    val saved = published.readText(Charsets.ISO_8859_1)
                    when (control) {
                        // The person's own journal words are added here, before any protection.
                        "archive" -> assertTrue("$control must be protected", saved.startsWith("DMARC1") && "Walked by the lake." !in saved)
                        "job-archive" -> assertTrue("$control must hold the journal words", saved.startsWith("PK") && "Walked by the lake." in saved)
                        else -> assertTrue("$control must publish the downloaded bytes", journalZip.contentEquals(published.readBytes()))
                    }
                }
                assertEquals(beforeCalls + 1, api.requests.count { it == operation })
                if (control.startsWith("prepare")) {
                    val body = api.requestBodies.last { it.first == "POST" && it.second == "families/$FAMILY_ID/exports" }.third
                    assertEquals(kind, com.google.gson.JsonParser.parseString(body).asJsonObject["kind"].asString)
                }
            }
        } catch (failure: Throwable) {
            throw AssertionError("Plan $index, $activeControl, $phase", failure)
        } finally { files.listFiles().orEmpty().filter { it !in initialFiles }.forEach { it.delete() }; com.dossiermd.security.VaultCustody.clearAll() }
        assertTrue(api.requests.none { it.contains("/billing") })
    }

}

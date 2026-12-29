package com.dossiermd.ui
import com.dossiermd.data.*
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeout
import com.google.gson.JsonParser
import java.io.File
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36],application=android.app.Application::class)
class RecentAuthTransportTest {
    @Test fun passkeyRefusalThenOwnerExchangeRequiresExplicitProtectedRetry()=runBlocking {
        val fake=FakeApi().strict()
            .on("auth/2fa/status","""{"enabled":true}""")
            .onMethod("auth/step-up/passkey/begin","POST","""{"handle":"handle","options":{}}""")
            .onMethod("auth/step-up","POST","""{"detail":{"code":"rate_limited","retry_after_seconds":120}}""",429)
            .onMethod("auth/signin-link/exchange","POST","""{"attempt_grant":"owner-grant","expires_in":300}""")
        val repo=fake.repository()
        val owner=RecentAuthOwner("user","family","server",repo.tokens.sessionOwnerGeneration())
        val state=RecentAuthState(repo){owner}
        val action=async{state.run(RecentAuthAction.Backup("family")){_,_,_->"admitted"}}
        val passkeys=StepUpPasskeys{"""{"id":"credential","type":"public-key"}"""}
        try {
            withTimeout(10_000){while(state.pending==null || state.busy)delay(10)}
            // A phone without passkeys says so and starts no check.
            state.prove("passkey",null,"123456",StepUpPasskeys(supported=false){error("no prompt")})
            assertEquals(RECENT_AUTH_PASSKEY_UNAVAILABLE,state.error)
            assertEquals(0,fake.requests.count{it.contains("auth/step-up")})
            state.prove("passkey",null,"123456",passkeys)
            assertFalse(state.retry.canRetry("passkey"))
            state.prove("passkey",null,"123456",passkeys)
            assertEquals(1,fake.requests.count{it=="POST auth/step-up"})
            state.signinCode.bind("owner@example.test","reauth")
            val ticket=requireNotNull(state.signinCode.begin())
            val nonce=state.signinCode.nonce
            val grant=repo.exchangeSigninLink(SigninLinkExchangeRequest(nonce,"reauth",email="owner@example.test",code="00000000000000000000000001"))
            assertTrue(state.signinCode.accept(ticket,grant))
            assertFalse(action.isCompleted)
            assertEquals(1,fake.requests.count{it=="POST auth/step-up"})
            // A cancelled passkey prompt hasn't submitted the grant and must leave it usable.
            state.prove("passkey",null,"123456",StepUpPasskeys{null})
            assertTrue(state.signinCode.ready)
            assertEquals(1,fake.requests.count{it=="POST auth/step-up"})
            fake.onMethod("auth/step-up","POST","""{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}""",200)
            withTimeout(10_000){state.prove("passkey",null,"123456",passkeys);assertEquals("admitted",action.await())}
            val sent=JsonParser.parseString(fake.requestBodies.last{it.second=="auth/step-up"}.third).asJsonObject
            assertEquals("owner-grant",sent["attempt_grant"].asString)
            assertEquals(nonce,sent["preauth_nonce"].asString)
            assertEquals("handle",sent["passkey_handle"].asString)
            assertEquals("credential",sent["credential"].asJsonObject["id"].asString)
            assertEquals("123456",sent["totp_code"].asString)
            assertFalse(sent.has("current_password"))
            assertFalse(state.signinCode.ready)
            assertEquals(2,fake.requests.count{it=="POST auth/step-up"})
            fake.assertNoUnmatchedRequests()
        }finally{state.dispose();action.cancel();fake.stop()}
    }

    @Test fun passkeyBodiesMatchGeneratedContractWithFactorOnlyOnCompletion()=runBlocking {
        val contractFile=generateSequence(File(".").absoluteFile){it.parentFile}.map{File(it,"openapi.json")}.first{it.isFile}
        val schemas=JsonParser.parseString(contractFile.readText()).asJsonObject["components"].asJsonObject["schemas"].asJsonObject
        for(code in listOf(null,"123456","recovery-code")) {
            val fake=FakeApi().strict().on("auth/2fa/status","""{"enabled":${code!=null}}""")
            try {
                val bodies=mutableListOf<Pair<String,com.google.gson.JsonObject>>()
                fake.onMethodResponse("auth/step-up/passkey/begin","POST"){request->
                    bodies.add("StepUpPasskeyBeginRequest" to JsonParser.parseString(request.body.readUtf8()).asJsonObject)
                    MockResponse().setHeader("Content-Type","application/json").setBody("""{"handle":"handle","options":{"challenge":"dGVzdA","rpId":"example.com","userVerification":"required"}}""")
                }
                fake.onMethodResponse("auth/step-up","POST"){request->
                    bodies.add("StepUpRequest" to JsonParser.parseString(request.body.readUtf8()).asJsonObject)
                    MockResponse().setHeader("Content-Type","application/json").setBody("""{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}""")
                }
                val repo=fake.repository();val owner=RecentAuthOwner("user","family","server",repo.tokens.sessionOwnerGeneration())
                val state=RecentAuthState(repo){owner}
                val action=async {state.run(RecentAuthAction.Backup("family")){_,_,_->"admitted"}}
                withTimeout(10_000){while(state.pending==null || state.busy)delay(10)}
                val credential=JsonParser.parseString("""{"id":"abc","rawId":"abc","type":"public-key","response":{"clientDataJSON":"YQ","authenticatorData":"Yg","signature":"Yw"}}""").asJsonObject
                try {
                    withTimeout(10_000) {
                        state.prove("passkey",null,code,StepUpPasskeys{credential.toString()})
                        assertEquals("admitted",action.await())
                    }
                }finally{state.dispose()}
                assertEquals(listOf("StepUpPasskeyBeginRequest","StepUpRequest"),bodies.map{it.first})
                for((name,body) in bodies) {
                    val schema=schemas[name].asJsonObject
                    assertFalse(schema["additionalProperties"].asBoolean)
                    assertTrue("$name has forbidden fields",schema["properties"].asJsonObject.keySet().containsAll(body.keySet()))
                    assertTrue(body.keySet().containsAll(schema["required"].asJsonArray.map{it.asString}))
                    assertEquals("family",body["family_id"].asString);assertEquals("bulk_egress",body["purpose"].asString)
                }
                assertEquals(setOf("family_id","purpose"),bodies[0].second.keySet())
                val complete=bodies[1].second
                assertEquals("handle",complete["passkey_handle"].asString);assertEquals(credential,complete["credential"])
                assertFalse(complete.has("current_password"))
                if(code==null)assertFalse(complete.has("totp_code")) else assertEquals(code,complete["totp_code"].asString)
                fake.assertNoUnmatchedRequests()
            }finally{fake.stop()}
        }
    }
    @Test fun receiptIsOnlyAnExplicitProtectedHeader()=runBlocking {
        val fake=FakeApi().strict();try{
            val calls=mutableListOf<String>()
            for((path,method) in listOf("archive" to "GET","backup" to "GET","exports" to "POST","exports/job/download" to "GET","measurements/export.csv" to "GET")){
                fake.onMethodResponse("families/family/$path",method){request->
                    assertEquals("receipt-sentinel",request.getHeader("X-Step-Up-Token"));assertFalse(request.path!!.contains("receipt-sentinel"));assertFalse(request.body.clone().readUtf8().contains("receipt-sentinel"));calls.add(path)
                    MockResponse().setHeader("Content-Type","application/json").setBody(if(path=="exports")"""{"id":"job","kind":"archive","status":"pending","created_at":"2026-01-01"}""" else "file")
                }
            }
            val service=fake.repository().api
            service.downloadArchive("family","receipt-sentinel").body()?.close()
            service.downloadBackup("family","receipt-sentinel").body()?.close()
            service.requestExport("family",ExportRequest("archive"),"receipt-sentinel")
            service.downloadExportJob("family","job","receipt-sentinel").body()?.close()
            service.exportMeasurementsCsv("family",stepUpToken="receipt-sentinel").body()?.close()
            assertEquals(5,calls.size);fake.assertNoUnmatchedRequests()
        }finally{fake.stop()}
    }

    @Test fun preAServerHasNoUnguardedFallback()=runBlocking {
        for(status in listOf(404,405)) {
            val fake=FakeApi().strict().onMethod("auth/step-up","POST","{}",status)
            try {
                val repo=fake.repository();val owner=RecentAuthOwner("user","family","server",repo.tokens.sessionOwnerGeneration())
                val controller=RecentAuthController({owner}){
                    val response=repo.api.stepUp(StepUpRequest("family",current_password="secret"))
                    RecentAuthReceipt(response.step_up_token,Double.MAX_VALUE,owner)
                }
                try{controller.run(RecentAuthAction.Backup("family")){_,_,_->fail("no bulk request")};fail()}
                catch(error:IllegalStateException){assertEquals(RECENT_AUTH_UNAVAILABLE,error.message)}
                assertEquals(listOf("POST auth/step-up"),fake.requests.toList())
                assertEquals(owner.session_generation,repo.tokens.sessionOwnerGeneration())
            }finally{fake.stop()}
        }
    }
    @Test fun prepareServerAcceptsProactiveProofBeforeBulkRequest()=runBlocking {
        val fake=FakeApi().strict().onMethod("auth/step-up","POST","""{"step_up_token":"receipt-sentinel","expires_at":"2099-01-01T00:00:00Z"}""")
        try {
            fake.onMethodResponse("families/family/backup","GET"){request->assertEquals("receipt-sentinel",request.getHeader("X-Step-Up-Token"));MockResponse().setBody("file")}
            val repo=fake.repository();val owner=RecentAuthOwner("user","family","server",repo.tokens.sessionOwnerGeneration())
            val controller=RecentAuthController({owner}){val proof=repo.api.stepUp(StepUpRequest("family",current_password="secret"));RecentAuthReceipt(proof.step_up_token,Double.MAX_VALUE,owner)}
            controller.run(RecentAuthAction.Backup("family")){token,captured,_->repo.api.downloadBackup(captured.familyId,token).body()?.close()}
            assertEquals(listOf("POST auth/step-up","GET families/family/backup"),fake.requests.toList())
        }finally{fake.stop()}
    }
    @Test fun expiresAtFiveMinutesAndDownloadsTheSameJobForBothKinds() = runBlocking {
        for (kind in listOf("archive", "backup")) {
            val fake = FakeApi().strict()
            try {
                fake.onMethod("families/family/exports", "POST", """{"id":"same-job","kind":"$kind","status":"ready","created_at":"2026-10-20T12:00:00Z"}""")
                fake.onMethodResponse("families/family/exports/same-job/download", "GET") { request ->
                    assertEquals("receipt-2", request.getHeader("X-Step-Up-Token"))
                    MockResponse().setBody("file")
                }
                fake.onMethodResponse("families/family/exports/same-job", "DELETE") { request ->
                    assertNull(request.getHeader("X-Step-Up-Token")); MockResponse().setResponseCode(204)
                }
                val api = fake.repository().api
                val owner = RecentAuthOwner("u", "family", "s", 1)
                var now = 0.0; var proofs = 0
                val state = RecentAuthController({ owner }, { now }) { proofs++; RecentAuthReceipt("receipt-$proofs", now + 300, owner) }
                val job = state.run(RecentAuthAction.Prepare("family", kind)) { token, captured, _ ->
                    api.requestExport(captured.familyId, ExportRequest((captured as RecentAuthAction.Prepare).kind), token)
                }
                now = 300.0
                state.run(RecentAuthAction.Job("family", job.id)) { token, captured, _ -> api.downloadExportJob(captured.familyId, (captured as RecentAuthAction.Job).jobId, token).body()?.close() }
                api.deleteExport("family", job.id)
                assertEquals(2, proofs)
                assertEquals(1, fake.requests.count { it == "POST families/family/exports" })
                assertEquals(1, fake.requests.count { it == "GET families/family/exports/same-job/download" })
                fake.assertNoUnmatchedRequests()
            } finally { fake.stop() }
        }
    }

}

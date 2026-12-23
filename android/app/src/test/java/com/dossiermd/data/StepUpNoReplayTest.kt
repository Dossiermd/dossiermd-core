package com.dossiermd.data
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.mockwebserver.*
import org.junit.Assert.*
import org.junit.Test
class StepUpNoReplayTest {
    @Test fun lostProofResponseCannotResendRecoveryCode() {
        for(path in listOf("/auth/step-up","/auth/step-up/passkey/begin","/families/family/exports","/families/family/key-change","/auth/2fa/recovery/acknowledge")) {
            val server=MockWebServer();server.start()
            try {
                server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
                server.enqueue(MockResponse().setBody("must not be reached"))
                val client=OkHttpClient.Builder().addInterceptor(StepUpNoReplayInterceptor()).build()
                val request=Request.Builder().url(server.url(path)).post("{}".toRequestBody("application/json".toMediaType())).build()
                try{client.newCall(request).execute().use{fail("lost reply must fail")}}catch(_:java.io.IOException){}
                assertEquals(1,server.requestCount)
            }finally{server.shutdown()}
        }
    }
}

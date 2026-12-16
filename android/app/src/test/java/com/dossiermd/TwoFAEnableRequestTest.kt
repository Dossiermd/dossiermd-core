package com.dossiermd

import com.dossiermd.data.TwoFACodeRequest
import com.dossiermd.data.TwoFAEnableRequest
import com.dossiermd.ui.twofaEnableError
import com.dossiermd.ui.twofaDisableError
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TwoFAEnableRequestTest {
    @Test fun enableSendsTheCurrentPasswordWithoutTrimming() {
        val body = JsonParser.parseString(Gson().toJson(TwoFAEnableRequest("123456", " password "))).asJsonObject
        assertEquals("123456", body["code"].asString)
        assertEquals(" password ", body["current_password"].asString)
    }

    @Test fun disableKeepsTheExistingCodeOnlyContract() {
        val body = JsonParser.parseString(Gson().toJson(TwoFACodeRequest("recovery-code"))).asJsonObject
        assertEquals("recovery-code", body["code"].asString)
        assertFalse(body.has("current_password"))
    }

    @Test fun validationUsesPlainCopy() {
        val error = HttpException(Response.error<Any>(422,
            """{"detail":[{"msg":"Field required"}]}""".toResponseBody("application/json".toMediaType())))
        assertEquals("Enter your current password and the 6-digit code from your app.", twofaEnableError(error))
    }

    @Test fun disableValidationUsesPlainCopy() {
        val error = HttpException(Response.error<Any>(422,
            """{"detail":[{"msg":"String too short"}]}""".toResponseBody("application/json".toMediaType())))
        assertEquals("Enter the 6-digit code from your app or a recovery code.", twofaDisableError(error))
    }

    @Test fun refusalsAndThrottlesPreserveTheServerDetail() {
        for ((status, detail) in listOf(400 to "current password is incorrect", 400 to "invalid code",
            429 to "Too many attempts. Please wait a moment and try again.")) {
            val error = HttpException(Response.error<Any>(status,
                """{"detail":"$detail"}""".toResponseBody("application/json".toMediaType())))
            val expected = if (status == 429) "Too many attempts. Try again in 1 minute." else detail
            assertEquals(expected, twofaEnableError(error))
            val disableError = HttpException(Response.error<Any>(status,
                """{"detail":"$detail"}""".toResponseBody("application/json".toMediaType())))
            assertEquals(expected, twofaDisableError(disableError))
        }
    }
}

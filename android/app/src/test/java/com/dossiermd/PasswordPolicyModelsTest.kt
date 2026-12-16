package com.dossiermd

import com.dossiermd.data.PasswordPolicyErrorDetail
import com.dossiermd.data.PasswordPolicyErrorOut
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

// TWIN: iOS PasswordPolicyModelsTests.swift; every declared 422 alternative remains decodable.
class PasswordPolicyModelsTest {
    private val gson = Gson()

    @Test fun decodesPolicyRefusalWithoutChangingRequestShapes() {
        val json = """{"detail":{"code":"password_length","field":"new_password","message":"Use 12 to 256 characters."}}"""
        val model = gson.fromJson(json, PasswordPolicyErrorOut::class.java)
        val detail = (model.detail as PasswordPolicyErrorDetail.Policy).value
        assertEquals("password_length", detail.code)
        assertEquals("new_password", detail.field)
        assertEquals(gson.fromJson(json, com.google.gson.JsonElement::class.java),
            gson.toJsonTree(model))
    }

    @Test fun decodesValidationArrayWithMixedLocationAndOptionalContext() {
        val json = """{"detail":[{"loc":["body",0,"email"],"msg":"Invalid email","type":"value_error","ctx":{"reason":"format"}}]}"""
        val model = gson.fromJson(json, PasswordPolicyErrorOut::class.java)
        val issue = (model.detail as PasswordPolicyErrorDetail.Validation).issues.single()
        assertEquals(0, issue.loc[1].asInt)
        assertEquals("format", issue.ctx!!["reason"]!!.asString)
        assertEquals(gson.fromJson(json, com.google.gson.JsonElement::class.java),
            gson.toJsonTree(model))
    }

    @Test fun decodesAccountPolicyChangeWithoutTreatingItAsAPasswordError() {
        val json = """{"detail":{"code":"account_policy_changed","message":"The account policy has changed. Review it and confirm again."}}"""
        val model = gson.fromJson(json, PasswordPolicyErrorOut::class.java)
        assertFalse(model.detail is PasswordPolicyErrorDetail.Policy)
        val detail = (model.detail as PasswordPolicyErrorDetail.AccountPolicy).value
        assertEquals("account_policy_changed", detail.code)
        assertEquals(gson.fromJson(json, com.google.gson.JsonElement::class.java), gson.toJsonTree(model))
    }

    @Test fun decodesPlainStringRefusalsWithoutTreatingThemAsPasswordErrors() {
        for (message in listOf("a name is required", "You must be 18 or older to create an account.")) {
            val json = """{"detail":"$message"}"""
            val model = gson.fromJson(json, PasswordPolicyErrorOut::class.java)
            assertFalse(model.detail is PasswordPolicyErrorDetail.Policy)
            assertEquals(message, (model.detail as PasswordPolicyErrorDetail.Message).value)
            assertEquals(gson.fromJson(json, com.google.gson.JsonElement::class.java), gson.toJsonTree(model))
        }
    }

    @Test fun onlyTheThreePasswordCodesDecodeAsPasswordPolicyErrors() {
        for (code in listOf("password_too_common", "password_contains_context", "password_length")) {
            val message = if (code == "password_length") "Use 12 to 256 characters." else
                "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD."
            val json = """{"detail":{"code":"$code","field":"password","message":"$message"}}"""
            val model = gson.fromJson(json, PasswordPolicyErrorOut::class.java)
            val detail = (model.detail as PasswordPolicyErrorDetail.Policy).value
            assertEquals(code, detail.code)
            assertEquals(message, detail.message)
        }
        val json = """{"detail":{"code":"other_policy","field":"password","message":"A different refusal."}}"""
        val model = gson.fromJson(json, PasswordPolicyErrorOut::class.java)
        assertFalse(model.detail is PasswordPolicyErrorDetail.Policy)
    }
}

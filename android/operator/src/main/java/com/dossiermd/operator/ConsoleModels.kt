package com.dossiermd.operator

import com.google.gson.JsonObject

// The console API's shapes, written by hand under their contract names;
// scripts/check_android_dtos.py compares them with openapi.json.

data class BrowserContextRead(val action: String = "read")
data class BrowserContextBegin(
    val expected_epoch: Long,
    val operation_id: String,
    val action: String = "begin_signin",
)
data class BrowserContextOut(val context_id: String, val epoch: Long)
data class BrowserRefreshRequest(val request_id: String)
data class BrowserLogoutRequest(val context_id: String, val target_epoch: Long, val operation_id: String)
data class BrowserSessionOut(val access_token: String)

data class AdminPhonePairOptionsRequest(val email: String, val password: String, val code: String)
data class AdminPhoneSigninRequest(val credential_id: String)
data class AdminChallengeOut(
    val challenge_id: String,
    val options: JsonObject,
    val password_required: Boolean = false,
)
data class AdminPasskeyCompleteRequest(val challenge_id: String, val credential: JsonObject, val label: String)
data class AdminFactorAnswerRequest(val challenge_id: String, val credential: JsonObject, val password: String?)

data class AdminAccountOut(
    val id: String,
    val email: String,
    val display_name: String,
    val role: String,
)

data class AdminStats(
    val users: Long,
    val active_users: Long,
    val admins: Long = 0,
    val feature_flags: Long = 0,
    val members: Long,
    val records: Long,
    val documents: Long,
    val storage_bytes: Long,
    val measurements: Long,
    val lab_panels: Long,
    val connections: Long,
    val shares: Long,
    val audit_events: Long,
)

data class AdminSecurityNoticeOut(val id: String, val kind: String, val created_at: String)

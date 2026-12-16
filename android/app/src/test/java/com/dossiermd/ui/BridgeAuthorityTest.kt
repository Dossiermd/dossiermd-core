package com.dossiermd.ui

import com.dossiermd.data.offline.OfflinePolicy
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import retrofit2.HttpException
import retrofit2.Response
import org.junit.Assert.*
import org.junit.Test

// ↔ web MoveOutDialog/ConnectionLinks tests / iOS BridgeAuthorityTests.swift.
class BridgeAuthorityTest {
    @Test fun pendingCopyRequiresBothRealConfirmations() {
        assertEquals("Send a connection request", BRIDGE_REQUEST_LABEL)
        assertEquals("The other family must accept the request and confirm the person before sharing starts.", BRIDGE_REQUEST_HINT)
        assertEquals("Connection request sent. Sharing starts after both confirmations.", bridgeRequestMessage("c1"))
        assertNull(bridgeRequestMessage(null))
    }
    @Test fun aSuggestionNeverLabelsItselfLinked() {
        assertEquals("Needs your confirmation", bridgeLinkStatus("pending", "f1", "f1"))
        assertEquals("Waiting to confirm", bridgeLinkStatus("pending", "f2", "f1"))
        assertEquals("Linked", bridgeLinkStatus("confirmed", "f1", "f1"))
    }
    @Test fun localBridgeRefusalsKeepTheSession() {
        for (status in listOf(404, 409)) {
            for (detail in listOf("Connection unavailable", "connection_unavailable", "measurement correction unavailable")) {
                val error = HttpException(Response.error<Any>(status,
                    "{\"detail\":\"$detail\"}".toResponseBody("application/json".toMediaType())))
                assertFalse(OfflinePolicy.isSessionRejected(error))
                assertFalse(OfflinePolicy.isApiRejection(error))
            }
        }
    }

}

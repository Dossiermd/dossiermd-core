package com.dossiermd.ui

import com.dossiermd.data.McpGrantOut
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Copy vectors. TWIN: web src/lib/aiAssistants.test.ts ↔ iOS AiAssistantsTests.swift (same literals). */
class AiAssistantsTest {
    private fun grant(
        name: String = "Laptop",
        kind: String = "connector",
        clientName: String? = null,
        redirectHost: String? = null,
    ) = McpGrantOut(
        id = "g1", family_id = "f1", family_name = "Rivera family", name = name, client_name = clientName,
        redirect_host = redirectHost, scope = "read", kind = kind, created_at = "2026-11-01T10:00:00Z",
        last_used_at = null, expires_at = "2027-01-30T10:00:00Z",
    )

    @Test fun namesThePage() {
        assertEquals("AI assistants", AI_ASSISTANTS_TITLE)
    }

    @Test fun saysSignOutEverywhereLeavesAssistantsConnected() {
        assertEquals(
            "AI assistants stay connected. Disconnect them on the AI assistants page.",
            SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE,
        )
    }

    @Test fun warnsWhatAReadGrantSharesAndWhereItGoes() {
        assertEquals(
            "Claude will be able to read the health records of the people in Rivera family. Your data will be sent to claude.ai.",
            consentWarning("Claude", "Rivera family", "claude.ai", false),
        )
    }

    @Test fun warnsThatAWriteGrantCanAlsoAddEntries() {
        assertEquals(
            "ChatGPT will be able to read and add entries to the health records of the people in Rivera family. Your data will be sent to chatgpt.com.",
            consentWarning("ChatGPT", "Rivera family", "chatgpt.com", true),
        )
    }

    // Several Disconnect buttons can be told apart.
    @Test fun namesEachDisconnectButtonAfterItsGrant() {
        assertEquals("Disconnect Laptop", disconnectLabel("Laptop", null))
        assertEquals(
            "Disconnect Claude (claude.ai), signed in 3 Nov 2026, 9:00",
            disconnectLabel("Claude (claude.ai)", "3 Nov 2026, 9:00"),
        )
        assertEquals("Signed in 3 Nov 2026, 9:00", signedInLabel("3 Nov 2026, 9:00"))
        assertEquals(
            "Signed in 3 Nov 2026, 9:00. It stops working at once. To use it again, connect it again.",
            disconnectDescription("3 Nov 2026, 9:00"),
        )
        assertEquals("It stops working at once. To use it again, connect it again.", disconnectDescription(null))
        assertEquals("Disconnect “Laptop”?", disconnectTitle("Laptop"))
    }

    // The server's `available` covers ANY family; a mint 404 is about the active one.
    @Test fun saysWhichFamiliesTheAvailabilityCopyIsAbout() {
        assertEquals("AI assistants aren't available for any of your families.", AI_ASSISTANTS_UNAVAILABLE)
        assertEquals("AI assistants aren't available for this family.", CREATE_TOKEN_FAMILY_UNAVAILABLE)
    }

    @Test fun labelsTheTwoScopes() {
        assertEquals("Read only", scopeLabel("read"))
        assertEquals("Read and add entries", scopeLabel("write"))
    }

    @Test fun labelsLastUseAndExpiry() {
        assertEquals("Never used", lastUsedLabel(null))
        assertEquals("Last used 3 Nov 2026, 9:00", lastUsedLabel("3 Nov 2026, 9:00"))
        assertEquals("Expires 30 Jan 2027", expiresLabel("30 Jan 2027"))
        assertEquals(
            listOf("30d" to "After 30 days", "90d" to "After 90 days (recommended)", "365d" to "After a year"),
            EXPIRY_OPTIONS,
        )
        assertEquals("Replace /path/to/dossiermd_mcp_bridge.py with where you saved the bridge script.", BRIDGE_PATH_NOTE)
    }

    @Test fun aTokenShowsItsNameAndNoHost() {
        val g = grant(name = "Claude Code on my laptop")
        assertEquals("Claude Code on my laptop", grantLabel(g))
        assertNull(grantHostLine(g))
    }

    @Test fun aHostedGrantWhoseNameAlreadyCarriesItsHostDoesNotRepeatIt() {
        val g = grant(kind = "oauth", name = "Claude (claude.ai)", clientName = "Claude", redirectHost = "claude.ai")
        assertEquals("Claude (claude.ai)", grantLabel(g))
        assertNull(grantHostLine(g))
    }

    @Test fun anOlderHostedGrantWithTheBareClientNameSaysWhereDataGoes() {
        val g = grant(kind = "oauth", name = "Claude", clientName = "Claude", redirectHost = "claude.ai")
        assertEquals("Claude", grantLabel(g))
        assertEquals("Data goes to claude.ai", grantHostLine(g))
    }

    @Test fun aDifferentHostInTheNameStillSaysWhereDataGoes() {
        val g = grant(kind = "oauth", name = "Claude (evil.example)", redirectHost = "claude.ai")
        assertEquals("Data goes to claude.ai", grantHostLine(g))
    }

    @Test fun buildsTheClaudeCodeCommandWithBothValuesSingleQuoted() {
        assertEquals(
            "claude mcp add --transport http dossiermd 'https://dossiermd.example.org/api/v1/mcp' --header 'Authorization: Bearer dmc_abc123'",
            claudeCodeCommand("https://dossiermd.example.org/api/v1/mcp", "dmc_abc123"),
        )
        // Shell syntax in the endpoint stays inert inside the quotes; a ' is quoted too.
        assertEquals(
            "claude mcp add --transport http dossiermd 'https://h.example.org/\$(id)' --header 'Authorization: Bearer dmc_abc123'",
            claudeCodeCommand("https://h.example.org/\$(id)", "dmc_abc123"),
        )
        assertEquals(
            "claude mcp add --transport http dossiermd 'https://h.example.org/a'\\''b' --header 'Authorization: Bearer dmc_abc123'",
            claudeCodeCommand("https://h.example.org/a'b", "dmc_abc123"),
        )
    }

    // The same refusals in web aiAssistants.test.ts and iOS AiAssistantsTests.swift.
    @Test fun showsNoCommandForAnUnsafeEndpointOrToken() {
        val url = "https://health.example.org/api/v1/mcp"
        for ((endpoint, token) in listOf(
            "http://health.example.org/api/v1/mcp" to "dmc_abc123",
            "https://health.example.org/api v1" to "dmc_abc123",
            "https://health.example.org/`id`" to "dmc_abc123",
            "javascript:alert(1)" to "dmc_abc123",
            url to "dmc_\$(id)",
            url to "dmc_a\"b",
            url to "dmc a",
            url to "",
        )) {
            assertNull("$endpoint / $token", claudeCodeCommand(endpoint, token))
        }
    }

    @Test fun buildsTheClaudeDesktopBridgeConfig() {
        val text = claudeDesktopConfig("https://dossiermd.example.org/api/v1/mcp", "dmc_abc123")
        assertEquals(
            "{\"mcpServers\":{\"dossiermd\":{\"command\":\"python3\",\"args\":[\"/path/to/dossiermd_mcp_bridge.py\"],\"env\":{\"DOSSIERMD_MCP_URL\":\"https://dossiermd.example.org/api/v1/mcp\",\"DOSSIERMD_MCP_TOKEN\":\"dmc_abc123\"}}}}",
            text,
        )
        val args = JsonParser.parseString(text).asJsonObject["mcpServers"].asJsonObject["dossiermd"].asJsonObject["args"].asJsonArray
        assertEquals(BRIDGE_PATH, args[0].asString)
    }

    // Beyond the web vectors: the config stays valid JSON whatever the URL holds (JSON.stringify escaping).
    @Test fun desktopConfigEscapesLikeJsonStringify() {
        val text = claudeDesktopConfig("https://h/\"x\\y\n", "t")
        val env = JsonParser.parseString(text).asJsonObject["mcpServers"].asJsonObject["dossiermd"].asJsonObject["env"].asJsonObject
        assertEquals("https://h/\"x\\y\n", env["DOSSIERMD_MCP_URL"].asString)
        assert(text.contains("\"https://h/\\\"x\\\\y\\n\""))
    }
}

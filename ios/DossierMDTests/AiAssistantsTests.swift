import XCTest
@testable import DossierMD

/// Copy vectors. TWIN: web src/lib/aiAssistants.test.ts ↔ Android AiAssistantsTest.kt (same literals).
final class AiAssistantsTests: XCTestCase {
    private func grant(name: String = "Laptop", kind: String = "connector", clientName: String? = nil,
                       redirectHost: String? = nil) -> McpGrantOut {
        McpGrantOut(id: "g1", family_id: "f1", family_name: "Rivera family", name: name, client_name: clientName,
                    redirect_host: redirectHost, scope: "read", kind: kind, created_at: "2026-11-01T10:00:00Z",
                    last_used_at: nil, expires_at: "2027-01-30T10:00:00Z")
    }

    func testNamesThePage() {
        XCTAssertEqual(AI_ASSISTANTS_TITLE, "AI assistants")
    }

    func testSaysSignOutEverywhereLeavesAssistantsConnected() {
        XCTAssertEqual(SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE,
                       "AI assistants stay connected. Disconnect them on the AI assistants page.")
    }

    func testWarnsWhatAReadGrantSharesAndWhereItGoes() {
        XCTAssertEqual(consentWarning("Claude", "Rivera family", "claude.ai", false),
                       "Claude will be able to read the health records of the people in Rivera family. Your data will be sent to claude.ai.")
    }

    func testWarnsThatAWriteGrantCanAlsoAddEntries() {
        XCTAssertEqual(consentWarning("ChatGPT", "Rivera family", "chatgpt.com", true),
                       "ChatGPT will be able to read and add entries to the health records of the people in Rivera family. Your data will be sent to chatgpt.com.")
    }

    // Several Disconnect buttons can be told apart.
    func testNamesEachDisconnectButtonAfterItsGrant() {
        XCTAssertEqual(disconnectLabel("Laptop", nil), "Disconnect Laptop")
        XCTAssertEqual(disconnectLabel("Claude (claude.ai)", "3 Nov 2026, 9:00"),
                       "Disconnect Claude (claude.ai), signed in 3 Nov 2026, 9:00")
        XCTAssertEqual(signedInLabel("3 Nov 2026, 9:00"), "Signed in 3 Nov 2026, 9:00")
        XCTAssertEqual(disconnectDescription("3 Nov 2026, 9:00"),
                       "Signed in 3 Nov 2026, 9:00. It stops working at once. To use it again, connect it again.")
        XCTAssertEqual(disconnectDescription(nil), "It stops working at once. To use it again, connect it again.")
        XCTAssertEqual(disconnectTitle("Laptop"), "Disconnect “Laptop”?")
    }

    // The server's `available` covers ANY family; a mint 404 is about the active one.
    func testSaysWhichFamiliesTheAvailabilityCopyIsAbout() {
        XCTAssertEqual(AI_ASSISTANTS_UNAVAILABLE, "AI assistants aren't available for any of your families.")
        XCTAssertEqual(CREATE_TOKEN_FAMILY_UNAVAILABLE, "AI assistants aren't available for this family.")
    }

    func testLabelsTheTwoScopes() {
        XCTAssertEqual(scopeLabel("read"), "Read only")
        XCTAssertEqual(scopeLabel("write"), "Read and add entries")
    }

    func testLabelsLastUseAndExpiry() {
        XCTAssertEqual(lastUsedLabel(nil), "Never used")
        XCTAssertEqual(lastUsedLabel("3 Nov 2026, 9:00"), "Last used 3 Nov 2026, 9:00")
        XCTAssertEqual(expiresLabel("30 Jan 2027"), "Expires 30 Jan 2027")
        XCTAssertEqual(EXPIRY_OPTIONS.map { $0.0 }, ["30d", "90d", "365d"])
        XCTAssertEqual(EXPIRY_OPTIONS.map { $0.1 }, ["After 30 days", "After 90 days (recommended)", "After a year"])
        XCTAssertEqual(BRIDGE_PATH_NOTE, "Replace /path/to/dossiermd_mcp_bridge.py with where you saved the bridge script.")
    }

    func testATokenShowsItsNameAndNoHost() {
        let g = grant(name: "Claude Code on my laptop")
        XCTAssertEqual(grantLabel(g), "Claude Code on my laptop")
        XCTAssertNil(grantHostLine(g))
    }

    func testAHostedGrantWhoseNameAlreadyCarriesItsHostDoesNotRepeatIt() {
        let g = grant(name: "Claude (claude.ai)", kind: "oauth", clientName: "Claude", redirectHost: "claude.ai")
        XCTAssertEqual(grantLabel(g), "Claude (claude.ai)")
        XCTAssertNil(grantHostLine(g))
    }

    func testAnOlderHostedGrantWithTheBareClientNameSaysWhereDataGoes() {
        let g = grant(name: "Claude", kind: "oauth", clientName: "Claude", redirectHost: "claude.ai")
        XCTAssertEqual(grantLabel(g), "Claude")
        XCTAssertEqual(grantHostLine(g), "Data goes to claude.ai")
    }

    func testADifferentHostInTheNameStillSaysWhereDataGoes() {
        let g = grant(name: "Claude (evil.example)", kind: "oauth", redirectHost: "claude.ai")
        XCTAssertEqual(grantHostLine(g), "Data goes to claude.ai")
    }

    func testBuildsTheClaudeCodeCommandWithBothValuesSingleQuoted() {
        XCTAssertEqual(claudeCodeCommand("https://app.example.com/api/v1/mcp", "dmc_abc123"),
                       "claude mcp add --transport http dossiermd 'https://app.example.com/api/v1/mcp' --header 'Authorization: Bearer dmc_abc123'")
        // Shell syntax in the endpoint stays inert inside the quotes; a ' is quoted too.
        XCTAssertEqual(claudeCodeCommand("https://h.example.org/$(id)", "dmc_abc123"),
                       "claude mcp add --transport http dossiermd 'https://h.example.org/$(id)' --header 'Authorization: Bearer dmc_abc123'")
        XCTAssertEqual(claudeCodeCommand("https://h.example.org/a'b", "dmc_abc123"),
                       "claude mcp add --transport http dossiermd 'https://h.example.org/a'\\''b' --header 'Authorization: Bearer dmc_abc123'")
    }

    // The same refusals in web aiAssistants.test.ts and Android AiAssistantsTest.kt.
    func testShowsNoCommandForAnUnsafeEndpointOrToken() {
        let url = "https://health.example.org/api/v1/mcp"
        let cases: [(String, String)] = [
            ("http://health.example.org/api/v1/mcp", "dmc_abc123"),
            ("https://health.example.org/api v1", "dmc_abc123"),
            ("https://health.example.org/`id`", "dmc_abc123"),
            ("javascript:alert(1)", "dmc_abc123"),
            (url, "dmc_$(id)"),
            (url, "dmc_a\"b"),
            (url, "dmc a"),
            (url, ""),
        ]
        for (endpoint, token) in cases {
            XCTAssertNil(claudeCodeCommand(endpoint, token), "\(endpoint) / \(token)")
        }
    }

    func testBuildsTheClaudeDesktopBridgeConfig() throws {
        let text = claudeDesktopConfig("https://app.example.com/api/v1/mcp", "dmc_abc123")
        XCTAssertEqual(Array(text.unicodeScalars), Array("{\"mcpServers\":{\"dossiermd\":{\"command\":\"python3\",\"args\":[\"/path/to/dossiermd_mcp_bridge.py\"],\"env\":{\"DOSSIERMD_MCP_URL\":\"https://app.example.com/api/v1/mcp\",\"DOSSIERMD_MCP_TOKEN\":\"dmc_abc123\"}}}}".unicodeScalars))
        let json = try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any]
        let server = (json?["mcpServers"] as? [String: Any])?["dossiermd"] as? [String: Any]
        XCTAssertEqual(server?["args"] as? [String], [BRIDGE_PATH])
    }

    // Beyond the web vectors: the config stays valid JSON whatever the URL holds (JSON.stringify escaping).
    func testDesktopConfigEscapesLikeJsonStringify() throws {
        let text = claudeDesktopConfig("https://h/\"x\\y\n", "t")
        XCTAssertTrue(text.contains("\"https://h/\\\"x\\\\y\\n\""))
        let json = try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any]
        let env = ((json?["mcpServers"] as? [String: Any])?["dossiermd"] as? [String: Any])?["env"] as? [String: String]
        XCTAssertEqual(env?["DOSSIERMD_MCP_URL"], "https://h/\"x\\y\n")
    }

    /// The form's key and its sharing receipt travel together, so a retry replaces a lost token.
    func testCreatingATokenSendsTheFormsKeyAndTheStepUpReceipt() async throws {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        AuthStubURLProtocol.respond { _ in
            .init(status: 201, contentType: "application/json", body: #"{"token":"dmc_x","grant":{"id":"g1","family_id":"f1","family_name":"Rivera family","name":"Laptop","scope":"read","kind":"connector","created_at":"2026-11-01T10:00:00Z"}}"#)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let body = McpTokenCreate(family_id: "f1", name: "Laptop", scope: "read", expires_in: "90d")
        _ = try await api.createMcpToken(body, idempotencyKey: "form-key-1", stepUpToken: "receipt")
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual("/me/mcp/tokens", sent.url?.path)
        XCTAssertEqual("form-key-1", sent.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertEqual("receipt", sent.value(forHTTPHeaderField: "X-Step-Up-Token"))
    }

    @MainActor
    func testClearAllDropsALiveToken() {
        let state = McpTokenState()
        let op = state.begin(owner: "owner")
        XCTAssertTrue(state.publish(owner: "owner", generation: op, token: "dmc_x"))
        McpTokenState.clearAll()
        XCTAssertNil(state.minted)
        XCTAssertFalse(state.publish(owner: "owner", generation: op, token: "dmc_x"))
    }
}

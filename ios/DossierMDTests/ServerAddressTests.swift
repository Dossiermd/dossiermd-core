import XCTest
@testable import DossierMD

// TWIN: shared vectors tests/fixtures/server_address_v1.json ↔ Android ServerAddressTest.kt.
final class ServerAddressTests: XCTestCase {
    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: ServerAddressTests.self)
            .url(forResource: "server_address_v1", withExtension: "json"))
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    func testCopyMatchesTheFixture() throws {
        let f = try fixture()
        let copy = try XCTUnwrap(f["copy"] as? [String: String])
        let ours: [String: String] = [
            "own_server_label": ServerAddressCopy.own_server_label,
            "dialog_title": ServerAddressCopy.dialog_title,
            "dialog_body": ServerAddressCopy.dialog_body,
            "address_label": ServerAddressCopy.address_label,
            "address_placeholder": ServerAddressCopy.address_placeholder,
            "trust_warning": ServerAddressCopy.trust_warning,
            "connect": ServerAddressCopy.connect,
            "checking": ServerAddressCopy.checking,
            "cancel": ServerAddressCopy.cancel,
            "error_empty": ServerAddressCopy.error_empty,
            "error_https_required": ServerAddressCopy.error_https_required,
            "error_invalid": ServerAddressCopy.error_invalid,
            "error_unreachable": ServerAddressCopy.errorUnreachable("{host}"),
            "signing_in_to": ServerAddressCopy.signingInTo("{host}"),
        ]
        XCTAssertEqual(copy, ours)
        for row in try XCTUnwrap(f["templates"] as? [[String: String]]) {
            let host = try XCTUnwrap(row["host"])
            let text = row["key"] == "error_unreachable" ? ServerAddressCopy.errorUnreachable(host) : ServerAddressCopy.signingInTo(host)
            XCTAssertEqual(text, row["text"])
        }
    }

    func testNormalisesEveryFixtureVector() throws {
        for row in try XCTUnwrap(try fixture()["normalize"] as? [[String: String]]) {
            let input = try XCTUnwrap(row["input"])
            let result = normalizeServerAddress(input)
            if let error = row["error"] {
                XCTAssertEqual(result, .invalid(error), input)
            } else {
                XCTAssertEqual(result, .ok(baseUrl: try XCTUnwrap(row["base_url"]), host: try XCTUnwrap(row["host"])), input)
                if case .ok(let baseUrl, let host) = result { XCTAssertEqual(serverHost(baseUrl), host, input) }
            }
        }
    }

    func testTheStoredChoiceResolvesLikeAndroid() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "ServerAddressTests"))
        defer { defaults.removePersistentDomain(forName: "ServerAddressTests") }
        XCTAssertEqual(ApiEnvironment.current(defaults, debug: false), .prodEu)
        XCTAssertEqual(ApiEnvironment.current(defaults, debug: true), .dev)
        ApiEnvironment.store(.custom, customBaseUrl: "https://health.example.org/api/", defaults)
        XCTAssertEqual(ApiEnvironment.current(defaults, debug: false), .custom)
        XCTAssertEqual(ApiEnvironment.baseUrl(defaults, debug: false), "https://health.example.org/api/")
        XCTAssertEqual(ApiEnvironment.ownServerHost(defaults), "health.example.org")
        // Choosing a preset forgets the address.
        ApiEnvironment.store(.prodUs, defaults)
        XCTAssertNil(ApiEnvironment.customBaseUrl(defaults))
        XCTAssertEqual(ApiEnvironment.baseUrl(defaults, debug: false), ApiEnv.prodUs.presetBaseUrl)
        // A stored address that is not https never becomes the base URL; Dev never in release.
        defaults.set("custom", forKey: ApiEnvironment.envKey)
        defaults.set("http://health.example.org/api/", forKey: ApiEnvironment.customUrlKey)
        XCTAssertEqual(ApiEnvironment.current(defaults, debug: false), .prodEu)
        defaults.set("dev", forKey: ApiEnvironment.envKey)
        XCTAssertEqual(ApiEnvironment.current(defaults, debug: false), .prodEu)
        XCTAssertEqual(ApiEnv.presets(debug: false), [.prodEu, .prodUs])
    }

    /// The phrase-only recovery entry opens the chosen server's own `/recover` page, like Android's
    /// `loginRecoveryUrl` (`LoginRecoveryParityTest`): the origin only, never a path, query or plain http.
    func testRecoveryOpensTheChosenServersRecoverPage() {
        for env in ApiEnv.regions {
            let base = env.presetBaseUrl!
            XCTAssertEqual(ApiEnvironment.recoveryUrl(baseUrl: base, debug: false)?.absoluteString,
                           "https://\(URLComponents(string: base)!.host!)/recover")
        }
        XCTAssertEqual(ApiEnvironment.recoveryUrl(baseUrl: "https://health.example.org:8443/api/", debug: false)?.absoluteString,
                       "https://health.example.org:8443/recover")
        XCTAssertNil(ApiEnvironment.recoveryUrl(baseUrl: "http://health.example.org/api/", debug: false))
        XCTAssertEqual(ApiEnvironment.recoveryUrl(baseUrl: "http://localhost:7400/", debug: true)?.absoluteString,
                       "http://localhost:7400/recover")
        XCTAssertNil(ApiEnvironment.recoveryUrl(baseUrl: "not a url", debug: false))
    }
}

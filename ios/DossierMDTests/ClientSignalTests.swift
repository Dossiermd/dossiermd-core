import XCTest
@testable import DossierMD

/// The client signal twin (ADR-0062): `Data/ClientSignal.swift` ↔ `app/services/client_signal.py`
/// ↔ web `lib/clientSignal.ts` ↔ Android `data/ClientSignal.kt`. Every suite reads the ONE fixture
/// `tests/fixtures/client_signal_v1.json` (a test-bundle resource in `ios/project.yml`), and
/// [testEveryFixtureTableHasACheck] fails when the fixture gains a table no check reads.
final class ClientSignalTests: XCTestCase {
    private var fixture: [String: Any] = [:]

    override func setUpWithError() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "client_signal_v1", withExtension: "json"))
        fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    private func rows(_ table: String) throws -> [[String: Any]] {
        let rows = try XCTUnwrap(fixture[table] as? [[String: Any]], "fixture has no \(table)")
        XCTAssertFalse(rows.isEmpty, "fixture table \(table) is empty")
        return rows
    }

    private func int(_ value: Any?) throws -> Int {
        try XCTUnwrap((value as? NSNumber)?.intValue)
    }

    private func ints(_ value: Any?) throws -> [Int] {
        try XCTUnwrap(value as? [Any]).map { try int($0) }
    }

    /// One check per fixture table, keyed by the table it reads.
    private var checks: [String: () throws -> Void] {
        [
            "headers": { [self] in
                let headers = try XCTUnwrap(fixture["headers"] as? [String: String])
                XCTAssertEqual(headers, ["kind": CLIENT_KIND_HEADER, "version": CLIENT_VERSION_HEADER,
                                         "capabilities": CLIENT_CAPABILITIES_HEADER])
            },
            "kinds": { [self] in
                let kinds = try XCTUnwrap(fixture["kinds"] as? [String])
                XCTAssertTrue(kinds.contains(CLIENT_KIND))
                // A kind the fixture lists is a known kind; any other is never below a floor.
                for kind in kinds {
                    XCTAssertTrue(clientBelowFloor(kind: kind, version: "1.0", minimumVersions: [kind: "2.0"]), kind)
                }
                XCTAssertFalse(clientBelowFloor(kind: "desktop", version: "1.0", minimumVersions: ["desktop": "2.0"]))
            },
            "capabilities": { [self] in
                XCTAssertEqual(fixture["capabilities"] as? [String], CLIENT_CAPABILITIES)
                XCTAssertEqual(parseClientCapabilities(CLIENT_CAPABILITIES.joined(separator: ",")), CLIENT_CAPABILITIES)
            },
            "upgrade_status": { [self] in XCTAssertEqual(try int(fixture["upgrade_status"]), UPGRADE_STATUS) },
            "upgrade_code": { [self] in XCTAssertEqual(fixture["upgrade_code"] as? String, UPGRADE_CODE) },
            "policy_path": { [self] in XCTAssertEqual(fixture["policy_path"] as? String, CLIENT_POLICY_PATH) },
            "limits": { [self] in
                let limits = try XCTUnwrap(fixture["limits"] as? [String: Any]).mapValues { try int($0) }
                XCTAssertEqual(limits, [
                    "version_max_chars": CLIENT_VERSION_MAX_CHARS,
                    "version_max_parts": CLIENT_VERSION_MAX_PARTS,
                    "version_part_max_digits": CLIENT_VERSION_PART_MAX_DIGITS,
                    "capability_max_chars": CLIENT_CAPABILITY_MAX_CHARS,
                    "capabilities_max_count": CLIENT_CAPABILITIES_MAX_COUNT,
                    "capabilities_header_max_chars": CLIENT_CAPABILITIES_HEADER_MAX_CHARS,
                ])
            },
            "copy": { [self] in
                let copy = try XCTUnwrap(fixture["copy"] as? [String: String])
                let ours = [
                    "UPDATE_REQUIRED_TITLE": UPDATE_REQUIRED_TITLE,
                    "UPDATE_REQUIRED_BODY_IOS": UPDATE_REQUIRED_BODY_IOS,
                    "UPDATE_REQUIRED_KEPT_NOTE": UPDATE_REQUIRED_KEPT_NOTE,
                    "UPDATE_REQUIRED_OPEN_STORE_IOS": UPDATE_REQUIRED_OPEN_STORE_IOS,
                    "UPDATE_REQUIRED_CHECK_AGAIN": UPDATE_REQUIRED_CHECK_AGAIN,
                    "UPDATE_REQUIRED_STILL": UPDATE_REQUIRED_STILL,
                    "UPDATE_REQUIRED_CHECK_FAILED": UPDATE_REQUIRED_CHECK_FAILED,
                    "UPDATE_REQUIRED_VIEW_OFFLINE": UPDATE_REQUIRED_VIEW_OFFLINE,
                    "UPDATE_REQUIRED_OFFLINE_BANNER": UPDATE_REQUIRED_OFFLINE_BANNER,
                    "UPDATE_REQUIRED_OFFLINE_BACK": UPDATE_REQUIRED_OFFLINE_BACK,
                    "SERVER_NEEDS_NEWER_APP": SERVER_NEEDS_NEWER_APP,
                    "VAULT_KEYS_CHANGED": VAULT_KEYS_CHANGED,
                ]
                for (key, value) in ours { XCTAssertEqual(copy[key], value, key) }
                // The rest belongs to the other clients; a new key must be placed on one side.
                XCTAssertEqual(Set(copy.keys).subtracting(ours.keys), [
                    "UPDATE_REQUIRED_BODY_WEB", "UPDATE_REQUIRED_BODY_ANDROID", "UPDATE_REQUIRED_RELOAD",
                    "UPDATE_REQUIRED_OPEN_STORE_ANDROID",
                ])
                XCTAssertEqual(ServerNeedsNewerAppError().errorDescription, SERVER_NEEDS_NEWER_APP)
                XCTAssertEqual(VaultKeysChangedError().errorDescription, VAULT_KEYS_CHANGED)
            },
            "vault_key_epoch": { [self] in
                let table = try XCTUnwrap(fixture["vault_key_epoch"] as? [String: Any])
                XCTAssertEqual(try int(table["status"]), VAULT_KEY_EPOCH_STATUS)
                XCTAssertEqual(table["code"] as? String, VAULT_KEY_EPOCH_CODE)
                let cases = try XCTUnwrap(table["cases"] as? [[String: Any]])
                XCTAssertFalse(cases.isEmpty)
                for row in cases {
                    let body: Data?
                    switch row["body"] {
                    case let text as String: body = Data(text.utf8)
                    case let object as [String: Any]: body = try JSONSerialization.data(withJSONObject: object)
                    default: body = nil
                    }
                    XCTAssertEqual(isVaultKeyEpochMismatch(status: try int(row["status"]), body: body),
                                   row["result"] as? Bool, String(describing: row))
                }
            },
            "parse_version": { [self] in
                for row in try rows("parse_version") {
                    let input = try XCTUnwrap(row["input"] as? String)
                    let expected = row["parts"] is NSNull ? nil : try ints(row["parts"])
                    XCTAssertEqual(parseClientVersion(input), expected, "parse \(input.debugDescription)")
                }
                XCTAssertNil(parseClientVersion(nil))
            },
            "compare_versions": { [self] in
                for row in try rows("compare_versions") {
                    let a = try XCTUnwrap(parseClientVersion(row["a"] as? String))
                    let b = try XCTUnwrap(parseClientVersion(row["b"] as? String))
                    let result = try int(row["result"])
                    XCTAssertEqual(compareClientVersions(a, b), result, "\(a) vs \(b)")
                    XCTAssertEqual(compareClientVersions(b, a), -result, "\(b) vs \(a)")
                }
            },
            "parse_capabilities": { [self] in
                for row in try rows("parse_capabilities") {
                    let input = try XCTUnwrap(row["input"] as? String)
                    XCTAssertEqual(parseClientCapabilities(input), row["result"] as? [String], input.debugDescription)
                }
                XCTAssertEqual(parseClientCapabilities(nil), [])
                XCTAssertEqual(parseClientCapabilities(String(repeating: "a,", count: 257)), [], "over 512 characters")
                let many = (0 ..< 40).map { "c\($0)" }
                XCTAssertEqual(parseClientCapabilities(many.joined(separator: ",")), Array(many.prefix(CLIENT_CAPABILITIES_MAX_COUNT)))
            },
            "below_floor": { [self] in
                for row in try rows("below_floor") {
                    let kind = try XCTUnwrap(row["kind"] as? String)
                    let version = try XCTUnwrap(row["version"] as? String)
                    let floors = (row["minimum_versions"] as? [String: Any])?.mapValues { $0 is NSNull ? nil : Optional($0) }
                    XCTAssertEqual(clientBelowFloor(kind: kind, version: version, minimumVersions: floors),
                                   row["result"] as? Bool, "\(kind) \(version) \(String(describing: row["minimum_versions"]))")
                }
            },
            "upgrade_required": { [self] in
                for row in try rows("upgrade_required") {
                    let body: Data?
                    switch row["body"] {
                    case let text as String: body = Data(text.utf8)
                    case let object as [String: Any]: body = try JSONSerialization.data(withJSONObject: object)
                    default: body = nil
                    }
                    XCTAssertEqual(isClientUpgradeRequired(status: try int(row["status"]), body: body),
                                   row["result"] as? Bool, String(describing: row))
                }
            },
            "tno_mode": { [self] in
                let table = try XCTUnwrap(fixture["tno_mode"] as? [String: Any])
                XCTAssertEqual(table["known"] as? [String], ["compat", "enforce"])
                let names: [TnoMode: String] = [.compat: "compat", .enforce: "enforce", .updateRequired: "update_required"]
                let cases = try XCTUnwrap(table["cases"] as? [[String: Any]])
                XCTAssertFalse(cases.isEmpty)
                for row in cases {
                    let value: Any? = row["value"] is NSNull ? nil : row["value"]
                    XCTAssertEqual(names[tnoModeOf(value)], row["result"] as? String, String(describing: row["value"]))
                }
                XCTAssertEqual(tnoModeOf(nil), .updateRequired)
            },
        ]
    }

    func testEveryFixtureTable() throws {
        for (table, check) in checks.sorted(by: { $0.key < $1.key }) {
            XCTAssertNotNil(fixture[table], "fixture has no \(table)")
            try check()
        }
    }

    /// Every table but version/about has a check above, and every check reads a table the fixture has.
    func testEveryFixtureTableHasACheck() {
        XCTAssertEqual(Set(fixture.keys).subtracting(["version", "about"]), Set(checks.keys))
    }

    /// The headers are exactly the three, with the build constants and nothing else.
    func testClientSignalHeadersAreExactlyTheThreeConstants() {
        XCTAssertEqual(clientSignalHeaders(version: "1.4.2"), [
            "X-Client": "ios", "X-Client-Version": "1.4.2",
            "X-Client-Capabilities": "upgrade_required,vault_key_epoch",
        ])
        // No version in the bundle is sent as "", which the server reads as unknown.
        XCTAssertEqual(clientSignalHeaders(version: "")["X-Client-Version"], "")
        XCTAssertNil(parseClientVersion(""))
    }
}

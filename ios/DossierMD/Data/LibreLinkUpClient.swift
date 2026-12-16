import CryptoKit
import Foundation

/// On-device LibreLinkUp (Abbott LibreView) CGM client.
///
/// This is the **primary** LibreView path: the pull runs on the
/// user's own phone, from their own IP, and their LibreView password never leaves the device
/// (sealed in the Keychain — see [CgmCredentialStore]). Readings are POSTed to our backend via
/// the ordinary `/measurements/batch` seam. Contrast the *server-pull* connector
/// (`app/services/libreview.py`) which stores the credentials server-side and pulls from a
/// single server IP — the reason on-device exists.
///
/// This is a **1:1 port of `app/services/libreview.py`** (via the Android
/// `data/LibreLinkUpClient.kt`) — keep the three in lockstep: the login → version-920
/// handshake → regional-redirect → account-id → connections → graph flow, the
/// FactoryTimestamp-is-UTC / Timestamp-is-local rule, and the `[a-z0-9]{2,10}` region
/// guard (SSRF defence: the region is interpolated into the request host).
///
/// The pure helpers ([hostForRegion], [parseLibreTs], [readingTs], [buildGlucoseDrafts]) are
/// top-level so they're unit-tested without a network (see CgmMappingTests / LibreLinkUpClientTests).
struct LibreLinkUpException: Error, LocalizedError {
    let message: String

    init(_ message: String) {
        self.message = message
    }

    var errorDescription: String? { message }
}

/// One glucose sample as reported by LibreLinkUp (raw mg/dL — conversion happens at ingest).
struct GlucoseReading {
    let measuredAt: Date
    let valueMgdl: Double
}

/// Result of a pull: the readings, the region LibreLinkUp resolved us to (may differ from what
/// we sent, after a regional redirect) and the followed patient they belong to, so the caller
/// can persist both for next time.
struct GlucosePull {
    let readings: [GlucoseReading]
    let region: String?
    let patientId: String
}

// Which followed patient a connection imports. A LibreLinkUp account lists EVERY patient it
// follows (a parent following two children is ordinary), so taking the first one filed one
// person's glucose under another person. A connection pins the patient it was made for and
// refuses to guess. Byte-identical twins: `app/services/libreview.py` (NOT_FOLLOWING,
// PATIENT_AMBIGUOUS, PATIENT_GONE, select_patient) and Android `data/LibreLinkUpClient.kt`.
let NOT_FOLLOWING =
    "Connected to LibreView, but this account isn't following any Libre patient. "
    + "LibreLinkUp only shares data with followers: in the LibreLink (patient) app, go to "
    + "Connected Apps → LibreLinkUp and invite this account's email, then sync again. "
    + "(To pull your own sensor you'll need a separate follower email — an account can't "
    + "follow itself.)"
let PATIENT_AMBIGUOUS =
    "This LibreLinkUp account follows more than one person, so DossierMD can't tell whose "
    + "glucose to import. Connect a LibreLinkUp follower account that follows only this person."
let PATIENT_GONE =
    "This LibreLinkUp account no longer follows the person it was connected for, so nothing "
    + "was imported. Disconnect LibreView and connect it again."

/// The followed patient whose glucose this connection imports. `pinned` is the patient the
/// connection was made for. Without one, only an account that follows exactly one patient is
/// unambiguous; anything else throws rather than guess — a misattributed glucose reading is
/// worse than a missing one.
func selectPatient(_ patientIds: [String], pinned: String?) throws -> String {
    let ids = patientIds.filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    if ids.isEmpty { throw LibreLinkUpException(NOT_FOLLOWING) }
    if let pinned, !pinned.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
        if ids.contains(pinned) { return pinned }
        throw LibreLinkUpException(PATIENT_GONE)
    }
    if ids.count == 1 { return ids[0] }
    throw LibreLinkUpException(PATIENT_AMBIGUOUS)
}

private let DEFAULT_HOST = "api.libreview.io"
private let DEFAULT_VERSION = "4.16.0"

// LibreLinkUp Android-app handshake headers (required, or the API 4xxs).
// NOTE: deliberately NO `accept-encoding` header — URLSession (like OkHttp when the caller
// doesn't set the header) advertises gzip itself AND transparently decompresses the response,
// so the wire handshake matches the Python/Android clients.
private let BASE_HEADERS: [String: String] = [
    "cache-control": "no-cache",
    "connection": "Keep-Alive",
    "content-type": "application/json",
    "product": "llu.android",
]

private let REGION_RE = "^[a-z0-9]{2,10}$"

/// Build the regional API host, refusing any region that isn't a bare lowercase-alnum token —
/// so a value interpolated into the host (from the user OR Abbott's redirect) can't inject a
/// different authority/path. Mirrors `app/services/libreview.py:_host_for_region`.
func hostForRegion(_ region: String?) throws -> String {
    guard let region, !region.isEmpty else { return DEFAULT_HOST }
    guard region.range(of: REGION_RE, options: .regularExpression) != nil else {
        throw LibreLinkUpException("LibreView returned an unexpected region")
    }
    return "api-\(region).libreview.io"
}

// FactoryTimestamp is genuinely UTC; the plain Timestamp is device-LOCAL and is only stamped
// UTC as an approximate fallback (better an approximate time than none) — mirrors the Python.
private let TS_FORMATS: [DateFormatter] = {
    ["M/d/yyyy h:mm:ss a", "M/d/yyyy h:mm a"].map { pattern in
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.timeZone = TimeZone(identifier: "UTC")
        fmt.dateFormat = pattern
        fmt.isLenient = false
        return fmt
    }
}()

/// Parse a LibreView timestamp as UTC ("M/d/yyyy h:mm[:ss] a"), or nil if unparseable.
func parseLibreTs(_ s: String?) -> Date? {
    let v = (s ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    if v.isEmpty { return nil }
    for fmt in TS_FORMATS {
        if let parsed = fmt.date(from: v) { return parsed }
    }
    return nil
}

private func optString(_ item: [String: Any], _ key: String) -> String? {
    guard let s = item[key] as? String, !s.isEmpty else { return nil }
    return s
}

/// Prefer the UTC FactoryTimestamp; fall back to the local Timestamp only if it's missing.
func readingTs(_ item: [String: Any]) -> Date? {
    parseLibreTs(optString(item, "FactoryTimestamp")) ?? parseLibreTs(optString(item, "Timestamp"))
}

// Match the server's future-timestamp grace (MeasurementCreate._not_in_future = now + 5 min): drop
// only readings the batch endpoint would reject, so our drafts equal the stored set and the
// watermark (max draft) is provably the max stored — never poisoned by a far-future reading.
private let FUTURE_GRACE_MS: Int64 = 5 * 60 * 1000

private let ISO_INSTANT: ISO8601DateFormatter = {
    let fmt = ISO8601DateFormatter()
    fmt.formatOptions = [.withInternetDateTime]
    return fmt
}()

/// Convert a LibreLinkUp pull into `/measurements/batch` drafts, mirroring the storage rules in
/// `app/services/libreview.py:sync_integration` ↔ Android data/LibreLinkUpClient.kt:
///  - dedupe by **minute** (the "current" reading normally repeats the last graph point), and
///    **truncate the timestamp to the minute** so the batch endpoint's EXACT-timestamp `overwrite`
///    match agrees with our minute-level dedup — a re-post (watermark reset / reinstall) then
///    overwrites the same row instead of adding a second reading in that minute even if the minute's
///    representative shifted seconds between polls;
///  - drop readings **in the future** ([nowMillis]) — a clock-skewed or blank-FactoryTimestamp
///    reading (fell back to a device-local Timestamp stamped UTC) would be rejected by the server
///    (>5 min future) yet still poison the watermark and hide every later reading;
///  - keep only readings newer than [watermark] (epoch millis of the last one we posted), so a
///    periodic poller re-posting LibreLinkUp's ~12h graph window sends just the new samples;
///  - retain original mg/dL without rounding; the server alone derives canonical mmol/L;
///  - `overwrite = true` so a re-post is idempotent (delete-then-insert the same minute row).
///
/// Pure (clock injected via [nowMillis]) so it's unit-tested without a device. Twin of the backend
/// dedup/original-value logic. Canonical conversion: app/services/measurement.py write_measurement_value.
func buildGlucoseDrafts(
    readings: [GlucoseReading],
    memberId: String,
    watermark: Int64?,
    nowMillis: Int64 = Int64(Date().timeIntervalSince1970 * 1000)
) -> [MeasurementCreate] {
    var byMinute = [Int64: GlucoseReading]()
    var minuteOrder = [Int64]()
    for r in readings {
        let minuteKey = Int64(r.measuredAt.timeIntervalSince1970.rounded(.down)) / 60
        if byMinute[minuteKey] == nil {
            byMinute[minuteKey] = r
            minuteOrder.append(minuteKey)
        }
    }
    let floorMillis = watermark ?? Int64.min
    return minuteOrder
        .compactMap { key -> (Date, Double)? in
            guard let r = byMinute[key] else { return nil }
            return (Date(timeIntervalSince1970: TimeInterval(key * 60)), r.valueMgdl)
        }
        .filter { minute, _ in
            let ms = Int64(minute.timeIntervalSince1970 * 1000)
            return ms > floorMillis && ms <= nowMillis + FUTURE_GRACE_MS
        }
        .sorted { $0.0 < $1.0 }
        .map { minute, mgdl in
            MeasurementCreate(
                member_id: memberId,
                metric_type: "blood_glucose",
                value: mgdl,
                unit: "mg/dL",
                measured_at: ISO_INSTANT.string(from: minute),
                source: "device",
                overwrite: true
            )
        }
}

/// Blocks HTTP redirects — the LibreLinkUp regional redirect is an in-band JSON body, never an
/// HTTP 3xx; keeping redirects off means nothing can bounce the request to another host
/// (mirrors the Python client's follow_redirects=False / OkHttp followRedirects(false)).
private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

final class LibreLinkUpClient: @unchecked Sendable {
    private let http: URLSession
    // Injected so tests can point every region at a local mock server; production resolves the
    // real regional host through the SSRF-guarded [hostForRegion].
    private let baseUrlFor: (String?) throws -> URL

    init(
        http: URLSession = LibreLinkUpClient.defaultClient(),
        baseUrlFor: @escaping (String?) throws -> URL = { region in
            let host = try hostForRegion(region)
            return URL(string: "https://\(host)/")!
        }
    ) {
        self.http = http
        self.baseUrlFor = baseUrlFor
    }

    static func defaultClient() -> URLSession {
        let config = URLSessionConfiguration.ephemeral // no on-disk cache or cookie jar for glucose data
        config.timeoutIntervalForRequest = 20 // connect/read (OkHttp: 20s each)
        config.timeoutIntervalForResource = 30 // whole-call cap (OkHttp callTimeout)
        return URLSession(configuration: config, delegate: NoRedirectDelegate(), delegateQueue: nil)
    }

    private func accountId(_ userId: String) -> String {
        SHA256.hash(data: Data(userId.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private func headers(version: String, token: String? = nil, userId: String? = nil) -> [String: String] {
        var h = BASE_HEADERS
        h["version"] = version
        if let token { h["authorization"] = "Bearer \(token)" }
        // Newer LibreLinkUp requires the sha256 of the raw user-id string (not the email).
        if let userId { h["account-id"] = accountId(userId) }
        return h
    }

    /// If LibreLinkUp rejected the client version (status 920), the required version.
    private func minVersion(_ body: [String: Any]) -> String? {
        guard (body["status"] as? NSNumber)?.intValue == 920 else { return nil }
        let data = body["data"] as? [String: Any]
        return optString(data ?? [:], "minimumVersion")
    }

    private func request(_ url: URL, _ headers: [String: String], _ jsonBody: [String: Any]?) async throws -> [String: Any] {
        var req = URLRequest(url: url)
        for (k, v) in headers { req.setValue(v, forHTTPHeaderField: k) }
        if let jsonBody {
            req.httpMethod = "POST"
            req.httpBody = try? JSONSerialization.data(withJSONObject: jsonBody)
        }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await http.data(for: req)
        } catch {
            throw LibreLinkUpException("could not reach LibreView")
        }
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code >= 500 {
            throw LibreLinkUpException("LibreView is unavailable (\(code))")
        }
        let text = String(data: data, encoding: .utf8) ?? ""
        if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return [:] }
        guard let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw LibreLinkUpException("LibreView returned an unexpected response")
        }
        return parsed
    }

    /// Log in (with a single version-920 retry). Returns (token, userId, region); a regional
    /// redirect yields (nil, nil, region) so the caller re-logs in at the new host.
    private func login(_ base: URL, _ email: String, _ password: String) async throws -> (String?, String?, String?) {
        let loginUrl = base.appendingPathComponent("llu/auth/login")
        let creds: [String: Any] = ["email": email, "password": password]
        func post(_ version: String) async throws -> [String: Any] {
            try await request(loginUrl, headers(version: version), creds)
        }

        var body = try await post(DEFAULT_VERSION)
        if let min = minVersion(body) { body = try await post(min) }
        let data = body["data"] as? [String: Any] ?? [:]
        let redirect = (data["redirect"] as? NSNumber)?.boolValue ?? (data["redirect"] as? Bool ?? false)
        if redirect, let region = optString(data, "region") {
            return (nil, nil, region)
        }
        let token = optString(data["authTicket"] as? [String: Any] ?? [:], "token")
        let userId = optString(data["user"] as? [String: Any] ?? [:], "id")
        guard let token, let userId else {
            throw LibreLinkUpException("login failed — check your LibreView email and password")
        }
        return (token, userId, optString(data, "region"))
    }

    /// Log in and pull the recent glucose graph of the pinned (or only) followed patient — see
    /// `selectPatient`. Throws [LibreLinkUpException] on any problem.
    func fetchGlucose(
        email: String,
        password: String,
        region: String? = nil,
        patientId: String? = nil
    ) async throws -> GlucosePull {
        var resolvedRegion = region
        var base = try baseUrlFor(resolvedRegion)
        var (token, userId, redirect) = try await login(base, email, password)
        if token == nil, let redirect, !redirect.isEmpty { // follow the regional redirect once
            resolvedRegion = redirect
            base = try baseUrlFor(resolvedRegion)
            let retry = try await login(base, email, password)
            token = retry.0
            userId = retry.1
        }
        guard let token, let userId else {
            throw LibreLinkUpException("login failed — check your LibreView email and password")
        }

        var version = DEFAULT_VERSION
        let connUrl = base.appendingPathComponent("llu/connections")
        var conns = try await request(connUrl, headers(version: version, token: token, userId: userId), nil)
        if let min = minVersion(conns) { // client too old — adopt the server's minimum and retry
            version = min
            conns = try await request(connUrl, headers(version: version, token: token, userId: userId), nil)
        }

        // An empty list means this account follows no Libre patient: LibreLinkUp only exposes
        // patients you FOLLOW, so your own sensor isn't returned to your own account. Surface
        // that clearly rather than reporting a silent empty sync.
        let chosen = try selectPatient(
            connectionPatients(conns).map { ($0["patientId"] as? String) ?? "" },
            pinned: patientId
        )

        let graphUrl = base.appendingPathComponent("llu/connections")
            .appendingPathComponent(chosen)
            .appendingPathComponent("graph")
        let graph = try await request(graphUrl, headers(version: version, token: token, userId: userId), nil)
        let gdata = graph["data"] as? [String: Any] ?? [:]
        var readings = [GlucoseReading]()
        if let history = gdata["graphData"] as? [Any] {
            for item in history {
                guard let point = item as? [String: Any] else { continue }
                appendReading(&readings, point)
            }
        }
        if let connection = gdata["connection"] as? [String: Any],
           let current = connection["glucoseMeasurement"] as? [String: Any] {
            appendReading(&readings, current)
        }
        return GlucosePull(readings: readings, region: resolvedRegion, patientId: chosen)
    }

    private func appendReading(_ out: inout [GlucoseReading], _ item: [String: Any]) {
        guard let ts = readingTs(item) else { return }
        // A missing key, an explicit JSON null (sensor-gap rows), or a non-numeric value are
        // all skipped — matching the Python's `v is not None` / Kotlin's optDouble(NaN) guard.
        guard let value = (item["ValueInMgPerDl"] as? NSNumber)?.doubleValue, !value.isNaN else { return }
        out.append(GlucoseReading(measuredAt: ts, valueMgdl: value))
    }

    /// `data` is normally a list of patients you follow; some accounts/regions return a single
    /// object, or an empty/error shape — handle all of them (mirrors the Python).
    private func connectionPatients(_ conns: [String: Any]) -> [[String: Any]] {
        if let arr = conns["data"] as? [Any] {
            return arr.compactMap { $0 as? [String: Any] }
        }
        if let obj = conns["data"] as? [String: Any],
           let patientId = obj["patientId"] as? String, !patientId.isEmpty {
            return [obj]
        }
        return []
    }
}

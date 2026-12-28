import Foundation

// Port of data/ApiService.kt (the Retrofit interface) over URLSession.
//
// Conventions (see ios/PORTING.md):
// - Method names / parameter names / return DTO types are the Kotlin ones, verbatim.
// - Path parameters are unlabeled and positional (Retrofit @Path order); query
//   parameters keep their Kotlin names as labels with the same defaults; the
//   request body is the unlabeled trailing parameter (Retrofit @Body).
// - JSON uses property names as keys (no key strategy) — DTO parity with Gson.
// - Auth: the bearer access token is attached to every call except the auth
//   endpoints; on 401 a single-flight refresh runs once and the request retries
//   once (port of Network.kt's AuthInterceptor + TokenAuthenticator).
// - Every request carries the client signal (`stampClientSignal`: `X-Client: ios`,
//   `X-Client-Version`, `X-Client-Capabilities`; ADR-0062). Android sends `X-Client: android`.
//
// Deviations from Retrofit shapes (noted for reviewers):
// - Kotlin `ResponseBody` / `retrofit2.Response<ResponseBody>` returns → `Data`
//   (non-2xx throws `ApiError` instead of surfacing an unsuccessful Response).
// - Kotlin `retrofit2.Response<Unit>` returns → `Void` (throws on error).
// - Kotlin `@Part … RequestBody` text parts → plain `String` parameters; file
//   parts → the service-local `MultipartPart`.

/// One file (or binary blob) part of a multipart upload — the URLSession stand-in
/// for okhttp3.MultipartBody.Part.
struct MultipartPart {
    let name: String
    let filename: String?
    let contentType: String?
    let data: Data

    init(name: String, filename: String? = nil, contentType: String? = nil, data: Data) {
        self.name = name
        self.filename = filename
        self.contentType = contentType
        self.data = data
    }
}

/// HTTP error from the API — port of retrofit2.HttpException. Carries the status,
/// raw body and the response's Content-Type; `detail` extracts the backend
/// `{"detail": …}` message (port of the Android `httpDetail` helper in ui/PersonScreen.kt).
///
/// `contentType` is what separates the API speaking from something in front of it: the
/// backend answers every 401/403 with JSON, while a captive portal, proxy or load balancer
/// answers with HTML or nothing. Without it a hotel Wi-Fi's HTML 403 reads as "your session
/// was rejected" (twin of Android `OfflinePolicy.isApiRejection`). nil when no response
/// carried one (a missing header, or an error built without a response).
enum ApiError: Error, LocalizedError {
    case http(status: Int, body: String, contentType: String? = nil, requestId: String? = nil, retryAfterSeconds: Double? = nil)
    // TWIN: Android Network.kt authRetry / HttpException and web lib/api.ts ApiError.
    // Keep receipt-time authority separate from the HTTP payload. In particular, draining a
    // stream or awaiting the main actor must not restart the server's wait.
    indirect case retry(http: ApiError, retry: AuthRetry)

    var httpError: ApiError {
        if case .retry(let http, _) = self { return http.httpError }
        return self
    }

    func retainingAuthRetry(_ retry: AuthRetry?) -> ApiError {
        guard let retry else { return self }
        return .retry(http: httpError, retry: retry)
    }

    var status: Int {
        if case .http(let status, _, _, _, _) = httpError { return status }
        return 0
    }

    var body: String {
        if case .http(_, let body, _, _, _) = httpError { return body }
        return ""
    }

    var contentType: String? {
        if case .http(_, _, let contentType, _, _) = httpError { return contentType }
        return nil
    }

    var requestId: String? {
        if case .http(_, _, _, let requestId, _) = httpError { return requestId }
        return nil
    }

    var retryAfterSeconds: Double? {
        if case .http(_, _, _, _, let seconds) = httpError { return seconds }
        return nil
    }

    var retryDeadlineEpochSeconds: Double? {
        if case .retry(_, let retry) = self { return retry.deadlineEpochSeconds }
        return nil
    }

    var detail: String? { httpDetail(self) }
    // Twins: Android peekErrorDetail ↔ web ApiError.detail; never display arbitrary JSON.
    var structuredDetail: [String:Any]? {
        guard let data=body.data(using:.utf8),let object=try? JSONSerialization.jsonObject(with:data) as? [String:Any] else{return nil}
        return object["detail"] as? [String:Any]
    }

    var errorDescription: String? { detail ?? "HTTP \(status)" }
}

/// `ApiService.changePassword` was answered 204: a self-hosted DossierMD that predates the pair.
/// It sends 204 only AFTER changing the password and revoking this
/// phone's tokens, so the change took and the user must sign in again with the new password.
/// Its own error because every other failure means the outcome is unknown or the change was
/// refused, and "changed" read off the wrong one sends the user to sign in with a password that
/// never took.
struct PasswordChangedWithoutTokens: Error {}

/// Pull the FastAPI `{"detail": "..."}` message out of an HTTP error response, if present.
func httpDetail(_ e: ApiError) -> String? {
    guard case .http(_, let raw, _, _, _) = e.httpError, let data = raw.data(using: .utf8) else { return nil }
    guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = obj["detail"], !(detail is NSNull) else { return nil }
    if let s = detail as? String { return s.isEmpty ? nil : s }
    // Structured auth errors expose only their fixed message. Validation arrays may contain
    // submitted passwords/PHI in `input`; never turn arbitrary JSON into display copy.
    return (detail as? [String: Any])?["message"] as? String
}

/// Per-install identity sent on every request (twin of `deviceId()` in web/src/lib/api.ts;
/// backend app/models/device.py): a stable random id, minted once and persisted under its
/// OWN UserDefaults key — deliberately NOT in the Keychain token store, because logout
/// (TokenStore.clear) must keep it (a reset id would make every re-login look like a new
/// device → alert fatigue). The backend reads it only at token issuance (login/refresh/
/// register) to recognise this install and power the Settings → Security devices list.
enum DeviceIdentity {
    private static let deviceIdKey = "mm-device-id"

    /// Stable random install id (server-side shape `[A-Za-z0-9_-]{8,64}`; a UUID fits).
    static var deviceId: String {
        let defaults = UserDefaults.standard
        if let id = defaults.string(forKey: deviceIdKey),
           id.range(of: "^[A-Za-z0-9_-]{8,64}$", options: .regularExpression) != nil {
            return id
        }
        let id = UUID().uuidString
        defaults.set(id, forKey: deviceIdKey)
        return id
    }

    /// Friendly, NON-personal label sent as X-Device-Name: the hardware class ("iPhone" /
    /// "iPad"), never `UIDevice.name` (which can contain the owner's real name). UIDevice
    /// is main-actor isolated, so the real value is captured once at launch from
    /// MainViewModel.init (main actor) — written once before any request is made.
    static var deviceName = "iPhone"
}

/// Stamps the client signal (ADR-0062) on a request to DossierMD: `X-Client`,
/// `X-Client-Version` and `X-Client-Capabilities`, build constants only (`clientSignalHeaders`).
/// The ONE place they are set; every DossierMD request goes through it (`ApiService.makeRequest`
/// and the realtime stream). Never called for a third-party request.
func stampClientSignal(_ request: inout URLRequest, version: String = CLIENT_VERSION) {
    for (name, value) in clientSignalHeaders(version: version) {
        request.setValue(value, forHTTPHeaderField: name)
    }
}

/// URLSession client for the DossierMD API. Paths are relative to `Network.baseURL`
/// (which ends in `/`). The auth header + refresh-retry live in `execute`.
/// Not `final`: the offline read-fallback (`Data/Offline/OfflineFallbackApi.swift`) subclasses
/// this — Swift's stand-in for the Kotlin `ApiService by delegate` interface delegation.
class ApiService: @unchecked Sendable {
    func explanationCapability(_ familyId: String) async throws -> CapabilityOut {
        // Waits for the AI provider. TWIN: Android Network.kt LongDownloadTimeoutInterceptor.
        try await request("GET", "families/\(p(familyId))/record-explanations/capability", timeout: OfflinePolicy.readDeadline)
    }
    func explanationSource(_ familyId: String, _ kind: String, _ id: String) async throws -> SourcePreviewOut {
        try await request("GET", "families/\(p(familyId))/record-explanations/sources/\(p(kind))/\(p(id))")
    }
    func createExplanation(_ familyId: String, _ body: ExplanationCreate) async throws -> ExplanationOut {
        // Waits for the AI provider, then for a busy family (see explanationCapability).
        try await request("POST", "families/\(p(familyId))/record-explanations", body: body, timeout: OfflinePolicy.formWriteDeadline)
    }
    func explanation(_ familyId: String, _ id: String) async throws -> ExplanationOut {
        try await request("GET", "families/\(p(familyId))/record-explanations/\(p(id))")
    }
    func deleteExplanation(_ familyId: String, _ id: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/record-explanations/\(p(id))")
    }
    func saveExplanationQuestions(_ familyId: String, _ id: String, _ body: SavedQuestionsUpdate) async throws -> ExplanationOut {
        try await request("PUT", "families/\(p(familyId))/record-explanations/\(p(id))/saved-questions", body: body)
    }
    func savedExplanationQuestions(_ familyId: String, _ memberId: String, _ cursor: String? = nil) async throws -> SavedQuestionsPage {
        try await request("GET", "families/\(p(familyId))/record-explanations/saved-questions", query: [("member_id", memberId), ("cursor", cursor)])
    }
    func explanationCacheStatus(_ familyId: String, _ ids: [String]) async throws -> [CacheStatusOut] {
        try await request("GET", "families/\(p(familyId))/record-explanations/cache-status", query: ids.map { ("ids", $0) })
    }

    let tokens: TokenStore
    private let session: URLSession
    // TWIN: Android Network.refresh client. Streams can still hold their 401 connection while
    // awaiting refresh, so every entry point sends this POST through an independent session.
    private let refreshTransport: URLSession
    private let baseURL: () -> URL
    private let honorKnownOffline: Bool
    // The whole-call bound on the refresh POST (see [refreshTokens]); a test seam.
    private let refreshDeadline: TimeInterval
    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()

    init(
        tokens: TokenStore,
        session: URLSession = .shared,
        baseURL: @escaping () -> URL = { Network.baseURL },
        honorKnownOffline: Bool = false,
        refreshDeadline: TimeInterval = OfflinePolicy.readDeadline
    ) {
        self.tokens = tokens
        self.session = session
        self.refreshTransport = URLSession(configuration: session.configuration)
        self.baseURL = baseURL
        self.honorKnownOffline = honorKnownOffline
        self.refreshDeadline = refreshDeadline
    }

    deinit { refreshTransport.invalidateAndCancel() }

    /// Marks a deliberate keyless write (a background upload): the request goes out with no
    /// `X-Vault-Grant` and is never re-sent with keys after a 428. It is SENT ON THE WIRE, value
    /// "1", to the two measurement routes of `takesBackgroundWriteMarker`: the server takes a
    /// keyless write from a signed-in session only from a request that carries it (without it, and
    /// without keys, the answer is 428 `vault_locked`; a keyless `overwrite` of a custom series is
    /// 428 even with it). `batch` and `batchDevice` pass it, except for a `batchDevice` call with
    /// `keyless: false` (rows only the keys can replace): value "0", which never leaves the phone.
    /// TWIN: Android Network.kt `BACKGROUND_WRITE_HEADER` (same name, value "1").
    static let backgroundWriteHeader = "X-DossierMD-Background-Write"

    /// True inside a background run (the BGTask health and CGM syncs, HealthKit background
    /// delivery): every write sent from it goes out with no `X-Vault-Grant` and is never re-sent
    /// with keys after a 428, and a write to one of the two measurement routes also carries
    /// `backgroundWriteHeader` on the wire, unless it was sent with `keyless: false`: the server
    /// must refuse that one (428), or it would drop the fuller total and answer that all is well. A background write to any other route (sleep entries,
    /// health sources) is sent keyless WITHOUT the marker: the server refuses it and it waits for a
    /// foreground sync. Reads are not affected, and nothing an interactive screen sends is. Set
    /// only through `ApiService.$backgroundWrite.withValue(true) { … }`.
    @TaskLocal static var backgroundWrite: Bool = false

    /// The only routes that honour `backgroundWriteHeader`: `POST /families/{id}/measurements` and
    /// `POST /families/{id}/measurements/batch`.
    static func takesBackgroundWriteMarker(method: String?, path: String) -> Bool {
        method == "POST" &&
            path.range(of: "/families/[^/]+/measurements(/batch)?$", options: .regularExpression) != nil
    }

    /// Resolved base URL used for origin-scoped server-key pinning.
    var resolvedBaseURL: URL { baseURL() }

    // MARK: - Request machinery

    /// Percent-encode one path segment value (Retrofit encodes @Path values). A value that IS
    /// `.` or `..` is spelled `%2E` so URL resolution keeps it, and every send then refuses it
    /// (``isSafeApiPath(_:)``): it would otherwise address another endpoint.
    private func p(_ raw: String) -> String { Self.pathSegment(raw) }

    static func pathSegment(_ raw: String) -> String {
        if raw == "." || raw == ".." { return String(repeating: "%2E", count: raw.count) }
        let allowed = CharacterSet.urlPathAllowed.subtracting(CharacterSet(charactersIn: "/?"))
        return raw.addingPercentEncoding(withAllowedCharacters: allowed) ?? raw
    }

    /// The refusal for a request path that would address another endpoint. Never a transport
    /// failure, so nothing falls back to the vault or queues for a replay.
    struct UnsafeApiPathError: LocalizedError {
        var errorDescription: String? { "Refused to send a request to an unsafe API path." }
    }

    /// No dot segment (`.`, `..`, or their `%2e` spellings) and no backslash in a request path.
    /// TWIN: web `assertSafeApiPath` (web/src/lib/api.ts).
    static func isSafeApiPath(_ path: String) -> Bool {
        if path.contains("\\") { return false }
        return !path.split(separator: "/", omittingEmptySubsequences: false).contains { part in
            let s = part.lowercased().replacingOccurrences(of: "%2e", with: ".")
            return s == "." || s == ".."
        }
    }

    private func makeURL(_ path: String, _ query: [(String, String?)]) -> URL {
        let base = baseURL()
        guard let url = URL(string: path, relativeTo: base),
              var comps = URLComponents(url: url, resolvingAgainstBaseURL: true) else {
            return base
        }
        let items = query.compactMap { key, value in value.map { URLQueryItem(name: key, value: $0) } }
        if !items.isEmpty {
            comps.queryItems = items
            // URLComponents leaves "+" as it is, and the server reads that as a space (a revision's "+00:00").
            comps.percentEncodedQuery = comps.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        }
        // Absolute, so the auth-path suffix check in execute() sees "/auth/login".
        return comps.url?.absoluteURL ?? base
    }

    private func makeRequest(
        _ method: String,
        _ path: String,
        query: [(String, String?)],
        bodyData: Data?,
        contentType: String?,
        headers: [String: String]
    ) -> URLRequest {
        var request = URLRequest(url: makeURL(path, query))
        request.httpMethod = method
        stampClientSignal(&request)
        // Install identity — the backend reads these only at token issuance, to recognise
        // this install (new-device sign-in alerts + the Settings → Security devices list).
        request.setValue(DeviceIdentity.deviceId, forHTTPHeaderField: "X-Device-Id")
        request.setValue(DeviceIdentity.deviceName, forHTTPHeaderField: "X-Device-Name")
        if let contentType { request.setValue(contentType, forHTTPHeaderField: "Content-Type") }
        for (k, v) in headers { request.setValue(v, forHTTPHeaderField: k) }
        request.httpBody = bodyData
        return request
    }

    // TWIN: Android AuthInterceptor. An unreadable store is a transport failure before send.
    private func requestOwner() throws -> TokenStore.RefreshOwner? {
        switch tokens.credentialState() {
        case let .present(owner), let .refreshOnly(owner): return owner
        case .unavailable: throw URLError(.notConnectedToInternet)
        // The screens behind the app lock stay mounted. Without this their requests would go out with
        // no session, and the refusals would replace what the person was doing.
        case .locked where tokens.lockedInPlace: throw KnownOfflineError(appLocked: true)
        default: return nil
        }
    }

    // TWIN: Android AuthInterceptor. Every transport resolves pending auth before dispatch;
    // logout alone keeps its existing bearer without joining refresh.
    private func requestAccess(_ owner: TokenStore.RefreshOwner, refreshAllowed: Bool = true) async throws -> String? {
        if refreshAllowed && (owner.access == nil || tokens.hasPendingRefresh() || tokens.requiresRefreshSignIn()) {
            guard try await bearerAfterRefresh(owner) != nil else { throw URLError(.notConnectedToInternet) }
        }
        return try tokens.accessForOwnerChecked(owner)
    }

    private func rawRequestPath(_ url: URL?) -> String {
        guard let url else { return "" }
        if let encoded = URLComponents(url: url, resolvingAgainstBaseURL: false)?.percentEncodedPath, !encoded.isEmpty {
            return encoded
        }
        return url.path
    }

    /// Attaches the bearer and retries a 401 once through the owner-bound refresh flight.
    /// `keysOf` names the family whose keys the request needs where its path names none: a new API
    /// key or AI assistant connection wraps them. TWIN: Android `NamesFamily` ↔ web `familyIdOverride`.
    /// TWIN: Android AuthInterceptor + TokenAuthenticator in Network.kt.
    private func execute(_ req: URLRequest, keysOf familyId: String? = nil) async throws -> (Data, HTTPURLResponse) {
        try refuseWhileViewingOffline(req.url)
        var request = req
        let needsKeys = request.value(forHTTPHeaderField: Self.backgroundWriteHeader) == "0"
        if needsKeys { request.setValue(nil, forHTTPHeaderField: Self.backgroundWriteHeader) }
        let isBackgroundWrite = request.value(forHTTPHeaderField: Self.backgroundWriteHeader) != nil ||
            (Self.backgroundWrite && request.httpMethod != "GET")
        if isBackgroundWrite {
            // The server takes a keyless measurement write only from a request that says so on the
            // wire. A marker the caller passed is kept; a background run's write to one of the two
            // measurement routes gains it; no other route is given one.
            if !needsKeys, Self.takesBackgroundWriteMarker(method: request.httpMethod, path: request.url?.path ?? "") {
                request.setValue("1", forHTTPHeaderField: Self.backgroundWriteHeader)
            }
            // Background uploads are write-only and NEVER attach X-Vault-Grant.
            request.setValue(nil, forHTTPHeaderField: "X-Vault-Grant")
        }
        let path = request.url?.path ?? ""
        let rawPath = rawRequestPath(request.url)
        let isAuthPath = path.hasSuffix("/auth/login") || path.hasSuffix("/auth/refresh") ||
            path.hasSuffix("/auth/vault-epoch") ||
            // The ceremonies a signed-in login runs need its bearer, unlike sign-in and sign-up.
            (path.contains("/auth/opaque/") && !path.contains("/auth/opaque/reauth/") &&
                !path.contains("/auth/opaque/change-password/")) ||
            path.contains("/auth/recovery-escrow/") || path.hasSuffix(CLIENT_POLICY_PATH)
        // TWIN: Network.kt AuthInterceptor/TokenAuthenticator. Keep logout's bearer without refresh.
        let isLogout = path.hasSuffix("/auth/logout")
        // `shortCircuit`, not `offline`: a Retry the user asked for must reach the network, or it can
        // only repeat the answer it was tapped on (twin of Android KnownOfflineApi and of
        // OfflineFallbackApi's own gate, whose network path comes back through here).
        if honorKnownOffline, !isAuthPath,
           await MainActor.run(body: { OfflineState.shared.shortCircuit }) {
            throw KnownOfflineError()
        }
        let reqOriginUrl = request.url ?? baseURL()
        let owner = try (isAuthPath ? nil : requestOwner())
        // A 401 for a login that has since ended stands. An app lock is not an ending, so its 401
        // reads as offline. TWIN: Android AuthInterceptor's LoginTag.
        let login = tokens.loginGeneration()
        var activeBearer: String?
        if let owner, let access = try await requestAccess(owner, refreshAllowed: !isLogout) {
            activeBearer = access
            request.setValue("Bearer \(access)", forHTTPHeaderField: "Authorization")
            if !isBackgroundWrite,
               request.value(forHTTPHeaderField: "X-Vault-Grant") == nil,
               let grant = VaultCustody.grantHeaderForRequest(
                   rawPath: rawPath,
                   method: request.httpMethod ?? "GET",
                   bearerToken: access,
                   baseURL: reqOriginUrl,
                   familyId: familyId
               ) {
                request.setValue(grant, forHTTPHeaderField: "X-Vault-Grant")
            }
        }
        var (data, response) = try await dataResponse(for: request)
        VaultCustody.cacheEpochFromHeader(
            response.value(forHTTPHeaderField: "X-Vault-Epoch"),
            dateHeader: response.value(forHTTPHeaderField: "Date"),
            baseURL: reqOriginUrl
        )
        let capturedPreparation = request.httpMethod == "POST" && path.range(of:"/families/[^/]+/exports$",options:.regularExpression) != nil
        // TWIN: Android Network.kt isBulkProofOrPreparation; acknowledgements require explicit retry too.
        let recoveryAcknowledgement = request.httpMethod == "POST" && path.hasSuffix("/auth/2fa/recovery/acknowledge")
        let nonReplayable = path.hasSuffix("/auth/step-up") || path.hasSuffix("/auth/step-up/passkey/begin") ||
            capturedPreparation || recoveryAcknowledgement || request.httpBodyStream != nil
        if response.statusCode == 401, !isLogout, let owner, !nonReplayable, tokens.loginGeneration() == login {
            if let refreshed = try await bearerAfterRefresh(owner) {
                activeBearer = refreshed
                request.setValue("Bearer \(refreshed)", forHTTPHeaderField: "Authorization")
                if !isBackgroundWrite, request.value(forHTTPHeaderField: "X-Vault-Grant") != nil {
                    if let grant = VaultCustody.grantHeaderForRequest(
                        rawPath: rawPath,
                        method: request.httpMethod ?? "GET",
                        bearerToken: refreshed,
                        baseURL: reqOriginUrl,
                        familyId: familyId
                    ) {
                        request.setValue(grant, forHTTPHeaderField: "X-Vault-Grant")
                    } else {
                        request.setValue(nil, forHTTPHeaderField: "X-Vault-Grant")
                    }
                }
                (data, response) = try await dataResponse(for: request)
                VaultCustody.cacheEpochFromHeader(
                    response.value(forHTTPHeaderField: "X-Vault-Epoch"),
                    dateHeader: response.value(forHTTPHeaderField: "Date"),
                    baseURL: reqOriginUrl
                )
            }
        }
        // A 428 that asks for keys was sent before an export order made anything, so the order may
        // go again with them. TWIN: Android Network.kt isExportOrder.
        if !isBackgroundWrite, let bearer = activeBearer, !nonReplayable || capturedPreparation,
           let resent = try await resendWithVaultKeys(&request, data, response, owner: owner, bearer: bearer,
                                                      rawPath: rawPath, familyId: familyId, origin: reqOriginUrl) {
            (data, response) = resent
        }
        // The keys could not be refreshed, or the one re-send got the same answer: say so. Never a
        // session end. (A background write is keyless and keeps its own 428 handling.)
        if !isBackgroundWrite, isVaultKeyEpochMismatch(status: response.statusCode, body: data) {
            throw VaultKeysChangedError()
        }
        guard (200 ..< 300).contains(response.statusCode) else {
            throw authHTTPError(response, data, nowEpochSeconds: tokens.authRetryNow())
        }
        notePrivateOmitted(request, rawPath, response)
        return (data, response)
    }

    /// Whether this read left private entries out, for the line its page shows.
    private func notePrivateOmitted(_ request: URLRequest, _ rawPath: String, _ response: HTTPURLResponse) {
        let hubId = rawPath.hasSuffix("/hub-data")
            ? request.httpBody.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }?["hub_id"] as? String
            : nil
        guard request.httpMethod == "GET" || hubId != nil else { return }
        PrivateOmitted.shared.note(
            rawPath + (request.url?.query.map { "?\($0)" } ?? ""),
            omitted: response.value(forHTTPHeaderField: PRIVATE_OMITTED_HEADER) == "1", hubId: hubId
        )
    }

    /// The keyed re-sends after a 428 vault code. Each code is answered once, and the scopes they
    /// ask for add up, since an archive needs both the private key and the seeds. nil when nothing
    /// was sent again; the caller then keeps the 428. The next request seals the standard key alone.
    /// TWIN: Android Network.kt AuthInterceptor's 428 loop, web lib/api.ts `escalatedGrantScope`.
    private func resendWithVaultKeys(
        _ request: inout URLRequest, _ data: Data, _ response: HTTPURLResponse,
        owner: TokenStore.RefreshOwner?, bearer: String, rawPath: String, familyId: String?, origin: URL
    ) async throws -> (Data, HTTPURLResponse)? {
        var codes: Set<String> = []
        var answer: (Data, HTTPURLResponse)?
        while let next = try await resendOnceWithVaultKeys(
            &request, answer?.0 ?? data, answer?.1 ?? response, answered: &codes,
            owner: owner, bearer: bearer, rawPath: rawPath, familyId: familyId, origin: origin
        ) { answer = next }
        return answer
    }

    /// One of those re-sends (`vault_grant_stale`, `vault_locked`, `vault_private_key_required` →
    /// private scope, `vault_pending_batches` → blind seeds, `vault_key_epoch_mismatch` → ONE
    /// refresh of that family's keys first, `familyKeysRefreshed`). nil when the answer is not such
    /// a 428, its code was answered already, or no grant can be sealed (no keys on this device).
    private func resendOnceWithVaultKeys(
        _ request: inout URLRequest, _ data: Data, _ response: HTTPURLResponse, answered: inout Set<String>,
        owner: TokenStore.RefreshOwner?, bearer: String, rawPath: String, familyId: String?, origin: URL
    ) async throws -> (Data, HTTPURLResponse)? {
        guard response.statusCode == 428,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let detail = obj["detail"] as? [String: Any],
              let code = detail["code"] as? String,
              code == "vault_grant_stale" || code == "vault_locked" ||
                code == "vault_private_key_required" || code == "vault_pending_batches" ||
                code == VAULT_KEY_EPOCH_CODE else { return nil }
        // ONLY re-send keys for the family the original request addressed.
        // If `detail.family_id` names a different family (or the path had none), send NO keys.
        let addressedFamilyId = familyId?.lowercased() ?? VaultCustody.familyIdFromPath(rawPath)
        let rawDetailFamily = (detail["family_id"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let serverFamilyId = (rawDetailFamily?.isEmpty == false) ? rawDetailFamily : nil
        guard let addressedFamilyId, serverFamilyId == nil || serverFamilyId == addressedFamilyId,
              answered.insert(code).inserted else { return nil }
        if let epObj = detail["vault_epoch"],
           let epData = try? JSONSerialization.data(withJSONObject: epObj),
           let epStr = String(data: epData, encoding: .utf8) {
            VaultCustody.cacheEpochFromHeader(
                epStr,
                dateHeader: response.value(forHTTPHeaderField: "Date"),
                baseURL: origin
            )
        }
        if code == VAULT_KEY_EPOCH_CODE {
            guard await familyKeysRefreshed(detail, familyId: addressedFamilyId, origin: origin) else {
                askForPassword(owner, addressedFamilyId, detail["expected_key_epoch"] as? Int)
                return nil
            }
        }
        guard let retryGrant = VaultCustody.grantHeaderForRequest(
            rawPath: rawPath,
            method: request.httpMethod ?? "GET",
            bearerToken: bearer,
            baseURL: origin,
            includePrivate: answered.contains("vault_private_key_required"),
            includeBlindSeeds: answered.contains("vault_pending_batches"),
            familyId: addressedFamilyId
        ) else { return nil }
        request.setValue(retryGrant, forHTTPHeaderField: "X-Vault-Grant")
        let resent = try await dataResponse(for: request)
        VaultCustody.cacheEpochFromHeader(
            resent.1.value(forHTTPHeaderField: "X-Vault-Epoch"),
            dateHeader: resent.1.value(forHTTPHeaderField: "Date"),
            baseURL: origin
        )
        return resent
    }

    /// After a 428 `vault_key_epoch_mismatch` for `familyId`: true when this device now holds that
    /// family's bundle at a newer key epoch than the refused grant carried, so ONE re-send is
    /// worth making. At most one `GET /auth/vault-keys` per refused request, and none when another
    /// request already brought the newer bundle (so the interactive path and the replay do not
    /// both fetch). The body's `expected_key_epoch` / `actual_key_epoch` are hints only: they can
    /// skip a fetch or a pointless re-send, never make a bundle acceptable. The bundle itself comes
    /// through `VaultCustody.refreshFamilyBundle` (the unlock path's checks; never a lower epoch).
    /// Ends no session and clears nothing. TWIN: Android data/Network.kt.
    private func familyKeysRefreshed(_ detail: [String: Any], familyId: String, origin: URL) async -> Bool {
        let expected = detail["expected_key_epoch"] as? Int
        func farEnough() -> Bool {
            guard let held = VaultCustody.heldKeyEpoch(familyId) else { return false }
            return expected.map { held >= $0 } ?? true
        }
        if let held = VaultCustody.heldKeyEpoch(familyId), let sent = detail["actual_key_epoch"] as? Int, held > sent {
            return farEnough()
        }
        let keys: VaultKeysOut
        do { keys = try await request("GET", "auth/vault-keys") } catch { return false }
        guard VaultCustody.refreshFamilyBundle(
            keys, familyId: familyId,
            appLockEnabled: tokens.biometricEnabled() || tokens.pinLockEnabled(), baseURL: origin
        ) else { return false }
        return farEnough()
    }

    /// Only the password opens `familyId`'s new keys here (`VaultUnlockPrompt`). Not for a login or
    /// an unlocked session that ended while the request ran. TWIN: Android data/Network.kt.
    private func askForPassword(_ owner: TokenStore.RefreshOwner?, _ familyId: String, _ expected: Int?) {
        guard let owner else { return }
        let held = VaultCustody.heldKeyEpoch(familyId)
        if let held, let expected, held >= expected { return }
        try? tokens.withSessionGeneration(owner.generation) {
            VaultUnlockPrompt.shared.raise(familyId, neededEpoch: expected ?? (held ?? 0) + 1)
        }
    }

    private func dataResponse(for request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let transport = request.url?.path.hasSuffix("/auth/refresh") == true ? refreshTransport : session
        let (data, response) = try await transport.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw ApiError.http(status: 0, body: "non-HTTP response", contentType: nil, requestId: nil, retryAfterSeconds: nil)
        }
        // ADR-0062: the ONE place every buffered answer passes (typed calls, the refresh, the
        // queued-write replay, the keyed re-send). DossierMD's own 426 `client_upgrade_required`
        // raises the app-wide "Update required" state (memory only) and fails the call as "could
        // not ask". It touches no token, vault, queue or generation. The streaming path does the
        // same in `streamRequest`. TWIN: Android `ClientSignalInterceptor`.
        try throwIfUpgradeRequired(http, data)
        return (data, http)
    }

    /// While the person views the offline copy behind "Update required"
    /// (`ClientUpgradeState.offlineOnly`), NOTHING is sent but the public policy re-check: every
    /// other request is refused here, before dispatch, as a known-offline call. So a read is
    /// answered from the vault, a quick-log is queued, and no refresh, replay or probe reaches
    /// the server. Called first by every path that sends (`execute`, `streamRequest`,
    /// `replayQuickLogReceipt`). TWIN: Android `ClientSignalInterceptor`.
    private func refuseWhileViewingOffline(_ url: URL?) throws {
        // Every sending path comes through here first, so the path check rides along.
        guard Self.isSafeApiPath(rawRequestPath(url)) else { throw UnsafeApiPathError() }
        if ClientUpgradeState.offlineOnly, url?.path.hasSuffix(CLIENT_POLICY_PATH) != true {
            throw KnownOfflineError()
        }
    }

    /// DossierMD's own JSON 426 `client_upgrade_required`, and only that: raise the state, fail
    /// the call as ``ClientUpgradeRequiredError``.
    private func throwIfUpgradeRequired(_ response: HTTPURLResponse, _ body: Data) throws {
        guard response.statusCode == UPGRADE_STATUS,
              response.value(forHTTPHeaderField: "Content-Type")?.range(of: "json", options: .caseInsensitive) != nil,
              isClientUpgradeRequired(status: response.statusCode, body: body) else { return }
        ClientUpgradeState.signal()
        throw ClientUpgradeRequiredError()
    }

    // TWIN: Android accessForOwnerChecked. Refresh-only state may start a mint; unreadable
    // credentials must surface as unreachable before and after the shared flight.
    private func checkedRefreshOwner() throws -> TokenStore.RefreshOwner? {
        do { return try tokens.refreshOwnerChecked() }
        catch { throw URLError(.notConnectedToInternet) }
    }

    /// On 401, refresh once with the stored refresh token — ONE refresh however many calls 401'd
    /// at once, across every ApiService over this TokenStore ([TokenStore.refreshSingleFlight]; the
    /// app runs two, and a guard per client sent one POST per client). If DOSSIERMD rejects the
    /// refresh token, clear the session (the UI observes this as "logged out").
    ///
    /// `.rejected` also covers "this owner's session is gone" (signed out, signed in again, locked):
    /// the original 401 then stands, as the Kotlin authenticator returns null. `.unreachable` when
    /// the refresh got no answer from DossierMD itself, including one that did not answer within
    /// `refreshDeadline` (twin of Android's `refreshClient.callTimeout(READ_DEADLINE_MS)`): without
    /// that bound only URLSession's 600 s resource limit stopped a trickling POST, and every later
    /// 401 for this owner, and the replay drain, waited on it. Throws `CancellationError` for a
    /// caller that left while the refresh was on the wire, or a transport error for unreadable
    /// credentials. Checked reloads also preserve an unlocked owner with no access token.
    // TWIN: Android Network refreshOnce / repository refreshAccess. All entry points join this
    // flight; a repository caller's 4s bound cancels its wait, never the shared 20s network task.
    func refreshOwned(_ owner: TokenStore.RefreshOwner, reusePublishedAccess: Bool = false) async throws -> TokenStore.RefreshResult {
        try await refreshSession(owner, reusePublishedAccess: reusePublishedAccess)
    }

    func refreshSession(_ owner: TokenStore.RefreshOwner, reusePublishedAccess: Bool = false) async throws -> TokenStore.RefreshResult {
        let capturedBase = baseURL()
        guard tokens.refreshBaseMatches(capturedBase.absoluteString) else { return .unreachable }
        // Viewing the offline copy: no refresh is prepared or sent (nothing is persisted either).
        if ClientUpgradeState.offlineOnly { return .unreachable }
        return try await tokens.refreshSingleFlight(owner, reusePublishedAccess: reusePublishedAccess, deadline: refreshDeadline) { [self] in
            var askedAbout: String?
            do {
                guard let latest = try checkedRefreshOwner(), latest.generation == owner.generation else { return .rejected }
                if latest != owner { return tokens.newerDurableAccess(owner) ?? .rejected }
                if tokens.requiresRefreshSignIn() { return .signInRequired }
                guard tokens.rotationReady(owner), baseURL() == capturedBase,
                      let pending = try await tokens.prepareRefresh(owner) else {
                    return tokens.newerDurableAccess(owner) ?? .unreachable
                }
                askedAbout = pending.request.change_id
                var request = makeRequest("POST", "auth/refresh", query: [], bodyData: try encoder.encode(pending.request),
                                          contentType: "application/json", headers: [:])
                request.url = capturedBase.appendingPathComponent("auth/refresh")
                let (data, _) = try await execute(request)
                let refreshed = try decoder.decode(TokenPair.self, from: data)
                return try await tokens.saveRefreshed(owner, refreshed, changeId: askedAbout) ? .refreshed(refreshed.access_token) : .rejected
            } catch {
                if let retry = authRetry(error, tokens.authRetryNow()) { return .deferred(retry) }
                if let api = error as? ApiError, api.status == 409,
                   OfflinePolicy.isApiRejection(error, statusCodes: [409]),
                   api.structuredDetail?["code"] as? String == "refresh_superseded" {
                    if let newer = tokens.newerDurableAccess(owner) { return newer }
                    do { return try await tokens.markRefreshSuperseded(owner) ? .signInRequired : .rejected }
                    catch { return .unreachable }
                }
                if OfflinePolicy.isApiRejection(error) {
                    let refusal = RefreshRefusal.of(error)
                    // Sent while a password change was on the wire: the refusal may only mean that
                    // the change went through. The refresh that asks about it decides.
                    if askedAbout == nil, tokens.pendingChange() != nil {
                        _ = tokens.holdRefreshRefusal(owner, refusal)
                        return .unreachable
                    }
                    return tokens.rejectRefresh(owner, refusal) ? .refused(refusal) : .unreachable
                }
                // A token published for the same session meanwhile is as good as this flight's own.
                // Read it with the checked read: `newerDurableAccess` holds the owner back when the
                // store cannot be read, and a failed refresh must leave the session as it was.
                guard let live = try? tokens.accessForOwnerChecked(owner), live != owner.access else { return .unreachable }
                return tokens.newerDurableAccess(owner) ?? .unreachable
            }
        }
    }

    /// After a 401 on a request sent as `owner`: the bearer to retry it with once, or nil when that
    /// 401 stands. Throws `URLError(.notConnectedToInternet)` when the refresh could not reach
    /// DossierMD (twin of Android `TokenAuthenticator`'s offline IOException): handing back the
    /// original 401 told the caller DossierMD had answered, as its own JSON, which
    /// `OfflinePolicy.isUnreachable` refuses — so a vaulted read skipped the snapshot and a
    /// quick-log was refused instead of queued, on every access-token expiry over a flaky link.
    /// The original request was dispatched: this must never become a pre-dispatch KnownOfflineError.
    private func bearerAfterRefresh(_ owner: TokenStore.RefreshOwner) async throws -> String? {
        // TWIN: Android TokenAuthenticator.accessForOwner. An unreadable store fails this one request as
        // offline; going on to the refresh would hold the session back until the next check.
        _ = try checkedRefreshOwner()
        switch try await refreshSession(owner) {
        case .refreshed:
            guard let access = try tokens.accessForOwnerChecked(owner) else { throw URLError(.notConnectedToInternet) }
            return access
        case .refused:
            guard tokens.isRejection(for: owner) else { throw URLError(.notConnectedToInternet) }
            return nil
        case .deferred(let retry):
            guard tokens.refreshOwner() == owner else { throw URLError(.notConnectedToInternet) }
            throw URLError(.notConnectedToInternet, userInfo: ["AuthRetry": retry])
        case .unreachable, .rejected, .signInRequired: throw URLError(.notConnectedToInternet)
        }
    }

    /// Encodes a JSON body. A session opened by OPAQUE never sends the account password
    /// (`AccountPasswordBody`): the password runs an OPAQUE exchange with
    /// `POST /auth/opaque/reauth/start` on this device and the body carries the proof
    /// (`opaque_ceremony_id` + `opaque_ke3`) where the password was, the field sent empty or left
    /// out. A wrong password is found here and reads as the server's own 400. Nothing protected is
    /// sent for the legacy password and email changes (the forms run `changeOpaquePassword` /
    /// `opaqueEmailChange`) or a Secret Key account, which the app cannot ask for mid-form yet.
    /// TWIN: Android data/Network.kt `OpaquePasswordProofInterceptor` ↔ web lib/opaqueAccount.ts
    /// `passwordProofFields`.
    private func encodeBody<B: Encodable>(_ body: B) async throws -> Data {
        let encoded = try encoder.encode(body)
        guard let carrier = body as? AccountPasswordBody, let password = carrier.accountPassword, !password.isEmpty,
              VaultCustody.isZeroKnowledgeSession() else { return encoded }
        if carrier is ChangePasswordRequest { throw OpaqueAccount.Refusal(message: OpaqueAccount.passwordChangeNotPrepared) }
        if carrier is ChangeEmailRequest { throw OpaqueAccount.Refusal(message: OpaqueAccount.emailChangeNotPrepared) }
        let keys = try await vaultKeys()
        if keys.has_secret_key { throw OpaqueAccount.Refusal(message: OpaqueAccount.secretKeyUnavailable) }
        let email = try await me().email
        let proof = try await OpaqueAccount.reauthProof(email: email, password: password, secretKey: nil) { ke1 in
            try await self.opaqueReauthStart(OpaqueProofStartIn(ke1: ke1))
        }
        return try OpaqueAccount.provenBody(encoded, proof: proof, omit: carrier.omitsPasswordBesideProof)
    }

    private func decodeBody<T: Decodable>(_ data: Data) throws -> T {
        try decoder.decode(T.self, from: data)
    }

    /// Decode a body that may legitimately be `null`/empty (Kotlin nullable returns).
    private func decodeOptionalBody<T: Decodable>(_ data: Data) throws -> T? {
        if data.isEmpty { return nil }
        if String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) == "null" { return nil }
        return try decoder.decode(T.self, from: data)
    }

    // Typed helpers — bodyless / Encodable-body variants for each return shape.

    private func request<T: Decodable>(
        _ method: String, _ path: String, query: [(String, String?)] = [], headers: [String: String] = [:],
        timeout: TimeInterval? = nil
    ) async throws -> T {
        var request = makeRequest(method, path, query: query, bodyData: nil, contentType: nil, headers: headers)
        if let timeout { request.timeoutInterval = timeout }
        let (data, _) = try await execute(request)
        return try path.contains("/record-explanations") ? ExplanationJSONCodec.decode(T.self, from: data) : decodeBody(data)
    }

    private func request<T: Decodable, B: Encodable>(
        _ method: String, _ path: String, query: [(String, String?)] = [], body: B, headers: [String: String] = [:],
        timeout: TimeInterval? = nil
    ) async throws -> T {
        let encoded = try await encodeBody(body)
        var request = makeRequest(method, path, query: query, bodyData: encoded, contentType: "application/json", headers: headers)
        if let timeout { request.timeoutInterval = timeout }
        let (data, _) = try await execute(request)
        return try path.contains("/record-explanations") ? ExplanationJSONCodec.decode(T.self, from: data) : decodeBody(data)
    }

    private func request<T: Decodable>(
        _ method: String, _ path: String, query: [(String, String?)] = [], bodyJson: String, headers: [String: String] = [:]
    ) async throws -> T {
        let (data, response) = try await execute(makeRequest(method, path, query: query, bodyData: Data(bodyJson.utf8), contentType: "application/json", headers: headers))
        guard response.value(forHTTPHeaderField: "Content-Type")?.lowercased().contains("application/json") == true else {
            throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "Create response was not confirmed"))
        }
        return try decodeBody(data)
    }

    /// One history page: the decoded rows plus `X-Next-Cursor` and the body's size.
    /// TWIN: Android `Response<List<T>>.historyPage()` (data/HistoryPage.kt).
    private func requestPage<T: Decodable>(_ path: String, query: [(String, String?)]) async throws -> HistoryPage<T> {
        let (data, response) = try await execute(makeRequest("GET", path, query: query, bodyData: nil, contentType: nil, headers: [:]))
        let rows: [T] = try decodeBody(data)
        return HistoryPage(items: rows, nextCursor: response.value(forHTTPHeaderField: nextCursorHeader), bytes: data.count)
    }

    /// One catalogue answer: the rows and the `X-Catalogue-Scope` the server searched.
    /// TWIN: Android `Response<List<T>>.catalogueAnswer()` (ui/SupplementsScreen.kt).
    private func requestCatalogue<T: Decodable>(_ path: String, query: [(String, String?)]) async throws -> CatalogueAnswer<T> {
        let (data, response) = try await execute(makeRequest("GET", path, query: query, bodyData: nil, contentType: nil, headers: [:]))
        let rows: [T] = try decodeBody(data)
        return CatalogueAnswer(items: rows, scope: response.value(forHTTPHeaderField: catalogueScopeHeader))
    }

    private func requestOptional<T: Decodable>(
        _ method: String, _ path: String, query: [(String, String?)] = []
    ) async throws -> T? {
        let (data, _) = try await execute(makeRequest(method, path, query: query, bodyData: nil, contentType: nil, headers: [:]))
        return try decodeOptionalBody(data)
    }

    private func requestOptional<T: Decodable, B: Encodable>(
        _ method: String, _ path: String, query: [(String, String?)] = [], body: B
    ) async throws -> T? {
        let encoded = try await encodeBody(body)
        let (data, _) = try await execute(makeRequest(method, path, query: query, bodyData: encoded, contentType: "application/json", headers: [:]))
        return try decodeOptionalBody(data)
    }

    private func requestVoid(
        _ method: String, _ path: String, query: [(String, String?)] = []
    ) async throws {
        _ = try await execute(makeRequest(method, path, query: query, bodyData: nil, contentType: nil, headers: [:]))
    }

    private func requestVoid<B: Encodable>(
        _ method: String, _ path: String, query: [(String, String?)] = [], body: B
    ) async throws {
        let encoded = try await encodeBody(body)
        _ = try await execute(makeRequest(method, path, query: query, bodyData: encoded, contentType: "application/json", headers: [:]))
    }

    /// `timeout` overrides the session's 10 s inactivity timer for this one request.
    private func requestData(
        _ method: String, _ path: String, query: [(String, String?)] = [], headers: [String: String] = [:],
        timeout: TimeInterval? = nil
    ) async throws -> Data {
        var request = makeRequest(method, path, query: query, bodyData: nil, contentType: nil, headers: headers)
        if let timeout { request.timeoutInterval = timeout }
        let (data, _) = try await execute(request)
        return data
    }

    /// The `Idempotency-Key` header for a keyed create, or none. One key per form instance (or per
    /// queued quick-log), resent unchanged on every retry of that create — including execute's 401
    /// re-send — so the server answers a retry whose first attempt landed with that first row
    /// instead of a second one (`app/services/idempotency.py` QUEUE_KINDS and FORM_KINDS).
    private func idempotency(_ key: String?) -> [String: String] {
        key.map { ["Idempotency-Key": $0] } ?? [:]
    }

    /// `timeout` overrides the session's 10 s inactivity timer for this one request.
    private func multipartRequest<T: Decodable>(
        _ method: String, _ path: String,
        fields: [(String, String?)],
        parts: [MultipartPart],
        query: [(String, String?)] = [],
        headers: [String: String] = [:],
        timeout: TimeInterval? = nil
    ) async throws -> T {
        let boundary = "dossiermd-\(UUID().uuidString)"
        var body = Data()
        func append(_ s: String) { body.append(Data(s.utf8)) }
        for (name, value) in fields {
            guard let value else { continue } // nil RequestBody parts are simply omitted
            append("--\(boundary)\r\n")
            append("Content-Disposition: form-data; name=\"\(name)\"\r\n")
            append("Content-Type: text/plain\r\n\r\n") // mirrors the Android text/plain parts
            append(value)
            append("\r\n")
        }
        for part in parts {
            append("--\(boundary)\r\n")
            var disposition = "Content-Disposition: form-data; name=\"\(part.name)\""
            if let filename = part.filename {
                disposition += "; filename=\"\(filename.replacingOccurrences(of: "\"", with: "_"))\""
            }
            append(disposition + "\r\n")
            if let contentType = part.contentType { append("Content-Type: \(contentType)\r\n") }
            append("\r\n")
            body.append(part.data)
            append("\r\n")
        }
        append("--\(boundary)--\r\n")
        var request = makeRequest(method, path, query: query, bodyData: body,
                                  contentType: "multipart/form-data; boundary=\(boundary)", headers: headers)
        if let timeout { request.timeoutInterval = timeout }
        let (data, _) = try await execute(request)
        return try decodeBody(data)
    }

    /// Open a streaming request (SSE-style bodies). Applies the same auth +
    /// refresh-retry-once as `execute`; non-2xx drains the body into an ApiError.
    private func streamRequest<B: Encodable>(
        _ method: String, _ path: String, body: B?
    ) async throws -> URLSession.AsyncBytes {
        var bodyData: Data? = nil
        if let body { bodyData = try encoder.encode(body) }
        var request = makeRequest(method, path, query: [], bodyData: bodyData,
                                  contentType: bodyData == nil ? nil : "application/json", headers: [:])
        request.timeoutInterval = 300
        try refuseWhileViewingOffline(request.url)
        // Same owner capture as `execute`: the refresh below may only publish into (or reject)
        // the session that sent this request, never one a sign-out/sign-in replaced meanwhile.
        let rawPath = rawRequestPath(request.url)
        let reqOriginUrl = request.url ?? baseURL()
        let owner = try requestOwner()
        let login = tokens.loginGeneration()
        var activeBearer: String?
        if let owner, let access = try await requestAccess(owner) {
            activeBearer = access
            request.setValue("Bearer \(access)", forHTTPHeaderField: "Authorization")
            if let grant = VaultCustody.grantHeaderForRequest(
                rawPath: rawPath,
                method: method,
                bearerToken: access,
                baseURL: reqOriginUrl
            ) {
                request.setValue(grant, forHTTPHeaderField: "X-Vault-Grant")
            }
        }
        var (bytes, response) = try await bytesResponse(for: request)
        var responseReceivedAt = tokens.authRetryNow()
        VaultCustody.cacheEpochFromHeader(
            response.value(forHTTPHeaderField: "X-Vault-Epoch"),
            dateHeader: response.value(forHTTPHeaderField: "Date"),
            baseURL: reqOriginUrl
        )
        if response.statusCode == 401, let owner, request.httpBodyStream == nil, tokens.loginGeneration() == login {
            if let refreshed = try await bearerAfterRefresh(owner) {
                activeBearer = refreshed
                request.setValue("Bearer \(refreshed)", forHTTPHeaderField: "Authorization")
                if request.value(forHTTPHeaderField: "X-Vault-Grant") != nil {
                    if let grant = VaultCustody.grantHeaderForRequest(
                        rawPath: rawPath,
                        method: method,
                        bearerToken: refreshed,
                        baseURL: reqOriginUrl
                    ) {
                        request.setValue(grant, forHTTPHeaderField: "X-Vault-Grant")
                    } else {
                        request.setValue(nil, forHTTPHeaderField: "X-Vault-Grant")
                    }
                }
                (bytes, response) = try await bytesResponse(for: request)
                responseReceivedAt = tokens.authRetryNow()
                VaultCustody.cacheEpochFromHeader(
                    response.value(forHTTPHeaderField: "X-Vault-Epoch"),
                    dateHeader: response.value(forHTTPHeaderField: "Date"),
                    baseURL: reqOriginUrl
                )
            }
        }
        var preReadErrorBody: Data?
        if response.statusCode == 428, let bearer = activeBearer, request.httpBodyStream == nil {
            var raw428 = Data()
            for try await byte in bytes { raw428.append(byte); if raw428.count > 16_384 { break } }
            preReadErrorBody = raw428
            if let obj = try? JSONSerialization.jsonObject(with: raw428) as? [String: Any],
               let detail = obj["detail"] as? [String: Any],
               let code = detail["code"] as? String,
               (code == "vault_grant_stale" || code == "vault_locked" || code == VAULT_KEY_EPOCH_CODE) {
                // ONLY re-send keys for the family the original request addressed.
                let addressedFamilyId = VaultCustody.familyIdFromPath(rawPath)
                let rawDetailFamily = (detail["family_id"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                let serverFamilyId = (rawDetailFamily?.isEmpty == false) ? rawDetailFamily : nil
                if let addressedFamilyId, serverFamilyId == nil || serverFamilyId == addressedFamilyId {
                    if let epObj = detail["vault_epoch"],
                       let epData = try? JSONSerialization.data(withJSONObject: epObj),
                       let epStr = String(data: epData, encoding: .utf8) {
                        VaultCustody.cacheEpochFromHeader(
                            epStr,
                            dateHeader: response.value(forHTTPHeaderField: "Date"),
                            baseURL: reqOriginUrl
                        )
                    }
                    var keysReady = true
                    if code == VAULT_KEY_EPOCH_CODE {
                        keysReady = await familyKeysRefreshed(detail, familyId: addressedFamilyId, origin: reqOriginUrl)
                        if !keysReady { askForPassword(owner, addressedFamilyId, detail["expected_key_epoch"] as? Int) }
                    }
                    if keysReady, let retryGrant = VaultCustody.grantHeaderForRequest(
                        rawPath: rawPath,
                        method: method,
                        bearerToken: bearer,
                        baseURL: reqOriginUrl
                    ) {
                        request.setValue(retryGrant, forHTTPHeaderField: "X-Vault-Grant")
                        (bytes, response) = try await bytesResponse(for: request)
                        responseReceivedAt = tokens.authRetryNow()
                        preReadErrorBody = nil
                        VaultCustody.cacheEpochFromHeader(
                            response.value(forHTTPHeaderField: "X-Vault-Epoch"),
                            dateHeader: response.value(forHTTPHeaderField: "Date"),
                            baseURL: reqOriginUrl
                        )
                    }
                }
            }
        }
        guard (200 ..< 300).contains(response.statusCode) else {
            let raw: Data
            if let preReadErrorBody {
                raw = preReadErrorBody
            } else {
                var collected = Data()
                for try await byte in bytes { collected.append(byte); if collected.count > 65_536 { break } }
                raw = collected
            }
            try throwIfUpgradeRequired(response, raw)
            if isVaultKeyEpochMismatch(status: response.statusCode, body: raw) { throw VaultKeysChangedError() }
            throw authHTTPError(response, raw, nowEpochSeconds: responseReceivedAt)
        }
        return bytes
    }

    private func bytesResponse(for request: URLRequest) async throws -> (URLSession.AsyncBytes, HTTPURLResponse) {
        let (bytes, response) = try await session.bytes(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw ApiError.http(status: 0, body: "non-HTTP response", contentType: nil, requestId: nil, retryAfterSeconds: nil)
        }
        return (bytes, http)
    }

    // Query-value renderers (Retrofit stringification).
    private func q(_ v: Int?) -> String? { v.map(String.init) }
    private func q(_ v: Bool?) -> String? { v.map { $0 ? "true" : "false" } }

    // MARK: - Endpoints (order mirrors ApiService.kt)

    func vaultEpoch() async throws -> VaultEpochOut {
        try await request("GET", "auth/vault-epoch")
    }
    /// The minimum supported client versions (ADR-0062). Public: sent with no Authorization
    /// (`execute` treats it like the auth paths) and never refused by the floor itself.
    func clientPolicy() async throws -> ClientPolicyOut {
        try await request("GET", String(CLIENT_POLICY_PATH.dropFirst()))
    }
    /// The live terms, privacy and health-consent versions and statements a sign-up form shows.
    /// TWIN: web lib/api.ts `accountPolicy`.
    func accountPolicy() async throws -> AccountPolicyOut {
        try await request("GET", "auth/account-policy")
    }
    func opaqueRegisterStart(_ body: OpaqueRegisterStartIn) async throws -> OpaqueRegisterStartOut {
        try await request("POST", "auth/opaque/register/start", body: body)
    }
    func opaqueRegisterFinish(_ body: OpaqueRegisterFinishIn) async throws -> TokenPair {
        try await request("POST", "auth/opaque/register/finish", body: body)
    }
    /// A new code for a sign-up waiting on one. TWIN: Android ApiService `resendSignup`.
    func resendSignup(_ body: ResendSignupRequest) async throws -> VerificationSentOut {
        try await request("POST", "auth/register/resend", body: body)
    }
    func opaqueLoginStart(_ body: OpaqueLoginStartIn) async throws -> OpaqueLoginStartOut {
        try await request("POST", "auth/opaque/login/start", body: body)
    }
    func opaqueLoginFinish(_ body: OpaqueLoginFinishIn) async throws -> LoginResult {
        try await request("POST", "auth/opaque/login/finish", body: body)
    }
    /// The proof of the current password for one sensitive request (`OpaqueAccount`).
    func opaqueReauthStart(_ body: OpaqueProofStartIn) async throws -> OpaqueProofStartOut {
        try await request("POST", "auth/opaque/reauth/start", body: body)
    }
    /// Settles a proof no other request carries (`DossierMDRepository.unlockVaultInPlace`).
    func opaqueReauthFinish(_ body: OpaqueLoginFinishIn) async throws {
        try await requestVoid("POST", "auth/opaque/reauth/finish", body: body)
    }
    func memberPublicKeys(_ familyId: String) async throws -> [MemberPublicKeyOut] {
        try await request("GET", "units/\(p(familyId))/member-keys/public")
    }
    func familyKeyChange(_ familyId: String) async throws -> FamilyKeyChangeOut {
        try await request("GET", "families/\(p(familyId))/key-change")
    }
    /// `grant` carries ALL the current keys on the first try: a second try finds the proof spent.
    func requestFamilyKeyChange(_ familyId: String, grant: String, _ body: FamilyKeyChangeIn) async throws -> FamilyKeyChangeOut {
        try await request("POST", "families/\(p(familyId))/key-change", body: body, headers: ["X-Vault-Grant": grant])
    }
    func opaqueChangePasswordStart(_ body: OpaqueChangePasswordStartIn) async throws -> OpaqueChangePasswordStartOut {
        try await request("POST", "auth/opaque/change-password/start", body: body)
    }
    /// Answers with this device's replacement pair; every other session ends.
    func opaqueChangePasswordFinish(_ body: OpaqueChangePasswordFinishIn) async throws -> TokenPair {
        let encoded = try encoder.encode(body)
        var request = makeRequest("POST", "auth/opaque/change-password/finish", query: [], bodyData: encoded, contentType: "application/json", headers: [:])
        request.timeoutInterval = OfflinePolicy.formWriteDeadline
        let (data, _) = try await execute(request)
        return try decodeBody(data)
    }

    func vaultKeys() async throws -> VaultKeysOut {
        try await request("GET", "auth/vault-keys")
    }
    func setStrictTno(_ body: StrictTnoIn) async throws -> StrictTnoOut {
        try await request("POST", "auth/strict-tno", body: body)
    }
    func recoveryEscrowStart(_ body: RecoveryEscrowStartIn) async throws -> RecoveryEscrowStartOut {
        try await request("POST", "auth/recovery-escrow/start", body: body)
    }
    func recoveryEscrowRelease(_ body: RecoveryEscrowReleaseIn) async throws -> RecoveryEscrowReleaseOut {
        try await request("POST", "auth/recovery-escrow/release", body: body)
    }
    /// OPAQUE password reset (web lib/api.ts `opaqueResetStart`/`opaqueResetFinish`): the new
    /// password is blinded here and never sent. Used by the 72-hour recovery's finish
    /// (Data/OpaqueReset.swift).
    func opaqueResetStart(_ body: OpaqueResetStartIn) async throws -> OpaqueResetStartOut {
        try await request("POST", "auth/opaque/reset/start", body: body)
    }
    func opaqueResetFinish(_ body: OpaqueResetFinishIn) async throws -> OpaqueResetOut {
        try await request("POST", "auth/opaque/reset/finish", body: body)
    }

    func requestSigninLink(_ email: String) async throws {
        try await requestVoid("POST", "auth/signin-link/request", body: SigninLinkRequest(email: email))
    }
    func exchangeSigninLink(_ body: SigninLinkExchangeRequest) async throws -> AttemptGrantOut {
        try await request("POST", "auth/signin-link/exchange", body: body)
    }

    /// Server-side sign-out of THIS device (revokes its refresh token); best-effort — the
    /// client discards its local tokens regardless (see MainViewModel.logout, the web
    /// AuthProvider.logout twin).
    func logout() async throws {
        try await requestVoid("POST", "auth/logout")
    }

    /// Mint a one-use opaque ticket for the SSE stream (keeps the access token out
    /// of the ?ticket= query string / proxy logs). Authenticated via the bearer machinery.
    func eventTicket() async throws -> SseTicket {
        try await request("POST", "events/ticket")
    }

    func twofaStatus() async throws -> TwoFAStatus {
        try await request("GET", "auth/2fa/status")
    }

    // Setup takes the current password; it writes only a pending secret.
    func twofaSetup(_ body: TwoFASetupRequest) async throws -> TwoFASetupResponse {
        try await request("POST", "auth/2fa/setup", body: body)
    }

    func twofaEnable(_ body: TwoFAEnableRequest) async throws -> TwoFAEnableResponse {
        try await request("POST", "auth/2fa/enable", body: body)
    }

    func twofaAcknowledge(_ body: TwoFARecoveryAcknowledgeRequest) async throws {
        try await requestVoid("POST", "auth/2fa/recovery/acknowledge", body: body)
    }

    func twofaDisable(_ body: TwoFACodeRequest) async throws -> TwoFADisableResponse {
        try await request("POST", "auth/2fa/disable", body: body)
    }

    func twofaVerify(_ body: TwoFAVerifyRequest) async throws -> TokenPair {
        try await request("POST", "auth/2fa/verify", body: body)
    }

    // Passkeys: list, add (begin, then the platform prompt, then complete) and remove.
    func listPasskeys() async throws -> [PasskeyOut] {
        try await request("GET", "auth/passkeys")
    }

    func passkeyRegisterBegin(_ body: PasskeyRegisterBeginRequest) async throws -> [String: JSONValue] {
        try await request("POST", "auth/passkeys/register/begin", body: body)
    }

    func passkeyRegisterComplete(_ body: PasskeyRegisterCompleteRequest) async throws -> PasskeyOut {
        try await request("POST", "auth/passkeys/register/complete", body: body)
    }

    func deletePasskey(_ id: String, _ body: PasskeyRegisterBeginRequest) async throws {
        try await requestVoid("DELETE", "auth/passkeys/\(p(id))", body: body)
    }

    // The passkey check a correct password asked for, on an account with no authenticator app.
    func passkeyFactorBegin(_ body: PasskeyFactorBeginRequest) async throws -> PasskeyFactorOptionsOut {
        try await request("POST", "auth/passkey-factor/begin", body: body)
    }

    func passkeyFactorComplete(_ body: PasskeyFactorCompleteRequest) async throws -> TokenPair {
        try await request("POST", "auth/passkey-factor/complete", body: body)
    }

    // The body proves it's you (password, or a passkey older than the reset).
    func cancelResetHold(_ body: ResetHoldCancelRequest) async throws {
        try await requestVoid("DELETE", "auth/reset-hold", body: body)
    }

    func securityActivity(limit: Int? = nil, before: String? = nil) async throws -> [SecurityActivityOut] {
        try await request("GET", "me/security-activity", query: [("limit", limit.map(String.init)), ("before", before)])
    }

    func me() async throws -> Me {
        try await request("GET", "me")
    }

    /// Replay one queued offline quick-log write verbatim (Data/Offline/ReplayWorker.swift). The
    /// path suffix is one of the queued creates ("measurements", "doses", "sleep-entries",
    /// "supplements/<id>/log", "workout-sessions", …); the Idempotency-Key header makes a re-send
    /// safe — the backend answers a replayed key with the original status and
    /// {"id": …, "idempotent_replay": true}. Returns the HTTP status code and the response's
    /// Content-Type (not a DTO — the Kotlin `Response<ResponseBody>`) so the replay worker can
    /// distinguish 2xx / 4xx / 5xx without exceptions, and tell DossierMD's JSON from an
    /// appliance's HTML page (a redirect to a 200 portal page is not a receipt). A TRANSPORT
    /// failure still throws (URLError) — and so does a refresh that could not reach DossierMD.
    func replayQuickLog(
        _ familyId: String,
        _ path: String,
        _ idempotencyKey: String,
        _ body: Data
    ) async throws -> (status: Int, contentType: String?) {
        try await replay("POST", familyId, path, idempotencyKey, body)
    }

    /// The PUT sibling for a queued per-day upsert ("journal-entries" — PUT replaces the day, so a
    /// POST replay would be a 405). Same header contract and answer as [replayQuickLog]. Twin of
    /// Android `replayQuickLogPut`.
    func replayQuickLogPut(
        _ familyId: String,
        _ path: String,
        _ idempotencyKey: String,
        _ body: Data
    ) async throws -> (status: Int, contentType: String?) {
        try await replay("PUT", familyId, path, idempotencyKey, body)
    }

    private func replay(_ method: String, _ familyId: String, _ path: String, _ key: String, _ body: Data) async throws -> (status: Int, contentType: String?) {
        let receipt = try await replayQuickLogReceipt(method, familyId, path, key, body)
        return (receipt.status, receipt.contentType)
    }

    func replayQuickLogReceipt(
        _ method: String, _ familyId: String, _ path: String, _ idempotencyKey: String, _ body: Data
    ) async throws -> (status: Int, contentType: String?, id: String?, failureBody: String?) {
        // `path` is used pre-encoded (Retrofit `encoded = true` parity) — its slash in
        // "supplements/<id>/log" must stay a path separator.
        var request = makeRequest(
            method, "families/\(p(familyId))/\(path)", query: [], bodyData: body,
            contentType: "application/json", headers: ["Idempotency-Key": idempotencyKey]
        )
        // Same owner capture as `execute`: an access token that expired while this write sat in
        // the queue is refreshed once, into the session that queued it, and the write is retried
        // once under the SAME Idempotency-Key.
        //
        // A queued capture is a person's keyed write (`OfflineReplay` runs it outside any background
        // scope), so it carries `X-Vault-Grant` like `execute` and gets the same one keyed re-send
        // on a 428. It used to go out with no grant at all, so a tno_v3 family's queue could never
        // drain. A 428 still left here means no keys on this device: the drain keeps the entry
        // (`replayAwaitsVaultKeys`). TWIN: Android `sendReplay` through AuthInterceptor.
        try refuseWhileViewingOffline(request.url)
        let rawPath = rawRequestPath(request.url)
        let origin = request.url ?? baseURL()
        func sealGrant(_ bearer: String) {
            request.setValue(VaultCustody.grantHeaderForRequest(
                rawPath: rawPath, method: method, bearerToken: bearer, baseURL: origin
            ), forHTTPHeaderField: "X-Vault-Grant")
        }
        let owner = try requestOwner()
        let login = tokens.loginGeneration()
        var activeBearer: String?
        if let owner, let access = try await requestAccess(owner) {
            activeBearer = access
            request.setValue("Bearer \(access)", forHTTPHeaderField: "Authorization")
            sealGrant(access)
        }
        var (data, response) = try await dataResponse(for: request)
        VaultCustody.cacheEpochFromHeader(
            response.value(forHTTPHeaderField: "X-Vault-Epoch"),
            dateHeader: response.value(forHTTPHeaderField: "Date"),
            baseURL: origin
        )
        if response.statusCode == 401, let owner, tokens.loginGeneration() == login {
            if let refreshed = try await bearerAfterRefresh(owner) {
                activeBearer = refreshed
                request.setValue("Bearer \(refreshed)", forHTTPHeaderField: "Authorization")
                sealGrant(refreshed)
                (data, response) = try await dataResponse(for: request)
                VaultCustody.cacheEpochFromHeader(
                    response.value(forHTTPHeaderField: "X-Vault-Epoch"),
                    dateHeader: response.value(forHTTPHeaderField: "Date"),
                    baseURL: origin
                )
            }
        }
        if let bearer = activeBearer,
           let resent = try await resendWithVaultKeys(&request, data, response, owner: owner, bearer: bearer,
                                                      rawPath: rawPath, familyId: nil, origin: origin) {
            (data, response) = resent
        }
        // Same strict acknowledgement as the typed queue adapters; no read DTO or PHI retained.
        let receipt = try? JSONDecoder().decode(CreateReceipt.self, from: data)
        return (response.statusCode, response.value(forHTTPHeaderField: "Content-Type"), receipt?.id, response.statusCode >= 400 ? String(decoding: data, as: UTF8.self) : nil)
    }

    // --- signed-in devices (sessions; Settings → Security devices list) ---

    func devices() async throws -> [DeviceOut] {
        try await request("GET", "me/devices")
    }

    func revokeDevice(_ deviceId: String) async throws {
        try await requestVoid("POST", "me/devices/\(p(deviceId))/revoke")
    }

    /// Sign out EVERYWHERE: revokes every device — including the caller — immediately.
    /// Afterwards the client must clear its local session and show login.
    func revokeAllDevices() async throws {
        try await requestVoid("POST", "me/devices/revoke-all")
    }

    // --- API keys (public developer API) ---

    func apiScopes() async throws -> [ApiScopeOut] {
        try await request("GET", "me/api-tokens/scopes")
    }

    func apiTokens() async throws -> [ApiTokenOut] {
        try await request("GET", "me/api-tokens")
    }

    func createApiToken(_ body: ApiTokenCreate) async throws -> ApiTokenOut {
        let encoded = try await encodeBody(body)
        var request = makeRequest("POST", "me/api-tokens", query: [], bodyData: encoded,
                                  contentType: "application/json", headers: [:])
        request.timeoutInterval = OfflinePolicy.formWriteDeadline
        let (data, _) = try await execute(request, keysOf: body.family_id)
        return try decodeBody(data)
    }

    func revokeApiToken(_ tokenId: String) async throws {
        try await requestVoid("DELETE", "me/api-tokens/\(p(tokenId))")
    }

    func revokeAllApiTokens() async throws {
        try await requestVoid("DELETE", "me/api-tokens")
    }

    // --- AI assistants (patient MCP connector). Method names are the Android twin's. ---

    func mcpOverview() async throws -> McpOverviewOut {
        try await request("GET", "me/mcp")
    }

    /// Sharing step-up: callers wrap it in `runSharing` (twin: Android SharingCallSitesTest).
    func createMcpToken(_ body: McpTokenCreate, idempotencyKey: String? = nil, stepUpToken: String? = nil) async throws -> McpTokenCreatedOut {
        let encoded = try await encodeBody(body)
        let request = makeRequest("POST", "me/mcp/tokens", query: [], bodyData: encoded,
                                  contentType: "application/json", headers: keyedStepUp(idempotencyKey, stepUpToken))
        let (data, _) = try await execute(request, keysOf: body.family_id)
        return try decodeBody(data)
    }

    func revokeMcpGrant(_ grantId: String) async throws {
        try await requestVoid("DELETE", "me/mcp/grants/\(p(grantId))")
    }

    func apiTokenUsage(_ tokenId: String, days: Int = 30) async throws -> ApiUsageOut {
        try await request("GET", "me/api-tokens/\(p(tokenId))/usage", query: [("days", q(days))])
    }

    func members(_ familyId: String) async throws -> [MemberDto] {
        try await request("GET", "families/\(p(familyId))/members")
    }

    func member(_ familyId: String, _ memberId: String) async throws -> MemberDto {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))")
    }

    func hereditaryRisk(_ familyId: String, _ memberId: String) async throws -> [HereditaryRiskOut] {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/hereditary-risk")
    }

    // --- physician report share links (per person) ---

    func reportLinks(_ familyId: String, _ memberId: String) async throws -> [ReportLinkOut] {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/report-links")
    }

    func createReportLink(_ familyId: String, _ memberId: String, _ body: ReportLinkCreate, stepUpToken: String? = nil) async throws -> ReportLinkOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/report-links", body: body, headers: stepUpHeaders(stepUpToken))
    }

    // A bounded, online-only review; creates nothing. Never queued or vaulted.
    func previewReport(_ familyId: String, _ memberId: String, _ body: ReportPreviewRequest) async throws -> ReportPreviewOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/report-preview", body: body)
    }

    func deleteReportLink(_ familyId: String, _ linkId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/report-links/\(p(linkId))")
    }

    // --- DIY condition hubs (app/api/hubs.py). `hubId` is a UUID or a virtual
    // `r:<record>:<n>` id — `p()` leaves ':' as is (urlPathAllowed), so it is one path segment. ---

    func hubTemplates(_ familyId: String) async throws -> [HubTemplateOut] {
        try await request("GET", "families/\(p(familyId))/hub-templates")
    }

    func memberHubs(_ familyId: String, _ memberId: String) async throws -> [HubSummaryOut] {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/hubs")
    }

    func hub(_ familyId: String, _ hubId: String) async throws -> HubOut {
        try await request("GET", "families/\(p(familyId))/hubs/\(p(hubId))")
    }

    func createHub(_ familyId: String, _ memberId: String, _ body: HubCreate, idempotencyKey: String? = nil) async throws -> HubOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/hubs", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createHub(RequestBody); preserve the encoded attempt.
    func createHub(_ familyId: String, _ memberId: String, bodyJson: String, idempotencyKey: String? = nil) async throws -> HubOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/hubs", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateHub(_ familyId: String, _ hubId: String, _ body: HubUpdate) async throws -> HubOut {
        try await request("PUT", "families/\(p(familyId))/hubs/\(p(hubId))", body: body)
    }

    func deleteHub(_ familyId: String, _ hubId: String, revert: Bool = false) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/hubs/\(p(hubId))",
                              query: [("revert", revert ? "true" : nil)])
    }

    func hideHub(_ familyId: String, _ hubId: String) async throws -> HubSummaryOut {
        try await request("POST", "families/\(p(familyId))/hubs/\(p(hubId))/hide")
    }

    func unhideHub(_ familyId: String, _ hubId: String) async throws -> HubSummaryOut {
        try await request("POST", "families/\(p(familyId))/hubs/\(p(hubId))/unhide")
    }

    func hubSeries(_ familyId: String, _ memberId: String) async throws -> [HubSeriesOut] {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/hub-series")
    }

    /// A READ that uses POST only because an unsaved tile list is too long for a query string.
    func hubData(_ familyId: String, _ memberId: String, _ body: HubDataRequest) async throws -> HubDataOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/hub-data", body: body)
    }

    func hubSharePreview(_ familyId: String, _ hubId: String) async throws -> HubSharePreviewOut {
        try await request("GET", "families/\(p(familyId))/hubs/\(p(hubId))/share-preview")
    }

    // --- daily journal (private diary; one entry per person per day; never in reports) ---

    func journalEntries(_ familyId: String, memberId: String, start: String? = nil, end: String? = nil) async throws -> [JournalEntryOut] {
        try await request(
            "GET",
            "families/\(p(familyId))/journal-entries",
            query: [("member_id", memberId), ("start", start), ("end", end)]
        )
    }

    func upsertJournalEntry(_ familyId: String, idempotencyKey: String? = nil, _ body: JournalEntryUpsert) async throws -> JournalEntryOut {
        try await request("PUT", "families/\(p(familyId))/journal-entries", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android upsertJournalEntry(RequestBody); preserve the encoded attempt.
    func upsertJournalEntry(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("PUT", "families/\(p(familyId))/journal-entries", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    /// `expectedUpdatedAt`: the revision the person has seen; another one is refused (409).
    func deleteJournalEntry(_ familyId: String, _ entryId: String, expectedUpdatedAt: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/journal-entries/\(p(entryId))",
                              query: [("expected_updated_at", expectedUpdatedAt)])
    }

    /// Author-only: open this person's journal to the family, or close it again. Sharing
    /// grants READ only.
    func setJournalVisibility(_ familyId: String, memberId: String, visibility: String)
        async throws -> JournalVisibilityOut
    {
        try await request("PATCH",
                          "families/\(p(familyId))/members/\(p(memberId))/journal-visibility",
                          body: JournalVisibilityUpdate(journal_visibility: visibility))
    }

    /// All of a person's entries, newest first, a page at a time: only UI/JournalShare.swift needs them.
    func journalPage(_ familyId: String, memberId: String, end: String, before: String?, limit: Int) async throws -> [JournalEntryOut] {
        try await request("GET", "families/\(p(familyId))/journal-entries",
                          query: [("member_id", memberId), ("end", end), ("before", before), ("limit", "\(limit)")])
    }

    func saveJournalWords(_ familyId: String, memberId: String, _ body: JournalWordsUpdate) async throws -> JournalWordsOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/journal-words", body: body)
    }

    // --- lifestyle: social history + weight goal (one lazily-created row per person) ---

    func socialHistory(_ familyId: String, _ memberId: String) async throws -> SocialHistoryOut {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/social-history")
    }

    func setSocialHistory(_ familyId: String, _ memberId: String, _ body: SocialHistoryUpdate) async throws -> SocialHistoryOut {
        try await request("PUT", "families/\(p(familyId))/members/\(p(memberId))/social-history", body: body)
    }

    func weightGoal(_ familyId: String, _ memberId: String) async throws -> WeightGoalOut? {
        try await requestOptional("GET", "families/\(p(familyId))/members/\(p(memberId))/weight-goal")
    }

    func setWeightGoal(_ familyId: String, _ memberId: String, _ body: WeightGoalUpdate) async throws -> WeightGoalOut {
        try await request("PUT", "families/\(p(familyId))/members/\(p(memberId))/weight-goal", body: body)
    }

    func deleteWeightGoal(_ familyId: String, _ memberId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/members/\(p(memberId))/weight-goal")
    }

    // --- physician report: builder feed + saved templates + email schedules ---

    func getMemberReport(_ familyId: String, _ memberId: String, sections: String? = nil, windowDays: Int? = nil, tz: String? = nil) async throws -> ReportOut {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/report",
                          query: [("sections", sections), ("window_days", q(windowDays)), ("tz", try measurementRequestBounds(tz: tz).tz)])
    }

    func listReportTemplates(_ familyId: String) async throws -> [ReportTemplateOut] {
        try await request("GET", "families/\(p(familyId))/report-templates")
    }

    func createReportTemplate(_ familyId: String, idempotencyKey: String? = nil, _ body: ReportTemplateCreate) async throws -> ReportTemplateOut {
        try await request("POST", "families/\(p(familyId))/report-templates", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createReportTemplate(RequestBody); preserve the encoded attempt.
    func createReportTemplate(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> ReportTemplateOut {
        try await request("POST", "families/\(p(familyId))/report-templates", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateReportTemplate(_ familyId: String, _ templateId: String, _ body: ReportTemplateUpdate) async throws -> ReportTemplateOut {
        try await request("PATCH", "families/\(p(familyId))/report-templates/\(p(templateId))", body: body)
    }

    func deleteReportTemplate(_ familyId: String, _ templateId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/report-templates/\(p(templateId))")
    }

    func listReportSchedules(_ familyId: String) async throws -> [ReportScheduleOut] {
        try await request("GET", "families/\(p(familyId))/report-schedules")
    }

    func createReportSchedule(_ familyId: String, idempotencyKey: String? = nil, _ body: ReportScheduleCreate, stepUpToken: String? = nil) async throws -> ReportScheduleCreated {
        try await request("POST", "families/\(p(familyId))/report-schedules", body: body, headers: keyedStepUp(idempotencyKey, stepUpToken))
    }

    // TWIN: Android createReportSchedule(RequestBody); preserve the encoded attempt.
    func createReportSchedule(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String, stepUpToken: String? = nil) async throws -> ReportScheduleCreated {
        try await request("POST", "families/\(p(familyId))/report-schedules", bodyJson: bodyJson, headers: keyedStepUp(idempotencyKey, stepUpToken))
    }

    func replaceReportSchedulePassword(_ familyId: String, _ scheduleId: String) async throws -> ReportSchedulePasswordOut {
        try await request("POST", "families/\(p(familyId))/report-schedules/\(p(scheduleId))/password")
    }

    func updateReportSchedule(_ familyId: String, _ scheduleId: String, _ body: ReportScheduleUpdate) async throws -> ReportScheduleOut {
        try await request("PATCH", "families/\(p(familyId))/report-schedules/\(p(scheduleId))", body: body)
    }

    func deleteReportSchedule(_ familyId: String, _ scheduleId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/report-schedules/\(p(scheduleId))")
    }

    func memberPhoto(_ familyId: String, _ memberId: String) async throws -> Data {
        try await requestData("GET", "families/\(p(familyId))/members/\(p(memberId))/photo")
    }

    /// Set/replace a person's profile photo (multipart image, ≤5 MB). Returns the
    /// updated member (has_photo flips true), so the avatar can refresh.
    func uploadMemberPhoto(_ familyId: String, _ memberId: String, _ file: MultipartPart) async throws -> MemberDto {
        try await multipartRequest("PUT", "families/\(p(familyId))/members/\(p(memberId))/photo", fields: [], parts: [file])
    }

    func records(_ familyId: String, memberId: String? = nil, limit: Int? = nil, offset: Int? = nil) async throws -> [RecordOut] {
        // With limit/offset the server returns most-recent-first; else insertion order.
        try await request("GET", "families/\(p(familyId))/records",
                          query: [("member_id", memberId), ("limit", q(limit)), ("offset", q(offset))])
    }

    /// One record (record detail). Offline it reads the vaulted records snapshot.
    /// Twins: web api.getRecord / Android ApiService.record.
    func record(_ familyId: String, _ recordId: String) async throws -> RecordOut {
        try await request("GET", "families/\(p(familyId))/records/\(p(recordId))")
    }

    // History pages: one page per call; read through `labPanelHistory` (Data/HistoryPage.swift).
    func labPanels(_ familyId: String, memberId: String? = nil, limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<LabPanelOut> {
        try await requestPage("families/\(p(familyId))/lab-panels",
                              query: [("member_id", memberId), ("limit", q(limit)), ("cursor", cursor)])
    }

    /// Common analytes + panel templates, to pre-fill the "Add lab panel" dialog.
    func labCatalog(_ familyId: String) async throws -> LabCatalog {
        try await request("GET", "families/\(p(familyId))/lab-catalog")
    }

    func createLabPanel(_ familyId: String, idempotencyKey: String? = nil, _ body: LabPanelCreate) async throws -> LabPanelOut {
        try await request("POST", "families/\(p(familyId))/lab-panels", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createLabPanel(RequestBody); preserve the encoded attempt.
    func createLabPanel(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> LabPanelOut {
        try await request("POST", "families/\(p(familyId))/lab-panels", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    // Correct a recorded panel. `results` REPLACES the panel's results wholesale, so the
    // editor has to send back every field of every result it loaded.
    func updateLabPanel(_ familyId: String, _ panelId: String, _ body: LabPanelUpdate) async throws -> LabPanelOut {
        try await request("PATCH", "families/\(p(familyId))/lab-panels/\(p(panelId))", body: body)
    }

    /// Levine 2018 PhenoAge from the member's recent bloodwork. **404s when it cannot be
    /// computed** (a marker missing or stale, or no birth date) rather than returning a
    /// partial number — callers treat any failure as "not available" and hide the surface.
    func biologicalAge(_ familyId: String, _ memberId: String) async throws -> PhenoAgeOut {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/biological-age")
    }

    // --- care team directory ---

    // History page — read through Data/HistoryPage.swift's collectors.
    func careProviders(_ familyId: String, memberId: String? = nil, limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<CareProviderOut> {
        try await requestPage("families/\(p(familyId))/care-providers",
                              query: [("member_id", memberId), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createCareProvider(_ familyId: String, idempotencyKey: String? = nil, _ body: CareProviderCreate) async throws -> CareProviderOut {
        try await request("POST", "families/\(p(familyId))/care-providers", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createCareProvider(RequestBody); preserve the encoded attempt.
    func createCareProvider(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CareProviderOut {
        try await request("POST", "families/\(p(familyId))/care-providers", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateCareProvider(_ familyId: String, _ providerId: String, _ body: CareProviderCreate) async throws -> CareProviderOut {
        try await request("PATCH", "families/\(p(familyId))/care-providers/\(p(providerId))", body: body)
    }

    func deleteCareProvider(_ familyId: String, _ providerId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/care-providers/\(p(providerId))")
    }

    // --- insurance policies (care admin) ---

    // History page — read through Data/HistoryPage.swift's collectors.
    func insurancePolicies(_ familyId: String, memberId: String? = nil, limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<InsurancePolicyOut> {
        try await requestPage("families/\(p(familyId))/insurance-policies",
                              query: [("member_id", memberId), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createInsurancePolicy(_ familyId: String, idempotencyKey: String? = nil, _ body: InsurancePolicyCreate) async throws -> InsurancePolicyOut {
        try await request("POST", "families/\(p(familyId))/insurance-policies", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createInsurancePolicy(RequestBody); preserve the encoded attempt.
    func createInsurancePolicy(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> InsurancePolicyOut {
        try await request("POST", "families/\(p(familyId))/insurance-policies", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateInsurancePolicy(_ familyId: String, _ policyId: String, _ body: InsurancePolicyCreate) async throws -> InsurancePolicyOut {
        try await request("PATCH", "families/\(p(familyId))/insurance-policies/\(p(policyId))", body: body)
    }

    func deleteInsurancePolicy(_ familyId: String, _ policyId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/insurance-policies/\(p(policyId))")
    }

    // --- insurance claims (care admin) ---

    // History page — read through Data/HistoryPage.swift's collectors.
    func insuranceClaims(_ familyId: String, memberId: String? = nil, policyId: String? = nil,
            limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<InsuranceClaimOut> {
        try await requestPage("families/\(p(familyId))/insurance-claims",
                              query: [("member_id", memberId), ("policy_id", policyId), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createInsuranceClaim(_ familyId: String, idempotencyKey: String? = nil, _ body: InsuranceClaimCreate) async throws -> InsuranceClaimOut {
        try await request("POST", "families/\(p(familyId))/insurance-claims", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createInsuranceClaim(RequestBody); preserve the encoded attempt.
    func createInsuranceClaim(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> InsuranceClaimOut {
        try await request("POST", "families/\(p(familyId))/insurance-claims", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateInsuranceClaim(_ familyId: String, _ claimId: String, _ body: InsuranceClaimUpdate) async throws -> InsuranceClaimOut {
        try await request("PATCH", "families/\(p(familyId))/insurance-claims/\(p(claimId))", body: body)
    }

    func deleteInsuranceClaim(_ familyId: String, _ claimId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/insurance-claims/\(p(claimId))")
    }

    // --- out-of-pocket medical expenses (care admin) ---

    // History page — read through Data/HistoryPage.swift's collectors.
    func medicalExpenses(_ familyId: String, memberId: String? = nil, policyId: String? = nil,
            limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<MedicalExpenseOut> {
        try await requestPage("families/\(p(familyId))/medical-expenses",
                              query: [("member_id", memberId), ("policy_id", policyId), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createMedicalExpense(_ familyId: String, idempotencyKey: String? = nil, _ body: MedicalExpenseCreate) async throws -> MedicalExpenseOut {
        try await request("POST", "families/\(p(familyId))/medical-expenses", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createMedicalExpense(RequestBody); preserve the encoded attempt.
    func createMedicalExpense(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> MedicalExpenseOut {
        try await request("POST", "families/\(p(familyId))/medical-expenses", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateMedicalExpense(_ familyId: String, _ expenseId: String, _ body: MedicalExpenseUpdate) async throws -> MedicalExpenseOut {
        try await request("PATCH", "families/\(p(familyId))/medical-expenses/\(p(expenseId))", body: body)
    }

    func deleteMedicalExpense(_ familyId: String, _ expenseId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/medical-expenses/\(p(expenseId))")
    }

    // --- structured genetics (variant records) ---

    // History page — read through Data/HistoryPage.swift's collectors.
    func geneticVariants(_ familyId: String, memberId: String? = nil, limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<GeneticVariantOut> {
        try await requestPage("families/\(p(familyId))/genetic-variants",
                              query: [("member_id", memberId), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createGeneticVariant(_ familyId: String, idempotencyKey: String? = nil, _ body: GeneticVariantCreate) async throws -> GeneticVariantOut {
        try await request("POST", "families/\(p(familyId))/genetic-variants", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createGeneticVariant(RequestBody); preserve the encoded attempt.
    func createGeneticVariant(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> GeneticVariantOut {
        try await request("POST", "families/\(p(familyId))/genetic-variants", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateGeneticVariant(_ familyId: String, _ variantId: String, _ body: GeneticVariantCreate) async throws -> GeneticVariantOut {
        try await request("PATCH", "families/\(p(familyId))/genetic-variants/\(p(variantId))", body: body)
    }

    func deleteGeneticVariant(_ familyId: String, _ variantId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/genetic-variants/\(p(variantId))")
    }

    // --- treatment cycles (chemo / biologics / infusions) ---

    func treatmentCycles(_ familyId: String, memberId: String? = nil) async throws -> [TreatmentCycleOut] {
        try await request("GET", "families/\(p(familyId))/treatment-cycles", query: [("member_id", memberId)])
    }

    func createTreatmentCycle(_ familyId: String, idempotencyKey: String? = nil, _ body: TreatmentCycleCreate) async throws -> TreatmentCycleOut {
        try await request("POST", "families/\(p(familyId))/treatment-cycles", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createTreatmentCycle(RequestBody); preserve the encoded attempt.
    func createTreatmentCycle(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> TreatmentCycleOut {
        try await request("POST", "families/\(p(familyId))/treatment-cycles", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateTreatmentCycle(_ familyId: String, _ cycleId: String, _ body: TreatmentCycleCreate) async throws -> TreatmentCycleOut {
        try await request("PATCH", "families/\(p(familyId))/treatment-cycles/\(p(cycleId))", body: body)
    }

    func setTreatmentStatus(_ familyId: String, _ cycleId: String, _ body: TreatmentStatusUpdate) async throws -> TreatmentCycleOut {
        try await request("PATCH", "families/\(p(familyId))/treatment-cycles/\(p(cycleId))", body: body)
    }

    func deleteTreatmentCycle(_ familyId: String, _ cycleId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/treatment-cycles/\(p(cycleId))")
    }

    // Infusion reminders are armed/disarmed SERVER-side: the anchor maths (which cycle is
    // next), the one-series-per-cycle rule and the cancel-on-stop rule live in the backend so
    // the three clients can't drift on when a chemo patient is told to turn up. This client
    // used to compose the POST /events body itself.
    func armTreatmentReminders(_ familyId: String, _ cycleId: String) async throws -> TreatmentCycleOut {
        try await request("POST", "families/\(p(familyId))/treatment-cycles/\(p(cycleId))/reminders")
    }

    func disarmTreatmentReminders(_ familyId: String, _ cycleId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/treatment-cycles/\(p(cycleId))/reminders")
    }

    // --- newborn care log ---

    // History page — read through `newbornLogHistory` (Data/HistoryPage.swift).
    func newbornLogs(_ familyId: String, memberId: String? = nil, start: String? = nil, end: String? = nil,
                     limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<NewbornLogOut> {
        try await requestPage("families/\(p(familyId))/newborn-logs",
                              query: [("member_id", memberId), ("start", start), ("end", end), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createNewbornLog(_ familyId: String, idempotencyKey: String? = nil, _ body: NewbornLogCreate) async throws -> NewbornLogOut {
        try await request("POST", "families/\(p(familyId))/newborn-logs", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createNewbornLog(RequestBody); preserve the encoded attempt.
    func createNewbornLog(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/newborn-logs", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateNewbornLog(_ familyId: String, _ logId: String, _ body: NewbornLogUpdate) async throws -> NewbornLogOut {
        try await request("PATCH", "families/\(p(familyId))/newborn-logs/\(p(logId))", body: body)
    }

    func deleteNewbornLog(_ familyId: String, _ logId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/newborn-logs/\(p(logId))")
    }

    // --- data quality (Tier-0 only) ---

    func dataQuality(_ familyId: String) async throws -> DataQualityOut {
        try await request("GET", "families/\(p(familyId))/data-quality")
    }

    // --- episode / flare diary ---

    /// `start`/`end` are optional ISO datetimes; the history is paged — read through
    /// `episodeHistory` (Data/HistoryPage.swift).
    func episodes(
        _ familyId: String,
        memberId: String? = nil,
        start: String? = nil,
        end: String? = nil,
        limit: Int = historyPageLimit, cursor: String? = nil
    ) async throws -> HistoryPage<EpisodeOut> {
        try await requestPage(
            "families/\(p(familyId))/episodes",
            query: [("member_id", memberId), ("start", start), ("end", end), ("limit", q(limit)), ("cursor", cursor)]
        )
    }

    func createEpisode(_ familyId: String, idempotencyKey: String? = nil, _ body: EpisodeCreate) async throws -> EpisodeOut {
        try await request("POST", "families/\(p(familyId))/episodes", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createEpisode(RequestBody); preserve the encoded attempt.
    func createEpisode(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/episodes", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateEpisode(_ familyId: String, _ episodeId: String, _ body: EpisodeUpdate) async throws -> EpisodeOut {
        try await request("PATCH", "families/\(p(familyId))/episodes/\(p(episodeId))", body: body)
    }

    func deleteEpisode(_ familyId: String, _ episodeId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/episodes/\(p(episodeId))")
    }

    func deleteLabPanel(_ familyId: String, _ panelId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/lab-panels/\(p(panelId))")
    }

    /// One analyte's values over time (across panels), for the trend chart.
    /// Pages go to OLDER results, each ascending within the page — read through `analyteTrendHistory`.
    func analyteTrend(_ familyId: String, memberId: String, analyte: String,
                      limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<LabTrendPoint> {
        try await requestPage("families/\(p(familyId))/lab-results",
                              query: [("member_id", memberId), ("analyte", analyte), ("limit", q(limit)), ("cursor", cursor)])
    }

    func documents(
        _ familyId: String,
        memberId: String? = nil,
        documentType: String? = nil,
        year: Int? = nil,
        ungrouped: Bool? = nil,
        sort: String? = nil,
        sortBy: String? = nil, // "document_date" | "uploaded"
        limit: Int? = nil, offset: Int? = nil
    ) async throws -> [DocumentOut] {
        try await request("GET", "families/\(p(familyId))/documents", query: [
            ("member_id", memberId), ("document_type", documentType), ("year", q(year)),
            ("ungrouped", q(ungrouped)), ("sort", sort), ("sort_by", sortBy), ("limit", q(limit)), ("offset", q(offset)),
        ])
    }

    func updateDocument(_ familyId: String, _ documentId: String, _ body: DocumentUpdate) async throws -> DocumentOut {
        try await request("PATCH", "families/\(p(familyId))/documents/\(p(documentId))", body: body)
    }

    func collections(_ familyId: String, memberId: String? = nil) async throws -> [CollectionOut] {
        try await request("GET", "families/\(p(familyId))/collections", query: [("member_id", memberId)])
    }

    func collection(_ familyId: String, _ collectionId: String) async throws -> CollectionDetailOut {
        try await request("GET", "families/\(p(familyId))/collections/\(p(collectionId))")
    }

    func document(_ familyId: String, _ documentId: String) async throws -> DocumentOut {
        try await request("GET", "families/\(p(familyId))/documents/\(p(documentId))")
    }

    func documentContent(_ familyId: String, _ documentId: String) async throws -> Data {
        try await requestData("GET", "families/\(p(familyId))/documents/\(p(documentId))/content")
    }

    /// The bytes a share link may carry: a photo without its location and camera details.
    func documentContentForSharing(_ familyId: String, _ documentId: String) async throws -> Data {
        try await requestData("GET", "families/\(p(familyId))/documents/\(p(documentId))/content",
                              query: [("for_sharing", "true")], timeout: OfflinePolicy.longRequestDeadline)
    }

    func uploadDocument(
        _ familyId: String,
        _ memberId: String,
        _ documentType: String,
        _ documentDate: String?,
        _ password: String?,
        displayName: String? = nil,
        idempotencyKey: String? = nil,
        _ file: MultipartPart
    ) async throws -> [DocumentOut] {
        // `display_name` is an optional friendly name; the server applies it to a single document.
        try await multipartRequest("POST", "families/\(p(familyId))/documents", fields: [
            ("member_id", memberId), ("document_type", documentType),
            ("document_date", documentDate), ("password", password),
            ("display_name", displayName),
        ], parts: [file], headers: idempotency(idempotencyKey))
    }

    /// Upload a folder/zip of files as one collection ("study"). Many file parts OR
    /// a single .zip (unpacked server-side into the same collection).
    func uploadCollection(
        _ familyId: String,
        _ memberId: String,
        _ name: String,
        _ documentType: String,
        _ collectionDate: String?,
        idempotencyKey: String? = nil,
        _ files: [MultipartPart]
    ) async throws -> CollectionDetailOut {
        // A retried study after a lost answer replays the stored collection.
        try await multipartRequest("POST", "families/\(p(familyId))/collections", fields: [
            ("member_id", memberId), ("name", name),
            ("document_type", documentType), ("collection_date", collectionDate),
        ], parts: files, headers: idempotency(idempotencyKey))
    }

    func measurements(
        _ familyId: String,
        memberId: String? = nil,
        metricType: String? = nil,
        // One custom series (metricType "other"), so `limit` means the newest N of THAT series
        // rather than of every custom series the person logs.
        customMetric: String? = nil,
        // Optional time window (ISO datetimes) — e.g. one day at full resolution.
        // NB: with no start/end/limit the server now DEFAULTS to the last 90 days; pass an
        // explicit far-past `start` (e.g. "1900-01-01T00:00:00Z") for an all-time series.
        start: String? = nil,
        end: String? = nil,
        // Cap DB rows to the most-recent N; compose with `offset` for newest-first paging.
        limit: Int? = nil,
        offset: Int? = nil,
        // Decimate each metric series to ~this many points so long histories scale; nil =
        // full resolution. MIN/MAX decimation: every bucket emits both its lowest and its
        // highest reading, so no excursion is ever dropped (consecutive points can be a
        // local min then a local max, and the count can reach `maxPoints`).
        maxPoints: Int? = nil,
        tz: String? = nil
    ) async throws -> [MeasurementOut] {
        let window = try measurementRequestBounds(start: start, end: end, tz: tz)
        return try await request("GET", "families/\(p(familyId))/measurements", query: [
            ("member_id", memberId), ("metric_type", metricType), ("custom_metric", customMetric),
            ("start", window.start), ("end", window.end), ("tz", window.tz),
            ("limit", q(limit)), ("offset", q(offset)), ("max_points", q(maxPoints)),
        ])
    }

    /// One person's series over the last 90 days without reading a dense one in full: every reading
    /// when there are at most 1,000, else each series' first and newest ones.
    func measurementIndex(_ familyId: String, memberId: String) async throws -> MeasurementIndexOut {
        try await request("GET", "families/\(p(familyId))/measurements/index", query: [("member_id", memberId)])
    }

    /// Rollup aggregates — one point per bucket per series, no raw-row decrypt (wide chart
    /// windows). `grain` is "day" or "hour" (an hour grain lets a 90-day chart render at
    /// bucket resolution with the exact per-bucket extremes). Answers an ENVELOPE: the buckets
    /// plus the unit's rollup `coverage`, which the caller MUST honour (see UI/Rollup.swift
    /// `canRenderBuckets`). Defaults to the last 5 years when start and end are both omitted;
    /// 422 when the span exceeds ~10 years.
    func measurementsDaily(
        _ familyId: String,
        memberId: String? = nil,
        metricType: String? = nil,
        customMetric: String? = nil,
        grain: String? = nil,
        start: String? = nil,
        end: String? = nil,
        limit: Int? = nil
    ) async throws -> MeasurementDailyResponse {
        try await request("GET", "families/\(p(familyId))/measurements/daily", query: [
            ("member_id", memberId), ("metric_type", metricType),
            ("custom_metric", customMetric), ("grain", grain),
            ("start", start), ("end", end), ("limit", q(limit)),
        ])
    }

    /// Exact per-series statistics over a window — NEVER decimated (it reads every reading in
    /// start..end), so its `n` is the true count behind a max_points-sampled raw chart.
    /// The client reads only `n` (see SeriesSummaryOut). OfflineFallbackApi inherits this
    /// un-vaulted, so offline it simply throws. Twin: Android ApiService.measurementsSummary.
    func measurementsSummary(
        _ familyId: String,
        memberId: String? = nil,
        metricType: String? = nil,
        customMetric: String? = nil,
        start: String? = nil,
        end: String? = nil,
        bands: String? = nil,
        threshold_unit: String? = nil,
        tz: String? = nil,
        // Both options belong to every request and cache identity. Twin: Android histBins/agpSlots.
        histBins: Int = 12,
        agpSlots: Int = 0
    ) async throws -> [SeriesSummaryOut] {
        let window = try measurementRequestBounds(start: start, end: end, tz: tz)
        return try await request("GET", "families/\(p(familyId))/measurements/summary", query: [
            ("member_id", memberId), ("metric_type", metricType),
            ("custom_metric", customMetric), ("start", window.start), ("end", window.end), ("tz", window.tz),
            ("bands", bands), ("threshold_unit", threshold_unit),
            ("hist_bins", String(histBins)), ("agp_slots", String(agpSlots)),
        ])
    }

    /// Delete all of a member's readings from one source (e.g. "health_app") — for a clean
    /// re-import after the de-duplicated sync fix. `sourceId` scopes the wipe to ONE
    /// registered source so a re-import never also deletes FILE imports.
    func deleteMeasurementsBySource(_ familyId: String, memberId: String, source: String, sourceId: String? = nil) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/measurements", query: [
            ("member_id", memberId), ("source", source), ("source_id", sourceId),
        ])
    }

    func healthSources(_ familyId: String, memberId: String? = nil) async throws -> [HealthSourceOut] {
        try await request("GET", "families/\(p(familyId))/health-sources", query: [("member_id", memberId)])
    }

    func registerHealthSource(_ familyId: String, _ body: HealthSourceCreate) async throws -> HealthSourceOut {
        try await request("POST", "families/\(p(familyId))/health-sources", body: body)
    }

    func deleteHealthSource(_ familyId: String, _ sourceId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/health-sources/\(p(sourceId))")
    }

    /// Both batch calls wait `longRequestDeadline`: the server answers only after it has encrypted
    /// and committed up to 2,000 readings. Twin: Android `LongDownloadTimeoutInterceptor`.
    func batch(_ familyId: String, _ body: MeasurementBatch) async throws -> [MeasurementOut] {
        try await request("POST", "families/\(p(familyId))/measurements/batch", body: body,
                          headers: [Self.backgroundWriteHeader: "1"], timeout: OfflinePolicy.longRequestDeadline)
    }

    /// The phone sync's batch: same route, counted receipt (with cloud precedence).
    func measurementReference() async throws -> MeasurementReferenceOut {
        try await request("GET", "measurement-reference")
    }

    /// `keyless` marks it a write that carries no family keys; false sends an ordinary write, for
    /// rows only the keys can replace (`needsVaultKeysToReplace`).
    func batchDevice(_ familyId: String, _ body: MeasurementBatch, reportRejections: Bool = false,
                     keyless: Bool = true) async throws -> MeasurementBatchOut {
        try await request("POST", "families/\(p(familyId))/measurements/batch",
                          query: [("report_skipped_cloud", "true"), ("report_rejections", String(reportRejections))],
                          body: body, headers: [Self.backgroundWriteHeader: keyless ? "1" : "0"],
                          timeout: OfflinePolicy.longRequestDeadline)
    }

    func importMeasurements(_ familyId: String, _ memberId: String, _ fmt: String, _ file: MultipartPart) async throws -> MeasurementImportResult {
        try await multipartRequest("POST", "families/\(p(familyId))/measurements/import",
                                   fields: [("member_id", memberId), ("fmt", fmt)], parts: [file])
    }

    /// Two-phase file import, phase 1: parse + stage. Writes NO measurements. `format` nil
    /// lets the server sniff the file (there is deliberately no client-side detection twin).
    func previewMeasurementImport(_ familyId: String, _ memberId: String, _ format: String?, _ file: MultipartPart) async throws -> ImportPreviewOut {
        try await multipartRequest("POST", "families/\(p(familyId))/measurements/import/preview",
                                   fields: [("member_id", memberId), ("format", format)], parts: [file])
    }

    /// Phase 2: write the staged samples. No body — the run id IS the request.
    /// 409 = already committed, 410 = the staged run expired (re-upload).
    func commitMeasurementImport(_ familyId: String, _ runId: String) async throws -> ImportRunOut {
        try await request("POST", "families/\(p(familyId))/measurements/import/\(p(runId))/commit")
    }

    /// Import history, newest first. Never includes `pending` staging rows.
    func listImportRuns(_ familyId: String, memberId: String? = nil, limit: Int? = nil) async throws -> ImportRunListOut {
        try await request("GET", "families/\(p(familyId))/import-runs", query: [
            ("member_id", memberId), ("limit", limit.map { String($0) }),
        ])
    }

    func events(
        _ familyId: String,
        memberId: String? = nil,
        // Optional window (dates). With none, the server defaults to scheduled_for >= today-366d
        // (all future events always included). Month-grid views pass the visible window.
        start: String? = nil,
        end: String? = nil,
        limit: Int? = nil
    ) async throws -> [EventOut] {
        try await request("GET", "families/\(p(familyId))/events", query: [
            ("member_id", memberId), ("start", start), ("end", end), ("limit", q(limit)),
            // The zone a reminder's time is read in when neither it nor the account names one.
            ("viewer_tz", displayZone().identifier),
        ])
    }

    func notifications(_ familyId: String) async throws -> [NotificationOut] {
        try await request("GET", "families/\(p(familyId))/notifications")
    }

    func caregiverOverview(_ familyId: String) async throws -> CaregiverOverviewOut {
        try await request("GET", "families/\(p(familyId))/caregiver/overview")
    }

    func relationships(_ familyId: String) async throws -> [RelationshipOut] {
        try await request("GET", "families/\(p(familyId))/relationships")
    }

    func createMember(_ familyId: String, idempotencyKey: String? = nil, _ body: FamilyMemberCreate) async throws -> MemberDto {
        try await request("POST", "families/\(p(familyId))/members", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createMember(RequestBody); preserve the encoded attempt.
    func createMember(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> MemberDto {
        try await request("POST", "families/\(p(familyId))/members", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateMemberAbout(_ familyId: String, _ memberId: String, _ body: MemberAboutUpdate) async throws -> MemberDto {
        try await request("PATCH", "families/\(p(familyId))/members/\(p(memberId))", body: body)
    }

    // Only the name: a Settings rename renames the self person in each family (UI/SelfRename.swift).
    func renameMember(_ familyId: String, _ memberId: String, name: String) async throws -> MemberDto {
        let data = try JSONSerialization.data(withJSONObject: ["display_name": name])
        return try await request("PATCH", "families/\(p(familyId))/members/\(p(memberId))",
                                 bodyJson: String(decoding: data, as: UTF8.self))
    }

    func updateMemberProfile(_ familyId: String, _ memberId: String, _ body: FamilyMemberCreate,
                             previousBirthDate: String?) async throws -> MemberDto {
        try await request("PATCH", "families/\(p(familyId))/members/\(p(memberId))",
                          body: MemberProfileUpdateBody(member: body, previousBirthDate: previousBirthDate))
    }

    // Re-auth rides in a JSON body on the DELETE. Never queued offline.
    func deleteMember(_ familyId: String, _ memberId: String, _ body: MemberDeleteRequest) async throws -> ErasureAcceptedOut? {
        try await requestOptional("DELETE", "families/\(p(familyId))/members/\(p(memberId))", body: body)
    }

    func createRelationship(_ familyId: String, idempotencyKey: String? = nil, _ body: RelationshipCreate) async throws -> RelationshipOut {
        try await request("POST", "families/\(p(familyId))/relationships", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createRelationship(RequestBody); preserve the encoded attempt.
    func createRelationship(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> RelationshipOut {
        try await request("POST", "families/\(p(familyId))/relationships", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteRelationship(_ familyId: String, _ relationshipId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/relationships/\(p(relationshipId))")
    }

    func tree(_ familyId: String, rootMemberId: String? = nil) async throws -> TreeResponse {
        try await request("GET", "families/\(p(familyId))/tree", query: [("root_member_id", rootMemberId)])
    }

    func connectedTree(_ familyId: String, maxDegree: Int? = nil, maxUnits: Int? = nil) async throws -> ConnectedTreeResponse {
        try await request("GET", "families/\(p(familyId))/tree/connected",
                          query: [("max_degree", q(maxDegree)), ("max_units", q(maxUnits))])
    }

    // The family-history SUBJECT is explicit (wire `root_member_id`); nil = the caller.
    // Twin: Android `familyHistory(familyId, rootMemberId)`, web `api.familyHistory(familyId, rootMemberId)`.
    func familyHistory(_ familyId: String, rootMemberId: String? = nil) async throws -> FamilyHistoryResponse {
        try await request("GET", "families/\(p(familyId))/family-history", query: [("root_member_id", rootMemberId)])
    }

    // Connections live under /units/ (not /families/).

    func connectionCodeStatus(_ familyId: String) async throws -> ConnectionCodeStatus {
        try await request("GET", "units/\(p(familyId))/connection-code")
    }

    func createConnectionCode(_ familyId: String, stepUpToken: String? = nil) async throws -> ConnectionCodeIssued {
        try await request("POST", "units/\(p(familyId))/connection-code", headers: stepUpHeaders(stepUpToken))
    }

    func deleteConnectionCode(_ familyId: String) async throws {
        try await requestVoid("DELETE", "units/\(p(familyId))/connection-code")
    }

    func connections(_ familyId: String) async throws -> [ConnectionOut] {
        try await request("GET", "units/\(p(familyId))/connections")
    }

    func requestConnection(_ familyId: String, _ body: ConnectionCreate, stepUpToken: String? = nil) async throws -> ConnectionOut {
        try await request("POST", "units/\(p(familyId))/connections", body: body, headers: stepUpHeaders(stepUpToken))
    }

    func acceptConnection(_ connectionId: String, stepUpToken: String? = nil) async throws -> ConnectionOut {
        try await request("POST", "connections/\(p(connectionId))/accept", headers: stepUpHeaders(stepUpToken))
    }

    func rejectConnection(_ connectionId: String) async throws -> ConnectionOut {
        try await request("POST", "connections/\(p(connectionId))/reject")
    }

    /// Ends the connection for [familyId]. [expectedStatus] is the status the person saw: anything else by
    /// then is a 409 `connection_changed` and nothing ends. 'preserve' copies the other family's people
    /// into your tree as managed members first; 'remove' severs cleanly. revoke_shares, in either mode,
    /// also ends their access to the records you shared with them.
    func revokeConnection(_ connectionId: String, familyId: String, expectedStatus: String,
                          mode: String = "remove", revokeShares: Bool = false) async throws -> ConnectionRevokeOut {
        try await request("POST", "connections/\(p(connectionId))/revoke",
                          query: [("family_id", familyId), ("expected_status", expectedStatus),
                                  ("mode", mode), ("revoke_shares", q(revokeShares))])
    }

    // Member-linking across an accepted connection.

    func connectionLinks(_ connectionId: String) async throws -> [MemberLinkOut] {
        try await request("GET", "connections/\(p(connectionId))/links")
    }

    func candidateMembers(_ connectionId: String) async throws -> [LinkCandidateOut] {
        try await request("GET", "connections/\(p(connectionId))/candidate-members")
    }

    func proposeLink(_ connectionId: String, _ body: MemberLinkPropose) async throws -> MemberLinkOut {
        try await request("POST", "connections/\(p(connectionId))/links", body: body)
    }

    func confirmLink(_ linkId: String, _ body: MemberLinkConfirm) async throws -> MemberLinkOut {
        try await request("POST", "links/\(p(linkId))/confirm", body: body)
    }

    func removeLink(_ linkId: String) async throws -> MemberLinkOut {
        try await request("POST", "links/\(p(linkId))/remove")
    }

    // --- break-glass emergency access ---
    // Owner side (/families/{fid}/…): manage standing grants + veto incoming requests.

    func breakGlassGrants(_ familyId: String) async throws -> [BreakGlassGrantOut] {
        try await request("GET", "families/\(p(familyId))/break-glass-grants")
    }

    func createBreakGlassGrant(_ familyId: String, _ body: BreakGlassGrantCreate, stepUpToken: String? = nil) async throws -> BreakGlassGrantOut {
        try await request("POST", "families/\(p(familyId))/break-glass-grants", body: body, headers: stepUpHeaders(stepUpToken))
    }

    func updateBreakGlassGrant(_ familyId: String, _ grantId: String, _ body: BreakGlassGrantUpdate, stepUpToken: String? = nil) async throws -> BreakGlassGrantOut {
        try await request("PATCH", "families/\(p(familyId))/break-glass-grants/\(p(grantId))", body: body, headers: stepUpHeaders(stepUpToken))
    }

    func deleteBreakGlassGrant(_ familyId: String, _ grantId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/break-glass-grants/\(p(grantId))")
    }

    func breakGlassRequests(_ familyId: String) async throws -> [BreakGlassRequestOut] {
        try await request("GET", "families/\(p(familyId))/break-glass-requests")
    }

    func vetoBreakGlassRequest(_ familyId: String, _ requestId: String) async throws -> BreakGlassRequestOut {
        try await request("POST", "families/\(p(familyId))/break-glass-requests/\(p(requestId))/veto")
    }

    // Grantee side (/connections/{cid}/…): see what you may request, invoke it, poll the released link.
    // `family_id` is the family whose screen this is: one person can belong to both sides.

    func availableBreakGlass(_ connectionId: String, familyId: String) async throws -> [BreakGlassGrantOut] {
        try await request("GET", "connections/\(p(connectionId))/break-glass-grants", query: [("family_id", familyId)])
    }

    func breakGlassOutgoing(_ connectionId: String, familyId: String) async throws -> [BreakGlassRequestOut] {
        try await request("GET", "connections/\(p(connectionId))/break-glass", query: [("family_id", familyId)])
    }

    func requestBreakGlass(_ connectionId: String, familyId: String, _ body: BreakGlassRequestCreate) async throws -> BreakGlassRequestOut {
        try await request("POST", "connections/\(p(connectionId))/break-glass", query: [("family_id", familyId)], body: body)
    }

    /// Replace a lost one-time link: same scope and expiry, and the old link stops working.
    func reissueBreakGlass(_ connectionId: String, familyId: String, _ requestId: String, stepUpToken: String? = nil) async throws -> BreakGlassRequestOut {
        try await request("POST", "connections/\(p(connectionId))/break-glass/\(p(requestId))/reissue", query: [("family_id", familyId)], headers: stepUpHeaders(stepUpToken))
    }

    // Account / password.

    /// The pair the server minted for THIS session; the caller must save it.
    /// The change bumps `token_version`, revoking every token the phone holds: kept, the old pair's
    /// next 401 refreshed into a JSON refusal, and that rejection signs the user out and wipes the
    /// offline vault and the unsent queue. Deliberately not `@discardableResult` — dropping the
    /// pair IS that bug. A server that predates the pair answers 204 after the password has
    /// changed: that throws `PasswordChangedWithoutTokens`. Any other 2xx that is not the pair
    /// throws `DecodingError`, and it is NOT a change: a reverse-proxy auth gate's 200 sign-in
    /// page is one, and the POST never reached DossierMD.
    func changePassword(_ body: ChangePasswordRequest) async throws -> TokenPair {
        let encoded = try await encodeBody(body)
        let (data, response) = try await execute(makeRequest("POST", "auth/change-password", query: [], bodyData: encoded, contentType: "application/json", headers: [:]))
        if response.statusCode == 204 { throw PasswordChangedWithoutTokens() }
        return try decodeBody(data)
    }

    func changeEmail(_ body: ChangeEmailRequest) async throws -> ChangeEmailStartOut? {
        let encoded = try await encodeBody(body)
        let (data, response) = try await execute(makeRequest("POST", "auth/change-email", query: [], bodyData: encoded, contentType: "application/json", headers: [:]))
        if response.statusCode == 204 { return nil }
        let out: ChangeEmailStartOut = try decodeBody(data)
        return out
    }

    func startEmailVerify() async throws -> VerificationSentOut {
        try await request("POST", "auth/email/verify")
    }

    func confirmEmail(_ body: ConfirmEmailRequest) async throws {
        try await requestVoid("POST", "auth/email/confirm", body: body)
    }

    func resendEmailCode() async throws -> VerificationSentOut {
        try await request("POST", "auth/email/resend")
    }

    func requestReset(_ body: RequestResetRequest) async throws {
        try await requestVoid("POST", "auth/request-reset", body: body)
    }

    // In-app feedback (→ operator console) + help-article helpfulness votes.

    func submitFeedback(_ body: FeedbackCreate) async throws {
        try await requestVoid("POST", "feedback", body: body)
    }

    func voteHelpArticle(_ body: HelpVoteCreate) async throws {
        try await requestVoid("POST", "help-votes", body: body)
    }

    // --- support tickets (→ operator console; user-scoped, not family-scoped) ---

    func supportTickets() async throws -> [SupportTicketOut] {
        try await request("GET", "support/tickets")
    }

    func createSupportTicket(_ body: SupportTicketCreate) async throws -> SupportTicketOut {
        try await request("POST", "support/tickets", body: body)
    }

    func supportTicket(_ ticketId: String) async throws -> SupportTicketDetailOut {
        try await request("GET", "support/tickets/\(p(ticketId))")
    }

    func replySupportTicket(_ ticketId: String, _ body: SupportMessageCreate) async throws -> SupportMessageOut {
        try await request("POST", "support/tickets/\(p(ticketId))/messages", body: body)
    }

    func closeSupportTicket(_ ticketId: String) async throws -> SupportTicketOut {
        try await request("POST", "support/tickets/\(p(ticketId))/close")
    }

    // --- email in: forwarding address + trusted senders (user-scoped) and the Inbox ---
    // Every route 404s when the `email_in` feature is off for this deployment.

    func inboundAddress() async throws -> InboundAddressOut {
        try await request("GET", "me/inbound-address")
    }

    func updateInboundAddress(_ body: InboundAddressAction) async throws -> InboundAddressOut {
        try await request("POST", "me/inbound-address", body: body)
    }

    func trustedSenders() async throws -> [TrustedSenderOut] {
        try await request("GET", "me/trusted-senders")
    }

    func addTrustedSender(_ body: TrustedSenderCreate) async throws -> TrustedSenderOut {
        try await request("POST", "me/trusted-senders", body: body)
    }

    func removeTrustedSender(_ senderId: String) async throws {
        try await requestVoid("DELETE", "me/trusted-senders/\(p(senderId))")
    }

    func inbox(_ familyId: String) async throws -> [InboxItemOut] {
        try await request("GET", "families/\(p(familyId))/inbox")
    }

    func inboxCounts(_ familyId: String) async throws -> InboxCountsOut {
        try await request("GET", "families/\(p(familyId))/inbox/counts")
    }

    func inboxItem(_ familyId: String, _ itemId: String) async throws -> InboxItemDetailOut {
        try await request("GET", "families/\(p(familyId))/inbox/\(p(itemId))")
    }

    struct InboxPartDownload: Sendable {
        let bytes: Data
        let contentType: String?
    }

    /// Preserve the server-validated MIME, like Android's ResponseBody; never trust email metadata.
    func inboxPart(_ familyId: String, _ itemId: String, _ partId: String) async throws -> InboxPartDownload {
        var request = makeRequest("GET", "families/\(p(familyId))/inbox/\(p(itemId))/parts/\(p(partId))",
                                  query: [], bodyData: nil, contentType: nil, headers: [:])
        // TWIN: Android Network.kt Inbox scan routes ↔ web api.ts LONG_REQUEST_TIMEOUT_MS.
        request.timeoutInterval = OfflinePolicy.longRequestDeadline
        let (bytes, response) = try await execute(request)
        return InboxPartDownload(bytes: bytes, contentType: response.value(forHTTPHeaderField: "Content-Type"))
    }

    func acceptInboxItem(_ familyId: String, _ itemId: String, _ body: InboxAcceptRequest) async throws -> InboxItemOut {
        try await request("POST", "families/\(p(familyId))/inbox/\(p(itemId))/accept", body: body)
    }

    func discardInboxItem(_ familyId: String, _ itemId: String) async throws {
        try await requestVoid("POST", "families/\(p(familyId))/inbox/\(p(itemId))/discard")
    }

    func retryInboxItem(_ familyId: String, _ itemId: String) async throws -> InboxItemOut {
        try await request("POST", "families/\(p(familyId))/inbox/\(p(itemId))/retry")
    }

    func fileInboxItem(_ familyId: String, _ itemId: String, _ body: InboxFileRequest) async throws -> InboxFileResult {
        let encoded = try encoder.encode(body)
        var request = makeRequest("POST", "families/\(p(familyId))/inbox/\(p(itemId))/file",
                                  query: [], bodyData: encoded, contentType: "application/json", headers: [:])
        request.timeoutInterval = OfflinePolicy.longRequestDeadline
        let (data, _) = try await execute(request)
        return try decodeBody(data)
    }

    /// Deactivate the account; choose to revoke or keep what was shared with relatives.
    func closeAccount(_ body: CloseAccountRequest) async throws -> CloseAccountResponse {
        // execute's 200..<300 success range includes async erasure's 202 Accepted.
        try await request("POST", "auth/close-account", body: body)
    }

    func closeAccountPreview() async throws -> ClosePreviewOut {
        try await request("GET", "auth/close-account/preview")
    }

    func leaveFamily(_ familyId: String, _ body: LeaveFamilyRequest) async throws -> LeaveFamilyOut {
        try await request("POST", "families/\(p(familyId))/leave", body: body)
    }

    // Whole-family erasure (crypto-shred). Owner-only, immediate and irreversible.

    /// Tier-0 counts of what an erase would destroy — owner only.
    func familyErasePreview(_ familyId: String) async throws -> FamilyErasePreviewOut {
        try await request("GET", "families/\(p(familyId))/erase-preview")
    }

    /// Cut access immediately and queue irreversible erasure — owner only (202 Accepted).
    func eraseFamily(_ familyId: String, _ body: FamilyEraseRequest) async throws -> FamilyEraseOut {
        try await request("POST", "families/\(p(familyId))/erase", body: body)
    }

    /// The authenticated requester can follow deletion after the family's access was cut.
    func erasureRequest(_ id: String) async throws -> ErasureRequestOut {
        try await request("GET", "erasure-requests/\(p(id))")
    }

    func auditLog(
        _ familyId: String,
        limit: Int = 100,
        cursor: String? = nil,
        action: String? = nil,
        actor: String? = nil, // "people" | "system"
        q query: String? = nil, // substring on action/resource/reason
        start: String? = nil, // ISO datetime, >=
        end: String? = nil, // ISO datetime, <=
        view: String? = nil // "all" | "recent_changes"; omitted = all
    ) async throws -> HistoryPage<AuditEntryOut> {
        try await requestPage("families/\(p(familyId))/audit", query: [
            ("limit", q(limit)), ("cursor", cursor), ("action", action), ("actor", actor),
            ("q", query), ("start", start), ("end", end), ("view", view),
        ])
    }

    func usage(_ familyId: String) async throws -> UsageOut {
        try await request("GET", "families/\(p(familyId))/usage")
    }

    // Billing growth surfaces — read-only status + referral share + promo checklist.
    // App Store posture (mirrors the Android Google Play posture, stricter — see
    // ios/PORTING.md): NO purchase flows, NO subscription prices, NO checkout links.
    // All of these 404 when the corresponding feature is disabled — callers hide on failure.

    func billingStatus(_ familyId: String) async throws -> BillingStatusOut {
        try await request("GET", "families/\(p(familyId))/billing")
    }

    func referralInfo(_ familyId: String) async throws -> ReferralInfoOut {
        try await request("GET", "families/\(p(familyId))/billing/referral")
    }

    /// Idempotent: returns the existing code when one was already minted.
    func mintReferralCode(_ familyId: String) async throws -> ReferralCodeOut {
        try await request("POST", "families/\(p(familyId))/billing/referral-code")
    }

    func promoStatus(_ familyId: String) async throws -> PromoStatusOut {
        try await request("GET", "families/\(p(familyId))/billing/promo")
    }

    func updateUnit(_ familyId: String, _ body: UnitUpdate) async throws -> UnitDto {
        try await request("PATCH", "units/\(p(familyId))", body: body)
    }

    /// Invalidate this unit's recovery phrase and mint a fresh one (shown ONCE). Owner/admin
    /// only, re-authed with the caller's current login password. Rate-limited server-side.
    func reissueRecoveryPhrase(_ familyId: String, _ body: RecoveryReissueRequest) async throws -> RecoveryReissueOut {
        try await request("POST", "units/\(p(familyId))/recovery-phrase", body: body)
    }

    /// Move a login member out to their own personal family. Owner/admin of the family, or the
    /// member themselves. Returns the NEW family's one-time recovery phrase (shown ONCE).
    func moveOutMember(_ familyId: String, _ memberId: String, _ body: MoveOutRequest) async throws -> MoveOutResult {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/move-out", body: body)
    }

    /// Point your login at an existing (unclaimed) person in this unit — "that one is me" —
    /// and drop the empty placeholder person your account was created with. The step after
    /// seeding a unit from an imported archive, offered via ClaimSelfDialog. 409
    /// person_already_claimed / self_not_empty (see ClaimSelfDialog for the copy).
    func claimSelf(_ familyId: String, _ memberId: String, _ body: ClaimSelfRequest) async throws -> MemberDto {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/claim-self", body: body)
    }

    func createClaimGrant(_ familyId: String, _ memberId: String, _ body: ClaimGrantCreate, stepUpToken: String? = nil) async throws -> ClaimGrantOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/claim-grants", body: body, headers: stepUpHeaders(stepUpToken))
    }

    func revokeClaimGrants(_ familyId: String, _ memberId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/members/\(p(memberId))/claim-grants")
    }

    func stepUp(_ body:StepUpRequest) async throws->StepUpOut {
        try await request("POST","auth/step-up",body:body)
    }
    func stepUpPasskeyBegin(_ body:StepUpPasskeyBeginRequest) async throws->StepUpPasskeyBeginOut {
        try await request("POST","auth/step-up/passkey/begin",body:body)
    }
    func exportMeasurementsCsv(_ familyId:String,filters:[String:String]=[:],stepUpToken:String?=nil) async throws->Data {
        try await requestData("GET","families/\(p(familyId))/measurements/export.csv",query:filters.map{($0.key,Optional($0.value))},headers:stepUpHeaders(stepUpToken),timeout:OfflinePolicy.longRequestDeadline)
    }
    private func stepUpHeaders(_ token:String?)->[String:String] {token.map{["X-Step-Up-Token":$0]} ?? [:]}
    private func keyedStepUp(_ key:String?,_ token:String?)->[String:String] {idempotency(key).merging(stepUpHeaders(token)){first,_ in first}}
    // --- data portability (portable archive ZIP) ---

    /// The complete, browsable, re-importable archive: structured data + raw files +
    /// photos + an offline index.html viewer. A passphrase is not sent: `protectArchive`
    /// makes the protected file on this phone.
    ///
    /// Both downloads wait `longRequestDeadline` for bytes: the server builds the whole ZIP
    /// before it sends the first one, so the session's 10 s inactivity timer gave up on any
    /// sizeable unit, and each such attempt still counted against the export budget.
    func downloadArchive(_ familyId: String, stepUpToken:String?=nil, memberIds:[String]=[]) async throws -> Data {
        try await requestData("GET", "families/\(p(familyId))/archive", query:memberIds.map{("member_id",Optional($0))}, headers: stepUpHeaders(stepUpToken),
                              timeout: OfflinePolicy.longRequestDeadline)
    }

    /// The still-ENCRYPTED, restorable backup ZIP (dossiermd.backup.v2) — restore needs the
    /// recovery phrase. Distinct from the decrypted portable archive above.
    func downloadBackup(_ familyId: String, stepUpToken:String?=nil) async throws -> Data {
        try await requestData("GET", "families/\(p(familyId))/backup", headers:stepUpHeaders(stepUpToken), timeout: OfflinePolicy.longRequestDeadline)
    }

    /// A zero-standing-key family's recovery wrap, opened on the device to check a phrase
    /// (`Security/RecoveryCheck.swift`); nil for a legacy family.
    func recoveryPhraseWrap(_ familyId: String) async throws -> RecoveryWrapOut {
        try await request("GET", "units/\(p(familyId))/recovery-phrase/wrap")
    }

    /// A legacy family's read-only phrase check; a zero-standing-key family's runs on the device.
    func verifyRecoveryPhrase(_ familyId: String, _ body: RecoveryVerifyRequest) async throws -> RecoveryVerifyResponse {
        try await request("POST", "units/\(p(familyId))/recovery-phrase/verify", body: body)
    }

    /// Import (merge) a previously exported archive into this unit. Returns counts of
    /// what landed (members/records/measurements/documents/…) plus which imported person (if
    /// any) looks like the caller — see ArchiveImportResult. 409 archive_already_imported when
    /// the exact same archive was already imported before; force=true overrides that guard.
    /// The server answers only after the whole merge, so this waits the long-request budget, not
    /// the 10 s inactivity timer — a timeout here fails an import the server then completes, and
    /// the retry's 409 "Import anyway" makes a second copy. TWIN: android Network.kt
    /// `LongDownloadTimeoutInterceptor` (its `archiveImport` match).
    func importArchive(_ familyId: String, _ file: MultipartPart, force: Bool = false) async throws -> ArchiveImportResult {
        try await multipartRequest("POST", "families/\(p(familyId))/archive/import",
                                   fields: [], parts: [file],
                                   query: [("force", force ? "true" : nil)],
                                   timeout: OfflinePolicy.longRequestDeadline)
    }

    // --- async (worker-offloaded) exports — no request timeout / OOM for big families ---

    func requestExport(_ familyId: String, _ body: ExportRequest, stepUpToken:String?=nil) async throws -> ExportJobOut {
        try await request("POST", "families/\(p(familyId))/exports", body: body, headers:stepUpHeaders(stepUpToken))
    }

    func listExports(_ familyId: String) async throws -> [ExportJobOut] {
        try await request("GET", "families/\(p(familyId))/exports")
    }

    func deleteExport(_ familyId: String, _ jobId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/exports/\(p(jobId))")
    }

    func downloadExportJob(_ familyId: String, _ jobId: String, stepUpToken:String?=nil) async throws -> Data {
        try await requestData("GET", "families/\(p(familyId))/exports/\(p(jobId))/download", headers:stepUpHeaders(stepUpToken), timeout:OfflinePolicy.longRequestDeadline)
    }

    /// Server-side search: with a non-empty `q` the result includes matches from the
    /// bulk-imported full ICD-10/SNOMED set (for the unit's preferred taxonomy) on top
    /// of the curated common concepts; with no `q` only the small curated set is returned.
    /// `category` scopes Condition vs Allergy.
    func conditionCatalog(_ familyId: String, q query: String? = nil, category: String? = nil) async throws -> ConditionCatalogOut {
        try await request("GET", "families/\(p(familyId))/condition-catalog",
                          query: [("q", query), ("category", category)])
    }

    // --- safe writes ---

    func snoozeNotification(_ familyId: String, _ notificationId: String, minutes: Int = 60) async throws {
        try await requestVoid("POST", "families/\(p(familyId))/notifications/\(p(notificationId))/snooze",
                              query: [("minutes", q(minutes))])
    }

    func markNotificationRead(_ familyId: String, _ notificationId: String) async throws {
        try await requestVoid("POST", "families/\(p(familyId))/notifications/\(p(notificationId))/read")
    }

    // TWIN: Android createMeasurement; execute preserves these exact bytes on authenticated resend.
    func createMeasurement(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> MeasurementCreateReceipt {
        let (data, response) = try await execute(makeRequest("POST", "families/\(p(familyId))/measurements",
            query: [], bodyData: Data(bodyJson.utf8), contentType: "application/json", headers: idempotency(idempotencyKey)))
        guard response.value(forHTTPHeaderField: "Content-Type")?.lowercased().contains("application/json") == true else {
            throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "Measurement response was not confirmed"))
        }
        let receipt = try decoder.decode(MeasurementCreateReceipt.self, from: data)
        _ = try receipt.verifiedId()
        return receipt
    }

    func createEvent(_ familyId: String, idempotencyKey: String? = nil, _ body: EventCreate) async throws -> EventOut {
        try await request("POST", "families/\(p(familyId))/events", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createEvent(RequestBody); preserve the encoded attempt.
    func createEvent(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> EventOut {
        try await request("POST", "families/\(p(familyId))/events", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func resolveEvent(_ familyId: String, _ eventId: String, idempotencyKey: String? = nil, _ body: EventResolve) async throws -> EventOut {
        try await request("POST", "families/\(p(familyId))/events/\(p(eventId))/resolve", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android resolveEvent(RequestBody); preserve the encoded attempt.
    func resolveEvent(_ familyId: String, _ eventId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> EventOut {
        try await request("POST", "families/\(p(familyId))/events/\(p(eventId))/resolve", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func createRecord(_ familyId: String, idempotencyKey: String? = nil, _ body: RecordCreate) async throws -> RecordOut {
        try await request("POST", "families/\(p(familyId))/records", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createRecord(RequestBody); preserve the encoded attempt.
    func createRecord(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> RecordOut {
        try await request("POST", "families/\(p(familyId))/records", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    // --- edit / delete (PATCH ignores extra fields like member_id) ---

    func updateRecord(_ familyId: String, _ recordId: String, _ body: RecordCreate) async throws -> RecordOut {
        try await request("PATCH", "families/\(p(familyId))/records/\(p(recordId))", body: RecordUpdateBody(record: body))
    }

    func deleteRecord(_ familyId: String, _ recordId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/records/\(p(recordId))")
    }

    func updateEvent(
        _ familyId: String, _ eventId: String, _ body: EventCreate, clear: [EventUpdateBody.Key] = []
    ) async throws -> EventOut {
        try await request("PATCH", "families/\(p(familyId))/events/\(p(eventId))",
                          body: EventUpdateBody(event: body, clear: clear))
    }

    func deleteEvent(_ familyId: String, _ eventId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/events/\(p(eventId))")
    }

    func updateMeasurement(_ familyId: String, _ measurementId: String, _ body: MeasurementUpdate) async throws -> MeasurementOut {
        try await request("PATCH", "families/\(p(familyId))/measurements/\(p(measurementId))", body: body)
    }

    func deleteMeasurement(_ familyId: String, _ measurementId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/measurements/\(p(measurementId))")
    }

    // --- per-person reference ranges ---

    func metricRanges(_ familyId: String, memberId: String? = nil) async throws -> [MetricRangeOut] {
        try await request("GET", "families/\(p(familyId))/metric-ranges", query: [("member_id", memberId)])
    }

    func setMetricRange(_ familyId: String, _ body: MetricRangeUpsert) async throws -> MetricRangeOut {
        try await request("PUT", "families/\(p(familyId))/metric-ranges", body: body)
    }

    func setMetricFavorite(_ familyId: String, _ body: MetricRangeFavorite) async throws -> MetricRangeOut? {
        try await requestOptional("PUT", "families/\(p(familyId))/metric-ranges/favorite", body: body)
    }

    func deleteMetricRange(_ familyId: String, _ rangeId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/metric-ranges/\(p(rangeId))")
    }

    // --- ad-hoc dose log ---

    func doses(
        _ familyId: String,
        memberId: String? = nil,
        kind: String? = nil,
        // Optional window (ISO datetimes). With none, the server defaults to the last 366 days.
        start: String? = nil,
        end: String? = nil,
        limit: Int? = nil
    ) async throws -> [DoseLogOut] {
        try await request("GET", "families/\(p(familyId))/doses", query: [
            ("member_id", memberId), ("kind", kind), ("start", start), ("end", end), ("limit", q(limit)),
        ])
    }

    func createDose(_ familyId: String, idempotencyKey: String? = nil, _ body: DoseLogCreate) async throws -> DoseLogOut {
        try await request("POST", "families/\(p(familyId))/doses", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createDose(RequestBody); preserve the encoded attempt.
    func createDose(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/doses", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteDose(_ familyId: String, _ doseId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/doses/\(p(doseId))")
    }

    // --- trigger / pattern-finder (care hub) ---

    func conditionPackCatalog(_ familyId: String) async throws -> ConditionPackCatalog {
        try await request("GET", "families/\(p(familyId))/condition-pack-catalog")
    }

    func triggerAnalysis(_ familyId: String, _ memberId: String, pack: String, days: Int? = nil) async throws -> TriggerAnalysisOut {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/trigger-analysis",
                          query: [("pack", pack), ("days", q(days))])
    }

    func dailyCheckins(_ familyId: String, memberId: String) async throws -> [DailyCheckinOut] {
        try await request("GET", "families/\(p(familyId))/daily-checkins", query: [("member_id", memberId)])
    }

    func createCheckin(_ familyId: String, idempotencyKey: String? = nil, _ body: DailyCheckinCreate) async throws -> DailyCheckinOut {
        try await request("POST", "families/\(p(familyId))/daily-checkins", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createCheckin(RequestBody); preserve the encoded attempt.
    func createCheckin(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/daily-checkins", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    // --- POTS active-stand test ---

    func standTests(_ f: String, m: String) async throws -> [StandTestOut] {
        try await request("GET", "families/\(p(f))/stand-tests", query: [("member_id", m)])
    }

    func createStandTest(_ f: String, idempotencyKey: String? = nil, _ body: StandTestCreate) async throws -> StandTestOut {
        try await request("POST", "families/\(p(f))/stand-tests", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createStandTest(RequestBody); preserve the encoded attempt.
    func createStandTest(_ f: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(f))/stand-tests", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteStandTest(_ f: String, _ id: String) async throws {
        try await requestVoid("DELETE", "families/\(p(f))/stand-tests/\(p(id))")
    }

    func orthostaticSummary(_ f: String, _ m: String) async throws -> OrthostaticSummaryOut {
        try await request("GET", "families/\(p(f))/members/\(p(m))/orthostatic-summary")
    }

    // --- clinical assessments (standardized questionnaires) ---

    func questionnaireCatalog(_ familyId: String) async throws -> QuestionnaireCatalogOut {
        try await request("GET", "families/\(p(familyId))/questionnaire-catalog")
    }

    func assessments(
        _ familyId: String,
        memberId: String? = nil,
        questionnaireKey: String? = nil,
        // Optional window (taken_on dates) + row cap; no default window server-side.
        start: String? = nil,
        end: String? = nil,
        limit: Int? = nil
    ) async throws -> [AssessmentOut] {
        try await request("GET", "families/\(p(familyId))/assessments", query: [
            ("member_id", memberId), ("questionnaire_key", questionnaireKey),
            ("start", start), ("end", end), ("limit", q(limit)),
        ])
    }

    func createAssessment(_ familyId: String, idempotencyKey: String? = nil, _ body: AssessmentCreate) async throws -> AssessmentOut {
        try await request("POST", "families/\(p(familyId))/assessments", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createAssessment(RequestBody); preserve the encoded attempt.
    func createAssessment(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> AssessmentOut {
        try await request("POST", "families/\(p(familyId))/assessments", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteAssessment(_ familyId: String, _ assessmentId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/assessments/\(p(assessmentId))")
    }

    // --- measurement chart annotations ---

    func measurementAnnotations(
        _ familyId: String,
        memberId: String? = nil,
        metricType: String? = nil,
        customMetric: String? = nil
    ) async throws -> [MeasurementAnnotationOut] {
        try await request("GET", "families/\(p(familyId))/measurement-annotations", query: [
            ("member_id", memberId), ("metric_type", metricType), ("custom_metric", customMetric),
        ])
    }

    func createAnnotation(_ familyId: String, idempotencyKey: String? = nil, _ body: MeasurementAnnotationCreate) async throws -> MeasurementAnnotationOut {
        try await request("POST", "families/\(p(familyId))/measurement-annotations", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createAnnotation(RequestBody); preserve the encoded attempt.
    func createAnnotation(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> MeasurementAnnotationOut {
        try await request("POST", "families/\(p(familyId))/measurement-annotations", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteAnnotation(_ familyId: String, _ annotationId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/measurement-annotations/\(p(annotationId))")
    }

    // --- sleep ---

    func sleepEntries(
        _ familyId: String,
        memberId: String? = nil,
        // Optional window (night_of dates). With none, the server defaults to the last 366 days.
        start: String? = nil,
        end: String? = nil,
        limit: Int? = nil
    ) async throws -> [SleepEntryOut] {
        try await request("GET", "families/\(p(familyId))/sleep-entries", query: [
            ("member_id", memberId), ("start", start), ("end", end), ("limit", q(limit)),
        ])
    }

    func createSleep(_ familyId: String, idempotencyKey: String? = nil, _ body: SleepEntryCreate) async throws -> SleepEntryOut {
        try await request("POST", "families/\(p(familyId))/sleep-entries", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createSleep(RequestBody); preserve the encoded attempt.
    func createSleep(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/sleep-entries", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateSleep(_ familyId: String, _ entryId: String, _ body: SleepEntryUpdate) async throws -> SleepEntryOut {
        try await request("PATCH", "families/\(p(familyId))/sleep-entries/\(p(entryId))", body: body)
    }

    func deleteSleep(_ familyId: String, _ entryId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/sleep-entries/\(p(entryId))")
    }

    // --- cycle (menstrual tracking) ---

    /// [since] (YYYY-MM-DD) and [limit] bound the window the server decrypts — years of daily
    /// logs are otherwise all fetched to draw one month. [until] is the last day read; the same
    /// day as [since] reads that one day, however old.
    func cycleLogs(
        _ familyId: String, memberId: String? = nil, since: String? = nil, until: String? = nil, limit: Int? = nil,
        intimacyOnly: Bool = false
    ) async throws -> [CycleLogOut] {
        try await request(
            "GET", "families/\(p(familyId))/cycle-logs",
            query: [("member_id", memberId), ("since", since), ("until", until), ("limit", limit.map(String.init)),
                    ("intimacy_only", intimacyOnly ? "true" : nil)]
        )
    }

    func logCycle(_ familyId: String, idempotencyKey: String? = nil, _ body: CycleLogCreate) async throws -> CycleLogOut {
        try await request("POST", "families/\(p(familyId))/cycle-logs", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android logCycle(RequestBody); preserve the encoded attempt.
    func logCycle(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/cycle-logs", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    /// Partial day update — only the fields present in [body] are written (the POST upsert
    /// rewrites the whole day).
    func patchCycle(_ familyId: String, _ body: CycleLogPatch) async throws -> CycleLogOut {
        try await request("PATCH", "families/\(p(familyId))/cycle-logs", body: body)
    }

    func logIntimacy(_ familyId: String, idempotencyKey: String? = nil, _ body: IntimacyLogCreate) async throws -> CycleLogOut {
        try await request("POST", "families/\(p(familyId))/intimacy-log", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android logIntimacy(RequestBody); preserve the encoded attempt.
    func logIntimacy(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/intimacy-log", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    /// `expectedUpdatedAt`: the revision the person has seen; another one is refused (409).
    func deleteCycle(_ familyId: String, _ entryId: String, expectedUpdatedAt: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/cycle-logs/\(p(entryId))",
                              query: [("expected_updated_at", expectedUpdatedAt)])
    }

    func cyclePreference(_ familyId: String, memberId: String) async throws -> CyclePreferenceOut {
        try await request("GET", "families/\(p(familyId))/cycle-preference", query: [("member_id", memberId)])
    }

    func setCyclePreference(_ familyId: String, memberId: String, _ body: CyclePreferenceUpdate) async throws -> CyclePreferenceOut {
        try await request("PUT", "families/\(p(familyId))/cycle-preference",
                          query: [("member_id", memberId)], body: body)
    }

    /// Partial preference update — writes only the fields sent (e.g. flipping the
    /// ovulation-suppression flag without touching the expected lengths).
    func patchCyclePreference(_ familyId: String, memberId: String, _ body: CyclePreferencePatch) async throws -> CyclePreferenceOut {
        try await request("PATCH", "families/\(p(familyId))/cycle-preference",
                          query: [("member_id", memberId)], body: body)
    }

    // --- pregnancy (week-by-week, kicks, contractions) ---

    // History page — read through Data/HistoryPage.swift's collectors.
    func pregnancies(_ familyId: String, memberId: String? = nil, limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<PregnancyOut> {
        try await requestPage("families/\(p(familyId))/pregnancies",
                              query: [("member_id", memberId), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createPregnancy(_ familyId: String, idempotencyKey: String? = nil, _ body: PregnancyCreate) async throws -> PregnancyOut {
        try await request("POST", "families/\(p(familyId))/pregnancies", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createPregnancy(RequestBody); preserve the encoded attempt.
    func createPregnancy(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> PregnancyOut {
        try await request("POST", "families/\(p(familyId))/pregnancies", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updatePregnancy(_ familyId: String, _ pregnancyId: String, _ body: PregnancyUpdate) async throws -> PregnancyOut {
        try await request("PATCH", "families/\(p(familyId))/pregnancies/\(p(pregnancyId))", body: body)
    }

    func deletePregnancy(_ familyId: String, _ pregnancyId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/pregnancies/\(p(pregnancyId))")
    }

    // History page — read through `pregnancyLogHistory` (Data/HistoryPage.swift).
    func pregnancyLogs(_ familyId: String, pregnancyId: String, start: String? = nil, end: String? = nil,
                       limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<PregnancyLogOut> {
        try await requestPage("families/\(p(familyId))/pregnancy-logs",
                              query: [("pregnancy_id", pregnancyId), ("start", start), ("end", end), ("limit", q(limit)), ("cursor", cursor)])
    }

    func createPregnancyLog(_ familyId: String, idempotencyKey: String? = nil, _ body: PregnancyLogCreate) async throws -> PregnancyLogOut {
        try await request("POST", "families/\(p(familyId))/pregnancy-logs", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createPregnancyLog(RequestBody); preserve the encoded attempt.
    func createPregnancyLog(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/pregnancy-logs", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deletePregnancyLog(_ familyId: String, _ logId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/pregnancy-logs/\(p(logId))")
    }

    // --- travel health ---

    func travelCatalog(_ familyId: String) async throws -> TravelCatalogOut {
        try await request("GET", "families/\(p(familyId))/travel-catalog")
    }

    // --- immunizations ---

    func immunizations(_ familyId: String, memberId: String? = nil) async throws -> [ImmunizationOut] {
        try await request("GET", "families/\(p(familyId))/immunizations", query: [("member_id", memberId)])
    }

    func createImmunization(_ familyId: String, idempotencyKey: String? = nil, _ body: ImmunizationCreate) async throws -> ImmunizationOut {
        try await request("POST", "families/\(p(familyId))/immunizations", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createImmunization(RequestBody); preserve the encoded attempt.
    func createImmunization(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> ImmunizationOut {
        try await request("POST", "families/\(p(familyId))/immunizations", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteImmunization(_ familyId: String, _ immId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/immunizations/\(p(immId))")
    }

    // --- nutrition ---

    // History page — read through `foodEntryHistory` (Data/HistoryPage.swift).
    func foodEntries(_ familyId: String, memberId: String?, start: String? = nil, end: String? = nil,
                     limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<FoodEntryOut> {
        try await requestPage("families/\(p(familyId))/food-entries",
                              query: [("member_id", memberId), ("start", start), ("end", end), ("limit", q(limit)), ("cursor", cursor)])
    }

    func logFood(_ familyId: String, idempotencyKey: String? = nil, _ body: FoodEntryCreate) async throws -> FoodEntryOut {
        try await request("POST", "families/\(p(familyId))/food-entries", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android logFood(RequestBody); preserve the encoded attempt.
    func logFood(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/food-entries", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteFood(_ familyId: String, _ entryId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/food-entries/\(p(entryId))")
    }

    /// `X-Catalogue-Scope` says suggestions|full.
    func foodCatalog(_ familyId: String, q query: String = "") async throws -> CatalogueAnswer<FoodCatalogItemOut> {
        try await requestCatalogue("families/\(p(familyId))/food-catalog", query: [("q", query)])
    }

    /// Foods commonly high in one nutrient (per 100 g), for the nutrient card's "Where to find it".
    /// Empty until an operator has imported USDA data. Port of Android `nutrientSources`.
    func nutrientSources(_ familyId: String, _ nutrient: String, limit: Int = 5) async throws -> [NutrientSourceOut] {
        try await request("GET", "families/\(p(familyId))/food-catalog/sources",
                          query: [("nutrient", nutrient), ("limit", q(limit))])
    }

    func createFood(_ familyId: String, idempotencyKey: String? = nil, _ body: FoodCatalogCreate) async throws -> FoodCatalogItemOut {
        try await request("POST", "families/\(p(familyId))/food-catalog", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createFood(RequestBody); preserve the encoded attempt.
    func createFood(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> FoodCatalogItemOut {
        try await request("POST", "families/\(p(familyId))/food-catalog", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func nutritionGoal(_ familyId: String, memberId: String) async throws -> NutritionGoalOut {
        try await request("GET", "families/\(p(familyId))/nutrition-goal", query: [("member_id", memberId)])
    }

    func setNutritionGoal(_ familyId: String, memberId: String, _ body: NutritionGoalUpdate) async throws -> NutritionGoalOut {
        try await request("PUT", "families/\(p(familyId))/nutrition-goal",
                          query: [("member_id", memberId)], body: body)
    }

    // --- saved meals (meal presets) ---

    func mealPresets(_ familyId: String) async throws -> [MealPresetOut] {
        try await request("GET", "families/\(p(familyId))/meal-presets")
    }

    func createMealPreset(_ familyId: String, idempotencyKey: String? = nil, _ body: MealPresetCreate) async throws -> MealPresetOut {
        try await request("POST", "families/\(p(familyId))/meal-presets", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createMealPreset(RequestBody); preserve the encoded attempt.
    func createMealPreset(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> MealPresetOut {
        try await request("POST", "families/\(p(familyId))/meal-presets", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteMealPreset(_ familyId: String, _ presetId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/meal-presets/\(p(presetId))")
    }

    func logMealPreset(_ familyId: String, _ presetId: String, idempotencyKey: String? = nil, _ body: MealPresetLog) async throws -> FoodEntryOut {
        try await request("POST", "families/\(p(familyId))/meal-presets/\(p(presetId))/log", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android logMealPreset(RequestBody); preserve the encoded attempt.
    func logMealPreset(_ familyId: String, _ presetId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/meal-presets/\(p(presetId))/log", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    // --- estimating a meal from a description or a photo ---

    /// Confirm several rows at once — what an estimate's card saves. One request, so one
    /// boundary open server-side and one realtime publish.
    func logFoodBatch(_ familyId: String, idempotencyKey: String? = nil, _ body: FoodEntryBatch) async throws -> FoodBatchCreateResult {
        let result: FoodBatchCreateResult = try await request("POST", "families/\(p(familyId))/food-entries/batch", body: body, headers: idempotency(idempotencyKey))
        return try result.verifiedFor(body.member_id)
    }

    // TWIN: Android logFoodBatch(RequestBody); preserve the encoded attempt.
    func logFoodBatch(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> FoodBatchCreateResult {
        let body = try decoder.decode(FoodEntryBatch.self, from: Data(bodyJson.utf8))
        let result: FoodBatchCreateResult = try await request("POST", "families/\(p(familyId))/food-entries/batch", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
        return try result.verifiedFor(body.member_id)
    }

    /// What this deployment can actually do. Fetched at PAGE level and cached: `photo` is
    /// false on any install with no vision model, and the camera affordance is hidden rather
    /// than offered and then failing. The description tier needs nothing and is always there.
    func foodEstimateStatus(_ familyId: String) async throws -> FoodEstimateStatusOut {
        try await request("GET", "families/\(p(familyId))/food-estimate/status")
    }

    func grantFoodPhotoConsent(_ familyId: String) async throws -> FoodEstimateStatusOut {
        try await request("POST", "families/\(p(familyId))/food-estimate/consent")
    }

    func withdrawFoodPhotoConsent(_ familyId: String) async throws -> FoodEstimateStatusOut {
        try await request("DELETE", "families/\(p(familyId))/food-estimate/consent")
    }

    /// Upload the plate first and pass its id to the estimator, so the phone uploads once
    /// rather than once to estimate and again to save.
    func uploadMealPhoto(
        _ familyId: String,
        _ memberId: String,
        _ loggedOn: String,
        _ meal: String,
        idempotencyKey: String? = nil,
        _ file: MultipartPart
    ) async throws -> MealPhotoOut {
        // Its own key, separate from the later batch confirmation's.
        try await multipartRequest("POST", "families/\(p(familyId))/meal-photos", fields: [
            ("member_id", memberId), ("logged_on", loggedOn), ("meal", meal),
        ], parts: [file], headers: idempotency(idempotencyKey))
    }

    func mealPhoto(_ familyId: String, _ photoId: String) async throws -> Data {
        try await requestData("GET", "families/\(p(familyId))/meal-photos/\(p(photoId))")
    }

    func deleteMealPhoto(_ familyId: String, _ photoId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/meal-photos/\(p(photoId))")
    }

    /// Propose diary rows. Writes NOTHING — the user edits and confirms, then logFoodBatch saves.
    func estimateFood(_ familyId: String, _ body: FoodEstimateRequest) async throws -> FoodEstimateOut {
        let encoded = try encoder.encode(body)
        var request = makeRequest("POST", "families/\(p(familyId))/food-estimate",
                                  query: [], bodyData: encoded, contentType: "application/json", headers: [:])
        // A vision model on CPU takes ~40 s per photo (server ai_vision_timeout).
        // TWIN: Android Network.kt LongDownloadTimeoutInterceptor ↔ web api.ts estimateFood.
        request.timeoutInterval = OfflinePolicy.longRequestDeadline
        let (data, _) = try await execute(request)
        return try decodeBody(data)
    }

    // --- exercise / workouts ---

    func exerciseCatalog(
        _ familyId: String,
        q query: String = "",
        category: String? = nil,
        equipment: String? = nil
    ) async throws -> CatalogueAnswer<ExerciseCatalogItemOut> {
        // `X-Catalogue-Scope` says suggestions|full.
        try await requestCatalogue("families/\(p(familyId))/exercise-catalog",
                                   query: [("q", query), ("category", category), ("equipment", equipment)])
    }

    func createExercise(_ familyId: String, idempotencyKey: String? = nil, _ body: ExerciseCatalogItemOut) async throws -> ExerciseCatalogItemOut {
        try await request("POST", "families/\(p(familyId))/exercise-catalog", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createExercise(RequestBody); preserve the encoded attempt.
    func createExercise(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> ExerciseCatalogItemOut {
        try await request("POST", "families/\(p(familyId))/exercise-catalog", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func workoutSessions(
        _ familyId: String,
        memberId: String,
        // History page, at most 500 per page — read through `workoutSessionHistory`.
        start: String? = nil,
        end: String? = nil,
        limit: Int = historyPageLimit, cursor: String? = nil
    ) async throws -> HistoryPage<WorkoutSessionOut> {
        try await requestPage("families/\(p(familyId))/workout-sessions", query: [
            ("member_id", memberId), ("start", start), ("end", end), ("limit", q(limit)), ("cursor", cursor),
        ])
    }

    func assistantChat(_ familyId: String, _ body: AssistantChatRequest) async throws -> AssistantResponse {
        try await request("POST", "families/\(p(familyId))/assistant/chat", body: body)
    }

    /// Streaming assistant answer — the raw SSE byte stream; the repository's
    /// `assistantStream` reads the `data:` frames off it.
    func assistantChatStream(_ familyId: String, _ body: AssistantChatRequest) async throws -> URLSession.AsyncBytes {
        try await streamRequest("POST", "families/\(p(familyId))/assistant/chat/stream", body: body)
    }

    func assistantStatus(_ familyId: String) async throws -> AssistantStatus {
        try await request("GET", "families/\(p(familyId))/assistant/status")
    }

    func assistantThreads(_ familyId: String) async throws -> [AssistantThreadSummary] {
        try await request("GET", "families/\(p(familyId))/assistant/threads")
    }

    func createAssistantThread(_ familyId: String, _ body: AssistantThreadCreate) async throws -> AssistantThreadSummary {
        try await request("POST", "families/\(p(familyId))/assistant/threads", body: body)
    }

    func assistantThread(_ familyId: String, _ threadId: String) async throws -> AssistantThreadDetail {
        try await request("GET", "families/\(p(familyId))/assistant/threads/\(p(threadId))")
    }

    func renameAssistantThread(_ familyId: String, _ threadId: String, _ body: AssistantThreadRename) async throws -> AssistantThreadSummary {
        try await request("PATCH", "families/\(p(familyId))/assistant/threads/\(p(threadId))", body: body)
    }

    func deleteAssistantThread(_ familyId: String, _ threadId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/assistant/threads/\(p(threadId))")
    }

    func logWorkout(_ familyId: String, _ body: WorkoutSessionCreate) async throws -> WorkoutSessionOut {
        try await request("POST", "families/\(p(familyId))/workout-sessions", body: body)
    }

    // TWIN: Android logWorkout(RequestBody); preserve the encoded attempt.
    func logWorkout(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/workout-sessions", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateWorkout(_ familyId: String, _ sessionId: String, _ body: WorkoutSessionCreate) async throws -> WorkoutSessionOut {
        try await request("PUT", "families/\(p(familyId))/workout-sessions/\(p(sessionId))", body: body)
    }

    func deleteWorkout(_ familyId: String, _ sessionId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/workout-sessions/\(p(sessionId))")
    }

    /// The decrypted GPS track for one session (lazy — never in the session list).
    func workoutRoute(_ familyId: String, _ sessionId: String) async throws -> WorkoutRouteOut {
        try await request("GET", "families/\(p(familyId))/workout-sessions/\(p(sessionId))/route")
    }

    /// Import a GPS route file (GPX/TCX) as a cardio workout — parsed server-side, no egress.
    func importWorkoutRoute(_ familyId: String, _ memberId: String, idempotencyKey: String? = nil, _ file: MultipartPart) async throws -> WorkoutSessionOut {
        // A retried import after a lost answer replays the imported workout.
        try await multipartRequest("POST", "families/\(p(familyId))/workout-sessions/import",
                                   fields: [("member_id", memberId)], parts: [file], headers: idempotency(idempotencyKey))
    }

    func workoutRoutines(_ familyId: String) async throws -> [RoutineOut] {
        try await request("GET", "families/\(p(familyId))/workout-routines")
    }

    func createRoutine(_ familyId: String, idempotencyKey: String? = nil, _ body: RoutineCreate) async throws -> RoutineOut {
        try await request("POST", "families/\(p(familyId))/workout-routines", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createRoutine(RequestBody); preserve the encoded attempt.
    func createRoutine(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> RoutineOut {
        try await request("POST", "families/\(p(familyId))/workout-routines", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func updateRoutine(_ familyId: String, _ routineId: String, _ body: RoutineUpdate) async throws -> RoutineOut {
        try await request("PATCH", "families/\(p(familyId))/workout-routines/\(p(routineId))", body: body)
    }

    func deleteRoutine(_ familyId: String, _ routineId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/workout-routines/\(p(routineId))")
    }

    func sharedRoutines(_ connectionId: String, familyId: String) async throws -> [RoutineOut] {
        try await request("GET", "connections/\(p(connectionId))/shared-routines", query: [("family_id", familyId)])
    }

    func copyRoutine(_ connectionId: String, familyId: String, idempotencyKey: String? = nil, _ body: RoutineCopy) async throws -> RoutineOut {
        try await request("POST", "connections/\(p(connectionId))/copy-routine", query: [("family_id", familyId)], body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android copyRoutine(RequestBody); preserve the encoded attempt.
    func copyRoutine(_ connectionId: String, familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> RoutineOut {
        try await request("POST", "connections/\(p(connectionId))/copy-routine", query: [("family_id", familyId)], bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func workoutPlans(_ familyId: String) async throws -> [WorkoutPlanOut] {
        try await request("GET", "families/\(p(familyId))/workout-plans")
    }

    func createWorkoutPlan(_ familyId: String, idempotencyKey: String? = nil, _ body: WorkoutPlanCreate) async throws -> WorkoutPlanOut {
        try await request("POST", "families/\(p(familyId))/workout-plans", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createWorkoutPlan(RequestBody); preserve the encoded attempt.
    func createWorkoutPlan(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> WorkoutPlanOut {
        try await request("POST", "families/\(p(familyId))/workout-plans", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func deleteWorkoutPlan(_ familyId: String, _ planId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/workout-plans/\(p(planId))")
    }

    func workoutGoal(_ familyId: String, memberId: String) async throws -> WorkoutGoalOut {
        try await request("GET", "families/\(p(familyId))/workout-goal", query: [("member_id", memberId)])
    }

    func setWorkoutGoal(_ familyId: String, memberId: String, _ body: WorkoutGoalUpdate) async throws -> WorkoutGoalOut {
        try await request("PUT", "families/\(p(familyId))/workout-goal",
                          query: [("member_id", memberId)], body: body)
    }

    // --- supplements ---

    func supplements(
        _ familyId: String,
        memberId: String? = nil,
        includeInactive: Bool = false,
        kind: String? = nil
    ) async throws -> [SupplementOut] {
        try await request("GET", "families/\(p(familyId))/supplements", query: [
            ("member_id", memberId), ("include_inactive", q(includeInactive)), ("kind", kind),
        ])
    }

    func addSupplement(_ familyId: String, idempotencyKey: String? = nil, _ body: SupplementCreate) async throws -> SupplementOut {
        try await request("POST", "families/\(p(familyId))/supplements", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android addSupplement(RequestBody); preserve the encoded attempt.
    func addSupplement(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> SupplementOut {
        try await request("POST", "families/\(p(familyId))/supplements", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    /// The edit sheet's Save keys it (an edit can carry a supply count, which a resend after a lost
    /// answer would record twice); the server answers a replay with the item as it now stands and
    /// changes nothing. The one-field pause/resume updates stay un-keyed.
    /// TWIN: Android updateSupplement(…, idempotencyKey) / web api.updateSupplement.
    func updateSupplement(_ familyId: String, _ supplementId: String, idempotencyKey: String? = nil, _ body: SupplementUpdate) async throws -> SupplementOut {
        try await request("PATCH", "families/\(p(familyId))/supplements/\(p(supplementId))", body: body, headers: idempotency(idempotencyKey))
    }

    func deleteSupplement(_ familyId: String, _ supplementId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/supplements/\(p(supplementId))")
    }

    func logSupplement(_ familyId: String, _ supplementId: String, idempotencyKey: String? = nil, _ body: SupplementIntakeCreate) async throws -> SupplementIntakeOut {
        try await request("POST", "families/\(p(familyId))/supplements/\(p(supplementId))/log", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android logSupplement(RequestBody); preserve the encoded attempt.
    func logSupplement(_ familyId: String, _ supplementId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> CreateReceipt {
        try await request("POST", "families/\(p(familyId))/supplements/\(p(supplementId))/log", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    // --- supply ---

    /// A refill (> 0) or a count (≥ 0), answered with the whole item. The frozen-attempt overload: a
    /// Retry resends the same bytes under the same Idempotency-Key (a replay answers the current item
    /// and writes nothing). TWIN: Android recordSupplyStock(RequestBody).
    func recordSupplyStock(_ familyId: String, _ supplementId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> SupplementOut {
        try await request("POST", "families/\(p(familyId))/supplements/\(p(supplementId))/stock", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    /// The supply ledger, newest first, at most 100 rows. TWIN: Android listSupplyStock.
    func listSupplyStock(_ familyId: String, _ supplementId: String) async throws -> [StockEventOut] {
        try await request("GET", "families/\(p(familyId))/supplements/\(p(supplementId))/stock")
    }

    /// Removes one `removable` entry and answers the item. No key: DossierMD's own 404 on our own retry
    /// means it is already gone. TWIN: Android deleteSupplyStock.
    func deleteSupplyStock(_ familyId: String, _ supplementId: String, _ eventId: String) async throws -> SupplementOut {
        try await request("DELETE", "families/\(p(familyId))/supplements/\(p(supplementId))/stock/\(p(eventId))")
    }

    func supplementIntakes(
        _ familyId: String,
        supplementId: String? = nil,
        memberId: String? = nil,
        start: String? = nil,
        end: String? = nil,
        // With no start, the server defaults to the last 366 days (heatmap max window is 1Y).
        limit: Int? = nil,
        // IANA account zone (needs start and end): timestamped intakes match by their instant's
        // day in that zone, date-only ones by taken_on.
        dayTimezone: String? = nil
    ) async throws -> [SupplementIntakeOut] {
        try await request("GET", "families/\(p(familyId))/supplement-intakes", query: [
            ("supplement_id", supplementId), ("member_id", memberId),
            ("start", start), ("end", end), ("limit", q(limit)), ("day_timezone", dayTimezone),
        ])
    }

    func deleteSupplementIntake(_ familyId: String, _ intakeId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/supplement-intakes/\(p(intakeId))")
    }

    /// `X-Catalogue-Scope` says suggestions|full.
    func supplementCatalog(_ familyId: String, q query: String = "", kind: String? = nil) async throws -> CatalogueAnswer<SupplementCatalogItemOut> {
        try await requestCatalogue("families/\(p(familyId))/supplement-catalog",
                                   query: [("q", query), ("kind", kind)])
    }

    func createSupplementCatalog(_ familyId: String, idempotencyKey: String? = nil, _ body: SupplementCatalogCreate) async throws -> SupplementCatalogItemOut {
        try await request("POST", "families/\(p(familyId))/supplement-catalog", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android createSupplementCatalog(RequestBody); preserve the encoded attempt.
    func createSupplementCatalog(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> SupplementCatalogItemOut {
        try await request("POST", "families/\(p(familyId))/supplement-catalog", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    // --- integrations (server-pulled CGM, etc.) ---

    func integrations(_ familyId: String) async throws -> [IntegrationOut] {
        try await request("GET", "families/\(p(familyId))/integrations")
    }

    /// OAuth wearable connectors (Withings/Oura/Fitbit/Dexcom). native=true → the vendor redirects
    /// to the dossiermd:// custom scheme so the connect finishes in-app.
    func oauthAuthorize(_ familyId: String, _ provider: String, memberId: String, native: Bool = true) async throws -> OAuthAuthorizeOut {
        try await request("GET", "families/\(p(familyId))/integrations/oauth/\(p(provider))/authorize",
                          query: [("member_id", memberId), ("native", q(native))])
    }

    func completeOauth(_ familyId: String, _ provider: String, _ body: OAuthComplete) async throws -> IntegrationOut {
        try await request("POST", "families/\(p(familyId))/integrations/oauth/\(p(provider))/complete", body: body)
    }

    func syncIntegration(_ familyId: String, _ integrationId: String) async throws -> IntegrationOut {
        try await request("POST", "families/\(p(familyId))/integrations/\(p(integrationId))/sync")
    }

    func deleteIntegration(_ familyId: String, _ integrationId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/integrations/\(p(integrationId))")
    }

    // --- family users / memberships + invitations ---

    func memberships(_ familyId: String) async throws -> [MembershipOut] {
        try await request("GET", "families/\(p(familyId))/memberships")
    }

    func updateMembership(_ familyId: String, _ userId: String, _ body: MembershipUpdate) async throws -> MembershipOut {
        try await request("PATCH", "families/\(p(familyId))/memberships/\(p(userId))", body: body)
    }

    func confirmMembershipRole(_ familyId: String, _ userId: String) async throws -> MembershipOut {
        try await request("POST", "families/\(p(familyId))/memberships/\(p(userId))/confirm-role")
    }

    func declineMembershipRole(_ familyId: String, _ userId: String) async throws -> MembershipOut {
        try await request("POST", "families/\(p(familyId))/memberships/\(p(userId))/decline-role")
    }

    func removeMembership(_ familyId: String, _ userId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/memberships/\(p(userId))")
    }

    func invitations(_ familyId: String) async throws -> [InvitationOut] {
        try await request("GET", "units/\(p(familyId))/invitations")
    }

    func inviteMember(_ familyId: String, idempotencyKey: String? = nil, _ body: InvitationCreate, stepUpToken: String? = nil) async throws -> InvitationOut {
        try await request("POST", "units/\(p(familyId))/invitations", body: body, headers: keyedStepUp(idempotencyKey, stepUpToken))
    }

    // TWIN: Android inviteMember(RequestBody); preserve the encoded attempt.
    func inviteMember(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String, stepUpToken: String? = nil) async throws -> InvitationOut {
        try await request("POST", "units/\(p(familyId))/invitations", bodyJson: bodyJson, headers: keyedStepUp(idempotencyKey, stepUpToken))
    }

    func cancelInvitation(_ familyId: String, _ invitationId: String) async throws {
        try await requestVoid("DELETE", "units/\(p(familyId))/invitations/\(p(invitationId))")
    }

    func resendInvitation(_ familyId: String, _ invitationId: String, stepUpToken: String? = nil) async throws -> InvitationOut {
        try await request("POST", "units/\(p(familyId))/invitations/\(p(invitationId))/resend", headers: stepUpHeaders(stepUpToken))
    }

    // --- automatic family sharing policy ---

    func sharingPolicy(_ familyId: String) async throws -> SharingPolicyOut {
        try await request("GET", "families/\(p(familyId))/sharing-policy")
    }

    // A widening change answers a sharing 428; send it through the sharing step-up helper.
    func updateSharingPolicy(_ familyId: String, _ body: SharingPolicyUpdate, stepUpToken: String? = nil) async throws -> SharingPolicyOut {
        try await request("PUT", "families/\(p(familyId))/sharing-policy", body: body, headers: stepUpHeaders(stepUpToken))
    }

    // --- document measurement extraction + temporary share links ---

    func extractDocument(_ familyId: String, _ documentId: String, dateFormat: String? = nil) async throws -> DocumentExtract {
        try await request("POST", "families/\(p(familyId))/documents/\(p(documentId))/extract",
                          query: [("date_format", dateFormat)])
    }

    /// Extract candidate LAB ANALYTES from a report, for saving as one lab panel.
    func labExtractDocument(_ familyId: String, _ documentId: String, dateFormat: String? = nil) async throws -> DocumentLabExtract {
        try await request("POST", "families/\(p(familyId))/documents/\(p(documentId))/lab-extract",
                          query: [("date_format", dateFormat)])
    }

    /// Re-run text extraction (incl. OCR) on a document — e.g. a scan showing "Not parsed".
    func reparseDocument(_ familyId: String, _ documentId: String) async throws -> DocumentOut {
        try await request("POST", "families/\(p(familyId))/documents/\(p(documentId))/reparse")
    }

    /// Link / unlink a document to a medical record (condition, medication, …).
    func linkDocument(_ familyId: String, _ documentId: String, _ body: DocumentLinkCreate) async throws -> DocumentOut {
        try await request("POST", "families/\(p(familyId))/documents/\(p(documentId))/links", body: body)
    }

    func unlinkDocument(_ familyId: String, _ documentId: String, _ recordId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/documents/\(p(documentId))/links/\(p(recordId))")
    }

    /// Everything linked to one record: direct documents AND whole collections (metadata only).
    /// Twins: Android ApiService.recordDocumentLinks / web api.recordDocumentLinks. Not vaulted.
    func recordDocumentLinks(_ familyId: String, _ recordId: String) async throws -> RecordDocumentsOut {
        try await request("GET", "families/\(p(familyId))/records/\(p(recordId))/document-links")
    }

    func linkCollectionRecord(
        _ familyId: String, _ collectionId: String, _ body: DocumentLinkCreate
    ) async throws -> CollectionDetailOut {
        try await request("POST", "families/\(p(familyId))/collections/\(p(collectionId))/links", body: body)
    }

    func unlinkCollectionRecord(_ familyId: String, _ collectionId: String, _ recordId: String) async throws {
        try await requestVoid(
            "DELETE", "families/\(p(familyId))/collections/\(p(collectionId))/links/\(p(recordId))"
        )
    }

    func shareLinks(_ familyId: String, _ documentId: String) async throws -> [ShareLinkOut] {
        try await request("GET", "families/\(p(familyId))/documents/\(p(documentId))/share-links")
    }

    func createShareLink(_ familyId: String, _ documentId: String, _ body: ShareLinkCreate, stepUpToken: String? = nil) async throws -> ShareLinkOut {
        try await request("POST", "families/\(p(familyId))/documents/\(p(documentId))/share-links", body: body, headers: stepUpHeaders(stepUpToken))
    }

    func revokeShareLink(_ familyId: String, _ linkId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/document-share-links/\(p(linkId))")
    }

    /// Central "Sharing & access" overview: every active outbound grant in one list.
    func sharesOverview(_ familyId: String) async throws -> SharesOverview {
        try await request("GET", "families/\(p(familyId))/shares/overview")
    }

    func clearShareHistoryItem(_ familyId: String, _ linkId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/share-history/\(p(linkId))")
    }

    func clearShareHistory(_ familyId: String) async throws {
        try await requestVoid("POST", "families/\(p(familyId))/share-history/clear")
    }

    /// Global search across people, documents, records (decrypted titles), and lab panels.
    // Twins: web api.search / Android ApiService.search; only foreground search opts in.
    func search(_ familyId: String, q query: String, includeOwnPrivateRegimen: Bool = false) async throws -> SearchResults {
        try await request("GET", "families/\(p(familyId))/search", query: [
            ("q", query), ("include_own_private_regimen", String(includeOwnPrivateRegimen)),
        ])
    }

    func revokeRecordShare(_ familyId: String, _ sharedId: String) async throws {
        try await requestVoid("POST", "families/\(p(familyId))/shares/\(p(sharedId))/revoke")
    }

    func collectionShareLinks(_ familyId: String, _ collectionId: String) async throws -> [ShareLinkOut] {
        try await request("GET", "families/\(p(familyId))/collections/\(p(collectionId))/share-links")
    }

    func createCollectionShareLink(_ familyId: String, _ collectionId: String, _ body: ShareLinkCreate, stepUpToken: String? = nil) async throws -> ShareLinkOut {
        try await request("POST", "families/\(p(familyId))/collections/\(p(collectionId))/share-links", body: body, headers: stepUpHeaders(stepUpToken))
    }

    // --- device-sealed outward sharing (ADR-0061; app/api/outward.py) ---
    // prepare → seal on this device → upload → activate. Never queued offline: a share needs the
    // server now. The link key and password are never in any request; `execute` seals an
    // X-Vault-Grant with the standard key only, and asks again with the private key only on the
    // server's 428 (a private emergency copy). TWIN: Android data/ApiService.kt.

    /// A prepare answer decoded, plus its `report` member's exact bytes (`OutwardSeal.rawJsonMember`).
    private func prepareRequest<B: Encodable>(_ path: String, body: B?, headers: [String: String] = [:]) async throws -> OutwardPreparedResponse {
        var encoded: Data? = nil
        if let body { encoded = try await encodeBody(body) }
        let (data, _) = try await execute(makeRequest("POST", path, query: [], bodyData: encoded,
                                                      contentType: encoded == nil ? nil : "application/json", headers: headers))
        let prepared: OutwardPrepared = try decodeBody(data)
        return OutwardPreparedResponse(prepared: prepared, reportJson: OutwardSeal.rawJsonMember(data, key: "report"))
    }

    func prepareReportLink(_ familyId: String, _ memberId: String, _ body: ReportLinkPrepare, stepUpToken: String? = nil) async throws -> OutwardPreparedResponse {
        try await prepareRequest("families/\(p(familyId))/members/\(p(memberId))/report-links/prepare", body: body, headers: stepUpHeaders(stepUpToken))
    }

    func prepareDocumentLink(_ familyId: String, _ documentId: String, _ body: SealedDocumentLinkPrepare, stepUpToken: String? = nil) async throws -> OutwardPrepared {
        try await prepareRequest("families/\(p(familyId))/documents/\(p(documentId))/share-links/prepare", body: body, headers: stepUpHeaders(stepUpToken)).prepared
    }

    func prepareCollectionLink(_ familyId: String, _ collectionId: String, _ body: SealedDocumentLinkPrepare, stepUpToken: String? = nil) async throws -> OutwardPrepared {
        try await prepareRequest("families/\(p(familyId))/collections/\(p(collectionId))/share-links/prepare", body: body, headers: stepUpHeaders(stepUpToken)).prepared
    }

    /// The sealed envelope's bytes (`application/octet-stream`); 204.
    func uploadOutwardBlob(_ familyId: String, _ blobId: String, envelope: Data) async throws {
        var request = makeRequest("PUT", "families/\(p(familyId))/outward-blobs/\(p(blobId))", query: [], bodyData: envelope,
                                  contentType: "application/octet-stream", headers: [:])
        request.timeoutInterval = OfflinePolicy.longRequestDeadline
        _ = try await execute(request)
    }

    func activateReportLink(_ familyId: String, _ linkId: String, _ body: SealedLinkActivate) async throws -> SealedLinkCreated {
        try await request("POST", "families/\(p(familyId))/report-links/\(p(linkId))/activate", body: body)
    }

    func activateShareLink(_ familyId: String, _ linkId: String, _ body: SealedLinkActivate) async throws -> SealedLinkCreated {
        try await request("POST", "families/\(p(familyId))/share-links/\(p(linkId))/activate", body: body)
    }

    func emergencyContactKey(_ familyId: String, _ connectionId: String) async throws -> EmergencyContactKeyOut {
        try await request("GET", "families/\(p(familyId))/break-glass-contacts/\(p(connectionId))/key")
    }

    func outwardPending(_ familyId: String, privateKeys: Bool = false) async throws -> OutwardPendingOut {
        try await request("GET", "families/\(p(familyId))/outward/pending", query: [("private_keys", String(privateKeys))])
    }

    func prepareScheduleRun(_ familyId: String, _ scheduleId: String) async throws -> OutwardPreparedResponse {
        try await prepareRequest("families/\(p(familyId))/report-schedules/\(p(scheduleId))/runs/prepare", body: Optional<SealedLinkActivate>.none)
    }

    func activateScheduleRun(_ familyId: String, _ scheduleId: String, _ runId: String) async throws {
        try await requestVoid("POST", "families/\(p(familyId))/report-schedules/\(p(scheduleId))/runs/\(p(runId))/activate")
    }

    func prepareEmergencySnapshot(_ familyId: String, _ grantId: String) async throws -> OutwardPreparedResponse {
        try await prepareRequest("families/\(p(familyId))/breakglass/grants/\(p(grantId))/snapshot/prepare", body: Optional<SealedLinkActivate>.none)
    }

    func activateEmergencySnapshot(_ familyId: String, _ grantId: String, _ body: EmergencySnapshotActivate) async throws {
        try await requestVoid("POST", "families/\(p(familyId))/breakglass/grants/\(p(grantId))/snapshot/activate", body: body)
    }

    // Site administration lives in the SEPARATE operator console app — this patient
    // app carries no admin endpoints.

    // --- feature flags + self profile ---

    /// Resolved {key: bool} flag map for the current user; missing values are unavailable.
    func featureFlags(_ familyId: String? = nil) async throws -> [String: Bool] {
        try await request("GET", "feature-flags", query: [("family_id", familyId)])
    }

    func updateProfile(_ body: ProfileUpdate) async throws -> Me {
        try await request("PATCH", "me", body: body)
    }

    // --- barcode lookup (served entirely locally from the catalog; 404 if absent) ---

    func foodBarcode(_ familyId: String, _ barcode: String) async throws -> FoodCatalogItemOut {
        try await request("GET", "families/\(p(familyId))/food-barcode/\(p(barcode))")
    }

    // --- health-history intake (guided questionnaire) ---

    /// The Tier-0 question set the wizard renders generically.
    func intakeCatalog(_ familyId: String) async throws -> IntakeCatalogOut {
        try await request("GET", "families/\(p(familyId))/intake-catalog")
    }

    /// Owner/member filling in-app: records + applies immediately (status="applied").
    func submitIntake(_ familyId: String, _ memberId: String, idempotencyKey: String? = nil, _ body: IntakeSubmissionCreate) async throws -> IntakeSubmissionOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/intake-submissions", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android submitIntake(RequestBody); preserve the encoded attempt.
    func submitIntake(_ familyId: String, _ memberId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> IntakeSubmissionOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/intake-submissions", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    /// Review queue — link-sourced submissions land PENDING. A metadata-only history page:
    /// `member_id` filters on the server, `X-Next-Cursor` names the older page. Read through
    /// `intakeSubmissionHistory` (Data/HistoryPage.swift), never directly. TWIN: Android ApiService.
    func intakeSubmissions(_ familyId: String, status: String? = nil, memberId: String? = nil,
                           limit: Int = historyPageLimit, cursor: String? = nil) async throws -> HistoryPage<IntakeSubmissionSummaryOut> {
        try await requestPage("families/\(p(familyId))/intake-submissions",
                              query: [("status", status), ("member_id", memberId), ("limit", q(limit)), ("cursor", cursor)])
    }

    /// One submission with its saved answers, read only when its details are opened. Connected-only.
    func intakeSubmission(_ familyId: String, _ submissionId: String) async throws -> IntakeSubmissionOut {
        try await request("GET", "families/\(p(familyId))/intake-submissions/\(p(submissionId))")
    }

    func applyIntakeSubmission(_ familyId: String, _ submissionId: String) async throws -> IntakeSubmissionOut {
        try await request("POST", "families/\(p(familyId))/intake-submissions/\(p(submissionId))/apply")
    }

    func rejectIntakeSubmission(_ familyId: String, _ submissionId: String) async throws -> IntakeSubmissionOut {
        try await request("POST", "families/\(p(familyId))/intake-submissions/\(p(submissionId))/reject")
    }

    /// Capability links a relative (no account) opens to submit a history for this person.
    func createIntakeLink(_ familyId: String, _ memberId: String, _ body: IntakeLinkCreate, stepUpToken: String? = nil) async throws -> IntakeLinkOut {
        try await request("POST", "families/\(p(familyId))/members/\(p(memberId))/intake-links", body: body, headers: stepUpHeaders(stepUpToken))
    }

    func intakeLinks(_ familyId: String, _ memberId: String) async throws -> [IntakeLinkOut] {
        try await request("GET", "families/\(p(familyId))/members/\(p(memberId))/intake-links")
    }

    func deleteIntakeLink(_ familyId: String, _ linkId: String) async throws {
        try await requestVoid("DELETE", "families/\(p(familyId))/intake-links/\(p(linkId))")
    }

    // ── Voice assistant ──────────────────────────────────────────────────────
    // Parse an on-device transcript into proposed actions (nothing is saved). `apply-batch`
    // commits the confirmed actions in ONE transaction; the Idempotency-Key (one per confirm
    // attempt, reused on a retry of it) makes a re-sent tap a no-op. Gated by the `voice`
    // feature flag (404 when off).

    func voiceIntent(_ familyId: String, _ body: VoiceIntentRequest) async throws -> VoiceIntentOut {
        try await request("POST", "families/\(p(familyId))/voice-intent", body: body)
    }

    func voiceIntentApplyBatch(
        _ familyId: String,
        _ idempotencyKey: String,
        _ body: VoiceApplyBatch
    ) async throws -> VoiceApplyBatchOut {
        try await request(
            "POST", "families/\(p(familyId))/voice-intent/apply-batch", body: body,
            headers: ["Idempotency-Key": idempotencyKey]
        )
    }

    // TWIN: Android voiceIntentApplyBatch(RequestBody); preserve the encoded attempt.
    func voiceIntentApplyBatch(_ familyId: String, _ idempotencyKey: String, bodyJson: String) async throws -> VoiceApplyBatchOut {
        try await request("POST", "families/\(p(familyId))/voice-intent/apply-batch", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }

    func voiceIntentApply(_ familyId: String, idempotencyKey: String? = nil, _ body: VoiceApplyRequest) async throws -> VoiceApplyOut {
        try await request("POST", "families/\(p(familyId))/voice-intent/apply", body: body, headers: idempotency(idempotencyKey))
    }

    // TWIN: Android voiceIntentApply(RequestBody); preserve the encoded attempt.
    func voiceIntentApply(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String) async throws -> VoiceApplyOut {
        try await request("POST", "families/\(p(familyId))/voice-intent/apply", bodyJson: bodyJson, headers: idempotency(idempotencyKey))
    }
}

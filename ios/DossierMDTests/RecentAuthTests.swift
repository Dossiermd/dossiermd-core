import XCTest
@testable import DossierMD
final class RecentAuthTests: XCTestCase {
    func test_recent_auth_refusal_never_becomes_session_rejection() {
        XCTAssertTrue(recentAuthRequired(428,"recent_auth_required","bulk_egress"))
        XCTAssertTrue(shouldRetryRecentAuth(428,"recent_auth_required","bulk_egress",0,true))
        XCTAssertFalse(shouldRetryRecentAuth(428,"recent_auth_required","bulk_egress",1,true))
        XCTAssertFalse(shouldRetryRecentAuth(428,"recent_auth_required","bulk_egress",0,false))
        XCTAssertFalse(recentAuthRequired(400,"reauth_failed","bulk_egress"))
        XCTAssertFalse(recentAuthRequired(428,"recent_auth_required","account_close"))
        for status in [400,428,429,503] {XCTAssertFalse(OfflinePolicy.isApiRejection(ApiError.http(status:status,body:#"{"detail":{"code":"recent_auth_required","purpose":"bulk_egress"}}"#,contentType:"application/json",requestId:nil,retryAfterSeconds:nil)))}
    }
    func testExactFixtureAndRedaction() throws {
        let url=try XCTUnwrap(Bundle(for:Self.self).url(forResource:"recent_auth_v1",withExtension:"json"))
        let copy=try JSONDecoder().decode([String:String].self,from:Data(contentsOf:url))
        XCTAssertEqual(recentAuthCopy,copy)
        let receipt=RecentAuthReceipt(token:"sentinel",expires_at:300,owner:.init(user_id:"user",family_id:"family",server_origin:"server",session_generation:1))
        XCTAssertFalse(String(reflecting:receipt).contains("sentinel"))
    }
    @MainActor func testCapturedOwnerCancellationAndAdmittedExpiry() async throws {
        var owner=RecentAuthOwner(user_id:"u",family_id:"f",server_origin:"s",session_generation:1)
        var now=0.0;var proofs=0
        let controller=RecentAuthController(getOwner:{owner},now:{now},requestProof:{_ in proofs += 1;return RecentAuthReceipt(token:"t",expires_at:now+300,owner:owner)})
        try await controller.run(.backup("f")){_,_,valid in now=301;XCTAssertTrue(valid())}
        do {try await controller.run(.backup("f")){_,_,_ in owner=RecentAuthOwner(user_id:"u",family_id:"other",server_origin:"s",session_generation:1)};XCTFail()}catch is RecentAuthCancelled{}
        XCTAssertEqual(proofs,2)
    }
}

extension RecentAuthTests {
    // TWIN: Android RecentAuthDialogTest.aPasskeyAskedForLaterStaysOffered.
    @MainActor func testAPasskeyAskedForLaterStaysOffered() async throws {
        let tokens=TokenStore();try tokens.save(TokenPair(access_token:"access",refresh_token:"refresh",token_type:"bearer"))
        defer{tokens.clear();AuthStubURLProtocol.reset()}
        let config=URLSessionConfiguration.ephemeral;config.protocolClasses=[AuthStubURLProtocol.self]
        let api=ApiService(tokens:tokens,session:URLSession(configuration:config),baseURL:{URL(string:"https://example.test/")!})
        let repo=DossierMDRepository(api:api,tokens:tokens)
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond{request in
            let path=request.url!.path
            if path.hasSuffix("2fa/status"){return .init(status:200,contentType:"application/json",body:#"{"enabled":false,"has_passkey":false}"#)}
            if path.hasSuffix("passkey/begin"){return .init(status:200,contentType:"application/json",body:#"{"handle":"handle","options":{}}"#)}
            return .init(status:400,contentType:"application/json",body:#"{"detail":{"code":"passkey_required","message":"x"}}"#)
        }
        let state=RecentAuthState();state.setFamily("family")
        defer{state.cancel()}
        let action=Task{try? await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in XCTFail("not admitted")}}
        for _ in 0..<3000 {if state.open && !state.busy{break};try await Task.sleep(nanoseconds:10_000_000)}
        XCTAssertFalse(state.passkeyOffered)
        let passkeys=StepUpPasskeys(provider:{_ in nil})
        await state.prove(repo,"password",password:"secret",passkeys:passkeys)
        XCTAssertEqual(state.error,PASSKEY_REQUIRED);XCTAssertTrue(state.passkeyOffered)
        await state.prove(repo,"passkey",passkeys:passkeys)
        XCTAssertEqual(state.error,RECENT_AUTH_CANCELLED);XCTAssertTrue(state.passkeyOffered)
        state.cancel();await action.value
    }
    // TWIN: Android RecentAuthTransportTest / web useRecentAuth.test.tsx.
    @MainActor func testPasskeyRefusalThenOwnerExchangeRequiresExplicitProtectedRetry() async throws {
        let tokens=TokenStore();try tokens.save(TokenPair(access_token:"access",refresh_token:"refresh",token_type:"bearer"))
        defer{tokens.clear();AuthStubURLProtocol.reset()}
        let config=URLSessionConfiguration.ephemeral;config.protocolClasses=[AuthStubURLProtocol.self]
        let api=ApiService(tokens:tokens,session:URLSession(configuration:config),baseURL:{URL(string:"https://example.test/")!})
        let repo=DossierMDRepository(api:api,tokens:tokens)
        var completeBodies=[[String:Any]]()
        var exchangeNonce:String?
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond{request in
            let path=request.url!.path
            if path.hasSuffix("2fa/status"){return .init(status:200,contentType:"application/json",body:#"{"enabled":true}"#)}
            if path.hasSuffix("passkey/begin"){return .init(status:200,contentType:"application/json",body:#"{"handle":"handle","options":{}}"#)}
            let data:Data
            if let body=request.httpBody{data=body}
            else if let stream=request.httpBodyStream {
                stream.open();defer{stream.close()}
                var bytes=Data(),buffer=[UInt8](repeating:0,count:1024)
                while stream.hasBytesAvailable{let count=stream.read(&buffer,maxLength:buffer.count);if count<=0{break};bytes.append(contentsOf:buffer.prefix(count))}
                data=bytes
            }else{data=Data()}
            let body=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any] ?? [:]
            if path.hasSuffix("signin-link/exchange") {
                exchangeNonce=body["preauth_nonce"] as? String
                return .init(status:200,contentType:"application/json",body:#"{"attempt_grant":"owner-grant","expires_in":300}"#)
            }
            completeBodies.append(body)
            return completeBodies.count==1
                ? .init(status:429,contentType:"application/json",body:#"{"detail":{"code":"rate_limited"}}"#,headers:["Retry-After":"120"])
                : .init(status:200,contentType:"application/json",body:#"{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}"#)
        }
        let state=RecentAuthState();state.setFamily("family")
        defer{state.cancel()}
        var admitted=false
        let action=Task{try? await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in admitted=true}}
        for _ in 0..<3000 {if state.open && !state.busy{break};try await Task.sleep(nanoseconds:10_000_000)}
        XCTAssertTrue(state.open);XCTAssertFalse(state.busy)
        let passkeys=StepUpPasskeys(provider:{_ in ["id":"credential","type":"public-key"]})
        await state.prove(repo,"passkey",code:"123456",passkeys:passkeys)
        XCTAssertFalse(state.retry.canRetry("passkey"))
        await state.prove(repo,"passkey",code:"123456",passkeys:passkeys)
        XCTAssertEqual(completeBodies.count,1)
        state.ownerCode.code="00000000000000000000000001"
        await state.ownerCode.request(repo,email:"owner@example.test",stage:"reauth",exchange:true)
        XCTAssertTrue(state.ownerCode.canSubmit(state.retry,"passkey"))
        XCTAssertFalse(admitted);XCTAssertEqual(completeBodies.count,1)
        await state.prove(repo,"passkey",code:"123456",passkeys:StepUpPasskeys(provider:{_ in nil}))
        XCTAssertTrue(state.ownerCode.hasGrant)
        XCTAssertEqual(completeBodies.count,1)
        await state.prove(repo,"passkey",code:"123456",passkeys:passkeys)
        XCTAssertFalse(state.open)
        if state.open{state.cancel()}
        await action.value
        XCTAssertTrue(admitted);XCTAssertEqual(completeBodies.count,2)
        let sent=try XCTUnwrap(completeBodies.last)
        XCTAssertEqual(sent["attempt_grant"] as? String,"owner-grant")
        XCTAssertEqual(sent["preauth_nonce"] as? String,try XCTUnwrap(exchangeNonce))
        XCTAssertEqual(sent["passkey_handle"] as? String,"handle")
        XCTAssertEqual((sent["credential"] as? [String:Any])?["id"] as? String,"credential")
        XCTAssertEqual(sent["totp_code"] as? String,"123456")
        XCTAssertNil(sent["current_password"])
        XCTAssertFalse(state.ownerCode.hasGrant)
    }

    @MainActor func testCancelledProofCannotCompleteNewSameOwnerPrompt() async throws {
        let tokens=TokenStore();try! tokens.save(TokenPair(access_token:"access",refresh_token:"refresh",token_type:"bearer"))
        defer{tokens.clear();AuthStubURLProtocol.reset()}
        let config=URLSessionConfiguration.ephemeral;config.protocolClasses=[AuthStubURLProtocol.self]
        let api=ApiService(tokens:tokens,session:URLSession(configuration:config),baseURL:{URL(string:"http://localhost/")!})
        let repo=DossierMDRepository(api:api,tokens:tokens)
        AuthStubURLProtocol.respond{request in
            request.url!.path.hasSuffix("step-up") ? .init(status:200,contentType:"application/json",body:#"{"step_up_token":"old","expires_at":"2099-01-01T00:00:00Z"}"#,delay:0.15) : .init(status:200,contentType:"application/json",body:#"{"enabled":false}"#)
        }
        let state=RecentAuthState();state.setFamily("family")
        let first=Task{try? await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in XCTFail("cancelled action")}}
        for _ in 0..<3000 {if state.open && !state.busy{break};try await Task.sleep(nanoseconds:10_000_000)}
        let oldProof=Task{await state.prove(repo,"password",password:"secret",passkeys:StepUpPasskeys(provider:{_ in nil}))}
        for _ in 0..<3000 {if AuthStubURLProtocol.count(pathSuffix:"/auth/step-up")>0{break};try await Task.sleep(nanoseconds:10_000_000)}
        state.cancel()
        var published=false
        let second=Task{try? await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in published=true}}
        for _ in 0..<3000 {if state.open && !state.busy{break};try await Task.sleep(nanoseconds:10_000_000)}
        await oldProof.value
        XCTAssertTrue(state.open);XCTAssertFalse(published)
        state.cancel();await first.value;await second.value
    }
    @MainActor func testPendingFactorReadReservesOnePrompt() async throws {
        let tokens=TokenStore();try! tokens.save(TokenPair(access_token:"access",refresh_token:"refresh",token_type:"bearer"));defer{tokens.clear();AuthStubURLProtocol.reset()}
        let config=URLSessionConfiguration.ephemeral;config.protocolClasses=[AuthStubURLProtocol.self]
        let api=ApiService(tokens:tokens,session:URLSession(configuration:config),baseURL:{URL(string:"http://localhost/")!})
        let repo=DossierMDRepository(api:api,tokens:tokens)
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond{_ in .init(status:200,contentType:"application/json",body:#"{"enabled":false}"#,delay:0.1)}
        let state=RecentAuthState();state.setFamily("family")
        let first=Task{try? await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in XCTFail()}}
        await Task.yield()
        do{try await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in XCTFail()};XCTFail("second prompt must refuse")}catch{}
        // The one factor read has answered, so a second would have been sent by now.
        for _ in 0..<500 {if state.open && !state.busy{break};try await Task.sleep(nanoseconds:10_000_000)}
        XCTAssertTrue(state.open);XCTAssertFalse(state.busy)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix:"/auth/2fa/status"),1)
        state.cancel();await first.value
    }
}

extension RecentAuthTests {
    // State/transport coverage only. DataExportPlanControlsTests feeds these fixtures into
    // the actual DataExportScreen session and taps all six controls through the real dialog.
    @MainActor func testAllPlanStatesKeepSixControlsBehindProof() async throws {
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        api.provingPasswords()
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let actions: [RecentAuthAction] = [.archive("family", "captured-passphrase", []), .backup("family"), .prepare("family", "archive"), .prepare("family", "backup"), .job("family", "ready-archive"), .job("family", "ready-backup")]
        let filesBefore = Set((try? FileManager.default.contentsOfDirectory(atPath: LocalPHI.exports.path)) ?? [])
        defer {
            let after = Set((try? FileManager.default.contentsOfDirectory(atPath: LocalPHI.exports.path)) ?? [])
            for name in after.subtracting(filesBefore) { try? FileManager.default.removeItem(at: LocalPHI.exports.appendingPathComponent(name)) }
        }
        // The test host's scene can be inactive, and a download waits for an active one.
        // The probe takes each share sheet without opening it, so the next one has nothing to wait for.
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = try XCTUnwrap(scene.keyWindow)
        let previous = window.rootViewController
        window.rootViewController = FileShareProbeController()
        defer { window.rootViewController = previous }
        for usage in try portabilityUsageStates() {
            XCTAssertFalse(usage.archive_import_enabled)
            for action in actions {
                AuthStubURLProtocol.reset()
                AuthStubURLProtocol.respond { request in
                    let path = request.url!.path
                    if path.hasSuffix("/auth/2fa/status") {
                        return .init(status: 200, contentType: "application/json", body: #"{"enabled":false}"#)
                    }
                    if path.hasSuffix("/auth/step-up") {
                        return .init(status: 200, contentType: "application/json", body: #"{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}"#)
                    }
                    XCTAssertEqual(request.value(forHTTPHeaderField: "X-Step-Up-Token"), "receipt")
                    if path.hasSuffix("/exports") {
                        return .init(status: 200, contentType: "application/json", body: #"{"id":"ready","kind":"archive","status":"queued","created_at":"2026-10-20T12:00:00Z"}"#)
                    }
                    if path.hasSuffix("/archive") { XCTAssertEqual(request.value(forHTTPHeaderField: "X-Archive-Passphrase"), "captured-passphrase") }
                    return .init(status: 200, contentType: "application/zip", body: "file")
                }
                let state = RecentAuthState()
                state.setFamily("family")
                var performed = 0
                var released: Data?
                let fileId = UUID().uuidString.lowercased()
                let before = Set((try? FileManager.default.contentsOfDirectory(atPath: LocalPHI.exports.path)) ?? [])
                let cancelled = Task {
                    try? await state.run(action, repo: repo, returnFocus: {}) { _, _, _ in
                        XCTFail("Cancelled action released data")
                    }
                }
                for _ in 0..<500 { if state.open && !state.busy { break }; try await Task.sleep(nanoseconds: 10_000_000) }
                XCTAssertTrue(state.open)
                state.cancel()
                await cancelled.value
                XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/step-up"), 0)
                XCTAssertEqual(Set((try? FileManager.default.contentsOfDirectory(atPath: LocalPHI.exports.path)) ?? []), before)
                let confirmed = Task {
                    try await state.run(action, repo: repo, returnFocus: {}) { proof, captured, valid in
                        performed += 1
                        if case let .prepare(family, kind) = captured {
                            _ = try await api.requestExport(family, ExportRequest(kind: kind), stepUpToken: proof)
                        } else {
                            try await downloadZip(fileId: fileId, format: .zip, tokens: tokens, ownerValid: valid, scene: { scene }) {
                                let bytes: Data
                                switch captured {
                                case let .archive(family, passphrase, members): bytes = try await api.downloadArchive(family, passphrase: passphrase, stepUpToken: proof, memberIds: members)
                                case let .backup(family): bytes = try await api.downloadBackup(family, stepUpToken: proof)
                                case let .job(family, id): bytes = try await api.downloadExportJob(family, id, stepUpToken: proof)
                                default: XCTFail("Unexpected download action"); bytes = Data()
                                }
                                released = bytes
                                return bytes
                            }
                        }
                    }
                }
                for _ in 0..<500 { if state.open && !state.busy { break }; try await Task.sleep(nanoseconds: 10_000_000) }
                XCTAssertTrue(state.open)
                await state.prove(repo, "password", password: "secret", passkeys: StepUpPasskeys(provider: { _ in nil }))
                try await confirmed.value
                XCTAssertEqual(performed, 1)
                XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/step-up"), 1)
                let after = Set((try? FileManager.default.contentsOfDirectory(atPath: LocalPHI.exports.path)) ?? [])
                if case .prepare = action {
                    XCTAssertNil(released)
                    XCTAssertEqual(after, before)
                } else {
                    XCTAssertEqual(released, Data("file".utf8))
                    // The file stays only while its share sheet is open.
                    XCTAssertTrue(after.subtracting(before).isSubset(of: ["\(fileId).zip"]))
                    // The app deletes it once it sees that the sheet never opened, which can be during the next action.
                    try? FileManager.default.removeItem(at: LocalPHI.exports.appendingPathComponent("\(fileId).zip"))
                }
                XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/billing"), 0)
                state.dispose()
            }
        }
    }

    @MainActor func testExpiryDownloadsSameJobAndDeleteHasNoProof() async throws {
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        for kind in ["archive", "backup"] {
            AuthStubURLProtocol.reset()
            AuthStubURLProtocol.respond { request in
                if request.httpMethod == "DELETE" {
                    XCTAssertNil(request.value(forHTTPHeaderField: "X-Step-Up-Token"))
                    return .init(status: 204, contentType: "application/json", body: "")
                }
                if request.url!.path.hasSuffix("/download") {
                    XCTAssertTrue(request.url!.path.hasSuffix("/ready-\(kind)/download"))
                    XCTAssertEqual(request.value(forHTTPHeaderField: "X-Step-Up-Token"), "receipt-2")
                    return .init(status: 200, contentType: "application/zip", body: "file")
                }
                return .init(status: 200, contentType: "application/json", body: #"{"id":"ready-KIND","kind":"KIND","status":"queued","created_at":"2026-10-20T12:00:00Z"}"#.replacingOccurrences(of: "KIND", with: kind))
            }
            let owner = RecentAuthOwner(user_id: "u", family_id: "family", server_origin: "s", session_generation: 1)
            var now = 0.0
            var proofs = 0
            let controller = RecentAuthController(getOwner: { owner }, now: { now }, requestProof: { _ in
                proofs += 1
                return RecentAuthReceipt(token: "receipt-\(proofs)", expires_at: now + 300, owner: owner)
            })
            let job = try await controller.run(.prepare("family", kind)) { proof, _, _ in
                try await api.requestExport("family", ExportRequest(kind: kind), stepUpToken: proof)
            }
            now = 300
            _ = try await controller.run(.job("family", job.id)) { proof, _, _ in
                try await api.downloadExportJob("family", job.id, stepUpToken: proof)
            }
            XCTAssertEqual(proofs, 2)
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/exports"), 1)
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/ready-\(kind)/download"), 1)
            try await api.deleteExport("family", job.id)
        }
    }
}

extension RecentAuthTests {
    @MainActor func testRefusedAndStaleDownloadsCreateNoShareFile() async throws {
        let tokens=TokenStore();try! tokens.save(TokenPair(access_token:"access",refresh_token:"refresh",token_type:"bearer"));defer{tokens.clear()}
        let before=(try? FileManager.default.contentsOfDirectory(atPath:LocalPHI.exports.path)) ?? []
        let generation=LocalPHI.generation
        for status in [400,428,429,503] {
            do{try await downloadZip(fileId: "00000000-0000-0000-0000-000000000024", format: .zip,tokens:tokens,ownerValid:{true}){throw ApiError.http(status:status,body:#"{"detail":{"code":"recent_auth_required","purpose":"bulk_egress"}}"#,contentType:"application/json",requestId:nil,retryAfterSeconds:nil)};XCTFail()}catch{}
            XCTAssertEqual((try? FileManager.default.contentsOfDirectory(atPath:LocalPHI.exports.path)) ?? [],before)
            XCTAssertEqual(LocalPHI.generation,generation)
        }
        var current=true
        do{try await downloadZip(fileId: "00000000-0000-0000-0000-000000000024", format: .zip,tokens:tokens,ownerValid:{current}){current=false;return Data("file".utf8)};XCTFail()}catch is RecentAuthCancelled{}
        XCTAssertEqual((try? FileManager.default.contentsOfDirectory(atPath:LocalPHI.exports.path)) ?? [],before)
    }
}

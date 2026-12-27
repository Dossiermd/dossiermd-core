import Foundation

/// Device-sealed outward sharing (ADR-0061):
/// prepare → seal on this device → upload → activate, for a family whose keys this device holds
/// (`tno_v3`). A server-custody family keeps its one-shot mint; `sealsOnDevice` decides.
///
/// Secrets: the link key, the password and every derived key live in locals of one call. The
/// link key leaves only inside the URL fragment of the result, which the person copies or shares
/// themselves; the password only in the result, shown once. Neither is ever in a request, a log,
/// the Keychain, UserDefaults, the offline vault or the write queue — nothing here is queued: a
/// share needs the server now. (Swift `Data` cannot be reliably zeroed; the copies are dropped
/// when the call returns.)
///
/// Every recipient URL is built on this device's own web origin (`OutwardSeal.keyedLinkUrl`); the
/// server's key-less `url` is only a consistency check.
///
/// TWIN: Android `data/OutwardShares.kt` (same names) ↔ web `lib/outwardFlows.ts`.
enum OutwardShares {
    static let reportContentType = "application/json"
    static let familyKeysLocked = "This device can't unlock this family's keys right now."

    /// Whether shares from `familyId` are sealed on this device: it holds the family's vault keys.
    /// A server-custody family never has a bundle here (its prepare would answer 409
    /// `sealing_not_available`); a device-held family's legacy mint answers 409 `sealed_mint_required`.
    static func sealsOnDevice(_ familyId: String) -> Bool { VaultCustody.hasBundle(familyId) }

    /// The web origin a capability opens on (the `invitationLink` rule).
    static func webOrigin() -> String { webAppOrigin() }

    /// A sealed share failed BEFORE its activate was sent: no live link exists, so a retry is
    /// safe and the unknown-outcome latch must not engage. DossierMD's own definite refusals pass
    /// through unwrapped (the flows map them as before). TWIN: Android `NotActivatedException`.
    struct NotActivated: Error, LocalizedError {
        let underlying: Error
        var errorDescription: String? { (underlying as? LocalizedError)?.errorDescription ?? "The sealed copy was not activated." }
    }

    /// What a flow shows for a sealed-share failure: the failure under a `NotActivated`, else the
    /// error itself. TWIN: Android `OutwardShares.userFacing`.
    static func userFacing(_ error: Error) -> Error { (error as? NotActivated)?.underlying ?? error }

    /// One device-sealed link, shown once. `password` is nil for a link-key-only link.
    struct SealedLink: Equatable {
        let linkId: String
        let url: String
        let password: String?
        let expiresAt: String
        let asOf: String
    }

    private static func beforeActivate<T>(_ block: () async throws -> T) async throws -> T {
        do {
            return try await block()
        } catch is CancellationError {
            throw CancellationError()
        } catch let refusal as LocalWriteRefusal {
            throw refusal
        } catch let error as ApiError where !outcomeUnknown(error) {
            throw error
        } catch {
            throw NotActivated(underlying: error)
        }
    }

    /// PUT one envelope after checking its header against the reservation (an envelope whose
    /// header doesn't match never goes on the wire).
    private static func upload(_ api: ApiService, _ familyId: String, purpose: String, flags: UInt8,
                               blobId: String, envelope: Data) async throws {
        try OutwardSeal.requireHeader(envelope, purpose: purpose, flags: flags, blobId: blobId)
        try await api.uploadOutwardBlob(familyId, blobId, envelope: envelope)
    }

    /// The report frame: compact meta, then the report JSON exactly as the server sent it.
    static func reportFrame(_ response: OutwardPreparedResponse, subjectLabel: String?) throws -> Data {
        guard let report = response.reportJson else { throw OutwardSealError.invalid("the prepare carried no report") }
        return OutwardSeal.frame(
            meta: OutwardSeal.metaJson(asOf: response.prepared.as_of, contentType: reportContentType,
                                       filename: nil, subjectLabel: subjectLabel),
            body: report
        )
    }

    /// The password layer of a link: a fresh 12-character password and its own Argon2 salt.
    private struct LinkPassword {
        let password: String
        let salt: Data
        let keys: OutwardSeal.PasswordKeys
    }

    private static func newLinkPassword() throws -> LinkPassword {
        let password = OutwardSeal.generatePassword()
        let salt = TnoCrypto.randomBytes(OutwardSeal.saltLen)
        return LinkPassword(password: password, salt: salt, keys: try OutwardSeal.passwordKeys(password, salt: salt))
    }

    private static func activateBody(_ pw: LinkPassword?) -> SealedLinkActivate {
        guard let pw else { return SealedLinkActivate() }
        return SealedLinkActivate(auth_salt: TnoCrypto.b64uEncode(pw.salt), auth_verifier: TnoCrypto.b64uEncode(pw.keys.verifier))
    }

    /// A doctor report link. `onActivating` runs just before the activate is sent: from
    /// then on an unanswered request may have created a live link (the flow's latch); before it
    /// nothing can have.
    static func shareReport(
        _ api: ApiService,
        familyId: String,
        memberId: String,
        body: ReportLinkPrepare,
        subjectLabel: String?,
        stepUp: String?,
        origin: String = webOrigin(),
        onActivating: @MainActor () -> Void = {}
    ) async throws -> SealedLink {
        let kLink = TnoCrypto.randomBytes(OutwardSeal.keyLen)
        let (linkId, pw) = try await beforeActivate { () async throws -> (String, LinkPassword?) in
            let response = try await api.prepareReportLink(familyId, memberId, body, stepUpToken: stepUp)
            try OutwardSeal.checkPreparedTargets(response.prepared, .reportLink(memberId: memberId, sections: body.sections),
                                                 reportSections: reportSectionsOf(response.reportJson),
                                                 hasReport: response.reportJson != nil)
            guard let linkId = response.prepared.link_id else { throw OutwardSealError.invalid("no link reserved") }
            let pw = body.password ? try newLinkPassword() : nil
            let envelope = try OutwardSeal.seal(purpose: "report", blobId: response.prepared.blob_id,
                                                plaintext: try reportFrame(response, subjectLabel: subjectLabel),
                                                kLink: kLink, pwRoot: pw?.keys.pwRoot)
            try await upload(api, familyId, purpose: "report", flags: OutwardSeal.flagsFor(linkKey: true, password: pw != nil),
                             blobId: response.prepared.blob_id, envelope: envelope)
            return (linkId, pw)
        }
        await onActivating()
        let created = try await api.activateReportLink(familyId, linkId, activateBody(pw))
        return SealedLink(linkId: created.link_id,
                          url: try OutwardSeal.keyedLinkUrl(serverUrl: created.url, purpose: "report", token: created.token,
                                                            kLink: kLink, origin: origin),
                          password: pw?.password, expiresAt: created.expires_at, asOf: created.as_of)
    }

    /// One file of a document link: its bytes and what the recipient page shows.
    struct SealedFile {
        let bytes: Data
        let filename: String?
        let contentType: String
    }

    /// A document or collection link: every reserved file, in `document_ids` order, sealed
    /// under one link key (and one password). `readFile` reads a file as the server clears it for
    /// sharing; `prepare` is the document or the collection prepare. `scope` is what
    /// the person chose (`.document`, or `.collection` with the files they were SHOWN): a prepare
    /// naming anything else is refused before a file is read.
    static func shareDocuments(
        _ api: ApiService,
        familyId: String,
        scope: OutwardScope,
        password: Bool,
        prepare: () async throws -> OutwardPrepared,
        readFile: (String) async throws -> SealedFile,
        origin: String = webOrigin(),
        onActivating: @MainActor () -> Void = {}
    ) async throws -> SealedLink {
        let kLink = TnoCrypto.randomBytes(OutwardSeal.keyLen)
        let (linkId, pw) = try await beforeActivate { () async throws -> (String, LinkPassword?) in
            let prepared = try await prepare()
            switch scope {
            case .document, .collection: break
            default: throw LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH)
            }
            let pairs = try OutwardSeal.checkPreparedTargets(prepared, scope)
            guard let linkId = prepared.link_id else { throw OutwardSealError.invalid("no link reserved") }
            let pw = password ? try newLinkPassword() : nil
            let flags = OutwardSeal.flagsFor(linkKey: true, password: pw != nil)
            for pair in pairs {
                guard let documentId = pair.documentId else { throw LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH) }
                let blobId = pair.blobId
                let file = try await readFile(documentId)
                let frame = OutwardSeal.frame(
                    meta: OutwardSeal.metaJson(asOf: prepared.as_of, contentType: file.contentType,
                                               filename: file.filename, subjectLabel: nil),
                    body: file.bytes
                )
                let envelope = try OutwardSeal.seal(purpose: "document", blobId: blobId, plaintext: frame,
                                                    kLink: kLink, pwRoot: pw?.keys.pwRoot)
                try await upload(api, familyId, purpose: "document", flags: flags, blobId: blobId, envelope: envelope)
            }
            return (linkId, pw)
        }
        await onActivating()
        let created = try await api.activateShareLink(familyId, linkId, activateBody(pw))
        return SealedLink(linkId: created.link_id,
                          url: try OutwardSeal.keyedLinkUrl(serverUrl: created.url, purpose: "document", token: created.token,
                                                            kLink: kLink, origin: origin),
                          password: pw?.password, expiresAt: created.expires_at, asOf: created.as_of)
    }

    /// A document's metadata and the bytes the server clears for sharing (scan-gated).
    static func readDocument(_ api: ApiService, familyId: String, documentId: String) async throws -> SealedFile {
        let doc = try await api.document(familyId, documentId)
        let bytes = try await api.documentContentForSharing(familyId, documentId)
        return SealedFile(bytes: bytes, filename: doc.filename, contentType: doc.content_type)
    }

    // MARK: - Scheduled reports

    /// A schedule password made on this device, shown once, and the keys the server keeps.
    struct ScheduleSecret {
        let password: String
        let keys: SealedScheduleKeys
    }

    /// A schedule's password, set on this device: a fresh password and per-schedule salt,
    /// `pw_root` wrapped under DK_Standard for THIS schedule's id. A device-held family's schedule
    /// is created with no keys (password-required, it sends nothing); these go on its update.
    static func newScheduleKeys(familyId: String, scheduleId: String) throws -> ScheduleSecret {
        guard let fk = VaultCustody.outwardFamilyKeys(familyId) else { throw LocalWriteRefusal(message: familyKeysLocked) }
        let password = OutwardSeal.generatePassword()
        return ScheduleSecret(password: password, keys: try OutwardSeal.scheduleKeys(
            dk: fk.dkStandard, familyId: familyId, scheduleId: scheduleId, password: password,
            salt: TnoCrypto.randomBytes(OutwardSeal.saltLen)))
    }

    /// Set a sealed schedule's password (PATCH `sealed_keys`; the recipient is unchanged, so no
    /// step-up). The password is returned only once the server accepted the keys: any failure,
    /// a refusal or an unknown outcome, throws, so a caller never shows a password for a
    /// schedule that may not hold it. TWIN: web `resealSchedule` ↔ Android `bindScheduleKeys`.
    static func resealSchedule(_ api: ApiService, familyId: String, scheduleId: String) async throws -> String {
        let secret = try newScheduleKeys(familyId: familyId, scheduleId: scheduleId)
        _ = try await api.updateReportSchedule(familyId, scheduleId, ReportScheduleUpdate(sealed_keys: secret.keys))
        return secret.password
    }

    /// Prepare one run of a sealed schedule: seal the report under the schedule key. A key
    /// that does not open under THIS schedule's AAD is refused (no fallback).
    static func prepareScheduleRun(_ api: ApiService, familyId: String, scheduleId: String) async throws {
        let response = try await api.prepareScheduleRun(familyId, scheduleId)
        let prepared = response.prepared
        try OutwardSeal.checkPreparedTargets(prepared, .scheduleRun(scheduleId: scheduleId), hasReport: response.reportJson != nil)
        guard let runId = prepared.run_id else { throw OutwardSealError.invalid("no run reserved") }
        guard let wrapped = prepared.wrapped_key else { throw OutwardSealError.invalid("no schedule key") }
        guard let fk = VaultCustody.outwardFamilyKeys(familyId) else { throw LocalWriteRefusal(message: familyKeysLocked) }
        let pwRoot = try OutwardSeal.openScheduleKey(dk: fk.dkStandard, familyId: familyId, scheduleId: scheduleId,
                                                     wrapped: try TnoCrypto.b64uDecode(wrapped))
        let envelope = try OutwardSeal.seal(purpose: "schedule", blobId: prepared.blob_id,
                                            plaintext: try reportFrame(response, subjectLabel: nil), kLink: nil, pwRoot: pwRoot)
        try await upload(api, familyId, purpose: "schedule", flags: OutwardSeal.flagPassword, blobId: prepared.blob_id, envelope: envelope)
        try await api.activateScheduleRun(familyId, scheduleId, runId)
    }

    // MARK: - Emergency

    /// Refresh a grant's emergency snapshot: seal under K_emergency, then activate it for
    /// the epoch it was sealed under. A private grant's key is under DK_Private (slot 0x02).
    /// With `userId` known, an epoch below the one this device remembers for (user, grant)
    /// (`EmergencyApprovalSeqs.rememberedEpoch`) makes nothing (`EmergencyReviewRequired`, reason
    /// `staleEpoch`; TWIN: web `"stale_epoch"`): a
    /// server that kept an older epoch's wrapped key cannot have fresh data sealed under it. An
    /// accepted epoch is remembered. TWIN: Android `refreshEmergencySnapshot`.
    static func refreshEmergencySnapshot(_ api: ApiService, familyId: String, grantId: String,
                                         userId: String? = nil) async throws {
        let response = try await api.prepareEmergencySnapshot(familyId, grantId)
        let prepared = response.prepared
        try OutwardSeal.checkPreparedTargets(prepared, .emergency(grantId: grantId), hasReport: response.reportJson != nil)
        guard let epoch = prepared.epoch else { throw OutwardSealError.invalid("no key epoch") }
        if let userId {
            guard epoch >= EmergencyApprovalSeqs.rememberedEpoch(userId: userId, grantId: grantId) else {
                throw EmergencyReviewRequired(reason: staleEpoch)
            }
            EmergencyApprovalSeqs.rememberEpoch(userId: userId, grantId: grantId, epoch: epoch)
        }
        guard let wrappedB64 = prepared.wrapped_key else { throw OutwardSealError.invalid("no emergency key") }
        let wrapped = try TnoCrypto.b64uDecode(wrappedB64)
        guard let fk = VaultCustody.outwardFamilyKeys(familyId) else { throw LocalWriteRefusal(message: familyKeysLocked) }
        let dk: Data
        if wrapped.first == OutwardSeal.slotPrivate {
            guard let priv = fk.dkPrivate else { throw LocalWriteRefusal(message: familyKeysLocked) }
            dk = priv
        } else {
            dk = fk.dkStandard
        }
        let kEmergency = try OutwardSeal.unwrapUnderFamilyKey(dk, value: wrapped,
                                                              aad: OutwardSeal.emergencyKeyAad(grantId: grantId, epoch: epoch)).secret
        let envelope = try OutwardSeal.seal(purpose: "emergency", blobId: prepared.blob_id,
                                            plaintext: try reportFrame(response, subjectLabel: nil), kLink: kEmergency, pwRoot: nil)
        try await upload(api, familyId, purpose: "emergency", flags: OutwardSeal.flagLinkKey, blobId: prepared.blob_id, envelope: envelope)
        try await api.activateEmergencySnapshot(familyId, grantId, EmergencySnapshotActivate(blob_id: prepared.blob_id, epoch: epoch))
    }

    /// Who owns a grant's keys: the signed-in login (Share B's frame names it).
    struct GrantOwner: Equatable {
        let userId: String
        let email: String
    }

    /// A grant's settings as `checkEmergencyApproval` compares them.
    static func settings(of grant: BreakGlassGrantOut) -> OutwardSeal.GrantSettings {
        OutwardSeal.GrantSettings(grantId: grant.id, connectionId: grant.connection_id, memberId: grant.member_id,
                                  delayHours: grant.delay_hours, includePrivate: grant.include_private)
    }

    /// The automatic pass found no approval that opens here and matches the grant as it stands:
    /// no keys were made, and the grant's row asks for a Review (`EMERGENCY_REVIEW_REQUIRED`).
    struct EmergencyReviewRequired: Error, Equatable {
        /// Why, when it is not a missing/unopenable/older approval: `staleEpoch` for a snapshot
        /// prepare at an epoch older than this device remembers (web `"stale_epoch"`).
        var reason: String? = nil
    }
    static let staleEpoch = "stale_epoch"

    /// The family key that wraps K_emergency and the approval: DK_Private for a private grant.
    private static func emergencyFamilyKey(_ fk: VaultCustody.OutwardFamilyKeys, includePrivate: Bool) throws -> (dk: Data, slot: UInt8) {
        if includePrivate {
            guard let priv = fk.dkPrivate else { throw LocalWriteRefusal(message: familyKeysLocked) }
            return (priv, OutwardSeal.slotPrivate)
        }
        return (fk.dkStandard, OutwardSeal.slotStandard)
    }

    /// The family key this device holds for a wrapped value's slot byte (nil when not held here).
    private static func familyKeyForSlot(_ familyId: String) -> (UInt8) -> Data? {
        let fk = VaultCustody.outwardFamilyKeys(familyId)
        return { slot in
            switch slot {
            case OutwardSeal.slotStandard: return fk?.dkStandard
            case OutwardSeal.slotPrivate: return fk?.dkPrivate
            default: return nil
            }
        }
    }

    /// The contact's vault key, checked: the answer names the connection's other
    /// family as this device knows it (`knownContactFamilyId`), never this family, and the
    /// `approval` matches `settings` and that key. Nothing is wrapped otherwise.
    private static func checkedContact(_ contact: EmergencyContactKeyOut, familyId: String, knownContactFamilyId: String?,
                                       settings: OutwardSeal.GrantSettings,
                                       approval: OutwardSeal.EmergencyApproval?, rememberedSeq: Int) throws -> Data {
        let pub = try OutwardSeal.contactPubVault(contact, ownFamilyId: familyId)
        guard let knownContactFamilyId, contact.family_id.lowercased() == knownContactFamilyId.lowercased() else {
            throw LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH)
        }
        guard OutwardSeal.checkEmergencyApproval(familyId: familyId, knownContactFamilyId: knownContactFamilyId,
                                                 contactFamilyId: contact.family_id, contactPubVault: pub,
                                                 grant: settings, approval: approval, rememberedSeq: rememberedSeq) else {
            throw approval == nil || approval!.seq < rememberedSeq ? EmergencyReviewRequired() as Error
                : LocalWriteRefusal(message: OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH)
        }
        return pub
    }

    /// What a person approved by saving `settings` against the contact key the form SHOWED
    /// (the key shown is the key used). The fetched key must be the one whose SHA-256
    /// `shownContactKeySha256` names, else nothing is sealed or sent (`EMERGENCY_SETTINGS_MISMATCH`);
    /// a missing shown key refuses the same way. `seq` is one more than the grant's stored approval
    /// (when it opens here) and this device's remembered seq for the grant.
    private static func approvalFor(_ settings: OutwardSeal.GrantSettings, contact: EmergencyContactKeyOut,
                                    shownContactKeySha256: String?, storedSeq: Int?, rememberedSeq: Int) throws -> OutwardSeal.EmergencyApproval {
        let sha = OutwardSeal.contactKeySha256(try TnoCrypto.b64uDecode(contact.pub_vault))
        let seq = max(storedSeq ?? 0, rememberedSeq, 0) + 1
        guard let shownContactKeySha256, shownContactKeySha256.lowercased() == sha,
              OutwardSeal.approvalSeqRange.contains(seq) else {
            throw LocalWriteRefusal(message: OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH)
        }
        return OutwardSeal.EmergencyApproval(seq: seq, grantId: settings.grantId, connectionId: settings.connectionId,
                                             contactFamilyId: contact.family_id, contactKeySha256: sha,
                                             memberId: settings.memberId, delayHours: settings.delayHours,
                                             includePrivate: settings.includePrivate)
    }

    /// The grant's stored approval, opened with this device's family key (nil when absent or it
    /// does not open here).
    private static func storedApproval(_ grant: BreakGlassGrantOut, familyId: String) -> (value: Data, approval: OutwardSeal.EmergencyApproval)? {
        guard let value = grant.sealed_approval.flatMap({ try? TnoCrypto.b64uDecode($0) }),
              let approval = OutwardSeal.openEmergencyApproval(value, familyId: familyId, grantId: grant.id,
                                                               keyFor: familyKeyForSlot(familyId)) else { return nil }
        return (value, approval)
    }

    /// One key epoch for `settings`: Share A to the checked contact key, Share B (v5 frame)
    /// to the server's recovery key once it is checked against this device's pin, K_emergency and
    /// the approval under the family key.
    private static func emergencyKeys(_ api: ApiService, familyId: String, settings: OutwardSeal.GrantSettings, epoch: Int,
                                      owner: GrantOwner, contactPub: Data,
                                      approval: ((dk: Data, slot: UInt8)) throws -> Data) async throws -> EmergencyKeys {
        guard let recovery = try await api.vaultEpoch().pub_recovery else {
            throw LocalWriteRefusal(message: familyKeysLocked)
        }
        let pubRecovery = try TnoCrypto.b64uDecode(recovery)
        try VaultCustody.verifyRecoveryKeyAgainstPin(pubRecovery, baseURL: api.resolvedBaseURL)
        guard let fk = VaultCustody.outwardFamilyKeys(familyId) else { throw LocalWriteRefusal(message: familyKeysLocked) }
        let key = try emergencyFamilyKey(fk, includePrivate: settings.includePrivate)
        let m = try OutwardSeal.buildEmergencyKeys(
            familyId: familyId, grantId: settings.grantId, epoch: epoch, ownerId: owner.userId, ownerEmail: owner.email,
            delaySeconds: settings.delayHours * 3600, contactPubVault: contactPub, pubRecovery: pubRecovery,
            familyKey: key.dk, includePrivate: settings.includePrivate)
        return EmergencyKeys(epoch: m.epoch, wrapped_share_a: TnoCrypto.b64uEncode(m.wrappedShareA),
                             wrapped_share_b: TnoCrypto.b64uEncode(m.wrappedShareB),
                             wrapped_emergency_key: TnoCrypto.b64uEncode(m.wrappedEmergencyKey),
                             approval: TnoCrypto.b64uEncode(try approval(key)))
    }

    /// New emergency keys for a grant: the next epoch, bound to
    /// THIS grant's id and sent as the grant update's ONLY field (a new grant is created with none).
    /// Keys are made only against settings a person approved:
    /// - `submitted` set (a human save — the create form, or a Review that changed nothing): the
    ///   grant the server returned must state exactly what the person submitted, else NOTHING is
    ///   fetched or sealed and `EMERGENCY_SETTINGS_MISMATCH` is thrown; the approval is sealed fresh
    ///   against the contact key the form showed (`shownContactKeySha256`) with the
    ///   next `seq`.
    /// - `submitted` nil (the automatic foreground pass): the grant's stored `sealed_approval` must
    ///   open under this device's key, carry a `seq` no lower than this device remembers for the
    ///   grant, and match the grant as it stands and the fetched contact key, else
    ///   `EmergencyReviewRequired` (missing, unopenable or older) or a refusal (mismatch), with no keys.
    /// Either way the contact key answer must name `knownContactFamilyId` (the connection's other
    /// family as this device knows it), never this family, and the approval's `seq` is remembered
    /// (per signed-in user and grant) before the keys are sent. Throws on any failure; the grant
    /// then stays `rekey_required`. TWIN: web / Android `rekeyEmergencyGrant`.
    static func rekeyEmergencyGrant(_ api: ApiService, familyId: String, grant: BreakGlassGrantOut, owner: GrantOwner,
                                    knownContactFamilyId: String?,
                                    submitted: OutwardSeal.GrantSettings? = nil,
                                    shownContactKeySha256: String? = nil) async throws -> BreakGlassGrantOut {
        let current = settings(of: grant)
        if let submitted, !sameSettings(submitted, current) {
            throw LocalWriteRefusal(message: OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH)
        }
        let stored = storedApproval(grant, familyId: familyId)
        let remembered = EmergencyApprovalSeqs.remembered(userId: owner.userId, grantId: grant.id)
        // Automatic: an approval older than one this device has seen is a replay; ask for a Review.
        if submitted == nil, let stored, stored.approval.seq < remembered { throw EmergencyReviewRequired() }
        let contact = try await api.emergencyContactKey(familyId, grant.connection_id)
        let approval: OutwardSeal.EmergencyApproval?
        if submitted != nil {
            approval = try approvalFor(current, contact: contact, shownContactKeySha256: shownContactKeySha256,
                                       storedSeq: stored?.approval.seq, rememberedSeq: remembered)
        } else {
            approval = stored?.approval
        }
        let contactPub = try checkedContact(contact, familyId: familyId, knownContactFamilyId: knownContactFamilyId,
                                            settings: current, approval: approval, rememberedSeq: remembered)
        let epoch = nextEpoch(grant, owner: owner)
        let keys = try await emergencyKeys(api, familyId: familyId, settings: current, epoch: epoch,
                                           owner: owner, contactPub: contactPub) { key in
            // The person's approval, verbatim: it binds no epoch.
            if submitted == nil, let stored { return stored.value }
            return try OutwardSeal.sealEmergencyApproval(dk: key.dk, slot: key.slot, familyId: familyId, approval: approval!)
        }
        var update = BreakGlassGrantUpdate()
        update.emergency_keys = keys
        let saved = try await api.updateBreakGlassGrant(familyId, grant.id, update)
        rememberSaved(owner: owner, grantId: grant.id, seq: approval!.seq, epoch: epoch)
        return saved
    }

    /// The epoch new keys are made at: one above the grant's and any this device already keyed or
    /// accepted, so a server reporting an older `key_epoch` cannot hold two keys at one epoch.
    private static func nextEpoch(_ grant: BreakGlassGrantOut, owner: GrantOwner) -> Int {
        max(grant.key_epoch, EmergencyApprovalSeqs.rememberedEpoch(userId: owner.userId, grantId: grant.id)) + 1
    }

    /// Sealed (or accepted) and saved: from now on this device refuses an older approval or key
    /// epoch for the grant. Only after the save, so a failed save never leaves the stored approval
    /// below the remembered seq (TWIN: web / Android `rekeyEmergencyGrant`).
    private static func rememberSaved(owner: GrantOwner, grantId: String, seq: Int, epoch: Int) {
        EmergencyApprovalSeqs.remember(userId: owner.userId, grantId: grantId, seq: seq)
        EmergencyApprovalSeqs.rememberEpoch(userId: owner.userId, grantId: grantId, epoch: epoch)
    }

    /// Save an edit of an existing grant (the edit form and Review): the changed
    /// settings and a key epoch made for them go in ONE update (the server needs new keys with a
    /// changed delay or private scope), sealed with a fresh approval of what the person submitted.
    /// The grant the server returns must then state exactly that, else `EMERGENCY_SETTINGS_MISMATCH`
    /// (the keys sent are bound to the submitted settings, so no copy is prepared from them and the
    /// automatic pass will not rekey). TWIN: web / Android, same rules.
    static func editEmergencyGrant(_ api: ApiService, familyId: String, grant: BreakGlassGrantOut, sections: [String],
                                   delayHours: Int, includePrivate: Bool, linkExpiresDays: Int, owner: GrantOwner,
                                   knownContactFamilyId: String?, shownContactKeySha256: String?,
                                   stepUpToken: String?) async throws -> BreakGlassGrantOut {
        let submitted = OutwardSeal.GrantSettings(grantId: grant.id, connectionId: grant.connection_id, memberId: grant.member_id,
                                                  delayHours: delayHours, includePrivate: includePrivate)
        let remembered = EmergencyApprovalSeqs.remembered(userId: owner.userId, grantId: grant.id)
        let contact = try await api.emergencyContactKey(familyId, grant.connection_id)
        let approval = try approvalFor(submitted, contact: contact, shownContactKeySha256: shownContactKeySha256,
                                       storedSeq: storedApproval(grant, familyId: familyId)?.approval.seq,
                                       rememberedSeq: remembered)
        let contactPub = try checkedContact(contact, familyId: familyId, knownContactFamilyId: knownContactFamilyId,
                                            settings: submitted, approval: approval, rememberedSeq: remembered)
        let epoch = nextEpoch(grant, owner: owner)
        let keys = try await emergencyKeys(api, familyId: familyId, settings: submitted, epoch: epoch,
                                           owner: owner, contactPub: contactPub) { key in
            try OutwardSeal.sealEmergencyApproval(dk: key.dk, slot: key.slot, familyId: familyId, approval: approval)
        }
        let update = BreakGlassGrantUpdate(sections: sections, delay_hours: delayHours, include_private: includePrivate,
                                           link_expires_days: linkExpiresDays, active: true, emergency_keys: keys)
        let saved = try await api.updateBreakGlassGrant(familyId, grant.id, update, stepUpToken: stepUpToken)
        rememberSaved(owner: owner, grantId: grant.id, seq: approval.seq, epoch: epoch)
        guard sameSettings(settings(of: saved), submitted) else {
            throw LocalWriteRefusal(message: OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH)
        }
        return saved
    }

    /// This family's own safety code, from the vault public key THIS device holds (never a key
    /// the server names). Nil when the device holds no vault seed for the family.
    static func ownSafetyCode(_ familyId: String) -> String? {
        guard let seed = VaultCustody.outwardFamilyKeys(familyId)?.vaultSeed,
              let pair = try? TnoCrypto.xwingKeygenDerand(seed) else { return nil }
        return OutwardSeal.safetyCode(familyId: familyId, pubVault: pair.publicKey)
    }

    /// The contact family's safety code for the key the server names, or nil when the answer does
    /// not name the connection's other family as this device knows it (or names this family).
    static func contactSafetyCode(_ contact: EmergencyContactKeyOut, familyId: String, knownContactFamilyId: String) -> String? {
        guard contact.family_id.lowercased() == knownContactFamilyId.lowercased(),
              let pub = try? OutwardSeal.contactPubVault(contact, ownFamilyId: familyId) else { return nil }
        return OutwardSeal.safetyCode(familyId: contact.family_id, pubVault: pub)
    }

    /// Whether a grant's row asks for a Review (`EMERGENCY_REVIEW_REQUIRED`): it needs keys and the
    /// automatic pass would refuse — no stored approval that opens here and matches the grant as it
    /// stands (and, once read, the contact key). A grant just released, whose approval still
    /// matches, waits for the automatic pass instead. An approval older than the seq this device
    /// remembers for `userId` and the grant also asks for a Review.
    static func needsReview(_ grant: BreakGlassGrantOut, familyId: String, contact: EmergencyContactKeyOut?,
                            knownContactFamilyId: String, userId: String?) -> Bool {
        guard grant.rekey_required else { return false }
        guard let approval = storedApproval(grant, familyId: familyId)?.approval else { return true }
        if let userId, approval.seq < EmergencyApprovalSeqs.remembered(userId: userId, grantId: grant.id) { return true }
        let current = settings(of: grant)
        guard let contact, let pub = try? OutwardSeal.contactPubVault(contact, ownFamilyId: familyId) else {
            return !(sameSettings(OutwardSeal.GrantSettings(grantId: approval.grantId, connectionId: approval.connectionId,
                                                            memberId: approval.memberId, delayHours: approval.delayHours,
                                                            includePrivate: approval.includePrivate), current) &&
                approval.contactFamilyId.lowercased() == knownContactFamilyId.lowercased())
        }
        return !OutwardSeal.checkEmergencyApproval(familyId: familyId, knownContactFamilyId: knownContactFamilyId,
                                                   contactFamilyId: contact.family_id, contactPubVault: pub,
                                                   grant: current, approval: approval)
    }

    private static func sameSettings(_ a: OutwardSeal.GrantSettings, _ b: OutwardSeal.GrantSettings) -> Bool {
        a.grantId.lowercased() == b.grantId.lowercased() && a.connectionId.lowercased() == b.connectionId.lowercased() &&
            a.memberId.lowercased() == b.memberId.lowercased() && a.delayHours == b.delayHours &&
            a.includePrivate == b.includePrivate
    }

    /// The contact's side of a release: unwrap both shares with this family's vault
    /// seed, derive K_emergency and build the page URL with it in the fragment, on this device's
    /// own origin. Nil when the owner never prepared a copy (`EMERGENCY_NONE_CONTACT`). Throws when
    /// the release names another owner family, this device holds no seed, or the shares do not
    /// open (`EMERGENCY_OPEN_FAILED`). `ownerFamilyId` is the connection's other family.
    static func contactReleaseUrl(myFamilyId: String, ownerFamilyId: String, grantId: String,
                                  release: EmergencyReleaseOut, origin: String = webOrigin()) throws -> String? {
        guard OutwardSeal.releaseOwnerMatches(release, ownerFamilyId: ownerFamilyId) else {
            throw LocalWriteRefusal(message: OutwardSharingCopy.EMERGENCY_OPEN_FAILED)
        }
        guard let snapshot = release.snapshot, let epoch = release.epoch,
              let shareA = release.wrapped_share_a, let shareB = release.wrapped_share_b_release else { return nil }
        guard let seed = VaultCustody.outwardFamilyKeys(myFamilyId)?.vaultSeed else {
            throw LocalWriteRefusal(message: OutwardSharingCopy.EMERGENCY_OPEN_FAILED)
        }
        let vault = try TnoCrypto.xwingKeygenDerand(seed)
        let k = try OutwardSeal.contactEmergencyKey(
            contactVault: vault, ownerFamilyId: ownerFamilyId, grantId: grantId, requestId: release.request_id,
            epoch: epoch, wrappedShareA: try TnoCrypto.b64uDecode(shareA),
            wrappedShareBRelease: try TnoCrypto.b64uDecode(shareB))
        return try OutwardSeal.keyedLinkUrl(serverUrl: snapshot.url, purpose: "emergency", token: snapshot.token,
                                            kLink: k, origin: origin)
    }

    // MARK: - Pending work

    /// Work through `/outward/pending` one item at a time: prepare each listed schedule run and
    /// refresh each listed emergency snapshot. Declares `private_keys` when this device holds
    /// the family's private key, so grants that include private items are listed too; their prepare
    /// answers the typed 428 and is sent again with that key. A `rekey_required` grant
    /// gets its next key epoch first when `owner` is known (`rekeyEmergencyGrant`, automatic: only
    /// against the grant's stored approval — a grant without one waits for its owner's Review); a
    /// `rekey_required` schedule waits for its owner's "New password". One item's failure does not
    /// stop the rest; nothing is queued, nothing prompts. Returns how many were done.
    static func processPending(_ api: ApiService, familyId: String, owner: GrantOwner? = nil) async throws -> Int {
        guard sealsOnDevice(familyId) else { return 0 }
        let pending = try await api.outwardPending(
            familyId, privateKeys: VaultCustody.outwardFamilyKeys(familyId)?.dkPrivate != nil)
        var done = 0
        for item in pending.schedules where item.reason != "rekey_required" {
            try Task.checkCancellation()
            if await attempt({ try await prepareScheduleRun(api, familyId: familyId, scheduleId: item.schedule_id) }) { done += 1 }
        }
        var grants: [BreakGlassGrantOut]? = nil
        var connections: [ConnectionOut]? = nil
        for item in pending.emergency {
            try Task.checkCancellation()
            if item.reason == "rekey_required" {
                guard let owner else { continue }
                let rekeyed = await attempt({
                    let all: [BreakGlassGrantOut]
                    if let cached = grants {
                        all = cached
                    } else {
                        all = try await api.breakGlassGrants(familyId)
                        grants = all
                    }
                    guard let grant = all.first(where: { $0.id.lowercased() == item.grant_id.lowercased() }) else {
                        throw LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH)
                    }
                    // Only the grant's creator may set its keys (`can_set_keys`); anyone else waits.
                    guard grant.can_set_keys else { throw LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH) }
                    if connections == nil { connections = try await api.connections(familyId) }
                    let known = connections?.first {
                        $0.id.lowercased() == grant.connection_id.lowercased() && $0.status == "accepted"
                    }?.other_family_id
                    // Automatic: only against the approval a person sealed (no `submitted`).
                    _ = try await rekeyEmergencyGrant(api, familyId: familyId, grant: grant, owner: owner,
                                                      knownContactFamilyId: known)
                })
                if !rekeyed { continue }
            }
            if await attempt({ try await refreshEmergencySnapshot(api, familyId: familyId, grantId: item.grant_id,
                                                                  userId: owner?.userId) }) { done += 1 }
        }
        return done
    }

    /// Another device may hold the lease or the item may have gone; the next trigger retries.
    private static func attempt(_ block: () async throws -> Void) async -> Bool {
        do { try await block(); return true } catch { return false }
    }
}

extension OutwardShares.SealedLink {
    /// The once-shown link in the shape `CreatedReportLink` renders (url + password, never emailed).
    func asReportLink(memberId: String, sections: [String]) -> ReportLinkOut {
        ReportLinkOut(id: linkId, token: nil, url: url, password: password, password_protected: password != nil,
                      emailed: false, sections: sections, member_id: memberId, expires_at: expiresAt, created_at: asOf)
    }
}

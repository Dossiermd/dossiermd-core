import Foundation

/// What this device asked a prepare to reserve. The server is not trusted to choose what is
/// shared: a prepare whose answer does not match what the person chose is refused BEFORE any
/// file is read, anything is sealed or uploaded, or an activate is sent, so no live link can
/// result. TWINS: web `outwardSeal.ts` `PreparedExpectation` ↔ Android `PreparedExpectation`.
enum OutwardScope: Equatable {
    /// A doctor report link about `memberId`; `sections` as asked (nil = the server's defaults).
    case reportLink(memberId: String, sections: [String]?)
    /// A run of exactly this schedule.
    case scheduleRun(scheduleId: String)
    /// A snapshot for exactly this grant.
    case emergency(grantId: String)
    /// One document: exactly this one (`memberId` its person, when this device knows it).
    case document(documentId: String, memberId: String? = nil)
    /// A collection: exactly the files the person was SHOWN (never a fresh read).
    case collection(documentIds: [String], memberId: String? = nil)

    var purpose: String {
        switch self {
        case .reportLink: return "report"
        case .scheduleRun: return "schedule"
        case .emergency: return "emergency"
        case .document, .collection: return "document"
        }
    }
}

/// Shown when a prepare's answer does not match the request; nothing was shared.
let OUTWARD_SCOPE_MISMATCH = "DossierMD answered for something other than what you chose, so nothing was shared. Try again."

extension OutwardSeal {
    /// Refuse a prepare whose answer does not match `scope` (the house refusal: nothing was sent
    /// after it, so a retry is safe and the unknown-outcome latch does not engage). The echoes —
    /// purpose, person, schedule or grant — must be exactly what was asked, and an id that belongs
    /// to another kind of copy must be absent. `reportSections` is the `sections` array of the
    /// response's `report`, when it carried one. Ids compare case-insensitively. Returns the blob
    /// ids paired with the document ids, in the server's order.
    /// TWINS: web `outwardSeal.ts` `checkPreparedTargets` ↔ Android `OutwardShares.checkPreparedTargets`.
    @discardableResult
    static func checkPreparedTargets(_ prepared: OutwardPrepared, _ scope: OutwardScope, reportSections: [String]? = nil,
                                     hasReport: Bool = false) throws -> [(blobId: String, documentId: String?)] {
        func refuse() -> LocalWriteRefusal { LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH) }
        func same(_ got: String?, _ want: String?) -> Bool {
            guard let got, let want else { return false }
            return got.lowercased() == want.lowercased()
        }
        let blobs = (prepared.blob_ids.isEmpty ? [prepared.blob_id] : prepared.blob_ids).map { $0.lowercased() }
        let documents = prepared.document_ids.map { $0.lowercased() }
        guard Set(blobs).count == blobs.count, blobs.contains(prepared.blob_id.lowercased()) else { throw refuse() }
        guard prepared.purpose == scope.purpose else { throw refuse() }
        switch scope {
        case .reportLink(let memberId, _):
            guard same(prepared.member_id, memberId) else { throw refuse() }
        case .document(_, let memberId), .collection(_, let memberId):
            if let memberId, !same(prepared.member_id, memberId) { throw refuse() }
        case .scheduleRun, .emergency:
            break
        }
        if case .scheduleRun(let scheduleId) = scope {
            guard same(prepared.schedule_id, scheduleId) else { throw refuse() }
        } else if prepared.schedule_id != nil || prepared.run_id != nil {
            throw refuse()
        }
        if case .emergency(let grantId) = scope {
            guard same(prepared.grant_id, grantId) else { throw refuse() }
        } else if prepared.grant_id != nil || prepared.epoch != nil {
            throw refuse()
        }
        switch scope {
        case .reportLink(_, let sections):
            guard prepared.link_id != nil, prepared.wrapped_key == nil, hasReport, blobs.count == 1,
                  documents.isEmpty else { throw refuse() }
            if let sections {
                guard let got = reportSections, Set(got).isSubset(of: Set(sections)) else { throw refuse() }
            }
        case .scheduleRun:
            guard prepared.run_id != nil, prepared.wrapped_key != nil, prepared.link_id == nil, hasReport,
                  blobs.count == 1, documents.isEmpty else { throw refuse() }
        case .emergency:
            guard prepared.epoch != nil, prepared.wrapped_key != nil, prepared.link_id == nil, hasReport,
                  blobs.count == 1, documents.isEmpty else { throw refuse() }
        case .document(let documentId, _):
            guard prepared.link_id != nil, prepared.wrapped_key == nil, !hasReport, blobs.count == 1,
                  documents == [documentId.lowercased()] else { throw refuse() }
        case .collection(let shownIds, _):
            let shown = shownIds.map { $0.lowercased() }
            guard prepared.link_id != nil, prepared.wrapped_key == nil, !hasReport, !documents.isEmpty,
                  documents.count == shown.count, Set(shown).count == shown.count,
                  Set(documents).count == documents.count, Set(documents).isSubset(of: Set(shown)),
                  blobs.count == documents.count else { throw refuse() }
        }
        return blobs.enumerated().map { (blobId: $0.element, documentId: documents.indices.contains($0.offset) ? documents[$0.offset] : nil) }
    }
}

/// The `sections` of a report's exact JSON bytes, or nil when it has none.
func reportSectionsOf(_ reportJson: Data?) -> [String]? {
    guard let reportJson,
          let object = try? JSONSerialization.jsonObject(with: reportJson) as? [String: Any] else { return nil }
    return object["sections"] as? [String]
}

/// One file of a sealed document link as the dialog lists it before Share.
struct SharedFile: Equatable, Sendable {
    let id: String
    let name: String
}

/// The ids to share when a fresh read at Share time still matches what the person was shown,
/// else nil: the dialog shows the fresh list (`OutwardSharingCopy.COLLECTION_CHANGED`) and waits
/// for another confirmation. TWIN: web `ShareLinkDialog.tsx` `sameFiles` ↔ Android `sameFiles`.
func sealedShareTargets(shown: [SharedFile], fresh: [SharedFile]) -> [String]? {
    func key(_ f: SharedFile) -> String { "\(f.id.lowercased())|\(f.name)" }
    guard !shown.isEmpty, shown.map(key) == fresh.map(key) else { return nil }
    return shown.map(\.id)
}

// MARK: - The recipient URL on this device's own origin

extension OutwardSeal {
    /// The `scheme://host[:port]` of a URL string, lowercased, or nil when it has none.
    static func urlOrigin(_ url: String) -> String? {
        guard let c = URLComponents(string: url), let scheme = c.scheme?.lowercased(),
              let host = c.host?.lowercased(), !host.isEmpty else { return nil }
        return c.port.map { "\(scheme)://\(host):\($0)" } ?? "\(scheme)://\(host)"
    }

    /// The recipient URL for a sealed link: ALWAYS built on this device's own web origin, never
    /// on an origin the server chose (a host it named would otherwise receive the key from whoever
    /// opens the link). The server's key-less `serverUrl` is only a consistency check: on our
    /// origin it must equal our key-less page URL exactly, else this throws; on any other origin
    /// (or unreadable) it is ignored. TWIN: web `outwardSeal.ts` `keyedLinkUrl`.
    static func keyedLinkUrl(serverUrl: String?, purpose: String, token: String, kLink: Data, origin: String) throws -> String {
        guard !token.isEmpty else { throw OutwardSealError.invalid("link has no token") }
        let keyed = recipientUrl(origin: origin, purpose: purpose, token: token, kLink: kLink)
        let ours = String(keyed[..<keyed.range(of: "&k=", options: .backwards)!.lowerBound])
        if let serverUrl, let theirs = urlOrigin(serverUrl), theirs == urlOrigin(ours), serverUrl != ours {
            throw OutwardSealError.invalid("link url does not match this link")
        }
        return keyed
    }
}

// MARK: - Schedule keys bound to their schedule

extension OutwardSeal {
    /// A schedule's keys for `password`/`salt`, `pw_root` wrapped under DK_Standard with THIS
    /// schedule's AAD (`dm-outward-skey-v1|{family}|{schedule}`). A schedule is created with no
    /// keys; these go on its update, once its id exists.
    static func scheduleKeys(dk: Data, familyId: String, scheduleId: String, password: String, salt: Data) throws -> SealedScheduleKeys {
        let pk = try passwordKeys(password, salt: salt)
        let wrapped = try wrapUnderFamilyKey(dk, slot: slotStandard, secret: pk.pwRoot,
                                             aad: scheduleKeyAad(familyId: familyId, scheduleId: scheduleId))
        return SealedScheduleKeys(kdf_salt: TnoCrypto.b64uEncode(salt), auth_verifier: TnoCrypto.b64uEncode(pk.verifier),
                                  wrapped_schedule_key: TnoCrypto.b64uEncode(wrapped))
    }

    /// `pw_root` of THIS schedule, or a throw: a key wrapped for another schedule never opens (the
    /// server cannot move one schedule's key to another), nor one outside the standard slot.
    static func openScheduleKey(dk: Data, familyId: String, scheduleId: String, wrapped: Data) throws -> Data {
        let opened = try unwrapUnderFamilyKey(dk, value: wrapped, aad: scheduleKeyAad(familyId: familyId, scheduleId: scheduleId))
        guard opened.slot == slotStandard else { throw OutwardSealError.invalid("schedule key not in the standard slot") }
        return opened.secret
    }
}

// MARK: - Emergency contact key and release

extension OutwardSeal {
    /// The contact family's vault public key for Share A, or a throw: it must belong to ANOTHER
    /// family (Share A must leave this family) and be an X-Wing public key.
    /// TWIN: web `rekeyEmergencyGrant` ↔ Android `rekeyEmergencyGrant` checks.
    static func contactPubVault(_ contact: EmergencyContactKeyOut, ownFamilyId: String) throws -> Data {
        guard contact.family_id.lowercased() != ownFamilyId.lowercased() else {
            throw LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH)
        }
        let pub = try TnoCrypto.b64uDecode(contact.pub_vault)
        guard pub.count == TnoCrypto.xwingPkLen else { throw LocalWriteRefusal(message: OUTWARD_SCOPE_MISMATCH) }
        return pub
    }

    /// A release names its owner family, which is bound into K_emergency's derivation: it must be
    /// the family on the other end of this connection, or nothing is opened.
    static func releaseOwnerMatches(_ release: EmergencyReleaseOut, ownerFamilyId: String) -> Bool {
        guard let named = release.owner_family_id else { return false }
        return named.lowercased() == ownerFamilyId.lowercased()
    }
}

import Foundation

// Device-sealed outward sharing (ADR-0061; app/api/outward.py, app/schemas OutwardPrepared …).
// TWIN: Android data/ApiModels.kt (OutwardPrepared, SealedLinkActivate, …) ↔ web
// lib/api.gen.ts. Every wrapped value and salt is base64url without padding.

/// `POST …/report-links/prepare`. `password` says whether the device adds a password layer; the
/// password itself never goes in a request.
struct ReportLinkPrepare: Codable, Hashable {
    var sections: [String]? = nil
    @DefaultEmptyList var condition_ids: [String] = []
    @DefaultZeroInt var expires_in_days: Int = 14
    var window_days: Int? = nil
    var hub_ref: String? = nil
    @DefaultTrue var password: Bool = true
    var review_token: String? = nil
    var label: String? = nil
}

/// `POST …/documents/{id}/share-links/prepare` and the collection twin.
struct SealedDocumentLinkPrepare: Codable, Hashable {
    @DefaultZeroInt var expires_in_days: Int = 14
    @DefaultTrue var password: Bool = true
}

/// A reserved sealed copy. The report to seal is NOT decoded here: `ApiService` hands back the
/// response's `report` member verbatim (`OutwardPreparedResponse.reportJson`), so nothing this
/// client does not model is dropped from the recipient's copy.
struct OutwardPrepared: Codable, Hashable {
    /// What the server reserved and for whom: checked against what this device asked for
    /// (`OutwardSeal.checkPreparedTargets`) before anything is read or sealed.
    var purpose: String
    var member_id: String? = nil
    var schedule_id: String? = nil
    var grant_id: String? = nil
    var blob_id: String
    @DefaultEmptyList var blob_ids: [String] = []
    @DefaultEmptyList var document_ids: [String] = []
    var as_of: String
    var expires_at: String
    var link_id: String? = nil
    var run_id: String? = nil
    var epoch: Int? = nil
    var wrapped_key: String? = nil
}

struct OutwardPreparedResponse {
    let prepared: OutwardPrepared
    /// The exact bytes of the response's `report` value, or nil when it carried none.
    let reportJson: Data?
}

/// Both or neither: a password-protected copy sends the device-made salt and verifier.
struct SealedLinkActivate: Codable, Hashable {
    var auth_salt: String? = nil
    var auth_verifier: String? = nil
}

/// The raw token, returned once. `url` is the server's key-less page URL: only a consistency
/// check (`OutwardSeal.keyedLinkUrl`); the device builds the URL on its own origin.
struct SealedLinkCreated: Codable, Hashable {
    var link_id: String
    var token: String
    var url: String? = nil
    var expires_at: String
    var as_of: String
}

struct OutwardPendingSchedule: Codable, Hashable {
    var schedule_id: String
    var run_for: String
    var reason: String
}

struct OutwardPendingEmergency: Codable, Hashable {
    var grant_id: String
    var reason: String
}

struct OutwardPendingOut: Codable, Hashable {
    @DefaultEmptyList var schedules: [OutwardPendingSchedule] = []
    @DefaultEmptyList var emergency: [OutwardPendingEmergency] = []
}

/// A sealed schedule's password material. The password never reaches the server.
struct SealedScheduleKeys: Codable, Hashable {
    var kdf_salt: String
    var kdf_params: String = OutwardSeal.kdfParams
    var auth_verifier: String
    var wrapped_schedule_key: String
}

/// One emergency key epoch made on the owner's device.
struct EmergencyKeys: Codable, Hashable {
    var epoch: Int
    var wrapped_share_a: String
    var wrapped_share_b: String
    var wrapped_emergency_key: String
    /// The person-approved settings, sealed on a device under the same family key as
    /// `wrapped_emergency_key`. Required; the server stores it and never opens it.
    var approval: String
}

struct EmergencySnapshotActivate: Codable, Hashable {
    var blob_id: String
    var epoch: Int
}

struct EmergencySnapshotLink: Codable, Hashable {
    var token: String
    var url: String? = nil
    var as_of: String
    var expires_at: String
}

/// What a contact device needs to open a released emergency copy.
struct EmergencyReleaseOut: Codable, Hashable {
    var request_id: String
    /// The owner family, part of K_emergency's derivation: it must be the connection's other family.
    var owner_family_id: String? = nil
    // All absent for a grant the owner's device never keyed (nothing to open).
    var epoch: Int? = nil
    var wrapped_share_a: String? = nil
    var wrapped_share_b_release: String? = nil
    var snapshot: EmergencySnapshotLink? = nil
}

/// The contact family's vault public key, for wrapping Share A. Nothing else about
/// that family. `GET /families/{id}/break-glass-contacts/{connection_id}/key`.
struct EmergencyContactKeyOut: Codable, Hashable {
    var family_id: String
    var key_epoch: Int
    var pub_vault: String
    var pub_vault_owner_sig: String? = nil
}

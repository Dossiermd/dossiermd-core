import Foundation

/// Scoped edit-profile null semantics. Twin: Android data/MemberProfileUpdateBody.kt.
struct MemberProfileUpdateBody: Encodable {
    let member: FamilyMemberCreate
    let previousBirthDate: String?
    private enum CodingKeys: String, CodingKey { case birth_date }

    func encode(to encoder: Encoder) throws {
        try member.encode(to: encoder)
        if let previousBirthDate, !previousBirthDate.isEmpty, member.birth_date == nil {
            var fields = encoder.container(keyedBy: CodingKeys.self)
            try fields.encodeNil(forKey: .birth_date)
        }
    }
}

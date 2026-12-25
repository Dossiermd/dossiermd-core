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

/// What setup's "About you" saves. A cleared answer is sent as null: left out, the server would keep the old one.
struct MemberAboutUpdate: Encodable {
    let birth_year: Int?
    let sex: String?
    private enum CodingKeys: String, CodingKey { case birth_year, sex }

    func encode(to encoder: Encoder) throws {
        var fields = encoder.container(keyedBy: CodingKeys.self)
        try fields.encode(birth_year, forKey: .birth_year)
        try fields.encode(sex, forKey: .sex)
    }
}

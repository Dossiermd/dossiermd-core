import Foundation

// A Settings rename renames the account; the server renames the person in every family it
// can, but a family that holds its own keys keeps the name encrypted and the profile save
// carries no key for it. So after the save, each family's own person is renamed through the
// member edit, which seals the name with that family's key. A family whose person already
// has the name (the server renamed it) is left alone. Best effort: a family that cannot be
// reached or edited now keeps its old name until the next rename.
//
// Twins: web lib/selfRename.ts ↔ Android ui/SelfRename.kt.
func renameSelfInFamilies(
    _ familyIds: [String],
    name: String,
    listMembers: (String) async throws -> [MemberDto],
    rename: (_ familyId: String, _ memberId: String, _ name: String) async throws -> Void
) async {
    for familyId in familyIds {
        if Task.isCancelled { return }
        do {
            guard let me = try await listMembers(familyId).first(where: { $0.is_self }) else { continue }
            if me.display_name != name { try await rename(familyId, me.id, name) }
        } catch {
            // Best effort, per family (see above).
        }
    }
}

// A Settings rename renames the account; the server renames the person in every family it
// can, but a family that holds its own keys keeps the name encrypted and the profile save
// carries no key for it. So after the save, each family's own person is renamed through the
// member edit, which seals the name with that family's key. A family whose person already
// has the name (the server renamed it) is left alone. Best effort: a family that cannot be
// reached or edited now keeps its old name until the next rename.
//
// Twins: Android ui/SelfRename.kt ↔ iOS UI/SelfRename.swift.
import type { Member, Unit } from "./types";

export interface SelfRenameApi {
  listMembers: (familyId: string) => Promise<Member[]>;
  updateMember: (familyId: string, memberId: string, body: { display_name: string }) => Promise<Member>;
}

export async function renameSelfInFamilies(api: SelfRenameApi, units: Unit[], name: string): Promise<void> {
  for (const unit of units) {
    try {
      const self = (await api.listMembers(unit.id)).find(m => m.is_self);
      if (self && self.display_name !== name) await api.updateMember(unit.id, self.id, { display_name: name });
    } catch {
      // Best effort, per family (see above).
    }
  }
}

package com.dossiermd.ui

import com.dossiermd.data.MemberDto
import kotlin.coroutines.cancellation.CancellationException

/**
 * A Settings rename renames the account; the server renames the person in every family it
 * can, but a family that holds its own keys keeps the name encrypted and the profile save
 * carries no key for it. So after the save, each family's own person is renamed through the
 * member edit, which seals the name with that family's key. A family whose person already
 * has the name (the server renamed it) is left alone. Best effort: a family that cannot be
 * reached or edited now keeps its old name until the next rename.
 *
 * Twins: web lib/selfRename.ts ↔ iOS UI/SelfRename.swift.
 */
internal suspend fun renameSelfInFamilies(
    familyIds: List<String>,
    name: String,
    listMembers: suspend (familyId: String) -> List<MemberDto>,
    rename: suspend (familyId: String, memberId: String, name: String) -> Unit,
) {
    for (familyId in familyIds) {
        try {
            val self = listMembers(familyId).firstOrNull { it.is_self } ?: continue
            if (self.display_name != name) rename(familyId, self.id, name)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            // Best effort, per family (see above).
        }
    }
}

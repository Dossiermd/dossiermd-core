package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ImmunizationCreate
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementCreate

private fun requirementLabel(req: String): String = when (req) {
    "required" -> "Required"
    "recommended" -> "Recommended"
    else -> "Routine — keep up to date"
}

private val REQUIREMENT_ORDER = listOf("required", "recommended", "routine")

/**
 * Travel health — pick a destination + person to see recommended/required vaccines (with
 * coverage from existing immunisations), prophylactic medications, and advice. Mirrors the
 * web TravelPage. Records a vaccine via the immunisation endpoint and adds a prophylaxis as
 * a medication, reusing the existing write paths.
 */
@Composable
fun TravelScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
    onOpenRegimen: OpenRegimen = { _, _, _ -> },
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    var refresh by remember { mutableStateOf(0) }
    val vaccineMemory = rememberCreateFormMemory(repo, fid, "travel-vaccines")
    var vaccineTargets by vaccineMemory.state("targets") { emptySet<String>() }

    val membersState by load(fid) { repo.api.members(fid) }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val members = membersState?.getOrNull().orEmpty()
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: members.firstOrNull()?.id

    // Prophylactic medications added from this page this session (person + destination key + name).
    // Each receipt names its PERSON, and the set survives a person switch: shared, one person's
    // receipt told the next they had it; reset on the switch, switching back offered the first person
    // "Add" again — and a second tap filed a duplicate medication, since nothing here re-reads them.
    var addedProphylaxis by remember(fid) { mutableStateOf(setOf<String>()) }
    // Vaccines recorded from this page (person:code). `load` keeps the pre-record list on screen
    // while the post-record re-read is in flight, and the row has just taken a fresh create key —
    // so without this receipt a live "Record" came back on a slow link and a second tap filed a
    // second dose.
    var recordedNow by remember(fid) { mutableStateOf(setOf<String>()) }
    val catalogState by load(fid) { repo.api.travelCatalog(fid) }
    // Keyed on the PERSON: `load` keeps a successful result on screen while a re-keyed read is in
    // flight, so switching person from the shell's chip marked the new person's vaccines "Recorded"
    // from the previous person's record until the new read landed. Only
    // the person's reads are keyed — the chosen destination survives the switch.
    val immsState by key(fid, memberId) {
        load(Triple(fid, memberId, refresh)) {
            if (memberId == null) emptyList() else repo.immunizations(fid, memberId)
        }
    }
    // Read-safe: Record is offered only once the read landed.
    val recordedCodes = immsState?.getOrNull().orEmpty().map { it.vaccine_code }.toSet()

    var destKey by remember { mutableStateOf<String?>(null) }
    var menuOpen by remember { mutableStateOf(false) }

    ScreenColumn("Travel health", eyebrow = "Records") {
        vaccineTargets.forEach { target ->
            val recordWrite = vaccineMemory.write(target)
            recordWrite.snapshot?.let { frozen ->
                // TWIN: iOS TravelScreen / web TravelPage label the frozen target, not the selected person.
                val pending = AppGson.fromJson(frozen.bodyJson, ImmunizationCreate::class.java)
                val person = members.firstOrNull { it.id == pending.member_id }?.display_name ?: "Person unavailable"
                // Read-safe: a name for a pending save; its code is the fallback.
                val vaccine = catalogState?.getOrNull()?.destinations.orEmpty().flatMap { it.vaccines }
                    .firstOrNull { it.code == pending.vaccine_code }?.name ?: pending.vaccine_code
                Text("$person · $vaccine")
                FormActionMessage(error = recordWrite.error, blockedReason = networkFormBlockReason(OfflineState.offline),
                    onRetry = if (recordWrite.canRetry) recordWrite::retry else null, retryEnabled = !recordWrite.busy, failureRevision = recordWrite.failureRevision,
                    onStartNewAfterReview = if (recordWrite.phase == WritePhase.PARKED) recordWrite::startNewAfterReview else null)
            }
        }
        if (memberId == null) {
            MutedText("Add a person to start planning.")
            return@ScreenColumn
        }

        ListState(catalogState, empty = "No destinations available.") { catalog ->
            val destinations = catalog.destinations
            val dest = destinations.firstOrNull { it.key == destKey } ?: destinations.firstOrNull()

            SectionCard("Where are you going?") {
                Box {
                    OutlinedButton(onClick = { menuOpen = true }, modifier = Modifier.fillMaxWidth()) {
                        Text(dest?.name ?: "Pick a destination")
                    }
                    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                        destinations.forEach { d ->
                            DropdownMenuItem(
                                text = { Text(d.name) },
                                onClick = { destKey = d.key; menuOpen = false },
                            )
                        }
                    }
                }
            }

            if (catalog.disclaimer.isNotBlank()) {
                MedicalDisclaimer(catalog.disclaimer)
            }

            if (dest != null) {
                SectionCard("Vaccines") {
                    // Until this person's record has been READ, no vaccine is known to be unrecorded:
                    // an in-flight or failed read used to list every one with a live Record button,
                    // and a tap filed a second dose dated today. While it is in flight the rows wait
                    // (each person switch passes through this); a failed read keeps the requirements
                    // readable but offers no Record until a retry succeeds.
                    when {
                        immsState == null -> MutedText("Checking which vaccines are already recorded…")
                        immsState?.isFailure == true -> {
                            MutedText("Couldn't check which vaccines are already recorded. Nothing has been lost.")
                            TextButton(onClick = { refresh++ }) { Text("Try again") }
                        }
                    }
                    val recordKnown = immsState?.isSuccess == true
                    val ordered = if (immsState == null) emptyList()
                    else REQUIREMENT_ORDER.flatMap { req -> dest.vaccines.filter { it.requirement == req } }
                    ordered.forEach { v ->
                        val recorded = recordedCodes.contains(v.code) || "$memberId:${v.code}" in recordedNow
                        // One write state per row: the button says when it is busy, the row keeps
                        // its action on failure and the reason sits under the row for a retry.
                        val target = "$memberId:${dest.key}:${v.code}"
                        val recordWrite = vaccineMemory.write(target)
                        // A one-tap create keys on its row and takes a fresh key once it lands: a
                        // tap retried after a lost response replays the dose instead of filing two.
                        RowItem(
                            title = v.name,
                            subtitle = requirementLabel(v.requirement) + (if (v.note.isNotBlank()) " · ${v.note}" else ""),
                            trailing = {
                                if (recorded && recordWrite.snapshot == null) {
                                    Text("Recorded", color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelMedium)
                                } else if (editable && recordKnown) {
                                    // Recording a dose is a write — viewers browse only.
                                    TextButton(enabled = !recordWrite.editsLocked, onClick = {
                                        vaccineTargets = vaccineTargets + target
                                        val body = ImmunizationCreate(member_id = memberId, vaccine_code = v.code,
                                            given_on = today(), notes = "${v.name} — travel: ${dest.name}")
                                        recordWrite.runKeyed(repo, fid, memberId, "immunizations", body,
                                            write = { frozen -> repo.api.createImmunization(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                                            onSuccess = { recordedNow = recordedNow + "$memberId:${v.code}"; refresh++ })
                                    }) { Text(if (recordWrite.busy) "Recording…" else "Record") }
                                }
                            },
                        )

                    }
                }

                if (dest.medications.isNotEmpty()) {
                    SectionCard("Prophylactic medications") {
                        dest.medications.forEach { m ->
                            val addKey = "$memberId:${dest.key}:${m.name}"
                            // One retained keyed attempt per medication row: Retry resends the frozen add.
                            val addWrite = rememberCreateFormWrite(repo, fid, listOf(memberId, "prophylaxis", addKey))
                            // Keyed on the row like the vaccine above, so a lost response cannot
                            // file the medication twice.
                            val added = addKey in addedProphylaxis
                            RowItem(
                                title = m.name,
                                subtitle = m.note.ifBlank { m.category },
                                // Adding a medication is a write — viewers browse only. Nothing on
                                // this page re-reads medications, so the row itself carries the
                                // receipt (and stops offering a second, duplicate add).
                                trailing = when {
                                    added -> ({ Text("Added", color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelMedium) })
                                    !editable -> null
                                    else -> ({
                                        TextButton(enabled = !addWrite.editsLocked, onClick = {
                                            addWrite.runKeyed(repo, fid, memberId, "supplements",
                                                SupplementCreate(
                                                    member_id = memberId,
                                                    kind = "medication",
                                                    name = m.name,
                                                    frequency = "daily",
                                                    started_on = today(),
                                                    notes = "Travel prophylaxis — ${dest.name}",
                                                ),
                                                write = { frozen -> sendRegimen(frozen.bodyJson) { repo.api.addSupplement(frozen.owner.familyId, frozen.copy(bodyJson = it).requestBody(), frozen.key) } },
                                                onSuccess = { addedProphylaxis = addedProphylaxis + addKey })
                                        }) { Text(if (addWrite.busy) "Adding…" else "Add") }
                                    })
                                },
                            )
                            FormActionMessage(addWrite.error, onRetry = addWrite.retryAction,
                                failureRevision = addWrite.failureRevision, onStartNewAfterReview = addWrite.startNewAction)
                            CreateDuplicateReview(addWrite, { id -> members.find { it.id == id }?.display_name }, onView = onOpenRegimen)
                        }
                        if (editable) {
                            MutedText("Adds an ongoing medication you can edit on the Medications page — your travel clinic decides the right one and timing.")
                        }
                    }
                }

                if (dest.advice.isNotEmpty()) {
                    SectionCard("Before & during your trip") {
                        dest.advice.forEach { MutedText("• $it") }
                    }
                }
            }
        }
    }
}

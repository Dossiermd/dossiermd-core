"""Native lifetime tripwires."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android/app/src/main/java/com/dossiermd/ui"


@pytest.mark.parametrize(
    "file, writer, memory",
    [
        ("PersonScreen.kt", "doseWrite", "doseMemory"),
        ("HubPanels.kt", "standWrite", "standMemory"),
        ("HubPanels.kt", "checkinWrite", "checkinMemory"),
    ],
)
def test_tracker_writer_and_fields_share_retained_memory(file, writer, memory):
    source = (ANDROID / file).read_text()
    assert f"val {memory} = rememberCreateFormMemory(" in source
    assert f"memory = {memory}" in source
    assert f"{writer}.runKeyed(" in source
    assert f"createWrite = {writer}" in source


@pytest.mark.parametrize(
    "file, dialog",
    [
        ("PersonScreen.kt", "LogDoseDialog"),
        ("HubPanels.kt", "StandTestDialog"),
    ],
)
def test_tracker_inputs_lock_without_disabling_the_scroll_surface(file, dialog):
    source = (ANDROID / file).read_text().split(f"fun {dialog}(", 1)[1]
    assert "rememberField(memory, " in source
    assert "createWrite?.editsLocked" in source
    assert "createWrite?.takeIf { it.canRetry }" in source


def test_android_batch_uses_frozen_wire_and_locks_each_row():
    source = (ANDROID / "FoodEstimate.kt").read_text()
    assert "write.runKeyed(" in source
    assert "frozen.requestBody(), frozen.key" in source
    assert 'memory.state("estimate-rows")' in source
    assert "EstimateRowEditor(row, locked = locked" in source
    assert "onRetry = write.retryAction" in source


def test_swift_batch_retains_the_plate_until_verified_ack():
    source = (ROOT / "ios/DossierMD/Screens/FoodEstimateDialog.swift").read_text()
    assert "runFormWrite(snapshot: snapshot)" in source
    assert "idempotencyKey: frozen.key, bodyJson: frozen.bodyJson" in source
    assert "guard submit.snapshot == nil" in source
    assert ".disabled(submit.editsLocked)" in source


def test_cycle_keeps_the_private_whole_day_body_when_the_date_owner_changes():
    android = (ANDROID / "CycleScreen.kt").read_text()
    swift = (ROOT / "ios/DossierMD/Screens/CycleScreen.swift").read_text()
    assert 'rememberCreateFormMemory(repo, fid, listOf(memberId, "cycle-day"))' in android
    assert (
        'val attempt = dayWrite.snapshotFor(repo, fid, memberId, "cycle-logs", body)\n'
        "                    dayWrite.runKeyed(attempt, write" in android
    )
    assert "onSelectDate = { dayMemory.resetFields(); dayWrite.clear(); date = it" in android
    assert "onStartNewAfterReview" in android
    assert "let frozen = write.begin(snapshot: proposal)" in swift
    assert (
        "repo.logCycleDay(snapshot.owner.familyId, try snapshot.decoded(CycleLogCreate.self), idempotencyKey: snapshot.key, replaces: replaces)"
        in swift
    )
    editor = swift.split("private struct DayEditorCard", 1)[1].split(
        "/// Display text for a stored BBT", 1
    )[0]
    recovery = editor.index("FormActionMessage(")
    controls = editor.index('DateField("Date"')
    save = editor.index('Button(saving ? "Saving…"', controls)
    lock = editor.index(".disabled(submit.editsLocked || clearingDay)", save)
    assert recovery < controls < save < lock
    assert 'DateField("Date", value: date, max: cycleTodayIso(), enabled:' not in editor
    # Owner/session retirement moved into CreateSubmitStore: the day and reminder
    # attempts are retained per owner, and the store erases them at the session boundary.
    assert (
        '.retainsCreateSubmit(owner: dayOwner(memberId ?? ""), row: Self.dayRow, onShow:' in swift
    )
    assert (
        '.retainsCreateSubmit(owner: reminderOwner(memberId ?? ""), row: Self.reminderRow)' in swift
    )

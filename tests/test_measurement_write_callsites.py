"""Accidental-bypass gate for the canonical measurement payload writer."""

import ast
import functools
from pathlib import Path

import pytest

from tests.edition import extension_tests
from tests.source_roots import python_sources

BAD_WRITERS = [
    "from app.models.measurement import Measurement as M\ndef bad():\n    return M(value_ciphertext=b'x')\n",
    "def bad(m, c):\n    m.value_ciphertext = c.encrypt(b'x')\n",
    "def bad(m):\n    setattr(m, 'canonical_value_ciphertext', b'x')\n",
    "from sqlalchemy import insert\nfrom app.models.measurement import Measurement\ndef bad():\n    return insert(Measurement).values(value_ciphertext=b'x')\n",
    "from app.services.measurement_codec import pack_samples as p\ndef bad(samples):\n    return p(samples)\n",
    "from app.models.measurement import Measurement as M\ndef bad():\n    t = M.__table__\n    return t.update().values({'value_ciphertext': b'x'})\n",
    "from sqlalchemy import text\ndef bad():\n    return text('UPDATE measurements SET canonical_value_ciphertext = :x')\n",
    "from sqlalchemy import text\ndef bad():\n    return text('INSERT INTO measurement_chunks (payload_ciphertext) VALUES (:x)')\n",
    "from sqlalchemy import insert\nfrom app.models.measurement import Measurement\ndef bad():\n    stmt = insert(Measurement)\n    return stmt.values(value_ciphertext=b'x')\n",
    "import app.models.measurement as mm\nimport sqlalchemy as sa\ndef bad():\n    return sa.insert(mm.Measurement).values(value_ciphertext=b'x')\n",
    "from sqlalchemy import insert\nfrom app.models import Measurement\ndef bad():\n    d = {'value_ciphertext': b'x'}\n    return insert(Measurement).values(**d)\n",
    "from sqlalchemy import update\nfrom app.models import MeasurementChunk\ndef bad():\n    d = {'payload_ciphertext': b'x'}\n    stmt = update(MeasurementChunk.__table__)\n    return stmt.values(d)\n",
    "from sqlalchemy import insert\nfrom app.models import Measurement\ndef bad(d):\n    return insert(Measurement).values(**d)\n",
    "from sqlalchemy import update\nfrom app.models import MeasurementChunk\ndef bad(d):\n    stmt = update(MeasurementChunk)\n    return stmt.values(d)\n",
    "import app.models.measurement as mm\ndef bad(d):\n    return mm.Measurement(**d)\n",
    "def bad(m):\n    return m.value_ciphertext\n",
    "def bad():\n    return {'canonical_value_ciphertext': b'x'}\n",
    "def bad(m):\n    return m.payload_ciphertext\n",
    "def bad():\n    return {'payload_ciphertext': b'x'}\n",
    "def bad():\n    return sink(canonical_value_ciphertext=b'x')\n",
]


@pytest.mark.parametrize("source", BAD_WRITERS)
def test_scanner_detects_unreviewed_writer_shapes(source):
    found = scan_source(source, "app.services.new_ingest")
    assert any("app.services.new_ingest:bad" in sites for sites in found.values())


def test_model_module_is_not_a_blanket_writer_exemption():
    found = scan_source("def bad(m):\n    m.value_ciphertext = b'new'\n", "app.models.new_ingest")
    assert found["ciphertext_write"] == {"app.models.new_ingest:bad"}


def test_only_core_makes_new_measurement_ciphertext():
    found = scan_measurement_writes(Path(__file__).resolve().parents[1])
    assert found["ciphertext_write"] == {"app.services.measurement:write_measurement_value"}
    assert found["pack"] == {"app.services.measurement:write_measurement_value"}
    assert_writer_gate(found)


@pytest.mark.parametrize("source", BAD_WRITERS)
def test_real_gate_rejects_injected_bypass(tmp_path, source):
    original = Path(__file__).resolve().parents[1]
    for path, _ in python_sources(original):
        dest = tmp_path / path.relative_to(original)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(path.read_text())
    assert_writer_gate(scan_measurement_writes(tmp_path))
    (tmp_path / "app/services/new_ingest.py").write_text(source)
    with pytest.raises(AssertionError):
        assert_writer_gate(scan_measurement_writes(tmp_path))


CORE = "app.services.measurement:write_measurement_value"
CALLERS = {
    "app.services.measurement:create_measurement",
    "app.services.measurement:create_measurements_bulk._encrypt_all",
    "app.services.measurement:overwrite_mirrored_copies._apply",
    "app.services.measurement:update_measurement_value",
    "app.services.measurement:extract_chunk_reading",
    "app.services.measurement:rewrite_chunk",
    "app.export.portable:apply_portable_import",
    "app.services.measurement_compaction:_compact_group",
    "app.backup.archive:apply_validated_backup",
    "app.services.measurement_canonical_repair:repair_measurement_canonical_batch",
    # Zero-standing-key custody. A keyless (one-way Pub_Vault) bulk write seals each reading
    # through the core in the bulk writer's own body, the connectors' keyless ingest does the
    # same for a pulled batch, and the fold re-seals those one-way rows through the core once
    # the family's keys are granted.
    "app.services.measurement:create_measurements_bulk",
    "app.services.connector_ingest:_persist_blind_tno_samples",
    "app.security.boundary:_fold_vault_batches_with_cipher",
}
CONSTRUCTORS = CALLERS - {
    "app.services.measurement_canonical_repair:repair_measurement_canonical_batch",
    "app.backup.archive:apply_validated_backup",
    "app.services.measurement:update_measurement_value",
    "app.services.measurement:create_measurements_bulk._encrypt_all",
    "app.services.measurement:overwrite_mirrored_copies._apply",
    # The fold rewrites existing rows in place; it constructs none.
    "app.security.boundary:_fold_vault_batches_with_cipher",
}
MODELS = {"Measurement", "MeasurementChunk"}
REFERENCE_FIELDS = {"value_ciphertext", "canonical_value_ciphertext", "payload_ciphertext"}
FIELDS = {
    "value_ciphertext",
    "canonical_value_ciphertext",
    "notes_ciphertext",
    "payload_ciphertext",
}
# Sole dynamic re-encryption exception: registered fields/AAD, proved by rotation tests.
ROTATION = {"app.security.rotation:_reencrypt_model"}
# Generic loading must be followed by restore-mode classification (runtime backup tests).
LOADERS = {"app.backup.archive:apply_validated_backup"}


# Exact audited reference scopes: readers, empty constructors, rotation/restore,
# and other domains sharing the payload column name. New scopes require review.
# This is deliberately separate from write/DML checks; permission to READ a
# ciphertext never exempts a scope from the constructor or mutation gate.
REFERENCES = {
    # Other domains' history pages name their payload column only to charge its
    # LENGTH against the page byte budget before any row is loaded (read, never write).
    "app.api.care_team:list_providers",
    "app.api.episodes:list_episodes",
    "app.api.genetics:list_variants",
    "app.api.insurance:list_claims",
    "app.api.insurance:list_expenses",
    "app.api.insurance:list_policies",
    "app.api.newborn:list_newborn_logs",
    "app.services.exercise:list_workout_sessions",
    "app.services.nutrition:list_food_entries",
    "app.services.pregnancy:list_pregnancy_logs",
    "app.backup.validation:_normalize",
    "app.services.measurement:delete_chunk_reading",
    "app.api.assessments:create_assessment",
    "app.api.assessments:list_assessments._decrypt_all",
    "app.api.assessments:update_assessment",
    "app.api.care_team:_decrypt",
    "app.api.care_team:update_care_provider",
    "app.api.episodes:_decrypt",
    "app.api.episodes:update_episode",
    "app.api.genetics:_decrypt",
    "app.api.genetics:update_genetic_variant",
    "app.api.hubs:create_hub",
    "app.api.hubs:hide_hub",
    "app.api.hubs:update_hub",
    "app.api.insurance:update_insurance_policy",
    "app.api.lifestyle:get_social_history",
    "app.api.lifestyle:put_social_history",
    "app.api.measurement:list_doses._decrypt_all",
    "app.api.newborn:_decrypt",
    "app.api.newborn:update_log",
    "app.api.treatment:_decrypt",
    "app.api.treatment:update_cycle",
    "app.backup.archive:<module>",
    "app.backup.archive:apply_validated_backup",
    "app.export.portable:_collect",
    "app.export.portable:apply_portable_import",
    "app.export.record_explanations:collect_explanations",
    "app.export.record_explanations:import_explanations",
    "app.rag.structured:_cycle_text",
    "app.rag.structured:_nutrition_text",
    "app.rag.structured:_sleep_text",
    "app.rag.structured:_supplement_line",
    "app.rag.structured:_treatment_line",
    "app.rag.structured:_workout_text",
    "app.security.rotation:<module>",
    "app.services.assessment:create_assessment",
    "app.services.care_team:create_provider",
    "app.services.checkin:decrypt_checkin",
    "app.services.checkin:log_checkin",
    "app.services.connector_ingest:_strict_existing",
    "app.services.cycle:_get_or_create_day",
    "app.services.cycle:decrypt_cycle",
    "app.services.cycle:log_cycle_day",
    "app.services.cycle:merge_cycle_day",
    "app.services.episode:create_episode",
    "app.services.exercise:_build_children",
    "app.services.exercise:_decrypt_with",
    "app.services.exercise:create_workout_session",
    "app.services.exercise:pulled_replay_state",
    "app.services.exercise:replace_workout_session",
    "app.services.genetics:create_variant",
    "app.services.hubs.adapters:assessment",
    "app.services.hubs.adapters:episodes",
    "app.services.hubs.adapters:insulin",
    "app.services.hubs.analysis:overlay_markers",
    "app.services.hubs.catalog:list_series",
    "app.services.hubs.series:_assessment",
    "app.services.hubs.series:_dose",
    "app.services.hubs.series:_episode",
    "app.services.hubs.series:_exercise",
    "app.services.hubs.series:read_buckets",
    "app.services.hubs.store:decrypt_payload",
    "app.services.hubs.store:encrypt_payload",
    "app.services.immunization:create_immunization",
    "app.services.immunization:decrypt_immunization",
    "app.services.insurance:create_claim",
    "app.services.insurance:create_expense",
    "app.services.insurance:create_policy",
    "app.services.insurance:decrypt_payload",
    "app.services.insurance:update_claim",
    "app.services.insurance:update_expense",
    "app.services.journal:decrypt_journal",
    "app.services.journal:upsert_journal_entry",
    "app.services.measurement:<module>",
    "app.services.measurement:_canonical_rollup_window",
    "app.services.measurement:_measurement_chunk_sample",
    "app.services.measurement:_decrypt_entered",
    "app.services.measurement:_refresh_rollups",
    "app.services.measurement:_refresh_rollups._work",
    "app.services.measurement:create_dose",
    "app.services.measurement:create_measurement",
    "app.services.measurement:create_measurements_bulk",
    "app.services.measurement:decode_chunk",
    "app.services.measurement:decrypt_measurement",
    "app.services.measurement:extract_chunk_reading",
    "app.services.measurement:find_chunk_for_reading",
    "app.services.measurement:list_daily_rollups",
    "app.services.measurement:open_chunk_reading_keys",
    "app.services.measurement:overwrite_chunk_readings",
    "app.services.measurement:read_series",
    "app.services.measurement:rewrite_chunk",
    "app.services.measurement:write_measurement_value",
    "app.services.measurement_canonical_repair:repair_measurement_canonical_batch",
    "app.services.measurement_compaction:_compact_group",
    "app.services.measurement_compaction:_sibling_chunks",
    "app.services.measurement_export:_write_chunks",
    "app.services.newborn:create_newborn_log",
    "app.services.nutrition:create_food_entries_bulk",
    "app.services.nutrition:create_food_entries_bulk._encrypt_all",
    "app.services.nutrition:create_food_entry",
    "app.services.nutrition:decrypt_food",
    "app.services.pregnancy:add_pregnancy_log",
    "app.services.pregnancy:decrypt_log",
    "app.services.record_explanations.lifecycle:read_explanation",
    "app.services.record_explanations.lifecycle:read_historical",
    "app.services.record_explanations.lifecycle:save_questions",
    "app.services.record_explanations.lifecycle:store_result",
    "app.services.record_explanations.worker:terminal",
    "app.services.report_share:_cycle_summary",
    "app.services.report_share:assemble_report",
    "app.services.report_share:collect_treatments._build",
    "app.services.search_index:_entries",
    "app.services.sharing:read_shared",
    # SharedRecord payload, moved out of share_record.
    "app.services.sharing:_encrypt_shared_record",
    # An existing share's payload re-encrypted under its own CEK after a record edit.
    "app.services.sharing:refresh_record_shares",
    # Sleep payload re-encryption by the sleep-semantics repair.
    "app.services.sleep_semantics_repair:repair_sleep_semantics_batch",
    # Supplement metadata reads that defer(Supplement.payload_ciphertext).
    "app.services.caregiver:find_adherence_drops",
    "app.services.caregiver:members_needing_attention",
    "app.worker.main:_digest_dispatch_callbacks.guard",
    # The refill-alert scan's Tier-0 candidate read.
    "app.services.supply:find_supply_alerts",
    "app.services.sleep:create_sleep_entry",
    "app.services.sleep:decrypt_sleep",
    "app.services.sleep:update_sleep_entry",
    "app.services.stand_test:create_stand_test",
    "app.services.stand_test:decrypt_stand_test",
    "app.services.supplement:create_supplement",
    "app.services.supplement:decrypt_payload",
    "app.services.supplement:update_supplement",
    "app.services.treatment:create_treatment_cycle",
    "app.services.triggers:compute_triggers",
    # Zero-standing-key custody: the keyless connector ingest and the fold that re-seals its
    # rows go through the core writer (see CALLERS); the private latch re-seals a hub's payload
    # and a pregnancy edit its own payload (other domains sharing the column name).
    "app.security.boundary:_fold_vault_batches_with_cipher",
    "app.services.connector_ingest:_persist_blind_tno_samples",
    "app.services.pregnancy:update_pregnancy",
    "app.services.private_egress:retire_source_egress",
}

# The hosted extension's writers are reviewed beside its own tests, where the tree has them.
try:
    _HOSTED_CALLERS = extension_tests("measurement_write_sites").CALLERS
    _HOSTED_REFERENCES = extension_tests("measurement_write_sites").REFERENCES
except ImportError:
    _HOSTED_CALLERS, _HOSTED_REFERENCES = set(), set()
CALLERS |= _HOSTED_CALLERS
CONSTRUCTORS |= _HOSTED_CALLERS
REFERENCES |= _HOSTED_REFERENCES


def scan_source(source: str, module: str) -> dict[str, set[str]]:
    import re

    found = {
        key: set()
        for key in (
            "constructor",
            "ciphertext_write",
            "pack",
            "core",
            "restore_load",
            "rotation",
            "dml",
            "ciphertext_reference",
        )
    }
    tree = ast.parse(source)
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for name in node.names:
                aliases[name.asname or name.name] = name.name
        elif isinstance(node, ast.Import):
            for imported in node.names:
                aliases[imported.asname or imported.name] = imported.name

    def name(node, names):
        if isinstance(node, ast.Name):
            return names.get(node.id, node.id)
        return getattr(node, "attr", "")

    def model_ref(node, names):
        return any(
            isinstance(n, (ast.Name, ast.Attribute)) and name(n, names) in MODELS
            for n in ast.walk(node)
        )

    def visit(node, scope, objects, names):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, node.name)
            objects = set(objects)
            names = dict(names)
            for arg in node.args.args + node.args.kwonlyargs:
                if arg.annotation and model_ref(arg.annotation, names):
                    objects.add(arg.arg)
        site = f"{module}:{'.'.join(scope) or '<module>'}"
        if (
            isinstance(node, ast.Attribute)
            and node.attr in REFERENCE_FIELDS
            or isinstance(node, ast.keyword)
            and node.arg in REFERENCE_FIELDS
            or isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in REFERENCE_FIELDS
        ):
            found["ciphertext_reference"].add(site)
        if isinstance(node, ast.Assign):
            if model_ref(node.value, names):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        objects.add(target.id)
                        # Track model/table/statement aliases, including calls.
                        if isinstance(node.value, (ast.Name, ast.Attribute)) or (
                            isinstance(node.value, ast.Call)
                            and name(node.value.func, names) in {"insert", "update", "values"}
                        ):
                            names[target.id] = "Measurement"
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            if (
                node.annotation
                and model_ref(node.annotation, names)
                and isinstance(node.target, ast.Name)
            ):
                objects.add(node.target.id)
            targets = [node.target]
        else:
            targets = []
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr in FIELDS:
                base = getattr(target.value, "id", "")
                if (
                    target.attr in {"value_ciphertext", "canonical_value_ciphertext"}
                    or base in objects
                ):
                    found["ciphertext_write"].add(site)
        if isinstance(node, ast.Call):
            fn = name(node.func, names)
            # Flag the statement itself, including aliases, tables and separately
            # assigned statements. Never depend on seeing inline payload values.
            if fn in {"insert", "update"} and model_ref(node, names):
                found["dml"].add(site)
            if fn == "values" and model_ref(node.func, names):
                found["dml"].add(site)
            if any(kw.arg is None for kw in node.keywords) and model_ref(node.func, names):
                found["dml"].add(site)
            if fn in MODELS:
                found["constructor"].add(site)
                if any(
                    kw.arg in FIELDS
                    and not (isinstance(kw.value, ast.Constant) and kw.value.value == b"")
                    for kw in node.keywords
                ):
                    found["ciphertext_write"].add(site)
            elif fn == "pack_samples":
                found["pack"].add(site)
            elif fn == "write_measurement_value":
                found["core"].add(site)
            elif fn == "setattr" and len(node.args) >= 3:
                field = node.args[1]
                if isinstance(field, ast.Constant) and field.value in FIELDS:
                    if (
                        field.value in {"value_ciphertext", "canonical_value_ciphertext"}
                        or getattr(node.args[0], "id", "") in objects
                    ):
                        found["ciphertext_write"].add(site)
                elif site in ROTATION:
                    found["rotation"].add(site)
                elif site in LOADERS:
                    found["restore_load"].add(site)
            elif fn == "values" and site in ROTATION:
                found["rotation"].add(site)
            elif fn == "model" and site in LOADERS:
                found["restore_load"].add(site)
            elif fn == "values" and model_ref(node.func, names):
                fields = {kw.arg for kw in node.keywords}
                for arg in node.args:
                    if isinstance(arg, ast.Dict):
                        fields.update(k.value for k in arg.keys if isinstance(k, ast.Constant))
                if fields & FIELDS:
                    found["ciphertext_write"].add(site)
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    sql = arg.value.casefold()
                    if re.search(
                        r"\b(?:update|insert\s+into)\s+[\"\w.]*measurement(?:s|_chunks)\b", sql
                    ) and any(f in sql for f in FIELDS):
                        found["ciphertext_write"].add(site)
        for child in ast.iter_child_nodes(node):
            visit(child, scope, objects, names)

    visit(tree, (), set(), aliases)
    return found


@functools.cache
def _scan_file(source: str, module: str) -> tuple[tuple[str, frozenset[str]], ...]:
    """``scan_source`` frozen: a pure function of one file's text and module name, so each
    mutant of a copied tree re-scans only the file it adds."""
    return tuple((key, frozenset(sites)) for key, sites in scan_source(source, module).items())


def scan_measurement_writes(root: Path) -> dict[str, set[str]]:
    """Scan the packages under the repository root ``root`` (tests/source_roots.py)."""
    found = scan_source("", "")
    for path, module in python_sources(root):
        for key, sites in _scan_file(path.read_text(), module):
            found[key].update(sites)
    return found


def assert_writer_gate(found):
    assert not found["dml"]
    assert found["ciphertext_reference"] == REFERENCES
    assert found["ciphertext_write"] == {CORE}
    assert found["pack"] == {CORE}
    assert found["core"] == CALLERS
    assert found["constructor"] == CONSTRUCTORS
    assert found["rotation"] == ROTATION
    assert found["restore_load"] == LOADERS
    for site in found["constructor"]:
        assert site in found["core"] or site + "._encrypt_all" in found["core"]

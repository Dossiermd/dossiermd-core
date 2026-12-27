"""Reviewed crypto write and orchestration inventory, independent of receiver names.

The AST discovers every encrypt call and direct FamilyCipher constructor. Cases
are executable scenarios, not source strings accepted as evidence of ordering.
"""

import ast
from functools import cache
from pathlib import Path

import pytest

from tests.crypto_write_cases import ORCHESTRATION_CASES, WRITE_CASES
from tests.edition import extension_tests
from tests.source_roots import python_sources

ROOT = Path(__file__).resolve().parents[1]

# These are primitives, rather than family-DEK database writers. Each exclusion
# names the key ownership model so a new constructor/encrypt call needs review.
PRIMITIVE_ENCRYPTION = {
    "app.security.envelope.FamilyCipher.encrypt": "audited family/CEK primitive",
    "app.security.envelope.FamilyCipher.encrypt_str": "string adapter over checked primitive",
    "app.security.kms.LocalKMS.wrap": "master-key envelope, not a family cipher lease",
    "app.security.recovery.wrap_dek_prepared": "one-use prepared recovery wrapping key",
    "app.services.sessions._seal_retry": (
        "refresh-secret-derived HKDF key; credential/session AAD, no family DEK"
    ),
    # The sync utility now delegates to the prepared core, which is the AES site.
    "app.export.archive_crypto.wrap_stream_prepared": "passphrase archive container key",
    # Regional backups: a random per-object data key over bytes that are already a pg_dump or
    # stored-file ciphertext; the key is sealed to the owner's custody public key. No family DEK.
    "app.backup.regional_crypto.encrypt_stream": "random per-object regional backup key",
    "app.backup.regional_crypto.seal_key": "RSA-OAEP seal to the custody public key",
    # Zero-standing-key custody (tno_v3). None of these holds a server-side family DEK lease:
    # each seals under a key the client supplied, a public key, or a one-use derived key.
    "app.security.envelope.PublicFamilyCipher.encrypt": (
        "one-way seal to the family's public vault key (Envelope v3 batch); no DEK, cannot read"
    ),
    "app.security.envelope.PublicFamilyCipher.encrypt_str": (
        "string adapter over the one-way public seal"
    ),
    "app.security.envelope.FamilyCipher.wrap_file_dek": (
        "per-file DEK wrap, an adapter over the checked family primitive"
    ),
    "app.security.envelope.encrypt_with_file_dek": (
        "random per-file DEK over the stored bytes; the DEK is wrapped by the family primitive"
    ),
    "app.security.envelope.encrypt_journal_prose": (
        "client-side reference for the client-only VK_Journal slot; the server never holds it"
    ),
    "app.security.envelope.wrap_key_to_xwing": (
        "X-Wing encapsulation to a recipient public key; no family cipher lease"
    ),
    "app.security.outward_seal.seal": (
        "client-side reference for the device-sealed outward envelope (ADR-0061); the keys "
        "are device-held and the server never seals"
    ),
    "app.security.outward_seal.wrap_under_family_key": (
        "client-side reference for a device-wrapped schedule/emergency key (ADR-0061)"
    ),
    "app.security.opaque.wrap_recovery_v4": (
        "Argon2id recovery-phrase key over the vault bundle; one-use, no family cipher lease"
    ),
    "app.security.opaque.wrap_user_private_bundle": (
        "password-derived MUK over the user's own private seeds (client-side reference)"
    ),
    "app.security.opaque.wrap_vk_journal": (
        "password-derived MUK over the client-only journal key (client-side reference)"
    ),
    "app.security.vault_grant.seal_vault_grant": (
        "client-side reference: per-request grant sealed to the signed grant-epoch public key"
    ),
    "app.security.capability_wrap.wrap_dk_for_pat": (
        "token-derived key over the standard family key for one API token"
    ),
    "app.security.capability_wrap.wrap_dk_for_mcp": (
        "token-derived key over the standard family key for one connector grant"
    ),
    "app.security.capability_wrap.wrap_dk_for_mcp_code": (
        "authorization-code-derived key over the standard family key until the code is spent"
    ),
    "app.security.capability_wrap.seal_graduation_bundle": (
        "graduation-link secret over a scoped key bundle, bound to one invitation"
    ),
    "app.security.worker_ticket.seal_vault_ticket": (
        "scoped one-job key bundle sealed to the worker epoch public key"
    ),
    "app.security.worker_ticket.seal_file_dek_ticket": (
        "one file's DEK sealed to the worker epoch public key for the malware scan"
    ),
    "app.security.worker_ticket.seal_worker_staging_blob": (
        "transient inbound-mail bytes sealed to the worker epoch public key"
    ),
    "app.services.password_reset_hold.seal_recovery_grant": (
        "one-use key from an X-Wing encapsulation to the device key a recovery hold was started "
        "with, over the released grant token; no family cipher lease"
    ),
    "app.services.export_jobs._encrypt_tno_artifact": (
        "random per-artifact DEK wrapped to the family's public vault key or supplied key"
    ),
    "app.services.search_index.FamilySearchIndex.sealed_copy": (
        "process-local search-cache blob under a key derived from the granted standard key"
    ),
}
CONSTRUCTORS = {
    # The one lock/key/audit implementation behind open_family_cipher and
    # open_family_cipher_unscoped (which delegate here and construct nothing themselves).
    "app.security.boundary._acquire_family_cipher": (
        "binds current key to the owning root transaction"
    ),
    "app.security.rotation.rotate_family_dek": "new DEK bound to the locked root transaction",
    # Client-supplied next-epoch keys for a tno_v3 family. Not wired to any endpoint, CLI or job yet.
    "app.security.rotation.rotate_tno_family_keys": (
        "new client-supplied vault keys bound to the locked root transaction"
    ),
    "app.services.sharing._encrypt_shared_record": "per-share CEK, source/destination family locks held",
    "app.services.sharing.read_shared": "per-share CEK read, no family-DEK writes",
    "app.services.sharing.refresh_record_shares": (
        "existing per-share CEK unwrapped under the owner lease; source/recipient locks held"
    ),
}
SPECIAL_WRITERS = {
    # A finished export or an uploaded import source, sealed under the family key
    # and bound to its own job row (AAD export_job:<id>). It runs in the export job's own
    # transaction under the family's exclusive lock, so a rotation either retires the row first
    # or sees it sealed under the new key; these scenarios cover the seal, the job binding and
    # both rotation orders.
    "app.services.export_jobs.store_artifact": (
        "tests/test_export_jobs_encrypted.py::test_a_finished_export_is_stored_as_ciphertext",
        "tests/test_export_jobs_encrypted.py::test_an_import_source_waits_as_ciphertext",
        "tests/test_export_jobs_encrypted.py::test_a_sealed_artifact_does_not_open_under_another_job",
        "tests/test_export_jobs_encrypted.py::test_rotating_the_family_key_retires_stored_exports",
        "tests/test_export_jobs_encrypted.py::test_an_import_already_running_when_the_key_rotates_fails_with_fixed_copy",
    ),
    # Re-encrypts an existing share's payload under its OWN CEK (no family-DEK row
    # write); the owner lease only unwraps that CEK. Real route scenarios below.
    "app.services.sharing.refresh_record_shares": (
        "tests/test_propagation.py::test_record_edit_refreshes_the_existing_active_share",
        "tests/test_propagation.py::test_revoked_share_is_not_refreshed_or_revived",
    ),
    # A returned, family-bound review token is not a stored encrypted row. Its
    # replay/authority/revision contract has its own service and PG scenarios.
    "app.services.supplement.check_duplicate_review": (
        "tests/test_regimen_creation_safety.py::test_review_binds_person_actor_family_operation_and_target",
        "tests/test_regimen_creation_safety.py::test_review_version_binds_candidate_revisions",
        "tests/test_regimen_creation_races.py::test_review_confirm_races_candidate_edit",
    ),
    # regional-restore's disconnect of every restored connector: an offline operator step on a
    # just-restored database (no serving traffic), writing a fresh empty credential bundle
    # through a write lease. The scenario opens what it stored under the family's key.
    "app.services.recovery.registry._disconnect_integrations": (
        "tests/test_recovery_registry.py::test_invalidation_kills_restored_authority_and_keeps_health_data",
    ),
    # Zero-standing-key (tno_v3) writers. The common harness seeds a server-key family and races
    # rotate_family_dek. A client-key family has neither: the server holds no DEK, a write needs
    # the request's grant (or seals one-way to the public vault key), and
    # rotate_tno_family_keys is not wired. Each writer has its own executed scenario instead,
    # which opens what it stored with the family's own keys.
    "app.api.connections._preserve_other_unit_members": (
        "tests/test_disconnect_keep.py::test_kept_people_have_a_name_and_a_sealing_family_never_stores_it_in_clear",
    ),
    # A linked person's name, sealed one-way to the other family (an outsider's write).
    "app.services.link_names.seal_link_name": (
        "tests/test_link_names.py::test_both_families_see_who_is_linked",
        "tests/test_link_names.py::test_the_name_survives_the_fold",
    ),
    "app.api.opaque_auth.opaque_register_finish": (
        "tests/test_tno_opaque_auth.py::test_opaque_signup_login_and_vault_grant_roundtrip",
        "tests/test_tno_metadata_encryption.py::test_tno_v3_blinds_and_encrypts_all_clinical_discriminators_filenames_and_names",
    ),
    "app.api.members.create_member": (
        "tests/test_tno_metadata_encryption.py::test_tno_v3_blinds_and_encrypts_all_clinical_discriminators_filenames_and_names",
    ),
    # The owner's own person on a family created with prepared client keys (a new unit, the
    # erasure survivor): the name is sealed one-way to the public vault key, as at sign-up.
    "app.services.units._add_self_member": (
        "tests/test_tno_v3_sealed_names.py::test_create_unit_seals_the_owner_name_on_a_device_held_family",
    ),
    "app.security.tno_metadata.persist_and_mask_member_name": (
        "tests/test_tno_journal_v4.py::test_claimed_journal_prose_stays_client_only_0x04_and_survives_archive_moveout",
    ),
    "app.security.tno_metadata.seal_custom_metric_with_cipher": (
        "tests/test_tno_series_names_and_class.py::test_series_names_and_medication_class_stay_encrypted",
    ),
    "app.security.tno_metadata.persist_and_mask_document_names": (
        "tests/test_tno_zero_standing_key.py::test_renaming_a_client_key_document_reseals_its_names_and_keeps_sql_redacted",
    ),
    # The rename re-seals the names (scenario below). The privacy-latch re-seal in this handler
    # is unreachable today: DocumentUpdate carries no exclude_from_processing field, so no
    # request can run it and only the refusal to downgrade is exercised.
    "app.api.documents.update_document": (
        "tests/test_tno_zero_standing_key.py::test_renaming_a_client_key_document_reseals_its_names_and_keeps_sql_redacted",
        "tests/test_tno_zero_standing_key.py::test_document_privacy_cannot_be_downgraded_via_update",
    ),
    # Re-seals one-way (public vault key) rows under the granted keys once the family unlocks.
    "app.security.boundary._fold_vault_batches_with_cipher": (
        "tests/test_tno_grants_and_lazy_batches.py::test_fold_vault_batches_full_table_and_deletes_only_unreferenced_batches",
        "tests/test_tno_private_marking_boundary.py::test_fold_keeps_and_reports_a_batch_whose_row_did_not_reencrypt",
        "tests/test_tno_private_marking_boundary.py::test_fold_retires_a_one_way_cipher_still_open_on_a_deleted_batch",
    ),
    # The worker seals a client-key family's Inbox summary one-way; the server-key path is
    # the "inbound-summary" writer case (encrypt_summary).
    "app.services.inbound_mail.process._finish": (
        "tests/test_tno_blind_ingest_and_backup.py::test_dual_sealed_inbound_mail_processes_while_user_offline_and_burns_staging_copy",
    ),
    # The private latch moves a client-key family's latched rows to the private slot with the
    # request's grant, or refuses before the flag when the grant lacks the private key.
    "app.services.private_egress.retire_source_egress": (
        "tests/test_tno_private_marking_boundary.py::test_latching_a_hub_private_with_a_standard_only_grant_is_refused_before_the_flag",
        "tests/test_tno_private_marking_boundary.py::test_a_keyless_context_still_sets_the_flag_and_asks_for_nothing",
    ),
    "app.services.event_privacy.preserve_linked_event_privacy": (
        "tests/test_tno_private_marking_boundary.py::test_deleting_a_private_source_moves_its_events_to_the_private_slot_or_refuses",
    ),
}
# The hosted extension's writers and their evidence are reviewed beside its own tests.
try:
    _HOSTED_WRITERS = extension_tests("crypto_write_evidence").SPECIAL_WRITERS
except ImportError:
    _HOSTED_WRITERS = {}
SPECIAL_WRITERS |= _HOSTED_WRITERS


pytestmark = pytest.mark.security_foundation


@cache
def _module_tree(path):
    return ast.parse(path.read_text())


@cache
def declarations(root=ROOT):
    result = {}
    for path, module in python_sources(root):
        tree = _module_tree(path)

        def visit(node, scope=(), *, module=module, path=path):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope += (node.name,)
                if not isinstance(node, ast.ClassDef):
                    result[".".join((module, *scope))] = (path, node)
            for child in ast.iter_child_nodes(node):
                visit(child, scope)

        visit(tree)
    return result


def encryption_sites(root=ROOT):
    result = set()
    for name, (_path, node) in declarations(root).items():
        # Nested helpers belong to their actual named transaction owner. Scanning
        # all receivers means aliases such as new_cipher/cek/active are included.
        if any(
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr in {"encrypt", "encrypt_str"}
            for call in ast.walk(node)
        ):
            module_function = name.split(".")
            result.add(".".join(module_function[:-1]) if ".<locals>." in name else name)
    # A nested implementation belongs to its enclosing scenario; retaining the
    # outer function also means adding an untested new sibling cannot hide it.
    return {name for name in result if not any(name.startswith(parent + ".") for parent in result)}


def direct_constructors(root=ROOT):
    result = set()
    for path, module in python_sources(root):
        tree = _module_tree(path)
        aliases = {"FamilyCipher"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "app.security.envelope":
                aliases.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "FamilyCipher"
                )
        changed = True
        while changed:
            changed = False
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Assign)
                    and isinstance(node.value, ast.Name)
                    and node.value.id in aliases
                ):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id not in aliases:
                            aliases.add(target.id)
                            changed = True

        def visit(node, scope=(), *, module=module, aliases=aliases):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope += (node.name,)
            if isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name)
                and node.func.id in aliases
                or isinstance(node.func, ast.Attribute)
                and node.func.attr == "FamilyCipher"
            ):
                result.add(".".join((module, *scope)))
            for child in ast.iter_child_nodes(node):
                visit(child, scope)

        visit(tree)
    return result


def discover_encryption_writers(root: Path) -> set[str]:
    """Find literal writes and constructor owners without consulting the reviewed cases."""
    repository = root.parent if root.name == "app" else root
    return encryption_sites(repository) | direct_constructors(repository)


def test_encryption_discovery_detects_an_unreviewed_alias_writer(tmp_path):
    source = tmp_path / "app"
    source.mkdir()
    (source / "new_writer.py").write_text(
        "from app.security.envelope import FamilyCipher as Cipher\n"
        "def unknown_writer(active):\n"
        "    return active.encrypt_str('synthetic')\n"
        "def unknown_constructor():\n"
        "    alias = Cipher\n"
        "    return alias(family_id='synthetic', _dek=bytearray(32))\n"
    )
    discovered = discover_encryption_writers(source)
    assert discovered == {"app.new_writer.unknown_writer", "app.new_writer.unknown_constructor"}
    assert not discovered & {name for case in WRITE_CASES for name in case.callables}


def test_all_encryption_sites_have_executed_writer_cases():
    declared = {name for case in WRITE_CASES for name in case.callables}
    sites = encryption_sites() - set(PRIMITIVE_ENCRYPTION)
    covered = declared | SPECIAL_WRITERS.keys()
    assert sites <= covered, f"writer scenarios missing: {sorted(sites - covered)}"
    assert len({case.name for case in WRITE_CASES}) == len(WRITE_CASES)
    known = declarations()
    assert declared <= known.keys(), f"writer declaration drift: {sorted(declared - known.keys())}"
    assert set(PRIMITIVE_ENCRYPTION) <= encryption_sites(), "stale primitive exclusion"
    for evidence in SPECIAL_WRITERS.values():
        for test_id in evidence:
            _assert_evidence_exists(test_id)


def test_session_retry_primitive_has_authentication_and_transaction_evidence():
    _assert_evidence_exists(
        "tests/test_sessions_core.py::test_retry_envelope_authenticates_every_component"
    )
    _assert_evidence_exists(
        "tests/test_sessions_pg.py::test_corrupt_retry_is_fixed_error_without_mutation"
    )


def test_only_reviewed_scopes_construct_family_ciphers():
    assert direct_constructors() == CONSTRUCTORS.keys()


def _assert_evidence_exists(test_id):
    filename, function = test_id.split("::")
    tree = _module_tree(ROOT / filename)
    assert any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function
        for node in ast.walk(tree)
    ), f"orchestration evidence drift: {test_id}"


def test_orchestration_inventory_has_current_declarations_and_evidence():
    known = declarations()
    for case in ORCHESTRATION_CASES:
        assert case.hazards and case.treatment and case.test_ids
        for name in case.callables:
            assert name in known, f"orchestration declaration drift: {name}"
        for test_id in case.test_ids:
            _assert_evidence_exists(test_id)


_FAMILY_PHASE_ROOTS = {
    "app.security.boundary.open_family_cipher",
    "app.security.boundary.family_cipher_scope",
    "app.security.locks.acquire_family_crypto_lock",
    "app.security.locks.acquire_family_crypto_locks",
}
_PREPARATION_CALLS = {
    "aembed",
    "aembed_many",
    "verdict",
    "scan_if_warm",
    "hash_password_async",
    "verify_password_async",
    "prepare_recovery_wrap",
    "prepare_recovery_unwrap",
    "parse_document_isolated",
    "vision_read",
    "second_read",
    "resolve_generation_identity",
    "resolve_generation_context",
    "sanitize_image_sandboxed_async",
}


@cache
def _orchestration_facts(root):
    """Conservative call graph for row-lock/preparation owners reaching family crypto.

    This is a drift detector, not a proof of lock order. It follows static imports,
    lexical helpers and Depends callbacks; known dispatcher methods are reviewed
    dynamic edges. Runtime witnesses remain necessary for actual phase boundaries.
    """
    modules, functions, inherited = {}, {}, {}
    for path, module in python_sources(root):
        module = module.removesuffix(".__init__")
        tree = _module_tree(path)
        aliases = {}

        def imports(nodes, aliases, *, module=module, path=path):
            for node in nodes:
                if isinstance(node, ast.Import):
                    for item in node.names:
                        aliases[item.asname or item.name.split(".")[0]] = (
                            item.name if item.asname else item.name.split(".")[0]
                        )
                elif isinstance(node, ast.ImportFrom):
                    package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
                    prefix = node.module or ""
                    if node.level:
                        prefix = ".".join(
                            (
                                *package.split(".")[: len(package.split(".")) - node.level + 1],
                                prefix,
                            )
                        ).rstrip(".")
                    for item in node.names:
                        aliases[item.asname or item.name] = f"{prefix}.{item.name}"
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    expression = node.value
                    suffix = []
                    while isinstance(expression, ast.Attribute):
                        suffix.insert(0, expression.attr)
                        expression = expression.value
                    if isinstance(expression, ast.Name) and expression.id in aliases:
                        target = ".".join((aliases[expression.id], *suffix))
                        assigned = node.targets if isinstance(node, ast.Assign) else [node.target]
                        for item in assigned:
                            if isinstance(item, ast.Name):
                                aliases[item.id] = target

        imports(tree.body, aliases)
        modules[module] = aliases

        def visit(
            node, scope=(), enclosing=None, *, module=module, aliases=aliases, imports=imports
        ):
            if isinstance(node, ast.ClassDef):
                class_name = ".".join((module, *scope, node.name))
                inherited[class_name] = [
                    base.id for base in node.bases if isinstance(base, ast.Name)
                ]
                scope += (node.name,)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope += (node.name,)
                name = ".".join((module, *scope))
                local = dict(aliases if enclosing is None else functions[enclosing][2])
                imports(ast.walk(node), local)
                functions[name] = (module, node, local, scope)
                enclosing = name
            for child in ast.iter_child_nodes(node):
                visit(child, scope, enclosing)

        visit(tree)

    def resolve(expression, module, aliases, scope):
        if isinstance(expression, ast.Name):
            if expression.id in aliases:
                return aliases[expression.id]
            for end in range(len(scope), -1, -1):
                candidate = ".".join((module, *scope[:end], expression.id))
                if candidate in functions:
                    return candidate
            if expression.id == "self" and len(scope) > 1:
                return ".".join((module, *scope[:-1]))
            return expression.id
        if isinstance(expression, ast.Attribute):
            return f"{resolve(expression.value, module, aliases, scope)}.{expression.attr}"
        return ""

    def redirect(name):
        for _ in range(4):
            prefix, _, tail = name.rpartition(".")
            if prefix in modules and tail in modules[prefix]:
                name = modules[prefix][tail]
            elif prefix in inherited and name not in functions:
                base = next(
                    (
                        f"{prefix.rsplit('.', 1)[0]}.{base}.{tail}"
                        for base in inherited[prefix]
                        if f"{prefix.rsplit('.', 1)[0]}.{base}.{tail}" in functions
                    ),
                    None,
                )
                if base is None:
                    break
                name = base
            else:
                break
        return name

    edges, row_locks, preparation, intent_owners = {}, set(), set(), set()
    for name, (module, node, aliases, scope) in functions.items():
        edges[name] = set()
        for call in (item for item in ast.walk(node) if isinstance(item, ast.Call)):
            target = redirect(resolve(call.func, module, aliases, scope))
            edges[name].add(target)
            if target == "app.tasks._stage":
                intent_owners.add(name)
            tail = target.rsplit(".", 1)[-1]
            if tail == "Depends":
                edges[name].update(
                    redirect(resolve(arg, module, aliases, scope)) for arg in call.args
                )
            if tail in {"scan_file", "parse_document", "run_export", "propagate"}:
                edges[name].add(f"app.tasks.InlineDispatcher.{tail}")
            if tail in _PREPARATION_CALLS:
                preparation.add(name)
            if tail == "with_for_update":
                row_locks.add(name)
    local_hazards = row_locks | preparation
    family = set(_FAMILY_PHASE_ROOTS)
    while True:
        expanded = family | {name for name, calls in edges.items() if calls & family}
        if expanded == family:
            break
        family = expanded
    reachable_hazards = row_locks | preparation
    while True:
        expanded = reachable_hazards | {
            name for name, calls in edges.items() if calls & reachable_hazards
        }
        if expanded == reachable_hazards:
            break
        reachable_hazards = expanded
    candidates = (reachable_hazards & family) | intent_owners
    candidates = {
        name
        for name in candidates
        if not any(name.startswith(parent + ".") for parent in candidates)
    }
    return (
        frozenset(candidates),
        frozenset(family),
        frozenset((local_hazards & family) | intent_owners),
    )


def discover_orchestration_hazards(root=ROOT):
    return set(_orchestration_facts(root)[0])


REVIEWED_ORCHESTRATION_EXCLUSIONS = {
    "app.api.auth.change_password": "auth-only credential locking/KDF policy lives in the auth flow",
    "app.worker.main.bulk_food_import_job": "catalog-only vendor ingest, no family cipher",
    "app.worker.main.bulk_code_import_job": "catalog-only vendor ingest, no family cipher",
    "app.worker.main.bulk_supplement_import_job": "catalog-only vendor ingest, no family cipher",
}


def test_reviewed_auth_catalog_and_billing_exclusions_never_reach_family_crypto():
    known = declarations()
    family = _orchestration_facts(ROOT)[1]
    for name, reason in REVIEWED_ORCHESTRATION_EXCLUSIONS.items():
        assert name in known and reason
        assert name not in family, f"reviewed non-family exclusion now reaches crypto: {name}"


def test_orchestration_discovery_retains_approved_positive_examples():
    assert {
        "app.services.file_scan._load",
        "app.tasks.InlineDispatcher.scan_file",
        "app.tasks.InlineDispatcher.parse_document",
        "app.api.assistant.chat",
        "app.api.assistant.chat_stream",
        "app.services.archive_import.ensure_archive_capacity",
        "app.worker.main.retire_switched_off_integrations",
        "app.services.units.create_unit",
        "app.services.erasure.cut.cut_family",
    } <= discover_orchestration_hazards()


def test_local_hazards_reaching_crypto_have_reviewed_orchestration_owners():
    # Forwarders remain visible in discovery, but this gate requires rows for
    # owners introducing a row lock, preparation call or committed intent. A new
    # wrapper around an already reviewed owner introduces no new local hazard.
    local_owners = _orchestration_facts(ROOT)[2]
    reviewed = (
        {name for case in ORCHESTRATION_CASES for name in case.callables}
        | {name for case in WRITE_CASES for name in case.callables}
        | set(SPECIAL_WRITERS)
    )
    assert local_owners <= reviewed, (
        f"orchestration owners missing: {sorted(local_owners - reviewed)}"
    )


def test_orchestration_discovery_follows_aliases_dependencies_and_nested_helpers(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    (app / "owner.py").write_text("""
from app.security.boundary import open_family_cipher as boundary
from app.security.locks import acquire_family_crypto_lock as lock
from app.security.passwords import hash_password_async as password
from app.services.documents import parse_document_isolated as parse
from fastapi import Depends

async def locked(session, family):
    await lock(session, family)

async def row_first(session, family):
    opened = boundary
    await session.execute(select(Target).with_for_update())
    async with opened(session, family, principal):
        pass

async def transitive(session, family):
    await locked(session, family)
    await password("synthetic")

async def dependency(session, family, authority=Depends(locked)):
    await parse("text/plain", "synthetic.txt", b"synthetic")

async def nested(session, family):
    async def prepare():
        await locked(session, family)
        await parse("text/plain", "synthetic.txt", b"synthetic")
    await prepare()

async def auth_only(session):
    await session.execute(select(User).with_for_update())
    await password("synthetic")
""")
    found = discover_orchestration_hazards(tmp_path)
    assert found == {
        "app.owner.row_first",
        "app.owner.transitive",
        "app.owner.dependency",
        "app.owner.nested",
    }

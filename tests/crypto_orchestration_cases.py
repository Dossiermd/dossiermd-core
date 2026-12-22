"""Reviewed transaction owners and their concrete regression evidence."""

from dataclasses import dataclass, field

from tests.edition import hosted_cases


@dataclass(frozen=True)
class OrchestrationCase:
    callables: tuple[str, ...]
    hazards: frozenset[str]
    treatment: str
    test_ids: tuple[str, ...]
    name: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "hazards", frozenset(self.hazards))
        object.__setattr__(self, "name", self.callables[0])


# Each row names the caller that owns the transaction, including dispatchers
# whose bodies contain no literal encryption. Evidence IDs must exist, and the
# real runtime/PG suites execute them separately.
ORCHESTRATION_CASES = (
    OrchestrationCase(
        ("app.services.password_reset_hold._release_one",),
        ("multi_family", "row_lock", "batch_commit"),
        "a zero-knowledge reset writes family-key wraps: the sorted crypto locks of every family "
        "the staged credential covers precede the account row lock; the staged family set, the "
        "hold's bindings and the sole-key-holder rule are rechecked under them; one commit per "
        "hold, and a stage that no longer protects a sole-holder family cancels instead",
        (
            "tests/test_tno_account_reset.py::test_a_reset_is_staged_and_applies_only_when_the_hold_releases",
            "tests/test_tno_account_reset.py::test_a_key_rotated_after_staging_refuses_the_release_for_a_sole_holder",
            "tests/test_tno_account_reset.py::test_applying_a_reset_never_deletes_a_wrap_it_does_not_replace",
            "tests/test_tno_account_invitations.py::test_a_rotation_during_the_hold_keeps_the_members_wrap_and_reports_waiting",
        ),
    ),
    OrchestrationCase(
        ("app.services.event_privacy.preserve_linked_event_privacy",),
        ("row_lock",),
        "caller holds the family freeze; every deletion candidate is row-locked before marking; "
        "a client-key family's linked events move to the private slot with the request's grant "
        "before the flag is set, or the delete is refused (428) with nothing changed",
        (
            "tests/test_tno_private_marking_boundary.py::test_deleting_a_private_source_moves_its_events_to_the_private_slot_or_refuses",
            "tests/test_bulk_delete_privacy.py::test_bulk_source_deletion_and_privacy_marker_roll_back_together",
        ),
    ),
    OrchestrationCase(
        ("app.api.sharing.revoke",),
        ("multi_family", "row_lock"),
        "Takes the sorted owner/recipient family locks a share refresh takes, then "
        "re-reads the share FOR UPDATE, so revoke and refresh serialise",
        (
            "tests/test_family_history_onset_pg.py::test_onset_refresh_lock_orders",
            "tests/test_family_history_subject.py::test_connected_onset_revoked_share_is_not_refreshed",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.sharing.refresh_record_shares",
            "app.tasks.InlineDispatcher.refresh_record_shares",
        ),
        ("multi_family", "row_lock", "dispatcher"),
        "Post-commit intent; fresh session re-reads source, actor and active shares "
        "under the ordered source/recipient locks; same CEK and provenance",
        (
            "tests/test_propagation.py::test_record_edit_refreshes_the_existing_active_share",
            "tests/test_propagation.py::test_revoked_share_is_not_refreshed_or_revived",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.records.delete_record",
            "app.services.report_share.assemble_report",
            "app.services.sharing.current_shared",
        ),
        ("multi_family", "row_lock"),
        "complete source/recipient freeze; metadata preflight and current actor before ciphertext",
        (
            "tests/test_private_egress_consumers.py::test_connected_transition_permanently_retires_wrap",
            "tests/test_private_egress_consumers.py::test_report_source_controls_use_real_queries",
            "tests/test_private_egress_pg.py::test_public_release_serializes",
        ),
    ),
    OrchestrationCase(
        ("app.services.file_scan._load", "app.services.file_scan.scan_stored_file"),
        ("row_lock", "scanner", "decompression", "dispatcher"),
        "commit coherent read/audit; scan unlocked; family-first full-revision apply",
        (
            "tests/test_file_scan.py::test_scan_prepares_without_transaction_and_discards_changed_revision",
        ),
    ),
    OrchestrationCase(
        (
            "app.tasks.InlineDispatcher.scan_file",
            "app.tasks.InlineDispatcher.propagate",
            "app.tasks.InlineDispatcher.parse_document",
            "app.tasks.InlineDispatcher.run_export",
            "app.tasks.run_committed_followups",
            "app.tasks.commit_and_run_followups",
        ),
        ("dispatcher", "parser", "scanner", "export"),
        "root-commit intent, fresh-session execution",
        (
            "tests/test_file_scan.py::test_inline_dispatcher_scans_only_after_successful_commit",
            "tests/test_ai_queue.py::test_failed_wake_never_parses_inline_and_the_sweep_recovers",
            "tests/test_export_jobs.py::test_async_archive_export_ready_and_downloadable",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.documents._read_document_parse",
            "app.services.documents.prepare_document_parse",
            "app.services.documents.apply_document_parse",
            "app.services.documents.parse_document",
        ),
        ("row_lock", "parser", "ocr", "model"),
        "read/prepare/apply with source and claim fences",
        ("tests/test_file_scan.py::test_clean_verdict_marks_clean_and_parses",),
    ),
    OrchestrationCase(
        ("app.api.assistant.chat", "app.api.assistant.chat_stream"),
        ("embedder", "model", "dispatcher"),
        "query first; committed empty reservation and complete dependency union; unlocked model; fresh authorized message write",
        (
            "tests/test_assistant.py::test_chat_embeds_before_decryption_and_thread_writes",
            "tests/test_assistant_crypto_preparation_pg.py::test_chat_model_releases_read_transaction_and_rechecks_final_apply",
            "tests/test_assistant_crypto_fences.py::test_changed_thread_target_refuses_prepared_answer",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.voice.parse_voice_intent",
            "app.api.voice.transcribe",
        ),
        ("model",),
        "commit target-family vocabulary audits; unlocked model; fresh target access",
        (
            "tests/test_voice.py::test_voice_llm_runs_after_discovery_commit",
            "tests/test_voice.py::test_voice_llm_rechecks_access_after_preparation",
            "tests/test_voice.py::test_transcribe_hints_lock_only_target_and_never_read_other_families",
        ),
    ),
    OrchestrationCase(
        (
            "app.rag.indexer.reindex_family",
            "app.rag.retrieval.prepare_retrieval_query",
            "app.rag.retrieval.retrieve_prepared",
        ),
        ("embedder",),
        "commit source snapshot; prepare vectors; revalidate before replacement",
        (
            "tests/test_rag_encrypted_embeddings.py::test_reindex_prepares_unlocked_and_drops_a_newly_private_source",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.oauth_health.sync_oauth_integration",
            "app.services.libreview.sync_integration",
            "app.services.integrations.sync_integration",
            "app.services.integrations.read_sync_grant",
            "app.services.integrations.lock_sync_grant",
        ),
        ("vendor", "row_lock"),
        "commit credential read; unlocked pull; fresh semantic grant comparison",
        (
            "tests/test_connector_crypto_phases.py::test_rotation_during_vendor_pull_keeps_the_same_grant",
        ),
    ),
    OrchestrationCase(
        (
            "app.worker.main.retire_switched_off_integrations",
            "app.worker.main._retire_switched_off_integration",
        ),
        ("row_lock",),
        "end ID discovery; family before refreshed grant row",
        ("tests/test_strava_off.py::test_retirement_takes_family_lock_before_grant_row",),
    ),
    OrchestrationCase(
        (
            "app.services.profile_sync.acquire_member_mirror_crypto_locks",
            "app.services.profile_sync.mirror_measurement",
            "app.services.propagation.propagate_record",
        ),
        ("multi_family", "row_lock"),
        "discover complete family set; sort once; refresh and recheck",
        (
            "tests/test_profile_crypto_locks.py::test_measurement_mirrors_into_two_lower_sorted_families",
        ),
    ),
    OrchestrationCase(
        (
            "app.export.portable.prepare_portable_import",
            "app.export.portable.apply_portable_import",
            "app.services.archive_import.ensure_archive_capacity",
            "app.services.export_jobs.run_export_job",
        ),
        ("zip", "parser", "scanner", "quota", "dispatcher"),
        "prepare every domain before quota/apply; commit-deferred followups",
        (
            "tests/test_portable_preparation.py::test_portable_apply_never_reopens_or_decodes_the_archive",
        ),
    ),
    OrchestrationCase(
        ("app.services.moveout.prepare_move_out", "app.services.moveout.move_out_member"),
        ("zip", "scanner", "kdf", "multi_family"),
        "stage plaintext/recovery outside locks; fresh destination key; whole-source fence",
        (
            "tests/test_moveout_recovery_guard.py::test_moveout_refuses_a_source_changed_during_archive_preparation",
        ),
    ),
    OrchestrationCase(
        (
            "app.security.boundary.provision_family_key",
            "app.security.boundary.rewrap_from_recovery",
            "app.security.boundary.reissue_recovery_phrase",
            "app.security.rotation.rotate_family_dek",
            "app.services.canary.create_canary_unit",
            "app.services.units.create_unit",
        ),
        ("kdf",),
        "prepare material before locks; select/wrap current key inside",
        ("tests/test_family_crypto_transactions.py::test_reissue_prepares_before_crypto_lock",),
    ),
    OrchestrationCase(
        (
            "app.services.erasure.preparation.prepare_erasure",
            "app.services.erasure.cut.cut_family",
            "app.services.erasure.cut.cut_person",
            "app.services.units.detach_login",
        ),
        ("kdf", "row_lock"),
        "prepare complete potential survivor destinations before outer locks; recheck candidates; zero unused material",
        (
            "tests/test_erasure_preparation.py::test_erasure_prepares_and_closes_recovery_before_outer_locks",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.auth.close_account",
            "app.services.erasure.login.erase_login",
            "app.services.erasure.cut.cut_login",
        ),
        ("kdf", "row_lock"),
        "unlocked credential preflight; membership/credential fence; no inactive-login reprovision KDF",
        (
            "tests/test_erasure_preparation.py::test_close_refuses_changed_preflight_before_factor_or_access_cut",
        ),
    ),
    OrchestrationCase(
        ("app.api.auth.change_email",),
        ("kdf", "row_lock"),
        "verify before family/user locks; fence credentials, membership and device",
        (
            "tests/test_auth_crypto_preparation.py::test_email_change_refuses_membership_drift_during_password_verification",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.meal_photo.create_meal_photo",
            "app.api.nutrition_estimate.upload_meal_photo",
        ),
        ("scanner", "parser", "quota"),
        "prepare sanitized bytes before finite-quota locks; reauthorize final apply",
        (
            "tests/test_meal_crypto_preparation.py::test_finite_quota_upload_scans_and_sanitizes_outside_transaction",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.inbox.inbox_part",
            "app.api.documents.extract_document",
            "app.api.documents.lab_extract_document",
        ),
        ("parser", "scanner"),
        "short coherent read; unlocked preparation; revision and authority check before response",
        (
            "tests/test_document_preview_phases.py::test_null_text_preview_never_parses_and_keeps_refusal_precedence",
            "tests/test_inbox_preview_phases.py::test_inbox_preview_splits_unlocked_and_rechecks_the_source",
        ),
    ),
    OrchestrationCase(
        ("app.export.portable.build_portable_archive",),
        ("zip", "dicom", "vendor"),
        "commit coherent source copy before compression/rendering; source and authority fence before egress",
        (
            "tests/test_export_crypto_phases.py::test_dicom_previews_run_after_the_export_read_phase_commits",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.measurement_compaction.compact_family",
            "app.services.measurement.backfill_rollups",
        ),
        ("batch_commit",),
        "fresh cipher per group/window; independent committed unwrap audit",
        ("tests/test_measurement_compaction.py::test_compaction_is_lossless_and_read_equivalent",),
    ),
    OrchestrationCase(
        (
            "app.api.auth.register",
            "app.api.auth._create_account",
            "app.api.auth_email._prepare_signup",
            "app.api.auth_email._complete_signup",
            "app.api.auth_email.verify_signup",
            "app.api.auth_email.verify_link",
        ),
        ("kdf", "challenge", "row_lock"),
        "prepare destination and password before challenge/user writes; refresh single-use proof",
        (
            "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
            "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
            "tests/test_lifecycle_crypto_preparation_pg.py::test_signup_code_and_link_park_real_password_and_recovery_kdf",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.auth._complete_invite_join",
            "app.api.auth._complete_invite_graduation",
            "app.api.auth._finish_proved_invitation",
            "app.api.capabilities.invite_accept",
            "app.api.auth.register_and_accept",
            "app.api.auth.register_and_graduate",
            "app.services.invitations.get_valid_invitation_by_hash",
            "app.services.invitations.apply_acceptance",
        ),
        ("kdf", "row_lock", "multi_family"),
        "prepare password and destination before invitation/family locks; recheck invitation and actor",
        (
            "tests/test_invitation_proof.py::test_proof_completes_once_after_password_and_commit",
            "tests/test_invitation_proof_pg.py::test_invite_authority_races",
            "tests/test_lifecycle_crypto_preparation_pg.py::test_auth_password_kdf_releases_rows_and_refuses_changed_proofs",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.units.create_new_unit",
            "app.api.units.reissue_unit_recovery_phrase",
            "app.api.units.verify_unit_recovery_phrase",
            "app.api.auth.recover_account",
        ),
        ("kdf", "row_lock", "session_proof"),
        "prepare before locked authorization; compare original password/session/recovery proof",
        (
            "tests/test_auth_flow.py::test_create_additional_unit",
            "tests/test_lifecycle_crypto_preparation_pg.py::test_lifecycle_recovery_kdf_has_no_crypto_or_target_lock",
            "tests/test_lifecycle_crypto_preparation_pg.py::test_auth_password_kdf_releases_rows_and_refuses_changed_proofs",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.account_rescue.redeem_rescue_link",
            "app.services.account_rescue._secure",
        ),
        ("kdf", "row_lock", "session_proof"),
        "KDF before every lock, then families and account; recheck the link under its lock",
        (
            "tests/test_account_rescue.py::test_a_link_is_single_use",
            "tests/test_account_takeover_pg.py::test_one_link_has_exactly_one_winner",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.units.remove_membership",
            "app.api.units.move_out",
            "app.api.erasure.leave_family",
            "app.api.members.delete_member",
        ),
        ("kdf", "row_lock", "multi_family"),
        "prepare before outer departure locks; preserve one atomic cut and refreshed authority",
        (
            "tests/test_erasure_preparation.py::test_family_erasure_refuses_changed_candidates_before_any_cut",
            "tests/test_lifecycle_crypto_preparation_pg.py::test_departure_adapters_prepare_replacements_before_locks_and_revalidate_access",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.admin.admin_erase_user",
            "app.cli._erase",
            "app.cli._reapply_erasures",
            "app.services.erasure.ledger.reapply_erasures",
        ),
        ("kdf", "row_lock", "replay"),
        "prepare potential replacement set before operator/replay acceptance; retain replay policy",
        (
            "tests/test_erasure_admin.py::test_operator_erase_is_accepted_audited_and_swept",
            "tests/test_erasure_admin.py::test_cli_erase_drains_real_engine_and_prints_only_ids_counts",
            "tests/test_erasure_ledger.py::test_reapply_reerases_a_restored_family_and_is_idempotent",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.integrations.connect_libreview",
            "app.api.integrations.oauth_complete",
            "app.api.integrations.sync_now",
        ),
        ("vendor", "row_lock", "session_proof"),
        "commit connected grant before optional pull; exchange unlocked; reauthorize after vendor phase",
        (
            "tests/test_connector_crypto_phases.py::test_inline_oauth_exchange_is_unlocked_and_rechecks_authority",
            "tests/test_connector_crypto_phases.py::test_manual_sync_rechecks_the_session_after_vendor_work",
            "tests/test_connector_crypto_phases_pg.py::test_inline_connect_exchange_and_initial_pull_release_their_locks",
        ),
    ),
    OrchestrationCase(
        ("app.worker.main.integrations_sync", "app.worker.main.sync_one_integration"),
        ("vendor", "row_lock", "dispatcher"),
        "commit attempt stamp before enqueue or direct fallback; fresh-session sync phases",
        (
            "tests/test_integrations_api.py::test_worker_dispatches_polar_with_the_ordinary_job_id",
            "tests/test_connector_crypto_phases_pg.py::test_scheduled_sync_job_uses_unlocked_vendor_phase",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.documents.upload_document",
            "app.api.documents.upload_collection",
            "app.api.documents._dispatch_stored",
            "app.api.documents.reparse_document",
            "app.api.members._lock_member_for_photo",
            "app.api.members.upload_member_photo",
            "app.api.members.delete_member_photo",
        ),
        ("parser", "scanner", "row_lock", "dispatcher"),
        "family before source/dedup rows; commit pending file and parse/scan intent before execution",
        (
            "tests/test_documents.py::test_keyed_upload_scans_nothing_in_the_request_and_locks_before_idempotency_insert",
            "tests/test_documents.py::test_inline_parse_route_locks_before_document_write",
            "tests/test_documents.py::test_parser_producer_commits_before_deferred_execution",
            "tests/test_photos.py::test_upload_fetch_and_delete_photo",
        ),
    ),
    OrchestrationCase(
        (
            "app.worker.main.parse_document_job",
            "app.worker.main.scan_file_job",
            "app.services.ai_queue.process_next_ai_job",
            "app.services.ai_queue.run_ai_job",
        ),
        ("parser", "scanner", "claim", "dispatcher"),
        "commit claims before preparation; fresh-session execution and current-attempt terminal writes",
        (
            "tests/test_ai_queue.py::test_process_next_parses_document",
            "tests/test_ai_queue.py::test_process_next_retries_then_fails",
            "tests/test_file_scan.py::test_worker_job_retries_while_the_scanner_is_unreachable",
            "tests/test_file_crypto_phase_fixtures.py::test_legacy_parse_job_runs_committed_unlocked_preparation",
            "tests/test_file_crypto_phases_pg.py::test_legacy_parse_job_releases_crypto_and_target_rows",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.data.import_archive",
            "app.api.data.request_import",
            "app.api.data.request_export",
            "app.api.data.download_archive",
            "app.api.data._ensure_capacity",
            "app.export.portable.import_portable_archive",
        ),
        ("zip", "scanner", "quota", "dispatcher", "session_proof"),
        "prepare archive/capacity before locks; recheck duplicate/quota/authority; defer execution",
        (
            "tests/test_export_jobs.py::test_async_import_roundtrip",
            "tests/test_portable_preparation.py::test_portable_apply_never_reopens_or_decodes_the_archive",
            "tests/test_export_crypto_phases.py::test_archive_rechecks_original_session_after_identity_preflight",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.measurement.import_measurements",
            "app.api.measurement.preview_measurement_import",
            "app.api.measurement.commit_measurement_import",
            "app.api.exercise.import_workout_route",
        ),
        ("parser", "scanner", "row_lock", "quota"),
        "prepare before dedup/staging/ImportRun locks; reopen current-key apply",
        (
            "tests/test_integrations_api.py::test_the_legacy_endpoint_and_the_two_phase_path_agree_exactly",
            "tests/test_measurement_import_service.py::test_commit_writes_the_staged_payload_and_stamps_one_source",
            "tests/test_workout_route.py::test_import_gpx_creates_cardio_session",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.inbound_mail.receive.receive_message",
            "app.services.inbound_mail.receive._store",
            "app.services.inbound_mail.process.process_inbound_message",
            "app.services.inbound_mail.trust.classify",
        ),
        ("dns", "scanner", "parser", "row_lock", "claim"),
        "retain committed receive/claim fences; DNS/scan/parse outside family transaction",
        (
            "tests/test_inbound_receive.py::test_queue_wake_observes_all_committed_messages",
            "tests/test_inbound_receive.py::test_pending_count_and_receipt_commit_hold_the_rotation_lock",
            "tests/test_inbound_process.py::test_suspended_worker_cannot_save_after_losing_claim",
            "tests/test_inbound_process.py::test_rotation_while_processing_keeps_summary_readable",
            "tests/test_inbound_trust.py::test_dns_verification_runs_outside_the_event_loop",
        ),
    ),
    OrchestrationCase(
        ("app.services.inbound_mail.filing.file_item", "app.services.inbound_mail.filing._scan"),
        ("parser", "scanner", "quota", "dispatcher"),
        "scan/split unlocked; refresh item/member before atomic filing and committed parse dispatch",
        (
            "tests/test_inbox_filing.py::test_filing_scans_before_mutation_and_audits_malware_with_opaque_name",
            "tests/test_inbox_filing.py::test_durable_parse_dispatch_is_before_commit_and_never_private",
            "tests/test_inbox_filing.py::test_filing_revalidates_authority_after_unlocked_preparation",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.record_explanations.lifecycle.request_explanation",
            "app.services.record_explanations.worker.run_explanation_job",
        ),
        ("vendor", "model", "row_lock", "claim"),
        "retain source-free identity preflight and guarded read/prepare/apply provider/claim fences",
        (
            "tests/test_record_explanations_api.py::test_queued_rechecks_before_inference",
            "tests/test_record_explanations_api.py::test_override_change_during_source_free_probe_never_accepts_mixed_configuration",
            "tests/test_record_explanation_lifecycle.py::test_encrypted_request_result_and_source_links_survive_restart",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.report_schedule.send_due_report_schedules",
            "app.services.erasure.outbox.run_due_side_effects",
            "app.services.erasure.outbox._run_one",
        ),
        ("smtp", "vendor", "row_lock"),
        "retain committed outbound intent before side effects; zero password KDF in locked link mint",
        (
            "tests/test_report_schedule_safety.py::test_cron_sends_after_commit_and_audits_real_link_id",
            "tests/test_report_schedule_safety.py::test_passwords_are_hashed_before_locking_the_schedule",
            "tests/test_erasure_outbox.py::test_notice_final_smtp_reply_controls_completion",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.assistant.list_threads",
            "app.api.assistant.get_thread",
            "app.rag.structured.gather_structured_context",
        ),
        ("row_lock", "coherent_read"),
        "fresh family-first source/key snapshot with read-only lease; retain original session proof",
        (
            "tests/test_assistant_read_crypto_phases.py::test_conversation_read_locks_before_first_ciphertext_load",
            "tests/test_assistant_read_crypto_phases.py::test_conversation_read_refreshes_cached_rows_after_rotation",
            "tests/test_assistant_read_crypto_phases.py::test_structured_read_refreshes_cached_payload_after_rotation",
        ),
    ),
    OrchestrationCase(
        (
            "app.security.rotation._rewrap_family",
            "app.security.rotation.rewrap_all_families",
            "app.cli._rewrap_master",
        ),
        ("multi_family", "kms", "row_lock"),
        "one refreshed family under its crypto lock per commit; verify new wraps and resume after failure",
        (
            "tests/test_family_crypto_transactions.py::test_master_rewrap_refuses_a_family_discovered_after_lock_selection",
            "tests/test_rotation_rewrap.py::test_many_families_commit_with_only_one_crypto_lock",
            "tests/test_rotation_rewrap.py::test_interrupted_rewrap_resumes_and_verifies_completed_families",
            "tests/test_scaling_crypto.py::test_rewrap_master_rewraps_dek_and_totp_without_touching_data",
        ),
    ),
    OrchestrationCase(
        ("app.db.get_session", "app.tasks.assert_followups_owned"),
        ("dispatcher", "producer_commit"),
        "ordinary dependency commit refuses unowned intent; only explicit producer drains callbacks",
        (
            "tests/test_committed_followups.py::test_db_dependency_rejects_an_unowned_followup_before_committing",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.family_erase.erase",
            "app.services.erasure.engine.execute_request",
            "app.services.erasure.engine.run_due_erasures",
            "app.services.erasure.sweep.sweep_person_rows",
        ),
        ("kdf", "row_lock", "multi_family", "replay"),
        "outer acceptance prepares first; engine/sweep retain family-first atomic cut and durable receipts",
        (
            "tests/test_family_erase.py::test_family_erase_rechecks_authority_after_the_family_lock",
            "tests/test_erasure_engine.py::test_sweep_completes_request_and_deletes_rows",
            "tests/test_erasure_person_sweep.py::test_person_sweep_modes",
        ),
    ),
    OrchestrationCase(
        ("app.api.units.invite_member_to_graduate", "app.api.units._resolve_pending_role"),
        ("kdf", "row_lock", "multi_family"),
        "prepare invitation credentials before locks; retain fresh locked roster for role resolution",
        (
            "tests/test_graduation.py::test_graduation_happy_path",
            "tests/test_journal_visibility.py::test_co_members_cannot_read_a_private_journal",
        ),
    ),
    OrchestrationCase(
        ("app.services.family_owner.assign_owner",),
        ("row_lock",),
        "no key work: family lock, then the fresh locked roster and login, then the operator's receipt",
        (
            "tests/test_family_owner.py::test_needs_a_fresh_confirmation_of_exactly_this_member",
            "tests/test_family_owner_pg.py::test_concurrent_assignments_make_one_owner",
        ),
    ),
    OrchestrationCase(
        (
            "app.backup.archive.restore_backup",
            "app.backup.archive.restore_backup_zip",
            "app.backup.archive.restore_backup_archive",
        ),
        ("kdf", "row_lock", "restore"),
        "retain restore recovery preparation before key reconstruction; hostile-input runner policy belongs to Tasks 4–6",
        (
            "tests/test_scaling_backup.py::test_backup_v1_json_still_restores",
            "tests/test_scaling_backup.py::test_backup_v2_zip_round_trip",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.inbound_mail.actions.owned_item",
            "app.services.inbound_mail.actions.accept_item",
            "app.services.inbound_mail.process._claimed_item",
            "app.services.inbound_mail.retention.prune_inbound_messages",
            "app.services.inbound_mail.retention.purge_user_inbound",
        ),
        ("row_lock", "claim", "dispatcher"),
        "retain owner/claim freshness, family-first purge and durable deferred raw-blob cleanup",
        (
            "tests/test_inbox_api.py::test_accept_reprocesses_and_can_trust_the_sender",
            "tests/test_inbound_process.py::test_invalid_claim_never_decrypts_or_changes_item",
            "tests/test_inbound_retention.py::test_prune_rechecks_candidates_after_acquiring_family_lock",
            "tests/test_inbound_retention.py::test_user_purge_does_not_autoflush_dirty_user_before_family_lock",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.inbound_mail.addresses.lock_address_owner",
            "app.services.inbound_mail.senders.add_own_sender",
        ),
        ("row_lock", "consent", "address_binding"),
        "lock complete sorted family set before owner/address rows; refresh binding and consent before mutation",
        (
            "tests/test_inbound_addresses.py::test_address_mutations_lock_user_then_refresh_active_state",
            "tests/test_inbound_senders.py::test_add_own_sender_sends_confirmation_and_link_confirms",
            "tests/test_inbound_pg.py::test_pg_consent_owner_change_wins_before_setup",
        ),
    ),
    OrchestrationCase(
        ("app.services.record_explanations.worker.claimed_artifact",),
        ("row_lock", "claim"),
        "retain fresh running-attempt check before artifact/source decrypt or terminal writes",
        ("tests/test_record_explanations_api.py::test_queued_rechecks_before_inference",),
    ),
)


ORCHESTRATION_CASES += (
    OrchestrationCase(
        (
            "app.services.connection_authority.lock_connection_sides",
            "app.api.links.confirm_link",
            "app.api.links.remove_link",
        ),
        ("row_lock", "multi_family"),
        "discover both sides; sorted family locks before refreshed connection/link rows; "
        "recheck binding, live families and local admin before consent/removal",
        (
            "tests/test_bridge_authority_pg.py::test_revoke_serializes_with_independent_consent",
            "tests/test_crypto_merged_orchestration.py::test_merged_owner_locks_families_before_target_rows",
            "tests/test_crypto_merged_orchestration.py::test_merged_owner_waits_for_family_then_rechecks_authority",
        ),
    ),
    OrchestrationCase(
        ("app.services.assistant_threads.load_author_thread",),
        ("row_lock",),
        "family lock and current author policy before refreshed optional thread row lock; "
        "complete eligible subject/source provenance before caller decrypts history",
        (
            "tests/test_assistant_authority.py::test_other_author_is_unavailable_before_decrypt",
            "tests/test_assistant_provenance_pg.py::test_concurrent_appends_serialize_final_positions_without_lost_history",
            "tests/test_assistant_provenance_pg.py::test_privacy_flip_vs_history_read_uses_source_share_lock",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.authority_repair._repair_authority_batch",
            "app.services.authority_repair._repair_bridges_batch",
            "app.services.authority_repair._repair_assistant_batch",
        ),
        ("row_lock", "multi_family", "batch_commit"),
        "discover bounded metadata candidates; try sorted complete family set before refreshed "
        "target rows, phase admission and checkpoint row; recheck family set/checkpoint; "
        "commit access-reducing repair with cursor or roll back busy/failed batch",
        (
            "tests/test_bridge_authority_pg.py::test_bridge_repair_row_timeout_and_restart_keep_committed_progress",
            "tests/test_bridge_authority_repair.py::test_bridge_batch_crash_rolls_back_effect_and_checkpoint",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.breakglass._locked_grant",
            "app.services.breakglass.create_request",
            "app.services.breakglass.resolve_request",
        ),
        ("row_lock", "multi_family"),
        "discover/sort bridge families before refreshed grant and request locks; recheck "
        "connection, subject, creator/requester policy and veto deadline before release; "
        "missing grant permits cancellation only, never report minting",
        (
            "tests/test_crypto_merged_orchestration.py::test_merged_owner_locks_families_before_target_rows",
            "tests/test_crypto_merged_orchestration.py::test_merged_owner_waits_for_family_then_rechecks_authority",
            "tests/test_target_policy_capabilities.py::test_delayed_breakglass_release_rechecks_stored_grant_creator",
            "tests/test_breakglass.py::test_two_concurrent_requests_for_one_grant_create_one_pending",
            "tests/test_breakglass.py::test_veto_blocks_release",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.breakglass._move_snapshot_to_release",
            "app.services.breakglass.reissue_sealed_release",
        ),
        ("row_lock",),
        "ADR-0061 sealed release: runs inside resolve_request / reissue under the grant and "
        "request locks those already hold; the blob row is locked before it moves from the "
        "emergency snapshot to the released link, the manifest is rechecked first, and the "
        "server only re-wraps Share B to the grantee's vault key, never joining the shares",
        (
            "tests/test_outward_emergency.py::test_emergency_round_trip_moves_the_snapshot_and_closes_the_epoch",
            "tests/test_outward_emergency.py::test_the_server_never_joins_the_shares",
            "tests/test_outward_emergency.py::test_a_snapshot_whose_source_turns_private_is_not_released",
        ),
    ),
    OrchestrationCase(
        (
            "app.api.outward.activate_report_link",
            "app.api.outward.activate_share_link",
            "app.api.outward.prepare_schedule_run",
            "app.api.outward.activate_schedule_run",
        ),
        ("row_lock",),
        "ADR-0061 device-sealed copies: the family freeze precedes the link/schedule row and the "
        "blob row lock; the lease, owner and manifest are rechecked under them, and the server "
        "stores ciphertext it cannot open",
        (
            "tests/test_outward_links.py::test_unactivated_link_is_no_link_and_activation_needs_matching_auth",
            "tests/test_outward_links.py::test_upload_header_mismatch_and_lease",
            "tests/test_outward_schedules.py::test_a_second_device_cannot_prepare_a_leased_run",
            "tests/test_outward_schedules.py::test_sealed_schedule_round_trip",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.condition_catalog_repair.repair_condition_catalog_batch",
            "app.services.condition_catalog_repair.repair_catalog_record",
            "app.services.condition_catalog_repair.normalise_restored_catalog_batch",
        ),
        ("row_lock", "batch_commit"),
        "batch takes family lock before checkpoint/record rows; explicit action inherits "
        "locked member authority and restore inherits apply_validated_backup's family lock; "
        "refresh targets before current-key decrypt/reseal, skip private background/restore rows; "
        "batch commits data and progress together after closing the cipher",
        (
            "tests/test_condition_catalog_repair.py::test_private_record_needs_explicit_user_action",
            "tests/test_condition_catalog_repair.py::test_exact_repair_is_atomic_and_idempotent",
            "tests/test_condition_catalog_repair.py::test_batch_failure_preserves_prefix_and_checkpoint",
            "tests/test_condition_catalog_repair.py::test_private_candidate_is_counted_without_read_or_write",
            "tests/test_scaling_backup.py::test_restored_catalog_pages_exclude_private_ciphertext_and_close_before_commit",
            "tests/test_condition_catalog_repair_pg.py::test_rotation_and_record_repair_use_current_key",
            "tests/test_condition_catalog_repair_pg.py::test_restore_and_record_repair_share_absent_family_lock",
            "tests/test_condition_catalog_repair_pg.py::test_edit_first_repair_reloads_title_and_privacy",
            "tests/test_crypto_merged_orchestration.py::test_merged_owner_waits_for_family_then_rechecks_authority",
        ),
    ),
    OrchestrationCase(
        ("app.services.integration_authority.lock_integration_actor",),
        ("row_lock", "multi_family"),
        "freeze profile/login family set before refreshed grant row; compare captured actor "
        "and credentials, then current policy/live subject before credential decrypt or vendor work; "
        "disable denied grants, resume policy pause only for explicit authorized Sync",
        (
            "tests/test_integration_actor.py::test_connector_actor_denial_precedes_credentials_and_vendor",
            "tests/test_crypto_merged_orchestration.py::test_integration_actor_refuses_reconnect_during_lock_discovery",
            "tests/test_target_policy_connector_pg.py::test_connector_policy_serializes_with_actor_change",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.recent_auth.lock_egress_binding",
            "app.services.export_jobs._run_download_job",
        ),
        ("row_lock", "export", "dispatcher"),
        "family then credential/device/job locks recheck current egress binding; commit running "
        "intent and release authority locks before the builder's own crypto phases; "
        "commit build audits/followups, then fresh authority "
        "transaction rechecks captured binding before artifact publication; failure cleanup "
        "takes only job row, performs no crypto and preserves any committed artifact owner",
        (
            "tests/test_recent_auth_pg.py::test_download_rechecks_authority_after_redis",
            "tests/test_recent_auth_pg.py::test_real_backup_mid_build_cut_never_becomes_ready",
            "tests/test_recent_auth_pg.py::test_backup_finalization_serializes_with_cut",
            "tests/test_export_recent_auth.py::test_worker_cannot_publish_under_replaced_job_authority",
            "tests/test_export_recent_auth.py::test_external_artifact_is_removed_when_ready_commit_fails",
            "tests/test_export_recent_auth.py::test_ready_artifact_survives_lost_commit_acknowledgement",
        ),
    ),
    OrchestrationCase(
        ("app.services.share_link.current_capability",),
        ("row_lock",),
        "no-autoflush stored-family discovery; family lock before refreshed capability share lock; "
        "recheck family binding, revocation, expiry and stored creator policy before caller reads",
        (
            "tests/test_target_policy_capabilities.py::test_public_and_direct_capabilities_refuse_before_effects",
            "tests/test_target_policy_capabilities.py::test_capability_discovery_does_not_flush_stale_rows",
            "tests/test_target_policy_capability_pg.py::test_capability_policy_serializes_with_creator_change",
        ),
    ),
    OrchestrationCase(
        ("app.api.auth.step_up", "app.services.recent_auth.proof_authority"),
        ("kdf", "row_lock", "session_proof"),
        "prepare proof before family, credential and device locks; recheck fingerprint before issue",
        (
            "tests/test_recent_auth_pg.py::test_proof_finalization_rechecks_after_cut_lock",
            "tests/test_recent_auth_admission.py::test_proof_admission_precedes_work",
        ),
    ),
    OrchestrationCase(
        ("app.services.connection_codes._lock_connection_families",),
        ("row_lock", "multi_family"),
        "sorted complete family advisory locks before refreshed family rows and connection authority",
        (
            "tests/test_connection_codes_pg.py::test_opposite_direction_requests_leave_one_active_pair",
            "tests/test_connection_codes_pg.py::test_request_rechecks_policy_after_wait",
        ),
    ),
    OrchestrationCase(
        ("app.services.claim_grants.lock_claim_grant", "app.services.units.claim_self_member"),
        ("row_lock", "session_proof"),
        "family lock before ordered credentials, target, placeholders and grant; recheck before claim",
        (
            "tests/test_claim_grants_pg.py::test_claim_authority_serializes",
            "tests/test_claim_grants.py::test_claim_rechecks_device_after_waiting_for_family_lock",
            "tests/test_claim_grants.py::test_claim_failure_rolls_back_all_identity_and_permission_writes",
        ),
    ),
    OrchestrationCase(
        ("app.services.measurement.update_measurement_value",),
        ("row_lock", "canonical_value"),
        "family crypto lock then rollup state then refreshed target; one live write lease",
        (
            "tests/test_measurement_rollup_lock_order.py::test_row_mutations_lock_rollups_before_data_rows",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.measurement_canonical_repair.repair_measurement_canonical_batch",
            "app.services.measurement_canonical_repair.backfill_measurement_canonical",
            "app.worker.main.measurement_canonical_backfill",
            "app.cli._backfill_measurement_canonical",
        ),
        ("row_lock", "commit", "canonical_value", "rollup"),
        "fresh nonblocking family lock and transaction-bound lease per primary batch and v3 window",
        (
            "tests/test_family_crypto_transactions_pg.py::test_every_writer_serializes_with_rotation",
            "tests/test_family_crypto_transactions_pg.py::test_every_writer_serializes_with_master_rewrap",
            "tests/test_measurement_canonical_worker_cli.py::test_operational_scan_isolates_families_and_stops_retrying_terminal_data",
        ),
    ),
    # Owners added by bundles 3-10 (tip-red cleanup 2026-10-26): each row records the
    # reviewed package's lock order and cites that package's existing regression tests.
    OrchestrationCase(
        ("app.services.quota.lock_family",),
        ("row_lock",),
        "family crypto lock before families FOR UPDATE; re-entrant under a caller's family freeze",
        (
            "tests/test_member_integrity.py::test_create_member_with_relationship_locks_unit_before_insert",
            "tests/test_report_erasure_pg.py::test_member_create_and_public_report_read_do_not_deadlock",
        ),
    ),
    OrchestrationCase(
        ("app.services.photo.clear_member_photo",),
        ("row_lock",),
        "family crypto lock, then the member row FOR KEY SHARE, before the photo ref is cleared",
        (
            "tests/test_scan_gate.py::test_deleting_a_blocked_photo_clears_the_tombstone",
            "tests/test_scaling_blobstore.py::test_photo_fs_backend_roundtrip_and_delete",
        ),
    ),
    OrchestrationCase(
        ("app.services.file_snapshot._capture_file",),
        ("row_lock",),
        "family crypto lock, then the file row FOR KEY SHARE; refreshed metadata, no stale identity",
        (
            "tests/test_file_snapshot.py::test_snapshot_row_lock_releases_before_outer_family_fence",
            "tests/test_file_snapshot.py::test_snapshot_refreshes_stale_metadata_and_survives_expiration",
        ),
    ),
    OrchestrationCase(
        ("app.services.file_scan.queue_rescan_batch",),
        ("row_lock", "dispatcher"),
        "nonblocking family lock per candidate, SKIP LOCKED rows; the caller commits before dispatch",
        (
            "tests/test_file_scan.py::test_cli_rescan_reports_incomplete_when_family_is_busy",
            "tests/test_file_scan.py::test_rescan_scope_and_statuses",
        ),
    ),
    OrchestrationCase(
        ("app.api.units.accept_invitation_action",),
        ("row_lock", "session_proof", "multi_family"),
        "family freeze, then credentials, member, invitation and challenge rows; consumed only on success",
        (
            "tests/test_invitation_proof.py::test_accept_preserves_retryable_lock_refusals",
            "tests/test_creator_access_pg.py::test_acceptance_retries_family_discovery_before_acquiring_a_lower_lock",
            "tests/test_capability_actions.py::test_handle_existing_account_start_and_complete",
        ),
    ),
    OrchestrationCase(
        (
            "app.worker.main._digest_dispatch_callbacks",
            "app.worker.main._digest_dispatch_callbacks.guard",
        ),
        ("row_lock", "smtp", "multi_family"),
        "send-time guard: rediscover and freeze source families, recheck owner and sources, recount",
        (
            "tests/test_private_digest_dispatch.py::test_digest_recomputes_after_privacy_flip",
            "tests/test_private_digest_dispatch.py::test_weekly_dispatch_with_blocked_file_notice",
            "tests/test_target_policy_capabilities.py::test_digest_rechecks_the_captured_owner",
        ),
    ),
    OrchestrationCase(
        (
            "app.services.intake.submit_intake_link",
            "app.services.intake.load_reviewable_submission",
            "app.api.intake.revoke_intake_link",
        ),
        ("row_lock",),
        "Family crypto lock, then the fresh link/submission row FOR UPDATE; current "
        "authority, use limit and pending cap rechecked before the charge, store or review",
        (
            "tests/test_intake_admission_pg.py::test_intake_admission_serializes",
            "tests/test_intake_admission_pg.py::test_reject_and_submit_at_the_cap_serialize",
            "tests/test_intake_admission.py::test_exhausted_link_reads_exactly_like_an_unknown_one",
        ),
    ),
)

# The demo seeder is the hosted extension's, and so is its reviewed row.
_demo = hosted_cases("crypto_demo_cases")
if _demo is not None:
    ORCHESTRATION_CASES += _demo.demo_orchestration_cases(OrchestrationCase)

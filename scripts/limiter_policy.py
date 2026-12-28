"""The reviewed definition of every limiter: its budget, where it is enforced and which test
proves it. Tooling: the limits themselves are in ``app/services/ratelimit.py`` and
``cost_admission.py``, and the server never reads this."""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType, ModuleType
from typing import Any, Literal, cast

from app.config import Settings
from app.extensions import ExtensionError, loaded_extensions
from app.services.ratelimit import (
    _REDIS_TIMEOUT_S,
    AUTH_POLICIES,
    CONNECTION_POLICIES,
    AuthPurpose,
    KeySource,
)


@dataclass(frozen=True)
class EnforcementRef:
    callable: str
    arguments: tuple[tuple[str, str | int | bool | tuple[str, ...]], ...] = ()
    kind: Literal["dependency", "service-call", "middleware"] = "dependency"
    phase: Literal["pre-lookup", "post-proof", "handler", "middleware"] = "handler"
    call_chain: tuple[str, ...] = ()
    regression_node: str = ""


OutageMode = Literal["open", "closed"]


@dataclass(frozen=True)
class LimiterDefinition:
    id: str
    key_source: KeySource
    ceiling: int | None
    window_seconds: float | None
    maximum_concurrency: int | None
    wait_deadline_seconds: float
    outage_mode: OutageMode
    body_limit_bytes: int | None
    decoded_limit_bytes: int | None
    # Exact alternative bindings for this same budget on different operations.
    enforcement: tuple[EnforcementRef, ...]


def _extension_policies() -> Iterator[tuple[str, ModuleType]]:
    """Each loaded extension's ``limiter_policy`` module, if it has one: ``limiters(settings)``
    returns its own definitions, and ``CAPABILITY_ADAPTERS`` names the handlers it mounts under
    /capabilities, which are bound to the anonymous global gate."""
    for name, _ in loaded_extensions():
        if importlib.util.find_spec(f"{name}.limiter_policy") is not None:
            # nosemgrep: non-literal-import -- imports an extension that is already loaded
            yield name, importlib.import_module(f"{name}.limiter_policy")


def limiter_registry(settings: Settings) -> Mapping[str, LimiterDefinition]:
    """Distinct existing controls. A definition alone is not a route enforcement claim.

    Generic counters are open on outage. Factor controls are closed only when storage
    is configured; their development no-store behavior does not satisfy new admission.
    Admission binds exact call paths and regression evidence to reviewed operations.
    """
    definitions: dict[str, LimiterDefinition] = {}

    def counter(
        id: str,
        source: KeySource,
        ceiling: int,
        window: int,
        function: str = "rate_limit",
        outage: OutageMode = "open",
    ) -> None:
        definitions[id] = LimiterDefinition(
            id,
            source,
            ceiling,
            window,
            None,
            _REDIS_TIMEOUT_S,
            outage,
            None,
            None,
            (EnforcementRef(f"app.services.ratelimit.{function}", kind="service-call"),),
        )

    counter("ai.minute", "user", settings.ai_rate_per_minute, 60, "ai_rate_limit")
    counter("ai.day", "user", settings.ai_rate_per_day, 86400, "ai_rate_limit")
    for pat_id, pat_ceiling, pat_window in (
        ("pat.minute", settings.api_rate_per_minute, 60),
        ("pat.day", settings.api_rate_per_day, 86400),
    ):
        definitions[pat_id] = LimiterDefinition(
            pat_id,
            "capability",
            pat_ceiling,
            pat_window,
            None,
            float("inf"),
            "open",
            None,
            None,
            (
                EnforcementRef(
                    "app.services.api_key.enforce_rate_limit",
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(
                        "app.deps.resolve_api_caller",
                        "app.services.api_key.enforce_rate_limit",
                    ),
                    regression_node="tests/test_api_v1.py::test_rate_limit_headers_and_breach",
                ),
            ),
        )
    controls: tuple[tuple[str, KeySource, int, int], ...] = (
        ("auth.login.network", "network", 20, 300),
        ("auth.login.account", "user", 10, 300),
        ("auth.register.network", "network", 10, 3600),
        ("auth.register.account", "user", 5, 3600),
        ("auth.demo.network", "network", 30, 300),
        ("auth.factor.network", "network", 15, 300),
        ("auth.factor_setup.user", "user", 10, 3600),
        ("auth.signin_method.user", "user", 5, 3600),
        ("auth.change_email.user", "user", 5, 3600),
        ("auth.reset.network", "network", 10, 3600),
        ("auth.reset.account", "user", 5, 3600),
        ("auth.reset_password.network", "network", 20, 3600),
        ("auth.recover.network", "network", 10, 3600),
        ("auth.recover.account", "user", 8, 3600),
        ("auth.verify.network", "network", 30, 3600),
        ("auth.verify.account", "user", 10, 3600),
        ("auth.resend.account", "user", 3, 3600),
        ("auth.email_resend.user", "user", 3, 3600),
        ("auth.email_confirm.user", "user", 10, 3600),
        ("auth.email_link.network", "network", 30, 3600),
        ("public.report_metadata", "capability", 60, 60),
        ("public.report_view", "capability", 60, 60),
        ("public.gift_metadata", "capability", 60, 60),
        ("public.intake_metadata", "capability", 60, 60),
        ("public.intake_open", "capability", 30, 60),
        ("public.intake_submit.capability", "capability", 10, 60),
        ("public.intake_submit.network", "network", 20, 60),
        ("public.document_metadata", "capability", 60, 60),
        ("public.document_view", "capability", 60, 60),
        ("public.shared_content.network", "network", 120, 60),
        ("public.document_content_gate", "capability", 60, 60),
        ("public.report_content_gate", "capability", 60, 60),
        ("hubs.data", "user", 120, 60),
        ("measurements.csv", "user", 6, 3600),
        ("recovery.reissue", "user", 5, 3600),
        ("recovery.verify", "user", 10, 300),
        ("developer.mint", "user", 5, 3600),
        ("family.erase", "user", 5, 3600),
        ("auth.country_availability.network", "network", 120, 3600),
        ("breakglass.reissue", "user", 10, 3600),
        ("treatment.write", "user", 60, 3600),
        ("inbound.confirm.network", "network", 20, 3600),
        ("inbound.confirm.user", "user", 5, 86400),
        ("inbound.address", "capability", 50, 86400),
        ("data.export.user", "user", 6, 3600),
        ("data.export.demo_network", "network", 3, 600),
        ("data.export.demo_global", "global", 30, 3600),
    )
    for id, source, ceiling, window in controls:
        counter(id, source, ceiling, window)
    counter("auth.reauth_failure", "user", 5, 3600, "FailureLimit.check")
    counter("public.share_password", "capability", 12, 60, "FailureLimit.check", "closed")
    counter("auth.factor_failure", "user", 10, 900, "FailureLimit.check", "closed")
    counter("auth.factor_checks", "user", 5, 300, "twofa_rate_limit", "closed")
    counter("auth.factor_challenge", "ceremony", 5, 300, "check_twofa_challenge", "closed")
    # Exact reviewed alternatives. Open counters describe current enforcement;
    # none supplies closed admission, including conditional export/AI branches.
    bindings: dict[str, list[EnforcementRef]] = {}

    def bind(
        ids: tuple[str, ...],
        chain: tuple[str, ...],
        node: str,
        phase: Literal["pre-lookup", "post-proof", "handler", "middleware"] = "handler",
    ) -> None:
        ref = EnforcementRef(
            chain[-1], kind="service-call", phase=phase, call_chain=chain, regression_node=node
        )
        for id in ids:
            bindings.setdefault(id, []).append(ref)

    bind(
        ("ai.minute", "ai.day"),
        ("app.api.assistant.chat", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.assistant.chat_stream", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.voice.transcribe", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.voice.parse_voice_intent", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.nutrition_estimate.estimate_food", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        ("app.api.nutrition_estimate.upload_meal_photo", "app.services.ratelimit.ai_rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("ai.minute", "ai.day"),
        (
            "app.api.record_explanations.create",
            "app.services.record_explanations.lifecycle.request_explanation",
            "app.services.ratelimit.ai_rate_limit",
        ),
        "tests/test_record_explanations_api.py::test_modes_refresh_dedupe_and_family_cap",
        "handler",
    )
    bind(
        ("measurements.csv",),
        ("app.api.measurement.export_measurements_csv", "app.services.ratelimit.rate_limit"),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("treatment.write",),
        (
            "app.api.treatment.create_cycle",
            "app.api.treatment._throttle",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("treatment.write",),
        (
            "app.api.treatment.update_cycle",
            "app.api.treatment._throttle",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_route_policy.py::test_bound_counter_refuses_before_handler_work",
        "handler",
    )
    bind(
        ("breakglass.reissue",),
        ("app.api.breakglass.reissue_break_glass_link", "app.services.ratelimit.rate_limit"),
        "tests/test_breakglass_release.py::test_reissue_is_rate_limited",
        "handler",
    )
    bind(
        ("hubs.data",),
        ("app.api.hubs.resolve_hub_data", "app.services.ratelimit.rate_limit"),
        "tests/test_hubs_api.py::test_create_replay_answers_at_the_hub_limit",
        "handler",
    )
    bind(
        ("recovery.reissue",),
        ("app.api.units.reissue_unit_recovery_phrase", "app.services.ratelimit.rate_limit"),
        "tests/test_scaling_infra.py::test_recovery_reissue_requires_the_current_password",
        "handler",
    )
    bind(
        ("recovery.verify",),
        ("app.api.units.verify_unit_recovery_phrase", "app.services.ratelimit.rate_limit"),
        "tests/test_scaling_infra.py::test_recovery_phrase_verify",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.export_data",
            "app.api.data._export_budget",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.download_backup",
            "app.api.data._export_budget",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.download_archive",
            "app.api.data._export_budget",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.import_archive",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.request_export",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.request_import",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("data.export.user", "data.export.demo_network", "data.export.demo_global"),
        (
            "app.api.data.import_data",
            "app.api.data._throttle_export",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_export_budget.py::test_the_cap_still_stops_the_seventh_build_before_it_runs",
        "handler",
    )
    bind(
        ("auth.signin_method.user",),
        ("app.api.passkeys.delete_passkey", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_passkey_begin_requires_password_and_enabled_factor",
        "handler",
    )
    bind(
        ("auth.country_availability.network",),
        (
            "app.api.auth.country_availability_check",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_country_availability.py::test_public_check_reports_an_available_country",
        "handler",
    )
    bind(
        ("public.report_content_gate",),
        ("app.api.capabilities.report_content", "app.services.ratelimit.rate_limit"),
        "tests/test_capability_actions.py::test_content_gate_refuses_before_any_lookup",
        "pre-lookup",
    )
    bind(
        ("public.document_content_gate",),
        ("app.api.capabilities.document_content", "app.services.ratelimit.rate_limit"),
        "tests/test_capability_actions.py::test_content_gate_refuses_before_any_lookup",
        "pre-lookup",
    )
    # ADR-0061: the sealed views spend the same per-capability gate before any lookup.
    bind(
        ("public.report_content_gate",),
        ("app.api.capabilities.report_sealed", "app.services.ratelimit.rate_limit"),
        "tests/test_outward_links.py::test_sealed_views_spend_the_content_gate_before_any_lookup",
        "pre-lookup",
    )
    bind(
        ("public.document_content_gate",),
        ("app.api.capabilities.document_sealed", "app.services.ratelimit.rate_limit"),
        "tests/test_outward_links.py::test_sealed_views_spend_the_content_gate_before_any_lookup",
        "pre-lookup",
    )
    bind(
        ("auth.signin_method.user",),
        ("app.api.auth.twofa_enable", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_enrollment_password_guesses_are_rate_limited",
        "handler",
    )
    bind(
        ("auth.factor_setup.user",),
        ("app.api.auth.twofa_setup", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_setup_has_a_per_account_call_limit",
        "handler",
    )
    bind(
        ("auth.factor.network",),
        (
            "app.api.auth.twofa_verify",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_step_up.py::test_existing_twofa_ip_limit_stays_in_place",
        "handler",
    )
    bind(
        ("auth.change_email.user",),
        ("app.api.auth.change_email", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_change_rate_limit_precedes_password_check",
        "handler",
    )
    bind(
        ("family.erase",),
        ("app.api.auth.close_account", "app.services.ratelimit.rate_limit"),
        "tests/test_family_erase.py::test_close_account_rate_limits_password_reverify",
        "handler",
    )
    bind(
        ("auth.demo.network",),
        (
            "app.api.auth.demo_session",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_admission_routes.py::test_demo_session_network_budget_refuses_the_31st_request",
        "handler",
    )
    bind(
        ("auth.email_confirm.user",),
        ("app.api.auth_email.confirm_email", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.email_resend.user",),
        ("app.api.auth_email.resend_email_code", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.email_resend.user",),
        ("app.api.auth_email.start_email_verify", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.login.network",),
        (
            "app.api.auth.login",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_devices.py::test_known_device_is_silent_new_device_alerts",
        "handler",
    )
    bind(
        ("auth.login.account",),
        ("app.api.auth.login", "app.services.ratelimit.rate_limit"),
        "tests/test_devices.py::test_known_device_is_silent_new_device_alerts",
        "handler",
    )
    bind(
        ("auth.signin_method.user",),
        ("app.api.passkeys.register_begin", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_passkey_begin_requires_password_and_enabled_factor",
        "handler",
    )
    bind(
        ("auth.recover.network",),
        (
            "app.api.auth.recover_account",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_session_end.py::test_recover_account_does_not_wait_on_smtp",
        "handler",
    )
    bind(
        ("auth.recover.account",),
        ("app.api.auth.recover_account", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_session_end.py::test_recover_account_does_not_wait_on_smtp",
        "handler",
    )
    bind(
        ("auth.register.network",),
        (
            "app.api.auth.register",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("auth.register.account",),
        ("app.api.auth.register", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("auth.resend.account",),
        ("app.api.auth_email.resend_signup", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.verify.network",),
        (
            "app.api.auth_email.verify_signup",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.verify.account",),
        ("app.api.auth_email.verify_signup", "app.services.ratelimit.rate_limit"),
        "tests/test_email_verification.py::test_verify_creates_a_verified_account_with_a_recovery_phrase",
        "handler",
    )
    bind(
        ("auth.reset.network",),
        (
            "app.api.auth.request_password_reset",
            "app.services.ratelimit.network_rate_limit",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("auth.reset.account",),
        ("app.api.auth.request_password_reset", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_flow.py::test_register_creates_personal_unit_with_recovery_code",
        "handler",
    )
    bind(
        ("family.erase",),
        ("app.api.family_erase.erase", "app.services.ratelimit.rate_limit"),
        "tests/test_family_erase.py::test_erase_deletes_family_leaves_other_families_intact",
        "handler",
    )
    bind(
        ("family.erase",),
        ("app.api.erasure.leave_family", "app.services.ratelimit.rate_limit"),
        "tests/test_family_erase.py::test_close_account_erases_solely_owned_family",
        "handler",
    )
    bind(
        ("developer.mint",),
        ("app.api.developer.create_api_token", "app.services.ratelimit.rate_limit"),
        "tests/test_auth_step_up.py::test_api_token_requires_current_password",
        "handler",
    )
    bind(
        ("inbound.confirm.user",),
        (
            "app.api.inbound_address.set_inbound_address",
            "app.services.inbound_mail.senders.seed_login_email",
            "app.services.inbound_mail.senders.add_own_sender",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_inbound_addresses.py::test_enable_get_rotate_disable",
        "handler",
    )
    bind(
        ("inbound.confirm.user",),
        (
            "app.api.inbound_senders.add_trusted_sender",
            "app.services.inbound_mail.senders.add_own_sender",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_inbound_senders.py::test_confirmation_emails_are_rate_limited",
        "handler",
    )
    bind(
        ("inbound.address",),
        (
            "app.api.inbound_webhook.postmark_inbound",
            "app.services.inbound_mail.receive.receive_message",
            "app.services.ratelimit.rate_limit",
        ),
        "tests/test_inbound_webhook.py::test_a_forward_is_stored_for_its_address",
        "post-proof",
    )
    for id, refs in bindings.items():
        definitions[id] = replace(definitions[id], enforcement=tuple(refs))

    new_controls: tuple[tuple[str, KeySource, int | None, int | None, int | None, str], ...] = (
        ("anonymous.global", "global", 120, 1, None, "admit_anonymous"),
        ("kdf.process", "process", None, None, 2, "run_kdf"),
        ("kdf.family", "family", None, None, 1, "run_kdf"),
    )
    for new_id, new_source, new_ceiling, new_window, concurrency, function in new_controls:
        definitions[new_id] = LimiterDefinition(
            new_id,
            new_source,
            new_ceiling,
            new_window,
            concurrency,
            1,
            "closed",
            None,
            None,
            (
                EnforcementRef(
                    f"app.services.cost_admission.{function}",
                    kind="service-call",
                    phase="pre-lookup",
                ),
            ),
        )
    # ZIP build admission — the family lease first, then a process slot.
    for zip_id, zip_source, zip_concurrency in (
        ("zip.family", "family", 1),
        ("zip.process", "process", 2),
    ):
        definitions[zip_id] = LimiterDefinition(
            zip_id,
            cast(KeySource, zip_source),
            None,
            None,
            zip_concurrency,
            1,
            "closed",
            None,
            None,
            (
                EnforcementRef(
                    "app.services.zip_build.zip_build_slot",
                    kind="service-call",
                    phase="post-proof",
                ),
            ),
        )
    definitions["parser.admission"] = LimiterDefinition(
        "parser.admission",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.preview_measurement_import",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.health_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-preview]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.import_measurements",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.health_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-legacy]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.exercise.import_workout_route",
                    "app.services.parser_algorithms.route_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_route_algorithm_admission_evidence[success]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.v1.documents.upload_document",
                    "app.api.documents.upload_document",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[PAT]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_collection",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[collection]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_document",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[upload]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.inbox_filing.file_inbox_item",
                    "app.services.inbound_mail.filing.file_item",
                    "app.services.inbound_mail.filing._prepare",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.preparation_reservation",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[inbox]",
            ),
        ),
    )

    definitions["parser.admission"] = replace(
        definitions["parser.admission"],
        enforcement=tuple(
            ref
            for ref in definitions["parser.admission"].enforcement
            if not ref.call_chain
            or ref.call_chain[0]
            not in ("app.api.documents.extract_document", "app.api.documents.lab_extract_document")
        )
        + (
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.resolve_voice_member_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.parse_voice_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[extract]",
            ),
            EnforcementRef(
                "app.services.parser_client.ParserClient.reserve",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.lab_extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ParserClient.reserve",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[lab-extract]",
            ),
        ),
    )
    definitions["parser.candidates"] = LimiterDefinition(
        "parser.candidates",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        16 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[extract]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.lab_extract_document",
                    "app.services.parser_algorithms.review_candidates_isolated",
                    "app.services.parser_algorithms._candidates",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[lab-extract]",
            ),
        ),
    )

    definitions["parser.voice_member"] = LimiterDefinition(
        "parser.voice_member",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        16 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.resolve_voice_member_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
        ),
    )

    definitions["parser.voice"] = LimiterDefinition(
        "parser.voice",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        16 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.voice.parse_voice_intent",
                    "app.services.parser_algorithms.parse_voice_isolated",
                    "app.services.parser_algorithms._voice",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_candidate_voice_api_admission_evidence[voice]",
            ),
        ),
    )

    definitions["parser.health"] = LimiterDefinition(
        "parser.health",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        25 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.import_measurements",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.parse_health_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-legacy]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.measurement.preview_measurement_import",
                    "app.api.measurement._read_health_import",
                    "app.services.parser_algorithms.parse_health_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_health_algorithm_admission_evidence[success-preview]",
            ),
        ),
    )

    definitions["parser.route"] = LimiterDefinition(
        "parser.route",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        25 * 1024**2,
        16 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.exercise.import_workout_route",
                    "app.services.parser_algorithms.parse_route_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_route_algorithm_admission_evidence[success]",
            ),
        ),
    )

    definitions["parser.preparation"] = LimiterDefinition(
        "parser.preparation",
        "family",
        None,
        None,
        1,
        120.0,
        "closed",
        100 * 1024**2,
        100 * 1024**2,
        (
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.v1.documents.upload_document",
                    "app.api.documents.upload_document",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[PAT]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_collection",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[collection]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.documents.upload_document",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[upload]",
            ),
            EnforcementRef(
                "app.services.parser_client.ClientReservation.execute",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    "app.api.inbox_filing.file_inbox_item",
                    "app.services.inbound_mail.filing.file_item",
                    "app.services.inbound_mail.filing._prepare",
                    "app.services.documents.prepare_upload_isolated",
                    "app.services.parser_client.ClientReservation.execute",
                ),
                regression_node="tests/test_parser_callsites.py::test_api_extraction_admission_evidence[inbox]",
            ),
        ),
    )

    # The remaining image decoders share the parser's family admission and framing.
    for control, chain, node, source_bytes, wall in (
        (
            "parser.image",
            (
                "app.api.nutrition_estimate.upload_meal_photo",
                "app.services.meal_photo.prepare_meal_photo",
                "app.services.image_sanitize.sanitize_image_sandboxed_async",
            ),
            "tests/test_parser_callsites.py::test_api_image_admission_evidence",
            5 * 1024**2,
            30,
        ),
        (
            "parser.dicom",
            (
                "app.api.data.download_archive",
                "app.export.portable.build_portable_archive",
                "app.export.portable._PreparedArchiveFiles.emit",
                "app.export.portable._emit_previews",
                "app.export.dicom_preview.rasterize_dicom_batch_sandboxed",
                "app.export.dicom_preview._render_batch",
            ),
            "tests/test_parser_callsites.py::test_api_dicom_admission_evidence",
            64 * 1024**2,
            120,
        ),
    ):
        reserve = "app.services.parser_client.ParserClient.reserve"
        execute = "app.services.parser_client.ClientReservation.execute"
        definition = definitions["parser.admission"]
        definitions["parser.admission"] = replace(
            definition,
            enforcement=(
                *definition.enforcement,
                EnforcementRef(
                    reserve,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, reserve),
                    regression_node=node,
                ),
            ),
        )
        definitions[control] = LimiterDefinition(
            control,
            "family",
            None,
            None,
            1,
            wall,
            "closed",
            source_bytes,
            16 * 1024**2,
            (
                EnforcementRef(
                    execute,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, execute),
                    regression_node=node,
                ),
            ),
        )

    # Images leaving to a third party are stripped of metadata in the same
    # family-bound broker, after the reading transaction commits (one image per job).
    strip_target = "app.services.image_sanitize.clean_image_for_egress"
    share_action = (
        "app.api.capabilities.document_content",
        "app.api.public.document_content_action",
    )
    strip_bindings = (
        (*share_action, strip_target),
        (*share_action, "app.services.share_link.clean_collection_images", strip_target),
        ("app.api.v1.documents.download_document", strip_target),
        ("app.api.documents.download_document", strip_target),
    )
    strip_nodes = (
        "tests/test_share_exif.py::test_share_link_photo_is_served_without_gps_exif",
        "tests/test_share_exif.py::test_share_link_collection_zip_photos_have_no_gps_exif",
        "tests/test_share_exif.py::test_api_v1_photo_download_has_no_gps_exif",
        "tests/test_share_exif.py::test_the_bytes_a_device_seals_have_no_gps_exif",
    )
    reserve = "app.services.parser_client.ParserClient.reserve"
    execute = "app.services.parser_client.ClientReservation.execute"
    definition = definitions["parser.admission"]
    definitions["parser.admission"] = replace(
        definition,
        enforcement=(
            *definition.enforcement,
            *(
                EnforcementRef(
                    reserve,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, reserve),
                    regression_node=node,
                )
                for chain, node in zip(strip_bindings, strip_nodes, strict=True)
            ),
        ),
    )
    definitions["parser.image_strip"] = LimiterDefinition(
        "parser.image_strip",
        "family",
        None,
        None,
        1,
        60,
        "closed",
        20 * 1024**2,
        15 * 1024**2,
        tuple(
            EnforcementRef(
                execute,
                kind="service-call",
                phase="post-proof",
                call_chain=(*chain, execute),
                regression_node=node,
            )
            for chain, node in zip(strip_bindings, strip_nodes, strict=True)
        ),
    )

    # The shared committed drain can execute parsing from these producers too.
    # Keep its admission separate from their unchanged sealed historical debt.
    for handler, case in (
        ("app.api.members.create_member", "member-create"),
        ("app.api.members.update_member", "member-update"),
        ("app.api.members.create_member_report_link", "report-link"),
        ("app.api.members.upload_member_photo", "photo-put"),
        ("app.api.members.get_member_photo", "photo-get"),
        ("app.api.members.delete_member_photo", "photo-delete"),
        ("app.api.documents.download_document", "document-get"),
        ("app.api.records.create_record", "record-create"),
        ("app.api.records.update_record", "record-update"),
        ("app.api.documents.download_collection", "collection"),
        ("app.api.data.download_archive", "archive"),
        ("app.api.data.request_export", "export"),
    ):
        definition = definitions["parser.admission"]
        definitions["parser.admission"] = replace(
            definition,
            enforcement=(
                *definition.enforcement,
                EnforcementRef(
                    "app.services.parser_client.ParserClient.reserve",
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(
                        handler,
                        "app.tasks.commit_and_run_followups",
                        "app.tasks.run_committed_followups",
                        "app.services.ai_queue.process_next_ai_job",
                        "app.services.ai_queue.run_ai_job",
                        "app.services.documents.parse_document",
                        "app.services.parser_client.extraction_reservation",
                        "app.services.parser_client.ParserClient.reserve",
                    ),
                    regression_node=(
                        f"tests/test_parser_callsites.py::test_postcommit_parser_admission[{case}]"
                    ),
                ),
            ),
        )

    invitation_nodes = {
        "register_and_accept": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[join]"
        ),
        "register_and_graduate": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]"
        ),
        "verify_invitation": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]"
        ),
        "start_accept_invitation": (
            "tests/test_invitation_proof.py::test_pg_invitation_admission[existing]"
        ),
    }
    anonymous = (
        "register_and_accept",
        "register_and_graduate",
        "verify_invitation",
    )

    def invite_ref(
        name: str,
        target: str,
        phase: Literal["pre-lookup", "post-proof", "handler", "middleware"],
        *helpers: str,
    ) -> EnforcementRef:
        module = (
            "auth"
            if name in ("register_and_accept", "register_and_graduate", "verify_invitation")
            else "units"
        )
        return EnforcementRef(
            target,
            kind="service-call",
            phase=phase,
            call_chain=(f"app.api.{module}.{name}", *helpers, target),
            regression_node=invitation_nodes[name],
        )

    invite_controls: tuple[tuple[str, KeySource, int | None, int | None, int | None, str], ...] = (
        (
            "invitation.network",
            "network",
            60,
            60,
            None,
            "app.services.ratelimit.network_rate_limit",
        ),
        (
            "invitation.start",
            "capability",
            3,
            3600,
            None,
            "app.services.ratelimit.invitation_attempt_limit",
        ),
        (
            "invitation.verify",
            "capability",
            10,
            1800,
            None,
            "app.services.ratelimit.invitation_attempt_limit",
        ),
        (
            "invitation.email.start.hour",
            "recipient",
            3,
            3600,
            None,
            "app.services.ratelimit.invitation_email_limit",
        ),
        (
            "invitation.email.start.day",
            "recipient",
            10,
            86400,
            None,
            "app.services.ratelimit.invitation_email_limit",
        ),
        (
            "invitation.email.verify.hour",
            "recipient",
            10,
            3600,
            None,
            "app.services.ratelimit.invitation_email_limit",
        ),
        (
            "invitation.graduation.family",
            "family",
            None,
            None,
            1,
            "app.services.invitation_proof.invitation_graduation_slot",
        ),
        (
            "invitation.graduation.process",
            "process",
            None,
            None,
            2,
            "app.services.invitation_proof.invitation_graduation_slot",
        ),
    )
    for (
        invite_id,
        invite_source,
        invite_ceiling,
        invite_window,
        invite_concurrency,
        target,
    ) in invite_controls:
        names = (
            anonymous
            if invite_id == "invitation.network"
            else (
                ("register_and_accept", "register_and_graduate", "start_accept_invitation")
                if ".start" in invite_id
                else ("verify_invitation",)
                if ".verify" in invite_id
                else ("verify_invitation",)
            )
        )
        invite_refs = tuple(
            invite_ref(
                name,
                target,
                "pre-lookup" if invite_id == "invitation.network" else "post-proof",
                *(
                    ("app.api.auth._start_invite_registration",)
                    if name.startswith("register_and_")
                    else ()
                ),
                *(
                    ("app.services.ratelimit.invitation_attempt_limit",)
                    if ".email." in invite_id
                    else ()
                ),
            )
            for name in names
        )
        definitions[invite_id] = LimiterDefinition(
            invite_id,
            invite_source,
            invite_ceiling,
            invite_window,
            invite_concurrency,
            1,
            "closed",
            None,
            None,
            invite_refs,
        )
    invite_refs = tuple(
        invite_ref(
            name,
            "app.services.cost_admission.admit_anonymous",
            "pre-lookup",
            *(
                ("app.api.auth._start_invite_registration",)
                if name.startswith("register_and_")
                else ()
            ),
        )
        for name in anonymous
    )
    definitions["anonymous.global"] = replace(
        definitions["anonymous.global"],
        enforcement=(*definitions["anonymous.global"].enforcement, *invite_refs),
    )
    for invite_id in ("kdf.process", "kdf.family"):
        definitions[invite_id] = replace(
            definitions[invite_id],
            enforcement=(
                *definitions[invite_id].enforcement,
                invite_ref(
                    "verify_invitation",
                    "app.services.cost_admission.run_kdf",
                    "post-proof",
                    "app.api.auth._invitation_kdf",
                ),
            ),
        )
    pg_node = "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]"
    for invite_id in ("kdf.family", "invitation.graduation.family"):
        definition = definitions[invite_id]
        definitions[invite_id] = replace(
            definition,
            enforcement=tuple(
                replace(ref, regression_node=pg_node)
                if "app.api.auth.verify_invitation" in ref.call_chain
                else ref
                for ref in definition.enforcement
            ),
        )
    # Exact auth call paths; the real-store HTTP regression executes every binding.
    node = "tests/test_auth_admission_routes.py::test_real_redis_route_enforcement"
    routes: tuple[tuple[AuthPurpose, tuple[str, ...]], ...] = (
        ("login", ("app.api.auth.login",)),
        ("factor", ("app.api.auth.twofa_verify",)),
        ("refresh", ("app.api.auth.refresh",)),
        (
            "passkey_begin",
            ("app.api.passkeys.login_begin", "app.services.passkeys.begin_authentication"),
        ),
        (
            "passkey_complete",
            ("app.api.passkeys.login_complete", "app.services.passkeys.complete_authentication"),
        ),
    )

    def auth_binding(
        chain: tuple[str, ...],
        phase: Literal["pre-lookup", "post-proof", "handler", "middleware"] = "pre-lookup",
        regression: str = node,
    ) -> EnforcementRef:
        return EnforcementRef(
            chain[-1],
            kind="service-call",
            phase=phase,
            call_chain=chain,
            regression_node=regression,
        )

    globals_bound = []
    for purpose, entry in routes:
        policy = AUTH_POLICIES[purpose]
        admit_chain = (*entry, "app.services.ratelimit.auth_admit")
        globals_bound.append(
            auth_binding(
                (
                    *admit_chain,
                    "app.services.ratelimit._admit_global",
                    "app.services.cost_admission.admit_anonymous",
                )
            )
        )
        if policy.network:
            definitions[f"auth.{purpose}.network"] = LimiterDefinition(
                f"auth.{purpose}.network",
                "network",
                *policy.network,
                None,
                1,
                "closed",
                None,
                None,
                (auth_binding((*admit_chain, "app.services.ratelimit.network_guess_admit")),),
            )
        continuation = "auth_admit" if purpose == "login" else "auth_account_admit"
        account_chain = (
            *entry,
            f"app.services.ratelimit.{continuation}",
            "app.services.ratelimit._reserve_auth",
        )
        if purpose in ("login", "factor", "refresh", "passkey_complete"):
            definitions[f"auth.{purpose}.account"] = LimiterDefinition(
                f"auth.{purpose}.account",
                "user",
                None,
                None,
                5,
                1,
                "closed",
                None,
                None,
                (
                    auth_binding(
                        account_chain, "pre-lookup" if purpose == "login" else "post-proof"
                    ),
                ),
            )
        for dimension in ("user", "session"):
            budget: tuple[int, int] | None = getattr(policy, dimension)
            if budget:
                definitions[f"auth.{purpose}.{dimension}"] = LimiterDefinition(
                    f"auth.{purpose}.{dimension}",
                    "user" if dimension == "user" else "capability",
                    *budget,
                    None,
                    1,
                    "closed",
                    None,
                    None,
                    (auth_binding(account_chain, "post-proof"),),
                )
    definitions["anonymous.global"] = replace(
        definitions["anonymous.global"],
        enforcement=tuple(globals_bound),
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *(
                ref
                for ref in definitions["kdf.process"].enforcement
                if ref.call_chain and ref.call_chain[0] == "app.api.auth.verify_invitation"
            ),
            auth_binding(("app.api.auth.login", "app.services.cost_admission.run_kdf"), "handler"),
        ),
    )
    definitions["auth.factor.ceremony"] = LimiterDefinition(
        "auth.factor.ceremony",
        "ceremony",
        5,
        300,
        5,
        1,
        "closed",
        None,
        None,
        (
            auth_binding(
                (
                    "app.api.auth.twofa_verify",
                    "app.services.ratelimit.auth_account_admit",
                    "app.services.ratelimit._reserve_auth",
                ),
                "post-proof",
            ),
        ),
    )
    for id, source, maximum, entry in (
        (
            "auth.passkey.live.global",
            "global",
            120,
            ("app.api.passkeys.login_begin", "app.services.passkeys.begin_authentication"),
        ),
        (
            "auth.passkey.live.network",
            "network",
            10,
            ("app.api.passkeys.login_begin", "app.services.passkeys.begin_authentication"),
        ),
        (
            "auth.passkey.verifier",
            "ceremony",
            1,
            ("app.api.passkeys.login_complete", "app.services.passkeys.complete_authentication"),
        ),
    ):
        definitions[id] = LimiterDefinition(
            id,
            source,
            None,
            None,
            maximum,
            1,
            "closed",
            None,
            None,
            (auth_binding((*entry, "app.services.passkeys._authentication_state")),),
        )
    definitions["auth.work.process"] = LimiterDefinition(
        "auth.work.process",
        "process",
        None,
        None,
        2,
        1,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.ratelimit.auth_work_slot",
                kind="service-call",
                regression_node="tests/test_auth_admission.py::test_work_slot_refuses_without_queueing",
            ),
        ),
    )
    # Exact handler → shared admission paths, executed by the
    # strict real-store regression for each operation (never inferred from registration).
    mutation_node = "tests/test_auth_admission_mutations.py::test_real_redis_mutation_enforcement"
    public_node = "tests/test_auth_admission_routes.py::test_real_redis_signup_reset_enforcement"
    authenticated: tuple[tuple[AuthPurpose, str, bool], ...] = (
        ("factor_setup", "app.api.auth.twofa_setup", True),
        ("factor_change", "app.api.auth.twofa_enable", True),
        ("factor_change", "app.api.auth.twofa_disable", True),
        ("passkey_enroll", "app.api.passkeys.register_begin", True),
        ("passkey_enroll", "app.api.passkeys.register_complete", False),
        ("passkey_enroll", "app.api.passkeys.delete_passkey", True),
        ("pat_mint", "app.api.developer.create_api_token", True),
        ("credential_change", "app.api.auth.change_password", True),
        ("credential_change", "app.api.auth.change_email", True),
        # Cancelling a reset hold re-proves the password or a passkey.
        ("credential_change", "app.api.auth.cancel_reset_hold", True),
        ("account_close", "app.api.auth.close_account", True),
        ("family_leave", "app.api.erasure.leave_family", True),
        ("family_erase", "app.api.family_erase.erase", True),
        # Erasing one person re-authenticates like a family erase.
        ("family_erase", "app.api.members.delete_member", True),
        # Claiming a restored family erases the claimant's own, re-authenticated the same way.
        ("family_erase", "app.api.units.finish_family_claim", True),
        ("recovery_reissue", "app.api.units.reissue_unit_recovery_phrase", True),
        # The family's keys change together with its recovery phrase.
        ("recovery_reissue", "app.api.family_key_change.request_family_key_change", True),
        ("security_read", "app.api.passkeys.list_passkeys", False),
        ("security_read", "app.api.users.security_activity", False),
    )
    public: tuple[tuple[AuthPurpose, str], ...] = (
        ("register", "app.api.auth.register"),
        ("register_accept", "app.api.auth.register_and_accept"),
        ("register_graduate", "app.api.auth.register_and_graduate"),
        ("invitation_verify", "app.api.auth.verify_invitation"),
        ("email_verify", "app.api.units.start_accept_invitation"),
        ("signup_confirm", "app.api.auth_email.verify_signup"),
        ("signup_resend", "app.api.auth_email.resend_signup"),
        ("email_verify", "app.api.auth_email.start_email_verify"),
        ("email_resend", "app.api.auth_email.resend_email_code"),
        ("email_confirm", "app.api.auth_email.confirm_email"),
        ("request_reset", "app.api.auth.request_password_reset"),
        ("recover", "app.api.auth.recover_account"),
        ("demo", "app.api.auth.demo_session"),
        ("country_availability", "app.api.auth.country_availability_check"),
        ("security_read", "app.api.auth.twofa_status"),
    )
    added: dict[str, list[EnforcementRef]] = {}

    def bind_control(id: str, chain: tuple[str, ...], regression: str) -> None:
        added.setdefault(id, []).append(
            EnforcementRef(
                chain[-1],
                kind="service-call",
                phase="handler"
                if id in {"kdf.process", "kdf.family", "auth.work.process", "bulk.passkey.state"}
                else "post-proof"
                if "app.api.auth.admit_authenticated" in chain
                or id.endswith((".user", ".session"))
                or (
                    id.endswith(".recipient")
                    and chain[0]
                    in {"app.api.auth.register_and_accept", "app.api.auth.register_and_graduate"}
                )
                else "pre-lookup",
                call_chain=chain,
                regression_node=regression,
            )
        )

    def purpose_bindings(purpose: AuthPurpose, prefix: tuple[str, ...], regression: str) -> None:
        policy = AUTH_POLICIES[purpose]
        chain = (*prefix, "app.services.ratelimit.auth_admit")
        if policy.anonymous:
            bind_control(
                "anonymous.global",
                (
                    *chain,
                    "app.services.ratelimit._admit_global",
                    "app.services.cost_admission.admit_anonymous",
                ),
                regression,
            )
        if policy.network:
            id = f"auth.{purpose}.network"
            definitions[id] = LimiterDefinition(
                id, "network", *policy.network, None, 1, "closed", None, None, ()
            )
            bind_control(id, (*chain, "app.services.ratelimit.network_guess_admit"), regression)
        for dim in ("account", "user", "session"):
            budget = getattr(policy, dim, None)
            if dim == "account" and not policy.failures:
                continue
            if dim != "account" and budget is None:
                continue
            id = f"auth.{purpose}.{dim}"
            definitions[id] = LimiterDefinition(
                id,
                "capability" if dim == "session" else "user",
                budget[0] if budget else None,
                budget[1] if budget else None,
                None if budget else 5,
                1,
                "closed",
                None,
                None,
                (),
            )
            bind_control(id, (*chain, "app.services.ratelimit._reserve_auth"), regression)

    owner_node = "tests/test_auth_owner_lane.py::test_real_redis_owner_route_enforcement"
    added.setdefault("anonymous.global", []).append(
        EnforcementRef(
            "app.services.cost_admission.admit_anonymous",
            kind="service-call",
            phase="post-proof",
            call_chain=(
                "app.api.passkeys.register_complete",
                "app.services.passkeys.complete_registration",
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            regression_node=(
                "tests/test_auth_owner_enrollment.py::"
                "test_real_redis_owner_enrollment_continuation[False]"
            ),
        )
    )
    purpose_bindings(
        "signin_request",
        ("app.api.auth.signin_link_request", "app.api.auth.admit_request"),
        owner_node,
    )
    exchange_chain = (
        "app.api.auth.signin_link_exchange",
        "app.services.auth_links.exchange_signin_link",
    )
    bind_control(
        "anonymous.global",
        (
            *exchange_chain,
            "app.services.ratelimit._admit_global",
            "app.services.cost_admission.admit_anonymous",
        ),
        owner_node,
    )
    owner_policy = AUTH_POLICIES["owner_exchange"]
    definitions["auth.owner_exchange.network"] = LimiterDefinition(
        "auth.owner_exchange.network",
        "network",
        *owner_policy.network,
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    bind_control(
        "auth.owner_exchange.network",
        (*exchange_chain, "app.services.ratelimit.network_guess_admit"),
        owner_node,
    )
    for dimension, budget in (("network", owner_policy.network), ("user", owner_policy.user)):
        id = f"auth.owner_exchange.protected_{dimension}"
        definitions[id] = LimiterDefinition(
            id, dimension, *budget, None, 1, "closed", None, None, ()
        )
        for chain in (exchange_chain, ("app.api.auth.request_password_reset",)):
            added.setdefault(id, []).append(
                EnforcementRef(
                    "app.services.auth_links.protected_admit",
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(*chain, "app.services.auth_links.protected_admit"),
                    regression_node=owner_node,
                )
            )

    bulk_node = "tests/test_recent_auth_admission.py::test_real_redis_bulk_proof_enforcement"
    definitions["bulk.passkey.state"] = LimiterDefinition(
        "bulk.passkey.state", "ceremony", 1, 300, None, _REDIS_TIMEOUT_S, "closed", None, None, ()
    )
    for dimension in ("session", "user"):
        password_node = f"{bulk_node}[password-{dimension}]"
        passkey_node = f"{bulk_node}[passkey-{dimension}]"
        begin_node = f"{bulk_node}[begin-{dimension}]"
        purpose_bindings(
            "bulk_step_up",
            (
                "app.api.auth.step_up",
                "app.api.auth.prepare_reauth",
                "app.api.auth.admit_authenticated",
            ),
            password_node,
        )
        purpose_bindings(
            "bulk_step_up",
            ("app.api.auth.step_up", "app.api.auth.admit_authenticated"),
            passkey_node,
        )
        purpose_bindings(
            "bulk_passkey_begin",
            ("app.api.auth.step_up_passkey_begin", "app.api.auth.admit_authenticated"),
            begin_node,
        )
        for id in ("kdf.process", "kdf.family"):
            bind_control(
                id,
                (
                    "app.api.auth.step_up",
                    "app.api.auth.prepare_reauth",
                    "app.api.auth.verify_reauth",
                    "app.security.passwords.verify_password_async",
                    "app.services.cost_admission.run_kdf",
                ),
                password_node,
            )
        bind_control(
            "bulk.passkey.state",
            ("app.api.auth.step_up_passkey_begin", "app.services.passkeys.begin_step_up"),
            begin_node,
        )
        bind_control(
            "bulk.passkey.state",
            ("app.api.auth.step_up", "app.services.passkeys.verify_step_up"),
            passkey_node,
        )
        bind_control(
            "auth.work.process",
            (
                "app.api.auth.step_up",
                "app.services.passkeys.verify_step_up",
                "app.services.ratelimit.auth_work_slot",
            ),
            passkey_node,
        )

    for purpose, handler, proof in authenticated:
        prefix = (
            (handler, "app.api.auth.prepare_mutation_reauthentication")
            if handler == "app.api.auth.close_account"
            else (handler, "app.api.auth.prepare_reauth")
            if proof
            else (handler, "app.services.passkeys.complete_registration")
            if handler == "app.api.passkeys.register_complete"
            else (handler,)
        )
        purpose_bindings(purpose, (*prefix, "app.api.auth.admit_authenticated"), mutation_node)
        if proof:
            chain = (
                *prefix,
                "app.api.auth.verify_reauth",
                "app.security.passwords.verify_password_async",
                "app.services.cost_admission.run_kdf",
            )
            if handler != "app.api.auth.twofa_disable":
                bind_control("kdf.process", chain, mutation_node)
            else:
                bind_control(
                    "kdf.process",
                    chain,
                    "tests/test_auth_owner_lane.py::test_real_redis_owner_factor_disable",
                )
            if purpose in (
                "pat_mint",
                "account_close",
                "family_leave",
                "family_erase",
                "recovery_reissue",
            ):
                bind_control("kdf.family", chain, mutation_node)
    # A route whose password is proved by its own OPAQUE ceremony proves the enrolled second
    # factor first, under its own credential-change admission.
    tno_node = "tests/test_tno_opaque_auth.py::test_tno_route_admission_enforcement"
    for handler in (
        "app.api.opaque_auth.configure_strict_tno",
        "app.api.opaque_auth.opaque_change_password_finish",
    ):
        purpose_bindings(
            "credential_change",
            (handler, "app.api.auth.check_second_factor", "app.api.auth.admit_authenticated"),
            tno_node,
        )
    for purpose, handler in public:
        prefix = (
            (handler, "app.api.auth._start_invite_registration")
            if purpose in ("register_accept", "register_graduate")
            else (handler,)
        )
        regression = (
            "tests/test_auth_admission_tip_merge.py::test_real_redis_tip_invitation_admission"
            if purpose in ("register_accept", "register_graduate", "invitation_verify")
            or handler.startswith("app.api.units.")
            and "accept_invitation" in handler
            else public_node
        )
        purpose_bindings(purpose, (*prefix, "app.api.auth.admit_request"), regression)
        policy = AUTH_POLICIES[purpose]
        if policy.recipient:
            id = f"auth.{purpose}.recipient"
            definitions[id] = LimiterDefinition(
                id, "recipient", *policy.recipient, None, 1, "closed", None, None, ()
            )
            middle = (
                ()
                if purpose in ("register_accept", "register_graduate", "email_resend")
                else ("app.api.auth.admit_request",)
            )
            bind_control(
                id,
                (*prefix, *middle, "app.services.ratelimit.auth_recipient_admit"),
                public_node if purpose in ("register_accept", "register_graduate") else regression,
            )
    # The invitation preview's only route is /capabilities/invite/preview (bound in
    # _capability_bindings).
    lookup_network = cast(tuple[int, int], AUTH_POLICIES["invitation_lookup"].network)
    definitions["auth.invitation_lookup.network"] = LimiterDefinition(
        "auth.invitation_lookup.network",
        "network",
        *lookup_network,
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    purpose_bindings(
        "recovery_acknowledge",
        ("app.api.auth.twofa_recovery_acknowledge", "app.api.auth.admit_request"),
        "tests/test_recovery_acknowledgement_policy.py::test_real_redis_acknowledgement_enforcement",
    )
    rescue_entry = ("app.api.auth.rescue_account", "app.services.account_rescue.redeem_rescue_link")
    purpose_bindings("rescue", (*rescue_entry, "app.services.account_rescue._admit"), public_node)
    bind_control(
        "kdf.process",
        (
            *rescue_entry,
            "app.security.passwords.hash_password_async",
            "app.services.cost_admission.run_kdf",
        ),
        public_node,
    )
    # A reset proof is checked under global admission; only unproven probes spend the
    # ordinary network ceiling. No state is kept per random token.
    reset_network = cast(tuple[int, int], AUTH_POLICIES["reset_password"].network)
    definitions["auth.reset_password.network"] = LimiterDefinition(
        "auth.reset_password.network",
        "network",
        *reset_network,
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    for handler, wrapper in (
        ("app.api.auth.register", "hash_password_async"),
        ("app.api.auth.recover_account", "hash_password_async"),
    ):
        chain = (
            handler,
            f"app.security.passwords.{wrapper}",
            "app.services.cost_admission.run_kdf",
        )
        bind_control("kdf.process", chain, public_node)
        if handler.endswith(("register_and_accept", "register_and_graduate", "recover_account")):
            bind_control("kdf.family", chain, public_node)
    definitions["auth.enrollment.user"] = LimiterDefinition(
        "auth.enrollment.user", "user", 5, 3600, None, 1, "closed", None, None, ()
    )
    for chain in (
        (
            "app.api.auth.twofa_setup",
            "app.api.auth.prepare_reauth",
            "app.api.auth.verify_reauth",
            "app.services.ratelimit.auth_enrollment_start",
        ),
        (
            "app.api.passkeys.register_begin",
            "app.api.auth.prepare_reauth",
            "app.api.auth.verify_reauth",
            "app.services.ratelimit.auth_enrollment_start",
        ),
    ):
        bind_control("auth.enrollment.user", chain, mutation_node)
    purpose_bindings(
        "claim_grant",
        (
            "app.api.units.create_claim_grant",
            "app.api.auth.prepare_mutation_reauthentication",
            "app.api.auth.admit_authenticated",
        ),
        "tests/test_claim_grants.py::test_grant_budget_is_closed_and_precedes_effects[mint]",
    )
    for id, refs in added.items():
        prior = (
            definitions[id].enforcement
            if id in ("anonymous.global", "kdf.process", "kdf.family")
            else ()
        )
        definitions[id] = replace(definitions[id], enforcement=(*prior, *refs))
    for handler in (
        ("app.api.auth_email.verify_signup",),
        (
            "app.api.capabilities.verify_email_confirm",
            "app.api.auth_email.verify_email_link_action",
        ),
    ):
        for work in (
            ("app.security.passwords.verify_password_async",),
            ("app.security.recovery.prepare_recovery_wrap", "app.security.recovery._prepare_async"),
        ):
            bind_control(
                "kdf.process",
                (
                    *handler,
                    "app.api.auth_email._prepare_signup",
                    *work,
                    "app.services.cost_admission.run_kdf",
                ),
                public_node,
            )
    bind_control(
        "auth.work.process",
        (
            "app.api.passkeys.register_complete",
            "app.services.passkeys.complete_registration",
            "app.services.ratelimit.auth_work_slot",
        ),
        mutation_node,
    )
    for handler, node in (
        (
            "app.api.auth.verify_invitation",
            "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]",
        ),
        ("app.api.erasure.leave_family", mutation_node),
    ):
        bind_control(
            "auth.work.process",
            (
                handler,
                "app.services.moveout.prepare_move_out",
                "app.services.ratelimit.auth_work_slot",
            ),
            node,
        )
    for id in ("kdf.process", "auth.work.process"):
        # Merge the additional parser/signup bindings without duplicating the prior ones.
        extra_refs = tuple(
            ref for ref in added.get(id, ()) if ref not in definitions[id].enforcement
        )
        definitions[id] = replace(
            definitions[id], enforcement=(*definitions[id].enforcement, *extra_refs)
        )
    # The password step's passkey check spends the bounds of the two
    # routes it twins, and the same ledger and jti as a TOTP code.
    factor_node = "tests/test_passkey_factor.py::test_real_redis_passkey_factor_enforcement"
    factor_begin = ("app.api.auth.passkey_factor_begin", "app.api.auth.admit_request")
    factor_complete = "app.api.auth.passkey_factor_complete"
    for id, chain, phase in (
        (
            "anonymous.global",
            (
                *factor_begin,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        ),
        (
            "auth.passkey_begin.network",
            (
                *factor_begin,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit.network_guess_admit",
            ),
            "pre-lookup",
        ),
        (
            "anonymous.global",
            (
                factor_complete,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        ),
        (
            "auth.factor.network",
            (
                factor_complete,
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit.network_guess_admit",
            ),
            "pre-lookup",
        ),
        (
            "auth.factor.account",
            (
                factor_complete,
                "app.services.ratelimit.auth_account_admit",
                "app.services.ratelimit._reserve_auth",
            ),
            "post-proof",
        ),
        (
            "auth.factor.ceremony",
            (
                factor_complete,
                "app.services.ratelimit.auth_account_admit",
                "app.services.ratelimit._reserve_auth",
            ),
            "post-proof",
        ),
        (
            "auth.work.process",
            (
                factor_complete,
                "app.services.passkeys.verify_factor",
                "app.services.ratelimit.auth_work_slot",
            ),
            "handler",
        ),
    ):
        definitions[id] = replace(
            definitions[id],
            enforcement=(*definitions[id].enforcement, auth_binding(chain, phase, factor_node)),
        )
    cooldown_refs = []
    for handler, cooldown_prefix, node in (
        ("app.api.auth.register", (), public_node),
        ("app.api.auth_email.resend_signup", (), public_node),
        ("app.api.auth_email.start_email_verify", (), public_node),
        ("app.api.auth_email.resend_email_code", (), public_node),
        (
            "app.api.auth.change_email",
            ("app.api.auth.prepare_reauth", "app.api.auth.verify_reauth"),
            mutation_node,
        ),
    ):
        chain = (
            handler,
            *cooldown_prefix,
            "app.api.auth.reserve_auth_email",
            "app.services.ratelimit.auth_mail_cooldown",
        )
        cooldown_refs.append(
            EnforcementRef(
                chain[-1],
                kind="service-call",
                phase="pre-lookup",
                call_chain=chain,
                regression_node=node,
            )
        )
    definitions["auth.verification.cooldown"] = LimiterDefinition(
        "auth.verification.cooldown",
        "recipient",
        1,
        60,
        None,
        1,
        "closed",
        None,
        None,
        tuple(cooldown_refs),
    )
    # E1 prepares recovery material before crypto/credential locks. Registry paths
    # follow the actual preparation core rather than the retired unwrap-then-KDF path.
    nested = [
        (
            ("app.api.auth.change_password", "app.security.passwords.hash_password_async"),
            mutation_node,
        ),
        (
            (
                "app.api.auth.recover_account",
                "app.security.recovery.unwrap_dek_async",
                "app.security.recovery.prepare_recovery_unwrap",
                "app.security.recovery._prepare_async",
            ),
            public_node,
        ),
        (
            (
                "app.api.auth.recover_account",
                "app.api.auth._burn_recovery_kdf",
                "app.security.recovery.unwrap_dek_async",
                "app.security.recovery.prepare_recovery_unwrap",
                "app.security.recovery._prepare_async",
            ),
            public_node,
        ),
    ]
    prepare_wrap = (
        "app.security.recovery.prepare_recovery_wrap",
        "app.security.recovery._prepare_async",
    )
    for prefix, regression in (
        (
            (
                "app.api.auth.register",
                "app.api.auth._create_account",
                "app.security.boundary.prepared_recovery_wrap",
            ),
            public_node,
        ),
        (
            (
                "app.api.auth_email.verify_signup",
                "app.api.auth_email._complete_signup",
                "app.api.auth._create_account",
                "app.security.boundary.prepared_recovery_wrap",
            ),
            public_node,
        ),
        (
            (
                "app.api.capabilities.verify_email_confirm",
                "app.api.auth_email.verify_email_link_action",
                "app.api.auth_email._complete_signup",
                "app.api.auth._create_account",
                "app.security.boundary.prepared_recovery_wrap",
            ),
            CAPABILITY_NODE,
        ),
        (("app.api.units.reissue_unit_recovery_phrase",), mutation_node),
        (("app.api.erasure.leave_family", "app.services.moveout.prepare_move_out"), mutation_node),
        (
            ("app.api.family_erase.erase", "app.services.erasure.preparation.prepare_erasure"),
            mutation_node,
        ),
        (
            (
                "app.api.units.finish_family_claim",
                "app.services.erasure.preparation.prepare_erasure",
            ),
            mutation_node,
        ),
        (
            ("app.api.erasure.leave_family", "app.services.erasure.preparation.prepare_erasure"),
            mutation_node,
        ),
    ):
        nested.append(((*prefix, *prepare_wrap), regression))
    for prefix, regression in nested:
        chain = (*prefix, "app.services.cost_admission.run_kdf")
        bind_control("kdf.process", chain, regression)
        if prefix[0] in (
            "app.api.auth.recover_account",
            "app.api.units.reissue_unit_recovery_phrase",
        ):
            bind_control("kdf.family", chain, regression)
    # Every adopted mint hasher, public verifier and archive passphrase
    # derive runs in the shared lane — two per process, one per known family.
    mint_node = "tests/test_mint_kdf.py::test_every_mint_hasher_is_admitted_off_loop[{}]"
    share = "app.services.share_link."
    share_hash = (
        f"{share}hash_share_password_async",
        "app.security.passwords.hash_password_async",
        "app.services.cost_admission.run_kdf",
    )
    prepared = (f"{share}preflight_then_prepare", f"{share}prepare_share_password", *share_hash)
    archive_key = (
        "app.export.archive_crypto.prepare_archive_key",
        "app.services.cost_admission.run_kdf",
    )
    for chain, entry in (
        (("app.api.documents.create_share_link", *prepared), "document"),
        (("app.api.documents.create_collection_share_link", *prepared), "collection"),
        (("app.api.members.create_member_report_link", *prepared), "report"),
        (("app.api.intake.create_intake_link", *prepared), "intake"),
        (("app.api.reports.create_report_schedule", *share_hash), "schedule_create"),
        (("app.api.reports.replace_report_schedule_password", *share_hash), "schedule_password"),
        (
            ("app.api.data.download_archive", "app.api.data._archive_key", *archive_key),
            "archive_wrap",
        ),
        (
            ("app.api.data.import_archive", "app.api.data._unwrap_admitted", *archive_key),
            "archive_unwrap",
        ),
    ):
        bind_control("kdf.process", chain, mint_node.format(entry))
        bind_control("kdf.family", chain, mint_node.format(entry))
    # ZIP build admission at every builder entrance (the family lease, then
    # a process slot). Streaming a finished artifact holds neither.
    entrance = ("app.services.zip_build.build_entrance", "app.services.zip_build.zip_build_slot")
    zip_refs = tuple(
        EnforcementRef(
            chain[-1],
            kind="service-call",
            phase="handler",
            call_chain=chain,
            regression_node=node,
        )
        for chain, node in (
            (
                (
                    "app.api.data.download_backup",
                    "app.backup.archive.create_backup_archive",
                    *entrance,
                ),
                "tests/test_zip_build.py::"
                "test_every_builder_writes_its_zip_members_on_the_zip_workers[backup]",
            ),
            (
                ("app.api.data.download_archive", "app.services.zip_build.zip_build_slot"),
                "tests/test_zip_build.py::"
                "test_every_builder_writes_its_zip_members_on_the_zip_workers[archive]",
            ),
            (
                ("app.api.documents.download_collection", f"{share}zip_documents", *entrance),
                "tests/test_collections.py::test_download_collection_as_zip",
            ),
            (
                (
                    "app.api.capabilities.document_content",
                    "app.api.public.document_content_action",
                    f"{share}read_collection_through_link",
                    f"{share}zip_documents",
                    *entrance,
                ),
                # PostgreSQL-backed (lease_client): the family lease is PG-only, and the
                # The hostile-label corpus holds a NUL that PostgreSQL text cannot store.
                "tests/test_collections.py::"
                "test_shared_collection_zip_admits_through_the_family_lease",
            ),
        )
    )
    for zip_id in ("zip.family", "zip.process"):
        definitions[zip_id] = replace(definitions[zip_id], enforcement=zip_refs)
    definitions["kdf.family"] = replace(
        definitions["kdf.family"],
        enforcement=tuple(
            dict.fromkeys((*definitions["kdf.family"].enforcement, *added["kdf.family"]))
        ),
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=tuple(
            dict.fromkeys((*definitions["kdf.process"].enforcement, *added["kdf.process"]))
        ),
    )
    definitions["auth.work.process"] = replace(
        definitions["auth.work.process"],
        enforcement=tuple(
            ref for ref in definitions["auth.work.process"].enforcement if ref.call_chain
        )
        + (
            auth_binding(
                (
                    "app.api.passkeys.login_complete",
                    "app.services.passkeys.complete_authentication",
                    "app.services.ratelimit.auth_work_slot",
                ),
                "post-proof",
            ),
        ),
    )
    definitions["auth.work.family"] = LimiterDefinition(
        "auth.work.family",
        "family",
        None,
        None,
        1,
        1,
        "closed",
        None,
        None,
        tuple(
            EnforcementRef(
                "app.services.ratelimit.auth_work_slot",
                kind="service-call",
                phase="post-proof",
                call_chain=(
                    handler,
                    "app.services.moveout.prepare_move_out",
                    "app.services.ratelimit.auth_work_slot",
                ),
                regression_node=regression,
            )
            for handler, regression in (
                (
                    "app.api.auth.verify_invitation",
                    "tests/test_invitation_proof.py::test_pg_invitation_admission[graduation]",
                ),
                ("app.api.erasure.leave_family", mutation_node),
            )
        ),
    )
    # Retired auth counters remain only in the sealed historical debt, never as live policy.
    for id in (
        "auth.register.account",
        "auth.signin_method.user",
        "auth.change_email.user",
        "auth.reset.network",
        "auth.reset.account",
        "auth.recover.account",
        "auth.verify.network",
        "auth.verify.account",
        "auth.resend.account",
        "auth.email_link.network",
        "auth.email_confirm.user",
        "developer.mint",
        "family.erase",
        "recovery.reissue",
        "invitations.lookup",
        "auth.reauth_failure",
        "auth.factor_failure",
    ):
        definitions.pop(id, None)
    browser_operations = (
        ("user", "context", "app.api.browser_sessions.patient_browser_context", "_context"),
        ("admin", "context", "app.api.browser_sessions.admin_browser_context", "_context"),
        ("user", "begin", "app.api.browser_sessions.patient_browser_context", "_context"),
        ("admin", "begin", "app.api.browser_sessions.admin_browser_context", "_context"),
        ("user", "refresh", "app.api.auth.refresh", "browser_refresh"),
        ("admin", "refresh", "app.api.admin_auth.admin_refresh", "browser_refresh"),
        ("user", "logout", "app.api.auth.logout", "browser_logout"),
        ("admin", "logout", "app.api.browser_sessions.admin_browser_logout", "browser_logout"),
    )
    for realm in ("user", "admin"):
        refs = []
        globals = []
        for selected, operation, endpoint, helper in browser_operations:
            if selected != realm:
                continue
            chain = (
                endpoint,
                *((f"app.api.browser_sessions.{helper}",) if helper else ()),
                "app.services.ratelimit.browser_auth_admission",
            )
            node = (
                f"tests/test_browser_route_policy.py::test_browser_admission[{realm}-{operation}]"
            )
            refs.append(
                EnforcementRef(
                    "app.services.ratelimit.browser_auth_admission",
                    kind="service-call",
                    phase="pre-lookup",
                    call_chain=chain,
                    regression_node=node,
                )
            )
            globals.append(
                EnforcementRef(
                    "app.services.cost_admission.admit_anonymous",
                    kind="service-call",
                    phase="pre-lookup",
                    call_chain=(*chain, "app.services.cost_admission.admit_anonymous"),
                    regression_node=node,
                )
            )
        definitions[f"browser.{realm}.network"] = LimiterDefinition(
            f"browser.{realm}.network",
            "network",
            60,
            60,
            None,
            1,
            "closed",
            None,
            None,
            tuple(refs),
        )
        definitions["anonymous.global"] = replace(
            definitions["anonymous.global"],
            enforcement=(*definitions["anonymous.global"].enforcement, *globals),
        )
    for connection_purpose, policies in CONNECTION_POLICIES.items():
        handler = {
            "read": "get_connection_code",
            "mint": "create_connection_code",
            "revoke": "delete_connection_code",
            "resolve": "request_connection",
            "notify": "request_connection",
        }[connection_purpose]
        for id, source, cap, window in policies:
            definitions[id] = LimiterDefinition(
                id,
                source,
                cap,
                window,
                None,
                1,
                "closed",
                None,
                None,
                (
                    EnforcementRef(
                        "app.services.ratelimit.connection_admit",
                        arguments=(("purpose", connection_purpose),),
                        kind="service-call",
                        phase="handler",
                        call_chain=(
                            f"app.api.connections.{handler}",
                            "app.services.ratelimit.connection_admit",
                        ),
                        regression_node="tests/test_connection_codes.py::test_real_redis_connection_route_enforcement",
                    ),
                ),
            )
    grant_refs = tuple(
        EnforcementRef(
            "app.services.ratelimit.claim_mutation_limit",
            kind="service-call",
            phase="handler",
            call_chain=(f"app.api.units.{name}", "app.services.ratelimit.claim_mutation_limit"),
            regression_node=f"tests/test_claim_grants.py::test_grant_budget_is_closed_and_precedes_effects[{operation}]",
        )
        for name, operation in (("create_claim_grant", "mint"), ("revoke_claim_grants", "revoke"))
    )
    definitions["claim.mutation"] = LimiterDefinition(
        "claim.mutation", "user", 30, 60, None, 1, "closed", None, None, grant_refs
    )
    # The combined record → linked documents/collections read, per path family.
    definitions["record-links.family"] = LimiterDefinition(
        "record-links.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_record_document_links",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.documents.record_document_links",
                    "app.services.cost_admission.admit_record_document_links",
                ),
                regression_node="tests/test_record_document_links_pg.py::test_record_document_links_admission",
            ),
        ),
    )
    # The newest reading per series, one decrypt each: the home tiles' headline read.
    definitions["measurements.latest.family"] = LimiterDefinition(
        "measurements.latest.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_latest_measurements",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.measurement.get_latest_measurements",
                    "app.services.cost_admission.admit_latest_measurements",
                ),
                regression_node=(
                    "tests/test_measurements_latest_family_route.py"
                    "::test_latest_measurements_admission"
                ),
            ),
        ),
    )
    # A person's series with a few readings each: the Measurements and person pages.
    definitions["measurements.index.family"] = LimiterDefinition(
        "measurements.index.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_measurement_index",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.measurement.get_measurement_index",
                    "app.services.cost_admission.admit_measurement_index",
                ),
                regression_node=(
                    "tests/test_measurement_index.py::test_measurement_index_admission"
                ),
            ),
        ),
    )
    # A finished export's download decrypts the sealed artifact.
    definitions["export.download.family"] = LimiterDefinition(
        "export.download.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_export_download",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.data.download_export",
                    "app.services.cost_admission.admit_export_download",
                ),
                regression_node=(
                    "tests/test_export_jobs_encrypted.py::test_export_download_admission"
                ),
            ),
        ),
    )
    # Medication supply: the stock history read, a refill/count and an entry removal share one
    # closed per-family budget, charged before the item lookup or any decrypt.
    definitions["supply.stock.family"] = LimiterDefinition(
        "supply.stock.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        tuple(
            EnforcementRef(
                "app.services.cost_admission.admit_supply_stock",
                kind="service-call",
                phase="handler",
                call_chain=(
                    f"app.api.supplement.{handler}",
                    "app.services.cost_admission.admit_supply_stock",
                ),
                regression_node="tests/test_supply_api.py::test_supply_stock_admission",
            )
            for handler in ("list_supply_stock", "record_supply_stock", "delete_supply_stock")
        ),
    )
    # An author's journal words saved in their other form, one bounded batch at a time.
    definitions["journal.words.family"] = LimiterDefinition(
        "journal.words.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_journal_words",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.journal.save_journal_words",
                    "app.services.cost_admission.admit_journal_words",
                ),
                regression_node="tests/test_tno_shared_journal.py::test_journal_words_admission",
            ),
        ),
    )
    # One closed per-family budget for every reviewed report assembly.
    from app.services.cost_admission import REPORT_WORK_FAMILY_LIMIT

    definitions["report.work.family"] = LimiterDefinition(
        "report.work.family",
        "family",
        REPORT_WORK_FAMILY_LIMIT,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        tuple(
            EnforcementRef(
                "app.services.cost_admission.admit_report_work",
                kind="service-call",
                phase="handler",
                call_chain=(*chain, "app.services.cost_admission.admit_report_work"),
                regression_node=f"tests/test_report_review_pg.py::{node}",
            )
            for chain, node in (
                (("app.api.reports.create_report_preview",), "test_report_work_admission"),
                (
                    ("app.api.members.create_member_report_link",),
                    "test_report_work_admission_follows_authority",
                ),
                (
                    ("app.api.reports.create_report_template", "app.api.reports._admit_review"),
                    "test_report_work_admission_follows_authority",
                ),
                (
                    ("app.api.reports.update_report_template", "app.api.reports._admit_review"),
                    "test_report_work_admission_follows_authority",
                ),
            )
        ),
    )
    # Making a graduation link unseals the entries that wait for the family's keys.
    from app.services.cost_admission import GRADUATION_INVITE_FAMILY_LIMIT

    definitions["graduation.invite.family"] = LimiterDefinition(
        "graduation.invite.family",
        "family",
        GRADUATION_INVITE_FAMILY_LIMIT,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_graduation_invite",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.units.invite_member_to_graduate",
                    "app.services.cost_admission.admit_graduation_invite",
                ),
                regression_node=(
                    "tests/test_graduation_waiting_entries_pg.py::test_graduation_invite_admission"
                ),
            ),
        ),
    )
    # One questionnaire's answers (one decrypt) per authorised detail read.
    definitions["intake.detail.family"] = LimiterDefinition(
        "intake.detail.family",
        "family",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.services.cost_admission.admit_intake_detail",
                kind="service-call",
                phase="handler",
                call_chain=(
                    "app.api.intake.get_submission",
                    "app.services.cost_admission.admit_intake_detail",
                ),
                regression_node=("tests/test_intake_admission_pg.py::test_intake_detail_admission"),
            ),
        ),
    )
    # An Inbox attachment download decrypts and re-splits the whole
    # stored email, so it takes a per-login and a per-family budget, then one of two slots.
    # "Try again" decrypts the email too and shares both budgets.
    from app.services.cost_admission import INBOX_PART_FAMILY_LIMIT, INBOX_PART_USER_LIMIT

    inbox_part = "app.api.inbox.inbox_part"
    for id, source, ceiling in (
        ("inbox.part.user", "user", INBOX_PART_USER_LIMIT),
        ("inbox.part.family", "family", INBOX_PART_FAMILY_LIMIT),
    ):
        definitions[id] = LimiterDefinition(
            id,
            source,
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            tuple(
                EnforcementRef(
                    "app.services.cost_admission.admit_inbox_part",
                    kind="service-call",
                    phase="handler",
                    call_chain=(handler, "app.services.cost_admission.admit_inbox_part"),
                    regression_node=f"tests/test_inbox_api.py::{node}",
                )
                for handler, node in (
                    (inbox_part, "test_inbox_part_admission"),
                    ("app.api.inbox.retry_inbox_item", "test_inbox_retry_admission"),
                )
            ),
        )
    definitions["inbox.part.work"] = LimiterDefinition(
        "inbox.part.work",
        "process",
        None,
        None,
        2,
        1,
        "closed",
        None,
        None,
        (
            EnforcementRef(
                "app.api.inbox._part_split_slot",
                kind="service-call",
                phase="handler",
                call_chain=(inbox_part, "app.api.inbox._part_split_slot"),
                regression_node=(
                    "tests/test_inbox_api.py::test_a_third_concurrent_attachment_split_is_refused"
                ),
            ),
        ),
    )
    _capability_bindings(definitions)
    for kdf_id in ("kdf.process", "kdf.family"):
        definitions[kdf_id] = replace(
            definitions[kdf_id],
            enforcement=(
                *definitions[kdf_id].enforcement,
                EnforcementRef(
                    "app.services.cost_admission.run_kdf",
                    kind="service-call",
                    phase="handler",
                    call_chain=(
                        "app.api.units.create_claim_grant",
                        "app.api.auth.prepare_mutation_reauthentication",
                        "app.api.auth.verify_reauth",
                        "app.security.passwords.verify_password_async",
                        "app.services.cost_admission.run_kdf",
                    ),
                    regression_node="tests/test_claim_grants.py::test_grant_budget_is_closed_and_precedes_effects[mint]",
                ),
            ),
        )
    _operator_ceremony_bindings(definitions)
    _tno_auth_bindings(definitions)
    _outward_bindings(definitions)
    for name, module in _extension_policies():
        for id, definition in module.limiters(settings).items():
            if id in definitions:
                raise ExtensionError(f"extension {name!r} redefines the limiter for {id!r}")
            definitions[id] = definition
    return MappingProxyType(definitions)


OUTWARD_NODE = "tests/test_outward_admission_pg.py::test_outward_route_admission"


def _outward_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """ADR-0061: the sealed outward operations' closed per-login budgets, plus the report-work
    and post-commit parser admissions their report assemblies already pass through."""
    from app.services import cost_admission as costs

    api = "app.api.outward"
    admit = "app.services.cost_admission."
    hour = costs.OUTWARD_HOUR_SECONDS
    for id, function, ceiling, window, chains in (
        (
            "outward.link.prepare.user",
            "admit_outward_link_prepare",
            costs.OUTWARD_LINK_PREPARE_LIMIT,
            hour,
            (
                ((f"{api}.prepare_report_link",), "report-prepare"),
                ((f"{api}.prepare_document_link", f"{api}._prepare_document_link"), "doc-prepare"),
                (
                    (f"{api}.prepare_collection_link", f"{api}._prepare_document_link"),
                    "collection-prepare",
                ),
            ),
        ),
        (
            "outward.link.activate.user",
            "admit_outward_link_activate",
            costs.OUTWARD_LINK_ACTIVATE_LIMIT,
            hour,
            (
                ((f"{api}.activate_report_link",), "report-activate"),
                ((f"{api}.activate_share_link",), "doc-activate"),
            ),
        ),
        (
            "outward.schedule.user",
            "admit_outward_schedule",
            costs.OUTWARD_SCHEDULE_LIMIT,
            hour,
            (
                ((f"{api}.prepare_schedule_run",), "run-prepare"),
                ((f"{api}.activate_schedule_run",), "run-activate"),
            ),
        ),
        (
            "outward.snapshot.user",
            "admit_outward_snapshot",
            costs.OUTWARD_SNAPSHOT_LIMIT,
            hour,
            (
                ((f"{api}.prepare_emergency_snapshot",), "snapshot-prepare"),
                ((f"{api}.activate_emergency_snapshot",), "snapshot-activate"),
            ),
        ),
        (
            "outward.upload.user",
            "admit_outward_upload",
            costs.OUTWARD_UPLOAD_LIMIT,
            hour,
            (((f"{api}.upload_outward_blob",), "upload"),),
        ),
        (
            "outward.pending.user",
            "admit_outward_pending",
            costs.OUTWARD_READ_LIMIT,
            60,
            (((f"{api}.outward_pending",), "pending"),),
        ),
        (
            "breakglass.contact_key.user",
            "admit_contact_key",
            costs.OUTWARD_READ_LIMIT,
            60,
            ((("app.api.breakglass.get_emergency_contact_key",), "contact-key"),),
        ),
    ):
        definitions[id] = LimiterDefinition(
            id,
            "user",
            ceiling,
            window,
            None,
            1.0,
            "closed",
            None,
            None,
            tuple(
                EnforcementRef(
                    admit + function,
                    kind="service-call",
                    phase="handler",
                    call_chain=(*chain, admit + function),
                    regression_node=f"{OUTWARD_NODE}[{case}]",
                )
                for chain, case in chains
            ),
        )
    assemblies = (
        ("prepare_report_link", "report-prepare", "sealed-report"),
        ("prepare_schedule_run", "run-prepare", "sealed-run"),
        ("prepare_emergency_snapshot", "snapshot-prepare", "sealed-snapshot"),
    )
    work = definitions["report.work.family"]
    definitions["report.work.family"] = replace(
        work,
        enforcement=(
            *work.enforcement,
            *(
                EnforcementRef(
                    admit + "admit_report_work",
                    kind="service-call",
                    phase="handler",
                    call_chain=(f"{api}.{handler}", admit + "admit_report_work"),
                    regression_node=f"{OUTWARD_NODE}[{case}]",
                )
                for handler, case, _ in assemblies
            ),
        ),
    )
    reserve = "app.services.parser_client.ParserClient.reserve"
    parser = definitions["parser.admission"]
    definitions["parser.admission"] = replace(
        parser,
        enforcement=(
            *parser.enforcement,
            *(
                EnforcementRef(
                    reserve,
                    kind="service-call",
                    phase="post-proof",
                    call_chain=(
                        f"{api}.{handler}",
                        "app.tasks.commit_and_run_followups",
                        "app.tasks.run_committed_followups",
                        "app.services.ai_queue.process_next_ai_job",
                        "app.services.ai_queue.run_ai_job",
                        "app.services.documents.parse_document",
                        "app.services.parser_client.extraction_reservation",
                        reserve,
                    ),
                    regression_node=(
                        f"tests/test_outward_admission_pg.py::test_sealed_postcommit_parser_admission[{case}]"
                    ),
                )
                for handler, _, case in assemblies
            ),
        ),
    )


TNO_AUTH_NODE = "tests/test_tno_opaque_auth.py::test_tno_route_admission_enforcement"


def _tno_auth_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """Closed admission bindings for the TNO v3 OPAQUE, vault-key, and recovery-escrow routes."""

    def add_ref(id: str, chain: tuple[str, ...], phase: Any) -> None:
        ref = EnforcementRef(
            chain[-1],
            kind="service-call",
            phase=phase,
            call_chain=chain,
            regression_node=TNO_AUTH_NODE,
        )
        definitions[id] = replace(definitions[id], enforcement=(*definitions[id].enforcement, ref))

    for own in ("vault_epoch", "opaque_login_finish"):
        definitions[f"auth.{own}.network"] = LimiterDefinition(
            f"auth.{own}.network",
            "network",
            *cast(tuple[int, int], AUTH_POLICIES[own].network),
            None,
            1,
            "closed",
            None,
            None,
            (),
        )
    reauth = AUTH_POLICIES["reauth"]
    for dim, budget in (("account", None), ("user", reauth.user), ("session", reauth.session)):
        definitions[f"auth.reauth.{dim}"] = LimiterDefinition(
            f"auth.reauth.{dim}",
            "capability" if dim == "session" else "user",
            budget[0] if budget else None,
            budget[1] if budget else None,
            None if budget else 5,
            1,
            "closed",
            None,
            None,
            (),
        )
    for purpose, endpoint in (
        ("vault_epoch", "app.api.opaque_auth.vault_epoch"),
        ("register", "app.api.opaque_auth.opaque_register_start"),
        ("register", "app.api.opaque_auth.opaque_register_finish"),
        # Verification on: the code step of a zero-knowledge sign-up.
        ("signup_confirm", "app.api.opaque_auth.opaque_register_finish"),
        ("recover", "app.api.opaque_auth.start_recovery_escrow"),
        ("recover", "app.api.opaque_auth.release_recovery_escrow"),
        # A new-account ceremony start, whichever invitation kind: the sign-up budget.
        ("register", "app.api.opaque_auth.opaque_invitation_start"),
        ("invitation_verify", "app.api.opaque_auth.opaque_invitation_finish"),
        ("reset_password", "app.api.opaque_auth.opaque_reset_start"),
        # The recovery-phrase authority: the account-recovery budget as well.
        ("recover", "app.api.opaque_auth.opaque_reset_start"),
        ("reset_password", "app.api.opaque_auth.opaque_reset_finish"),
    ):
        admit = (endpoint, "app.api.auth.admit_request", "app.services.ratelimit.auth_admit")
        add_ref(
            "anonymous.global",
            (
                *admit,
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        )
        add_ref(
            f"auth.{purpose}.network",
            (*admit, "app.services.ratelimit.network_guess_admit"),
            "pre-lookup",
        )
    add_ref(
        "auth.register.recipient",
        (
            "app.api.opaque_auth.opaque_register_start",
            "app.api.auth.admit_request",
            "app.services.ratelimit.auth_recipient_admit",
        ),
        "pre-lookup",
    )
    finish_admit = (
        "app.api.opaque_auth.opaque_login_finish",
        "app.services.ratelimit.auth_admit",
    )
    add_ref(
        "anonymous.global",
        (
            *finish_admit,
            "app.services.ratelimit._admit_global",
            "app.services.cost_admission.admit_anonymous",
        ),
        "pre-lookup",
    )
    add_ref(
        "auth.opaque_login_finish.network",
        (*finish_admit, "app.services.ratelimit.network_guess_admit"),
        "pre-lookup",
    )
    for login_ep in ("app.api.opaque_auth.opaque_login_start",):
        login_admit = (login_ep, "app.services.ratelimit.auth_admit")
        add_ref(
            "anonymous.global",
            (
                *login_admit,
                "app.services.ratelimit._admit_global",
                "app.services.cost_admission.admit_anonymous",
            ),
            "pre-lookup",
        )
        add_ref(
            "auth.login.network",
            (*login_admit, "app.services.ratelimit.network_guess_admit"),
            "pre-lookup",
        )
        add_ref(
            "auth.login.account",
            (*login_admit, "app.services.ratelimit._reserve_auth"),
            "pre-lookup",
        )
    for read_ep in (
        "app.api.opaque_auth.get_vault_keys",
        "app.api.units.list_member_public_keys",
        "app.api.units.get_unit_recovery_wrap",
        "app.api.family_key_change.get_family_key_change",
    ):
        vk_admit = (
            read_ep,
            "app.api.auth.admit_authenticated",
            "app.services.ratelimit.auth_admit",
        )
        add_ref(
            "auth.security_read.user",
            (*vk_admit, "app.services.ratelimit._reserve_auth"),
            "post-proof",
        )
    for cred_ep in (
        "app.api.opaque_auth.configure_strict_tno",
        "app.api.units.wrap_family_key_for_member",
        "app.api.units.start_family_claim",
        "app.api.opaque_auth.opaque_change_password_finish",
    ):
        strict_admit = (
            cred_ep,
            "app.api.auth.admit_authenticated",
            "app.services.ratelimit.auth_admit",
        )
        for dim in ("account", "user", "session"):
            add_ref(
                f"auth.credential_change.{dim}",
                (*strict_admit, "app.services.ratelimit._reserve_auth"),
                "post-proof",
            )
    # A proof used only on the device is settled by its own route, admitted under the same
    # re-auth budget its start spent (a valid KE3 clears the attempt that start charged).
    for dim in ("account", "user", "session"):
        add_ref(
            f"auth.reauth.{dim}",
            (
                "app.api.opaque_auth.opaque_reauth_finish",
                "app.api.auth.admit_authenticated",
                "app.services.ratelimit.auth_admit",
                "app.services.ratelimit._reserve_auth",
            ),
            "post-proof",
        )
    # A current-credential proof is charged where it opens (KE2 is an offline guess oracle).
    for proof_purpose, proof_ep in (
        ("credential_change", "app.api.opaque_auth.opaque_change_password_start"),
        ("reauth", "app.api.opaque_auth.opaque_reauth_start"),
    ):
        for dim in ("account", "user", "session"):
            add_ref(
                f"auth.{proof_purpose}.{dim}",
                (
                    proof_ep,
                    "app.api.opaque_auth._charged_proof_start",
                    "app.api.auth.admit_authenticated",
                    "app.services.ratelimit.auth_admit",
                    "app.services.ratelimit._reserve_auth",
                ),
                "post-proof",
            )
    add_ref(
        "auth.register.recipient",
        (
            "app.api.opaque_auth.opaque_invitation_start",
            "app.services.ratelimit.auth_recipient_admit",
        ),
        "post-proof",
    )
    for invite_ep, invite_id in (
        ("app.api.opaque_auth.opaque_invitation_start", "invitation.start"),
        ("app.api.opaque_auth.opaque_invitation_finish", "invitation.verify"),
    ):
        add_ref(
            "invitation.network",
            (invite_ep, "app.services.ratelimit.network_rate_limit"),
            "pre-lookup",
        )
        add_ref(
            invite_id,
            (invite_ep, "app.services.ratelimit.invitation_attempt_limit"),
            "post-proof",
        )
        # The same call spends the invitation's inbox-mail budget for that stage.
        for mail_id in (
            ("invitation.email.start.hour", "invitation.email.start.day")
            if invite_id == "invitation.start"
            else ("invitation.email.verify.hour",)
        ):
            add_ref(
                mail_id,
                (
                    invite_ep,
                    "app.services.ratelimit.invitation_attempt_limit",
                    "app.services.ratelimit.invitation_email_limit",
                ),
                "post-proof",
            )
    # A graduation completed with an OPAQUE record does the same handover work as the
    # password ceremony: the graduation slots, the move-out work slots and the recovery-wrap
    # KDF (handed to prepare_move_out as ``recovery_kdf``; run_kdf admits it either way).
    graduation = "app.api.opaque_auth.opaque_invitation_finish"
    move_out = (graduation, "app.services.moveout.prepare_move_out")
    for slot_id in ("invitation.graduation.family", "invitation.graduation.process"):
        add_ref(
            slot_id,
            (graduation, "app.services.invitation_proof.invitation_graduation_slot"),
            "post-proof",
        )
    for work_id in ("auth.work.process", "auth.work.family"):
        add_ref(work_id, (*move_out, "app.services.ratelimit.auth_work_slot"), "post-proof")
    for kdf_id in ("kdf.process", "kdf.family"):
        add_ref(
            kdf_id,
            (
                *move_out,
                "app.security.recovery.prepare_recovery_wrap",
                "app.security.recovery._prepare_async",
                "app.services.cost_admission.run_kdf",
            ),
            "post-proof",
        )


# Executed admission for the operator UV ceremony and its notice read.
OPERATOR_CEREMONY_NODE = "tests/test_admin_issuer.py::test_ceremony_admission_precedes_lookup[{}]"
_OPERATOR_CEREMONY = (
    ("login", "app.api.admin_auth.admin_login"),
    ("factor", "app.api.admin_auth.admin_factor_complete"),
    ("enroll-options", "app.api.admin_auth.admin_enrollment_options"),
    ("enroll-complete", "app.api.admin_auth.admin_enrollment_complete"),
    ("phone-options", "app.api.admin_auth.admin_phone_signin_options"),
    ("phone-pair-options", "app.api.admin_auth.admin_phone_pair_options"),
    ("phone-pair-complete", "app.api.admin_auth.admin_phone_pair_complete"),
)


def _operator_ceremony_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """The ceremony admits through the closed admin browser budget and the anonymous
    global gate (via ``admin_auth._admit``) before any lookup; its password step runs
    the KDF under the process slot. The notice list has its own closed operator budget."""

    def ref(callable: str, chain: tuple[str, ...], phase: Any, node: str) -> EnforcementRef:
        return EnforcementRef(
            callable, kind="service-call", phase=phase, call_chain=chain, regression_node=node
        )

    network, global_refs = [], []
    for case, endpoint in _OPERATOR_CEREMONY:
        node = OPERATOR_CEREMONY_NODE.format(case)
        chain = (
            endpoint,
            "app.api.admin_auth._admit",
            "app.services.ratelimit.browser_auth_admission",
        )
        network.append(ref(chain[-1], chain, "pre-lookup", node))
        admit = "app.services.cost_admission.admit_anonymous"
        global_refs.append(ref(admit, (*chain, admit), "pre-lookup", node))
    # The closed per-network / per-account ceremony budgets (they replace
    # the fail-open admin.login.* counters).
    ceremony_refs = []
    for case, endpoint in _OPERATOR_CEREMONY:
        chain = (
            endpoint,
            "app.api.admin_auth._admit",
            "app.services.cost_admission.admit_operator_ceremony",
        )
        ceremony_refs.append(
            ref(chain[-1], chain, "pre-lookup", OPERATOR_CEREMONY_NODE.format(case))
        )
    from app.services.cost_admission import (
        OPERATOR_CEREMONY_ACCOUNT_LIMIT,
        OPERATOR_CEREMONY_NETWORK_LIMIT,
        OPERATOR_CEREMONY_WINDOW_SECONDS,
    )

    for id, source, ceiling in (
        ("admin.ceremony.network", "network", OPERATOR_CEREMONY_NETWORK_LIMIT),
        ("admin.ceremony.account", "ceremony", OPERATOR_CEREMONY_ACCOUNT_LIMIT),
    ):
        definitions[id] = LimiterDefinition(
            id,
            source,
            ceiling,
            OPERATOR_CEREMONY_WINDOW_SECONDS,
            None,
            1.0,
            "closed",
            None,
            None,
            tuple(ceremony_refs),
        )
    for id, refs in (("browser.admin.network", network), ("anonymous.global", global_refs)):
        definitions[id] = replace(
            definitions[id], enforcement=(*definitions[id].enforcement, *refs)
        )
    login_kdf = (
        "app.api.admin_auth.admin_login",
        "app.api.admin_auth._password",
        "app.services.admin_factors.prove_operator_password",
        "app.security.passwords.verify_password_async",
        "app.services.cost_admission.run_kdf",
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *definitions["kdf.process"].enforcement,
            ref(login_kdf[-1], login_kdf, "handler", OPERATOR_CEREMONY_NODE.format("login")),
        ),
    )
    for case, endpoint in (
        ("enroll-options", "admin_enrollment_options"),
        ("phone-pair-options", "admin_phone_pair_options"),
    ):
        kdf_chain = (
            f"app.api.admin_auth.{endpoint}",
            "app.api.admin_auth._password",
            "app.services.admin_factors.prove_operator_password",
            "app.security.passwords.verify_password_async",
            "app.services.cost_admission.run_kdf",
        )
        definitions["kdf.process"] = replace(
            definitions["kdf.process"],
            enforcement=(
                *definitions["kdf.process"].enforcement,
                ref(kdf_chain[-1], kdf_chain, "handler", OPERATOR_CEREMONY_NODE.format(case)),
            ),
        )
    # The password beside a phone's verified signature, at sign-in and at step-up.
    from app.services.cost_admission import (
        OPERATOR_PHONE_PASSWORD_LIMIT,
        OPERATOR_PHONE_PASSWORD_WINDOW_SECONDS,
    )

    phone_node = "tests/test_admin_phones.py::test_phone_password_budget_denies_before_the_kdf"
    phone_chains = tuple(
        (f"app.api.admin_auth.{endpoint}", "app.api.admin_auth._phone_password")
        for endpoint in ("admin_factor_complete", "admin_step_up_complete")
    )
    admit_phone = "app.services.cost_admission.admit_operator_phone_password"
    definitions["admin.phone_password.user"] = LimiterDefinition(
        "admin.phone_password.user",
        "user",
        OPERATOR_PHONE_PASSWORD_LIMIT,
        OPERATOR_PHONE_PASSWORD_WINDOW_SECONDS,
        None,
        1.0,
        "closed",
        None,
        None,
        tuple(
            ref(admit_phone, (*chain, admit_phone), "handler", phone_node) for chain in phone_chains
        ),
    )
    phone_kdf = (
        "app.services.admin_factors.prove_phone_password",
        "app.services.admin_factors.prove_operator_password",
        "app.security.passwords.verify_password_async",
        "app.services.cost_admission.run_kdf",
    )
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *definitions["kdf.process"].enforcement,
            *(
                ref(phone_kdf[-1], (*chain, *phone_kdf), "handler", phone_node)
                for chain in phone_chains
            ),
        ),
    )
    # Closed per-operator budgets for step-up and the online factor reset.
    step_up_refs = tuple(
        ref(
            "app.services.cost_admission.admit_operator_step_up",
            (
                f"app.api.admin_auth.{endpoint}",
                "app.api.admin_auth._step_up_start",
                "app.services.cost_admission.admit_operator_step_up",
            ),
            "handler",
            "tests/test_admin_step_up.py::test_step_up_budget_denies_before_ceremony",
        )
        for endpoint in ("admin_step_up_options", "admin_step_up_complete")
    )
    # The operator's own passkeys share that budget; the own password has a tighter one.
    account_node = "tests/test_admin_account.py::test_passkey_budget_denies_before_effects"
    admit_step_up = "app.services.cost_admission.admit_operator_step_up"
    step_up_refs += tuple(
        ref(
            admit_step_up,
            (f"app.api.admin_auth.{endpoint}", *via, admit_step_up),
            "handler",
            account_node,
        )
        for endpoint, via in (
            ("admin_passkeys", ()),
            ("admin_passkey_options", ("app.api.admin_auth._step_up_start",)),
            ("admin_passkey_complete", ("app.api.admin_auth._step_up_start",)),
            ("admin_passkey_remove", ()),
            ("admin_phone_code", ()),
        )
    )
    definitions["admin.step_up.user"] = LimiterDefinition(
        "admin.step_up.user", "user", 30, 60, None, 1.0, "closed", None, None, step_up_refs
    )
    from app.services.cost_admission import (
        OPERATOR_PASSWORD_CHANGE_LIMIT,
        OPERATOR_PASSWORD_CHANGE_WINDOW_SECONDS,
    )

    password_node = "tests/test_admin_account.py::test_password_change_budget_denies_before_effects"  # noqa: S105 - a test
    password_chain = (
        "app.api.admin_auth.admin_change_password",
        "app.services.cost_admission.admit_operator_password_change",
    )
    definitions["admin.password.user"] = LimiterDefinition(
        "admin.password.user",
        "user",
        OPERATOR_PASSWORD_CHANGE_LIMIT,
        OPERATOR_PASSWORD_CHANGE_WINDOW_SECONDS,
        None,
        1.0,
        "closed",
        None,
        None,
        (ref(password_chain[-1], password_chain, "handler", password_node),),
    )
    change = (password_chain[0], "app.services.admin_account.change_password")
    run_kdf = "app.services.cost_admission.run_kdf"
    definitions["kdf.process"] = replace(
        definitions["kdf.process"],
        enforcement=(
            *definitions["kdf.process"].enforcement,
            *(
                ref(run_kdf, (*change, *steps, run_kdf), "handler", password_node)
                for steps in (
                    (
                        "app.services.admin_factors.prove_operator_password",
                        "app.security.passwords.verify_password_async",
                    ),
                    ("app.security.passwords.hash_password_async",),
                )
            ),
        ),
    )
    admit_privileged = "app.services.cost_admission.admit_operator_privileged"
    definitions["admin.privileged.user"] = LimiterDefinition(
        "admin.privileged.user",
        "user",
        30,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        tuple(
            ref(admit_privileged, (f"app.api.{endpoint}", admit_privileged), "handler", node)
            for endpoint, node in (
                (
                    "admin.reset_admin_factor",
                    "tests/test_admin_step_up.py::test_factor_reset_budget_denies_before_effects",
                ),
                (
                    "admin.admin_ownerless_families",
                    "tests/test_family_owner.py::test_budget_denies_before_effects",
                ),
                (
                    "admin.admin_assign_family_owner",
                    "tests/test_family_owner.py::test_budget_denies_before_effects",
                ),
                (
                    "observability.email_in",
                    "tests/test_inbound_health.py::test_budget_denies_before_any_read",
                ),
            )
        ),
    )
    notice_chain = (
        "app.api.admin_auth.admin_security_notices",
        "app.services.cost_admission.admit_operator_notice_read",
    )
    definitions["admin.notices.user"] = LimiterDefinition(
        "admin.notices.user",
        "user",
        120,
        60,
        None,
        1.0,
        "closed",
        None,
        None,
        (
            ref(
                notice_chain[-1],
                notice_chain,
                "handler",
                "tests/test_admin_issuer.py::test_security_notice_budget_denies_before_query",
            ),
        ),
    )
    # One shared gate per role tier: each route of the security console takes its budget from the
    # gate it depends on, so the two nodes below drive every route through one binding per gate.
    from app.services.cost_admission import SECOPS_READ_LIMIT, SECOPS_RESPOND_LIMIT

    for id, ceiling, admit, node, gates in (
        (
            "admin.secops.read.user",
            SECOPS_READ_LIMIT,
            "admit_secops_read",
            "test_read_budget_denies_before_work",
            ("secops_read_gate", "secops_health_gate"),
        ),
        (
            "admin.secops.respond.user",
            SECOPS_RESPOND_LIMIT,
            "admit_secops_respond",
            "test_respond_budget_denies_before_work",
            ("secops_respond_gate", "secops_mute_gate", "secops_transition_gate"),
        ),
    ):
        admission = f"app.services.cost_admission.{admit}"
        definitions[id] = LimiterDefinition(
            id,
            "user",
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            tuple(
                ref(
                    admission,
                    (f"app.api.admin_secops.{gate}", admission),
                    "handler",
                    f"tests/test_secops_api.py::{node}",
                )
                for gate in gates
            ),
        )
    # The patient AI-assistant connector. Anonymous OAuth
    # routes and discovery: three separate per-network buckets before any lookup (token and
    # revoke; authorize and registration; discovery), then the global bucket only after a
    # FAILED client, code, refresh token or verifier lookup. Settings → AI assistants and the
    # consent page: one closed bucket per login.
    from app.services.cost_admission import (
        MCP_MANAGE_LIMIT,
        MCP_OAUTH_AUTHORIZE_NETWORK_LIMIT,
        MCP_OAUTH_DISCOVERY_NETWORK_LIMIT,
        MCP_OAUTH_GLOBAL_LIMIT,
        MCP_OAUTH_STATE_GLOBAL_LIMIT,
        MCP_OAUTH_TOKEN_NETWORK_LIMIT,
    )

    mcp_node = "tests/test_mcp_oauth.py::test_mcp_budgets_deny_before_work"
    failed_node = "tests/test_mcp_budgets.py::test_only_failed_lookups_spend_the_global_budget"
    state_node = "tests/test_mcp_budgets.py::test_state_budget_refuses_registration_and_authorize"
    oauth_v1 = "app.api.v1.oauth"
    discovery = "app.api.wellknown_oauth"
    # Per-network bucket id -> (ceiling, entry points, the route module's admit hop, admission).
    network_buckets = (
        (
            "mcp.oauth.token.network",
            MCP_OAUTH_TOKEN_NETWORK_LIMIT,
            tuple(f"{oauth_v1}.{name}" for name in ("token", "revoke")),
            f"{oauth_v1}.admit_token_network",
            "app.services.cost_admission.admit_mcp_oauth_token_network",
        ),
        (
            "mcp.oauth.authorize.network",
            MCP_OAUTH_AUTHORIZE_NETWORK_LIMIT,
            tuple(f"{oauth_v1}.{name}" for name in ("register_client", "authorize")),
            f"{oauth_v1}.admit_authorize_network",
            "app.services.cost_admission.admit_mcp_oauth_authorize_network",
        ),
        (
            "mcp.oauth.discovery.network",
            MCP_OAUTH_DISCOVERY_NETWORK_LIMIT,
            tuple(
                f"{discovery}.{name}"
                for name in ("protected_resource_metadata", "authorization_server_metadata")
            ),
            f"{discovery}._admitted",
            "app.services.cost_admission.admit_mcp_oauth_discovery_network",
        ),
    )
    manage = tuple(
        f"app.api.me_mcp.{name}"
        for name in (
            "mcp_overview",
            "create_mcp_token",
            "revoke_mcp_grant",
            "view_mcp_authorization",
            "decide_mcp_authorization",
        )
    )
    oauth_limiters: tuple[tuple[str, str, int, tuple[EnforcementRef, ...]], ...] = (
        *(
            (
                id,
                "network",
                ceiling,
                tuple(
                    ref(admission, (entry, hop, admission), "pre-lookup", mcp_node)
                    for entry in entries
                ),
            )
            for id, ceiling, entries, hop, admission in network_buckets
        ),
        # Charged in the handler, after a lookup failed, never on success.
        (
            "mcp.oauth.global",
            "global",
            MCP_OAUTH_GLOBAL_LIMIT,
            tuple(
                ref(
                    "app.services.cost_admission.admit_mcp_oauth_global",
                    (
                        f"{oauth_v1}.{name}",
                        f"{oauth_v1}.failed_lookup",
                        "app.services.cost_admission.admit_mcp_oauth_global",
                    ),
                    "handler",
                    failed_node,
                )
                for name in ("authorize", "token", "revoke")
            ),
        ),
        # Before the state-creating work of registration and authorize; never
        # charged by token, revoke or discovery.
        (
            "mcp.oauth.state.global",
            "global",
            MCP_OAUTH_STATE_GLOBAL_LIMIT,
            tuple(
                ref(
                    "app.services.cost_admission.admit_mcp_oauth_state_global",
                    (
                        f"{oauth_v1}.{name}",
                        f"{oauth_v1}.admit_state_global",
                        "app.services.cost_admission.admit_mcp_oauth_state_global",
                    ),
                    "handler",
                    state_node,
                )
                for name in ("register_client", "authorize")
            ),
        ),
    )
    for id, source, ceiling, bound in (
        *oauth_limiters,
        (
            "mcp.manage.user",
            "user",
            MCP_MANAGE_LIMIT,
            tuple(
                ref(
                    "app.services.cost_admission.admit_mcp_manage",
                    (endpoint, "app.services.cost_admission.admit_mcp_manage"),
                    "handler",
                    mcp_node,
                )
                for endpoint in manage
            ),
        ),
    ):
        definitions[id] = LimiterDefinition(
            id,
            cast(KeySource, source),
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            bound,
        )
    # The patient MCP endpoint: per network before the bearer is looked
    # up; global only after a FAILED lookup; once the token resolves, per grant (every
    # token of the connection) and then per family (every assistant), before any tool.
    from app.services.cost_admission import (
        MCP_PATIENT_FAMILY_HEAVY_LIMIT,
        MCP_PATIENT_FAMILY_LIMIT,
        MCP_PATIENT_GLOBAL_LIMIT,
        MCP_PATIENT_NETWORK_LIMIT,
        MCP_PATIENT_SEARCH_LIMIT,
        MCP_PATIENT_TOKEN_LIMIT,
    )

    patient_mcp = "app.mcp_patient.server.patient_mcp"
    patient_node = "tests/test_mcp_patient_reads.py::test_patient_budgets_deny_before_work"
    patient_search_node = "tests/test_mcp_patient_reads.py::test_search_budget_denies_before_work"
    patient_family_heavy_node = (
        "tests/test_mcp_budgets.py::test_grants_of_one_family_share_the_heavy_budget"
    )
    patient_limiters: tuple[tuple[str, str, int, tuple[str, ...], str], ...] = (
        (
            "mcp.patient.network",
            "network",
            MCP_PATIENT_NETWORK_LIMIT,
            (patient_mcp, "app.services.cost_admission.admit_mcp_patient_network"),
            "pre-lookup",
        ),
        (
            "mcp.patient.global",
            "global",
            MCP_PATIENT_GLOBAL_LIMIT,
            (patient_mcp, "app.services.cost_admission.admit_mcp_patient_global"),
            "handler",
        ),
        (
            "mcp.patient.token",
            "capability",
            MCP_PATIENT_TOKEN_LIMIT,
            (
                patient_mcp,
                "app.mcp_patient.server.resolve_patient",
                "app.services.cost_admission.admit_mcp_patient",
            ),
            "post-proof",
        ),
        (
            "mcp.patient.family",
            "family",
            MCP_PATIENT_FAMILY_LIMIT,
            (
                patient_mcp,
                "app.mcp_patient.server.resolve_patient",
                "app.services.cost_admission.admit_mcp_patient_family",
            ),
            "post-proof",
        ),
        # The search tool's own budget, charged in the tool before any read. The tool runs
        # through the MCP registry, so the route's static chain cannot reach it: the binding
        # starts at the tool and is proven by its own regression.
        (
            "mcp.patient.search",
            "capability",
            MCP_PATIENT_SEARCH_LIMIT,
            (
                "app.mcp_patient.search._search",
                "app.services.cost_admission.admit_mcp_patient_search",
            ),
            "post-proof",
        ),
        # The family-wide heavy budget beside it: search and prompt renders across every
        # grant of one family, bound at the tool like mcp.patient.search.
        (
            "mcp.patient.family.heavy",
            "family",
            MCP_PATIENT_FAMILY_HEAVY_LIMIT,
            (
                "app.mcp_patient.search._search",
                "app.services.cost_admission.admit_mcp_patient_family_heavy",
            ),
            "post-proof",
        ),
    )
    for id, source, ceiling, hops, phase in patient_limiters:
        definitions[id] = LimiterDefinition(
            id,
            cast(KeySource, source),
            ceiling,
            60,
            None,
            1.0,
            "closed",
            None,
            None,
            (
                ref(
                    hops[-1],
                    hops,
                    phase,
                    {
                        "mcp.patient.search": patient_search_node,
                        "mcp.patient.family.heavy": patient_family_heavy_node,
                    }.get(id, patient_node),
                ),
            ),
        )


# One strict real-store regression executes every capability binding below.
CAPABILITY_NODE = "tests/test_capability_policy.py::test_real_redis_capability_route_enforcement"
_CAPS = "app.api.capabilities"
_GLOBAL = ("app.services.ratelimit._admit_global", "app.services.cost_admission.admit_anonymous")
# Adapters that read the handle store only after app.services.capabilities' global gate.
_HANDLE_ADAPTERS = (
    "signin_exchange",
    "intake_meta",
    "intake_catalog",
    "intake_submit",
    "report_meta",
    "report_content",
    "report_sealed",
    "document_meta",
    "document_content",
    "document_sealed",
    "sender_confirmation",
)
_PASSWORD_ACTIONS = (
    ("intake_catalog", "intake_catalog_action", True),
    ("intake_submit", "intake_submit_action", False),
    ("report_content", "report_content_action", True),
    ("document_meta", "document_meta_action", True),
    ("document_content", "document_content_action", True),
)
_WORK_ACTIONS = (
    ("report_content", "report_content_action"),
    ("document_content", "document_content_action"),
)


def _capability_bindings(definitions: dict[str, LimiterDefinition]) -> None:
    """Exact call paths for the /capabilities adapters; no inherited debt."""

    def ref(chain: tuple[str, ...], phase: Literal["pre-lookup", "post-proof", "handler"]):
        return EnforcementRef(
            chain[-1],
            kind="service-call",
            phase=phase,
            call_chain=chain,
            regression_node=CAPABILITY_NODE,
        )

    added: dict[str, list[EnforcementRef]] = {}

    def bind(
        id: str, chain: tuple[str, ...], phase: Literal["pre-lookup", "post-proof", "handler"]
    ):
        added.setdefault(id, []).append(ref(chain, phase))

    open_chain = (f"{_CAPS}.open_capability", "app.services.capabilities.open_capability")
    bind(
        "anonymous.global",
        (*open_chain, "app.services.capabilities.admit_capability_request", *_GLOBAL),
        "pre-lookup",
    )
    bind(
        "auth.capability_open.network",
        (*open_chain, "app.services.ratelimit.network_guess_admit"),
        "pre-lookup",
    )
    for adapter in (
        *(f"{_CAPS}.{name}" for name in _HANDLE_ADAPTERS),
        *(a for _, m in _extension_policies() for a in getattr(m, "CAPABILITY_ADAPTERS", ())),
    ):
        bind(
            "anonymous.global",
            (
                adapter,
                f"{_CAPS}._reference",
                "app.services.capabilities.admit_capability_request",
                *_GLOBAL,
            ),
            "pre-lookup",
        )
    for name, purpose in (
        ("invite_preview", "invitation_lookup"),
        ("invite_accept", "email_confirm"),
        ("verify_email_confirm", "email_confirm"),
    ):
        prefix = (
            (f"{_CAPS}.{name}", f"{_CAPS}._invitation_admission")
            if name == "invite_preview"
            else (f"{_CAPS}.{name}",)
        )
        admit = (*prefix, "app.api.auth.admit_request", "app.services.ratelimit.auth_admit")
        bind("anonymous.global", (*admit, *_GLOBAL), "pre-lookup")
        bind(
            f"auth.{purpose}.network",
            (*admit, "app.services.ratelimit.network_guess_admit"),
            "pre-lookup",
        )
    bind(
        "invitation.network",
        (
            f"{_CAPS}.invite_preview",
            f"{_CAPS}._invitation_admission",
            "app.services.ratelimit.network_rate_limit",
        ),
        "pre-lookup",
    )
    attempt = (
        f"{_CAPS}.invite_accept",
        "app.api.units.accept_invitation_action",
        "app.services.ratelimit.invitation_attempt_limit",
    )
    bind("invitation.verify", attempt, "post-proof")
    bind(
        "invitation.email.verify.hour",
        (*attempt, "app.services.ratelimit.invitation_email_limit"),
        "post-proof",
    )
    reset = (f"{_CAPS}.reset_confirm", "app.services.capabilities.confirm_reset_capability")
    bind(
        "anonymous.global",
        (*reset, "app.services.password_reset.admit_reset_request", *_GLOBAL),
        "pre-lookup",
    )
    preflight = (
        *reset,
        "app.services.password_reset.confirm_reset_reference",
        "app.services.password_reset.prepare_reset_confirmation",
    )
    # A reference gone stale between the handle and the preflight spends ordinary guessing.
    bind(
        "auth.reset_password.network",
        (
            *preflight,
            "app.services.password_reset.reject_reset_proof",
            "app.services.ratelimit.network_guess_admit",
        ),
        "handler",
    )
    bind(
        "kdf.process",
        (
            *preflight,
            "app.security.passwords.hash_password_async",
            "app.services.cost_admission.run_kdf",
        ),
        "handler",
    )
    exchange = (f"{_CAPS}.signin_exchange", "app.services.auth_links.exchange_signin_link")
    bind("anonymous.global", (*exchange, *_GLOBAL), "pre-lookup")
    bind(
        "auth.owner_exchange.network",
        (*exchange, "app.services.ratelimit.network_guess_admit"),
        "pre-lookup",
    )
    for dimension in ("network", "user"):
        bind(
            f"auth.owner_exchange.protected_{dimension}",
            (*exchange, "app.services.auth_links.protected_admit"),
            "post-proof",
        )
    for name, action, released in _PASSWORD_ACTIONS:
        chain = (
            f"{_CAPS}.{name}",
            f"app.api.public.{action}",
            *(("app.api.public._gate_released",) if released else ()),
            "app.api.public._share_password_gate",
            "app.services.cost_admission.run_kdf",
        )
        for kdf_id in ("kdf.process", "kdf.family"):
            bind(kdf_id, chain, "handler")
    for name, action in _WORK_ACTIONS:
        chain = (
            f"{_CAPS}.{name}",
            f"app.api.public.{action}",
            "app.services.cost_admission.capability_work",
        )
        for work_id in ("capability.work.process", "capability.work.family"):
            bind(work_id, chain, "handler")
    definitions["auth.capability_open.network"] = LimiterDefinition(
        "auth.capability_open.network",
        "network",
        *cast(tuple[int, int], AUTH_POLICIES["capability_open"].network),
        None,
        1,
        "closed",
        None,
        None,
        (),
    )
    for work_id, source, concurrency in (
        ("capability.work.process", "process", 2),
        ("capability.work.family", "family", 1),
    ):
        definitions[work_id] = LimiterDefinition(
            work_id, source, None, None, concurrency, 1, "closed", None, None, ()
        )
    for id, refs in added.items():
        definitions[id] = replace(
            definitions[id], enforcement=(*definitions[id].enforcement, *refs)
        )

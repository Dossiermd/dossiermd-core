"""Session-local, executed admission evidence; never imported by the application."""

import sys
from collections import defaultdict
from contextvars import ContextVar

from fastapi import FastAPI
from fastapi.routing import _get_scope_effective_route_context

from app.services import admission_observer
from scripts.route_policy import OperationKey

request_scope = ContextVar("admission_request_scope", default=None)
service_scope = ContextVar("admission_service", default="api")
regression_node = ContextVar("admission_regression_node", default=None)

# Exact module.qualname of reviewed admit/refuse sites, shared with the AST gate.
REVIEWED_DECISION_SITES = frozenset(
    {
        "app.services.auth_links.protected_admit",
        "app.services.ratelimit.claim_mutation_limit",
        "app.services.ratelimit.catalog_repair_limit",
        "app.services.ratelimit.network_rate_limit",
        "app.services.ratelimit.browser_auth_admission",
        "app.services.ratelimit.invitation_attempt_limit",
        "app.services.ratelimit.invitation_email_limit",
        "app.services.invitation_proof.invitation_graduation_slot",
        "app.export.portable.validate_archive_sizes",
        "app.main.PublicBodyCapMiddleware.__call__",
        "app.services.cost_admission.admit_anonymous",
        "app.services.cost_admission.admit_operator_ceremony",
        "app.services.cost_admission._admit_closed",
        "app.services.cost_admission._owned_kdf",
        "app.services.cost_admission.capability_work",
        "app.services.share_link.zip_documents",
        # ZIP build admission (family lease, then a process slot).
        "app.services.zip_build.zip_build_slot",
        "app.services.ratelimit.FailureLimit.check",
        "app.services.ratelimit.rate_limit",
        "app.services.ratelimit.twofa_rate_limit",
        "app.services.ratelimit.check_twofa_challenge",
        "app.services.ratelimit.network_guess_admit",
        "app.services.ratelimit._reserve_auth",
        "app.services.ratelimit.auth_admit",
        "app.services.ratelimit.auth_account_admit",
        "app.services.ratelimit.auth_finish",
        "app.services.ratelimit.connection_admit",
        "app.services.ratelimit.auth_recipient_admit",
        "app.services.ratelimit.auth_mail_cooldown",
        "app.services.ratelimit.auth_enrollment_start",
        "app.services.ratelimit.auth_work_slot",
        "app.services.passkeys._authentication_state",
        "app.services.passkeys.begin_step_up",
        "app.services.passkeys.verify_step_up",
        "app.services.passkeys._check_authentication_payload",
        "app.services.api_key.enforce_rate_limit.<locals>._window",
        "app.services.parser_client.ParserClient.reserve",
        "app.services.parser_client.check_response",
        "app.services.parser_client.ClientReservation.execute",
        "parser_runner.main.bounded_metadata",
        "parser_runner.main.read_payload",
        "parser_runner.main.collect_result",
        "parser_runner.main.cancel_binding",
        "parser_runner.scheduler.Scheduler.reserve",
    }
)

# Reviewed key namespaces, never caller identifiers. Unknown namespaces provide
# no evidence. Keep these paired with limiter_registry's distinct counter IDs.
COUNTER_IDS = {
    "ai:min:": "ai.minute",
    "ai:day:": "ai.day",
    "login:ip:": "auth.login.network",
    "login:email:": "auth.login.account",
    "invitation:ip:": "invitation.network",
    "2fa:ip:": "auth.factor.network",
    "reportmeta:": "public.report_metadata",
    "reportview:": "public.report_view",
    "giftmeta:": "public.gift_metadata",
    "intakemeta:": "public.intake_metadata",
    "intakeopen:": "public.intake_open",
    "intakesubmit:tok:": "public.intake_submit.capability",
    "intakesubmit:ip:": "public.intake_submit.network",
    "docmeta:": "public.document_metadata",
    "docview:": "public.document_view",
    "sharedcontent:ip:": "public.shared_content.network",
    "docgate:": "public.document_content_gate",
    "reportgate:": "public.report_content_gate",
    "contact:ip:": "public.contact.network",
    "contact:email:": "public.contact.recipient",
    "contactthread:ip:": "public.contact_thread.network",
    "contactreply:ip:": "public.contact_reply.network",
    "contactreply:tok:": "public.contact_reply.capability",
    "support:create:": "support.create",
    "support:reply:": "support.reply",
    "hubdata:": "hubs.data",
    "measurecsv:user:": "measurements.csv",
    "recovery-verify:user:": "recovery.verify",
    "break-glass-reissue:user:": "breakglass.reissue",
    "treatment:user:": "treatment.write",
    "inbound:confirm-sender:ip:": "inbound.confirm.network",
    "inbound:confirm:": "inbound.confirm.user",
    "inbound:addr:": "inbound.address",
    "dataexport:user:": "data.export.user",
    "demoexport:ip:": "data.export.demo_network",
    "demoexport:all": "data.export.demo_global",
}


class AdmissionRecorderMiddleware:
    def __init__(self, app, service="api"):
        self.app, self.service = app, service

    async def __call__(self, scope, receive, send):
        token = request_scope.set(scope)
        namespace = service_scope.set(self.service)
        try:
            await self.app(scope, receive, send)
        finally:
            evidence = scope.pop("_pending_admission_evidence", [])
            for callback, limiter_id, node in evidence:
                callback(limiter_id, scope, node)
            request_scope.reset(token)
            service_scope.reset(namespace)


class AdmissionEvidence:
    def __init__(self):
        self.observations = defaultdict(set)
        self.phases = defaultdict(set)
        self.bad = set()
        self.violations = set()

    def record(self, limiter_id, key):
        # This callback is reached through admission_observer.record. Inspect its
        # caller only in tests; the production hook remains a single None check.
        frame = sys._getframe(2)
        site = f"{frame.f_globals['__name__']}.{frame.f_code.co_qualname}"
        del frame
        if site not in REVIEWED_DECISION_SITES:
            self.violations.add(site)
            return
        scope, node = request_scope.get(), regression_node.get()
        if scope is None or node is None:
            return
        if "route" not in scope:
            scope.setdefault("_pending_admission_evidence", []).append(
                (self.attach, limiter_id, node)
            )
            return
        if limiter_id == "rate_limit":
            limiter_id = next(
                (value for prefix, value in COUNTER_IDS.items() if key.startswith(prefix)), None
            )
        elif limiter_id == "FailureLimit.check":
            limiter_id = (
                "auth.factor_failure"
                if key.startswith("rl:2fa-failure:")
                else "auth.reauth_failure"
                if key.startswith("rl:reauth-failure:")
                else "public.share_password"
                if key.startswith("rl:sharepw:")
                else None
            )
        if limiter_id is None:
            return
        self.attach(limiter_id, scope, node)

    def attach(self, limiter_id, scope, node):
        if "route" not in scope:
            return
        route = scope["route"]
        context = _get_scope_effective_route_context(scope)
        # The pinned FastAPI include adapter keeps the original APIRoute in scope;
        # its effective context supplies include prefixes without endpoint guessing.
        path = context.path if context and context.original_route is route else route.path
        method = "WEBSOCKET" if scope["type"] == "websocket" else scope["method"]
        operation = OperationKey(method, scope.get("root_path", "") + path)
        self.observations[node].add((service_scope.get(), limiter_id, operation))

    def install(self, monkeypatch):
        original = FastAPI.__call__

        async def observed_call(app, scope, receive, send):
            await AdmissionRecorderMiddleware(
                lambda s, r, w: original(app, s, r, w), getattr(app.state, "policy_service", "api")
            )(scope, receive, send)

        monkeypatch.setattr(FastAPI, "__call__", observed_call)
        monkeypatch.setattr(admission_observer, "recorder", self.record)
        from parser_runner import observer

        monkeypatch.setattr(observer, "recorder", self.record)

    def report(self, report):
        if not report.passed or hasattr(report, "wasxfail"):
            self.bad.add(report.nodeid)
        self.phases[report.nodeid].add(report.when)

    def passed(self, *, service="api"):
        passing = {
            node: frozenset(
                (control, operation)
                for namespace, control, operation in observations
                if namespace == service
            )
            for node, observations in self.observations.items()
            if self.phases[node] == {"setup", "call", "teardown"} and node not in self.bad
        }
        # A reviewed row may name a parametrized regression by its bare node (no ``[id]``),
        # meaning every variant of it. pytest records each variant under its own ``[id]``.
        # The bare node therefore holds the union of its variants' observations, and only
        # while every variant that reported anything is complete and passing: one failed,
        # skipped or partial variant leaves the bare node with no evidence at all.
        broken = {
            node.partition("[")[0]
            for node, phases in self.phases.items()
            if "[" in node and (phases != {"setup", "call", "teardown"} or node in self.bad)
        } | {node.partition("[")[0] for node in self.bad if "[" in node}
        variants = defaultdict(frozenset)
        for node, observed in passing.items():
            bare = node.partition("[")[0]
            if "[" in node and bare not in broken:
                variants[bare] |= observed
        return {**variants, **passing}

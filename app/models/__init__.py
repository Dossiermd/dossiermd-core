"""Import all models so SQLAlchemy's metadata is fully populated."""

from app.extensions import import_extension_models
from app.models.account_rescue import AccountRescueLink
from app.models.admin_security import (
    AdminEnrollmentCapability,
    AdminSecurityNotice,
    AdminSessionAssurance,
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import ADMIN_ROLE_RANK, AdminRole, AdminUser
from app.models.ai_job import AiJob
from app.models.annotation import MeasurementAnnotation
from app.models.api_key import ApiUsageDaily, PersonalAccessToken
from app.models.archive_import import ArchiveImportRecord
from app.models.assessment import Assessment
from app.models.assistant import (
    AssistantMessage,
    AssistantThread,
    AssistantThreadSource,
    AssistantThreadSubject,
)
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.auth_security_notice import AuthSecurityNotice
from app.models.auth_session import (
    AuthSession,
    BrowserAuthContext,
    RefreshCredential,
    TotpUsedStep,
)
from app.models.base import Base
from app.models.blob_delete import BlobDelete
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.care_provider import CareProvider, CareProviderRecordLink
from app.models.checkin import DailyCheckin
from app.models.claim_grant import ClaimGrant
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.connection_code import ConnectionCode
from app.models.cycle import CycleLog
from app.models.cycle_preference import CyclePreference
from app.models.device import UserDevice
from app.models.document import (
    Document,
    DocumentShareLink,
    DocumentType,
    ParseStatus,
    RecordDocumentLink,
)
from app.models.dose import DoseLog
from app.models.email_challenge import EmailChallenge
from app.models.email_outbox import QueuedEmail
from app.models.embedding import DocumentChunk, RecordChunk
from app.models.episode import Episode
from app.models.erasure import (
    ErasureLedgerCheckpoint,
    ErasureLedgerEntry,
    ErasureRequest,
    ErasureSideEffect,
)
from app.models.exercise import (
    ExerciseCatalogItem,
    WorkoutExercise,
    WorkoutGoal,
    WorkoutPlan,
    WorkoutRoutine,
    WorkoutSession,
    WorkoutSet,
)
from app.models.export_job import ExportJob
from app.models.family import (
    BiologicalSex,
    Family,
    FamilyMember,
    Invitation,
    InvitationStatus,
    Membership,
    Role,
)
from app.models.family_key import FamilyKey, FamilyMemberKey, VaultBatch
from app.models.family_key_change import FamilyKeyChange
from app.models.feature_flag import FeatureFlag
from app.models.genetics import GeneticVariant
from app.models.hub import Hub
from app.models.idempotency import IdempotencyKey
from app.models.immunization import Immunization
from app.models.import_run import ImportRun
from app.models.inbound_mail import (
    InboundAddress,
    InboundMessage,
    InboundStatus,
    InboundVia,
    SenderTrust,
    TrustedSender,
    TrustedSenderOrigin,
)
from app.models.instance_setting import InstanceSetting
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.models.intake import IntakeLink, IntakeSubmission, IntakeSubmitReceipt
from app.models.integration import ConnectorDeletion, Integration, IntegrationDedupLedger
from app.models.journal import JournalEntry
from app.models.lab import LabPanel, LabResult, ResultFlag
from app.models.lifestyle import SocialHistory, WeightGoal
from app.models.mcp_connector import McpClient, McpGrant, McpToken
from app.models.measurement import Measurement, MetricType, ObservationSource
from app.models.medical_code import CodeSourceStatus, MedicalCode
from app.models.member_link import LinkStatus, MemberLink
from app.models.metric_range import MetricRange
from app.models.metric_snapshot import MetricSnapshot
from app.models.newborn import NewbornLog
from app.models.nutrition import (
    FoodCatalogItem,
    FoodEntry,
    FoodEntrySource,
    FoodSourceStatus,
    Meal,
    MealPhoto,
    MealPreset,
    NutritionGoal,
)
from app.models.outward import EmergencySnapshot, OutwardBlob, OutwardSource, ReportScheduleRun
from app.models.passkey import WebauthnCredential
from app.models.password_reset_authority import PasswordResetAuthority
from app.models.password_reset_hold import PasswordResetHold
from app.models.policy import SharingPolicy
from app.models.pregnancy import Pregnancy, PregnancyLog
from app.models.quota import PersonCreationDaily
from app.models.record import InheritancePattern, MedicalRecord, RecordType
from app.models.record_explanation import RecordExplanation, RecordExplanationSource
from app.models.relationship import MemberRelationship, RelationType
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.restore_replay import RestoreReplay
from app.models.schedule import (
    CalendarEvent,
    EventStatus,
    EventType,
    Notification,
    RecurrenceUnit,
    ReminderWorkCursor,
)
from app.models.secops import (
    SecopsAlert,
    SecopsBlock,
    SecopsEvent,
    SecopsMute,
    SecopsUnwrapHourly,
)
from app.models.share import SharedRecord, ShareStatus
from app.models.sleep import SleepEntry
from app.models.sse_ticket import SseTicket
from app.models.stand_test import StandTest
from app.models.supplement import (
    Supplement,
    SupplementCatalogItem,
    SupplementIntake,
    SupplementSpan,
    SupplementStockEvent,
)
from app.models.treatment import TreatmentCycle
from app.models.user import User
from app.models.weather import WeatherObservation

__all__ = [
    "EmergencySnapshot",
    "OutwardBlob",
    "OutwardSource",
    "ReportScheduleRun",
    "PersonCreationDaily",
    "ClinicalDataRepairState",
    "Base",
    "BlobDelete",
    "ClaimGrant",
    "AuthSecurityNotice",
    "PasswordResetAuthority",
    "PasswordResetHold",
    "AccountRescueLink",
    "AuthSession",
    "BrowserAuthContext",
    "RefreshCredential",
    "TotpUsedStep",
    "ErasureLedgerCheckpoint",
    "ErasureLedgerEntry",
    "ErasureRequest",
    "ErasureSideEffect",
    "User",
    "EmailChallenge",
    "AdminUser",
    "AdminRole",
    "AdminEnrollmentCapability",
    "AdminSecurityNotice",
    "AdminSessionAssurance",
    "AdminStepUpReceipt",
    "AdminWebauthnChallenge",
    "AdminWebauthnCredential",
    "ADMIN_ROLE_RANK",
    "FeatureFlag",
    "InstanceSetting",
    "WebauthnCredential",
    "Family",
    "Membership",
    "FamilyMember",
    "BiologicalSex",
    "Invitation",
    "InvitationStatus",
    "Role",
    "FamilyKey",
    "FamilyKeyChange",
    "FamilyMemberKey",
    "VaultBatch",
    "MedicalRecord",
    "RecordType",
    "RecordExplanation",
    "RecordExplanationSource",
    "InheritancePattern",
    "MemberRelationship",
    "RelationType",
    "RecordChunk",
    "DocumentChunk",
    "AuditLog",
    "AuditAction",
    "ActorType",
    "UnitConnection",
    "ConnectionCode",
    "ConnectionStatus",
    "CycleLog",
    "CyclePreference",
    "DailyCheckin",
    "Hub",
    "Immunization",
    "Pregnancy",
    "PregnancyLog",
    "MemberLink",
    "LinkStatus",
    "SharedRecord",
    "ShareStatus",
    "SharingPolicy",
    "Document",
    "DocumentType",
    "ParseStatus",
    "RecordDocumentLink",
    "DocumentShareLink",
    "CalendarEvent",
    "EventType",
    "EventStatus",
    "RecurrenceUnit",
    "Notification",
    "ReminderWorkCursor",
    "Measurement",
    "MetricType",
    "ObservationSource",
    "MetricRange",
    "MetricSnapshot",
    "QueuedEmail",
    "AssistantMessage",
    "AssistantThread",
    "AssistantThreadSource",
    "AssistantThreadSubject",
    "DoseLog",
    "Episode",
    "ExportJob",
    "ArchiveImportRecord",
    "ImportRun",
    "InboundAddress",
    "InboundMessage",
    "InboundStatus",
    "InboundVia",
    "SenderTrust",
    "SecopsEvent",
    "SecopsAlert",
    "SecopsMute",
    "SecopsBlock",
    "SecopsUnwrapHourly",
    "TrustedSender",
    "TrustedSenderOrigin",
    "AiJob",
    "CareProvider",
    "CareProviderRecordLink",
    "InsurancePolicy",
    "InsuranceClaim",
    "MedicalExpense",
    "NewbornLog",
    "GeneticVariant",
    "TreatmentCycle",
    "BreakGlassGrant",
    "BreakGlassRequest",
    "MeasurementAnnotation",
    "Assessment",
    "IntakeSubmission",
    "IntakeLink",
    "IntakeSubmitReceipt",
    "LabPanel",
    "LabResult",
    "ResultFlag",
    "JournalEntry",
    "SleepEntry",
    "SocialHistory",
    "WeightGoal",
    "StandTest",
    "ConnectorDeletion",
    "Integration",
    "IntegrationDedupLedger",
    "FoodCatalogItem",
    "FoodEntry",
    "FoodEntrySource",
    "MealPhoto",
    "MealPreset",
    "FoodSourceStatus",
    "Meal",
    "NutritionGoal",
    "ExerciseCatalogItem",
    "WorkoutSession",
    "WorkoutExercise",
    "WorkoutSet",
    "WorkoutGoal",
    "WorkoutPlan",
    "WorkoutRoutine",
    "Supplement",
    "SupplementIntake",
    "SupplementSpan",
    "SupplementStockEvent",
    "SupplementCatalogItem",
    "ProfileShareLink",
    "ReportSchedule",
    "ReportTemplate",
    "RestoreReplay",
    "SseTicket",
    "MedicalCode",
    "CodeSourceStatus",
    "WeatherObservation",
    "PersonalAccessToken",
    "McpClient",
    "McpGrant",
    "McpToken",
    "ApiUsageDaily",
    "UserDevice",
    "IdempotencyKey",
]

# Models of the extensions named in DM_EXTENSIONS. Last, so an extension's models can
# import the core's.
import_extension_models()

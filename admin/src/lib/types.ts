import type { Schemas } from "@/lib/schema";

// All admin-console DTOs derive from the generated OpenAPI contract — no drift.
export type TokenPair = Schemas["TokenPair"];
export type AdminAccount = Schemas["AdminAccountOut"];
export type AdminRole = Schemas["AdminRole"];
export type AdminStats = Schemas["AdminStats"];
export type PatientUser = Schemas["AdminUserOut"];
export type AuditEntry = Schemas["AuditEntryOut"];
export type FeatureFlag = Schemas["FeatureFlagOut"];
export type FeatureFlagRules = Schemas["FeatureFlagRules"];
export type FlagTargets = Schemas["FlagTargets"];
export type IntegrationAdmin = Schemas["IntegrationAdminOut"];
export type FoodSourceStatus = Schemas["FoodSourceStatusOut"];
export type CodeSourceStatus = Schemas["CodeSourceStatusOut"];
export type SupplementSourceStatus = Schemas["SupplementSourceStatusOut"];
export type OperatorAssignee = Schemas["OperatorAssigneeOut"];

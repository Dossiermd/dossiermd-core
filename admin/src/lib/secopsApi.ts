import { apiRequest, stepUpHeaders } from "./api";
import type {
  AlertState,
  BlockLevel,
  EntityType,
  RuleCategory,
  SecopsActivityOut,
  SecopsAlertDetailOut,
  SecopsAlertListOut,
  SecopsAlertTransitionRequest,
  SecopsBlockListOut,
  SecopsBlockOut,
  SecopsBlockPreviewOut,
  SecopsBlockRequest,
  SecopsEntityLookupRequest,
  SecopsEntityOut,
  SecopsEventListOut,
  SecopsHealthOut,
  SecopsMuteOut,
  SecopsMuteRequest,
  SecopsOverviewOut,
  SecopsPlantedEndedOut,
  SecopsPostureOut,
  SecopsRevokeTokenOut,
  SecopsRevokeTokenRequest,
  SecopsRuleListOut,
  SecopsSecureAccountOut,
  SecopsSecureAccountRequest,
  SecopsSensorListOut,
  Severity,
} from "./secopsTypes";
import type { OperatorAssignee } from "./types";

const BASE = "/admin/secops";

function query(params: Record<string, string | number | boolean | undefined>): string {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value !== undefined) q.set(key, String(value));
  const text = q.toString();
  return text ? `?${text}` : "";
}

// `endMute` and `liftBlock` answer 204, and useStepUp resolves undefined on cancel: they resolve
// true so a caller's `done === undefined` check means only a cancel.
export type { SecopsPlantedEndedOut };
export type SecureAccountResult = SecopsSecureAccountOut;

export const secopsApi = {
  health: () => apiRequest<SecopsHealthOut>(`${BASE}/health`),
  overview: (hours = 24) => apiRequest<SecopsOverviewOut>(`${BASE}/overview${query({ hours })}`),
  posture: () => apiRequest<SecopsPostureOut>(`${BASE}/posture`),
  activity: (hours = 24) => apiRequest<SecopsActivityOut>(`${BASE}/activity${query({ hours })}`),

  alerts: (params: {
    state?: AlertState;
    severity?: Severity;
    category?: RuleCategory;
    assignee?: string;
    limit?: number;
    offset?: number;
  } = {}) => apiRequest<SecopsAlertListOut>(`${BASE}/alerts${query(params)}`),
  alert: (id: string) => apiRequest<SecopsAlertDetailOut>(`${BASE}/alerts/${id}`),
  /** Step-up is needed to resolve a high or critical alert, or to reopen one on a panel entity type. */
  transitionAlert: (id: string, body: SecopsAlertTransitionRequest, receipt?: string) =>
    apiRequest<SecopsAlertDetailOut>(`${BASE}/alerts/${id}/transition`, {
      method: "POST",
      body,
      headers: receipt ? stepUpHeaders(receipt) : undefined,
    }),

  events: (params: {
    hours?: number;
    kind?: string;
    category?: string;
    route_class?: string;
    limit?: number;
    offset?: number;
  } = {}) => apiRequest<SecopsEventListOut>(`${BASE}/events${query(params)}`),

  lookupEntity: (body: SecopsEntityLookupRequest, receipt: string) =>
    apiRequest<SecopsEntityOut>(`${BASE}/entities/lookup`, { method: "POST", body, headers: stepUpHeaders(receipt) }),
  entity: (entityType: EntityType, entityKey: string, alertId: string, revealEmail = false) =>
    apiRequest<SecopsEntityOut>(
      `${BASE}/entities/${entityType}/${encodeURIComponent(entityKey)}${query({
        alert_id: alertId,
        reveal_email: revealEmail || undefined,
      })}`,
    ),

  /** Who the server accepts on an alert, and the names the alert queue shows. */
  assignees: () => apiRequest<OperatorAssignee[]>(`${BASE}/assignees`),

  rules: () => apiRequest<SecopsRuleListOut>(`${BASE}/rules`),
  createMute: (body: SecopsMuteRequest, receipt: string) =>
    apiRequest<SecopsMuteOut>(`${BASE}/mutes`, { method: "POST", body, headers: stepUpHeaders(receipt) }),
  endMute: (id: string, receipt: string) =>
    apiRequest<void>(`${BASE}/mutes/${id}`, { method: "DELETE", headers: stepUpHeaders(receipt) }).then(
      () => true as const,
    ),

  sensors: () => apiRequest<SecopsSensorListOut>(`${BASE}/sensors`),

  blocks: () => apiRequest<SecopsBlockListOut>(`${BASE}/blocks`),
  blockPreview: (level: BlockLevel, networkKey: string) =>
    apiRequest<SecopsBlockPreviewOut>(`${BASE}/blocks/preview${query({ level, network_key: networkKey })}`),
  createBlock: (body: SecopsBlockRequest, receipt: string) =>
    apiRequest<SecopsBlockOut>(`${BASE}/blocks`, { method: "POST", body, headers: stepUpHeaders(receipt) }),
  liftBlock: (id: string, receipt: string) =>
    apiRequest<void>(`${BASE}/blocks/${id}`, { method: "DELETE", headers: stepUpHeaders(receipt) }).then(
      () => true as const,
    ),

  secureAccount: (body: SecopsSecureAccountRequest, receipt: string) =>
    apiRequest<SecureAccountResult>(`${BASE}/respond/secure-account`, {
      method: "POST",
      body,
      headers: stepUpHeaders(receipt),
    }),
  revokeToken: (body: SecopsRevokeTokenRequest, receipt: string) =>
    apiRequest<SecopsRevokeTokenOut>(`${BASE}/respond/revoke-token`, {
      method: "POST",
      body,
      headers: stepUpHeaders(receipt),
    }),
};

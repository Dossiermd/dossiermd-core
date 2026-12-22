import { policyDeniedMessage, POLICY_DENIED_MESSAGE } from "@/lib/targetPolicy";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  DropletIcon,
  Footprints,
  HeartPulse,
  MapPin,
  RefreshCw,
  Scale,
  Smartphone,
  Trash2,
  Upload,
  Watch,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { BetaBadge } from "@/components/BetaBadge";
import { PollReadError } from "@/components/PollReadError";
import { PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { LoadingScreen, Spinner } from "@/components/ui/feedback";
import { IconTile, SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { useFeatureFlags } from "@/lib/featureFlags";
import {
  BETA_INTEGRATIONS,
  POLAR_HISTORY_NOTE,
  cloudPrecedenceNote,
  cloudPrecedenceErrorNote,
  offerBetaNote,
  DISCONTINUED_STATUS,
  integrationFlagKey,
  integrationStatus,
  integrationSyncMessage,
  connectActionLabel,
  retiredConnectNote,
  AUTHORIZE_URL_REFUSED,
  safeAuthorizeUrl,
} from "@/lib/integrations";
import { useUnitRole } from "@/lib/roles";
import type { Integration } from "@/lib/types";
import { formatDate, formatDateTime } from "@/lib/utils";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

type Tone = React.ComponentProps<typeof IconTile>["tone"];

/** Where the LibreView pull actually runs, and why it isn't here.
 *
 *  The web app deliberately collects no LibreView credentials. The pull has to happen somewhere,
 *  and on a phone it happens on the user's own device, from their own IP, with the password sealed
 *  in the platform keystore — the browser can't do that (it can't even reach api.libreview.io;
 *  CORS), so the web equivalent would mean posting a reusable medical-account password to us and
 *  pulling every user's LibreLinkUp login from one server IP. We'd rather send people to the app.
 *
 *  Enforced by tests/test_libreview_client_policy.py.
 */
function LibreViewOnDeviceNote() {
  return (
    <div className="space-y-2 rounded-xl border border-border bg-muted/40 p-4">
      <p className="text-sm font-semibold">Set this up in the DossierMD app</p>
      <p className="text-xs text-muted-foreground">
        The phone app signs in to LibreView from your own device and your own IP address, and seals
        your password in the phone&rsquo;s secure keystore — it never reaches this server, only the
        glucose readings do. Open <span className="font-medium">Integrations</span> in the app and
        choose <span className="font-medium">LibreView on this device</span>; readings then flow
        into the same charts you&rsquo;re looking at here.
      </p>
    </div>
  );
}

/** The OAuth wearable connectors whose backend is built (app/services/oauth_health.py).
 *  An operator enables one by setting its client id/secret; if unset, /authorize 400s
 *  and we surface that inline. */
export const OAUTH_PROVIDERS: {
  key: string;
  name: string;
  subtitle: string;
  icon: ReactNode;
  tone: Tone;
}[] = [
  { key: "withings", name: "Withings", subtitle: "Scale, blood pressure, temperature", icon: <Scale />, tone: "sage" },
  { key: "oura", name: "Oura", subtitle: "Ring — heart rate, SpO₂, sleep", icon: <HeartPulse />, tone: "clay" },
  { key: "fitbit", name: "Fitbit", subtitle: "Activity, heart rate, SpO₂, weight", icon: <Footprints />, tone: "teal" },
  { key: "dexcom", name: "Dexcom", subtitle: "Continuous glucose monitor", icon: <DropletIcon />, tone: "ochre" },
  { key: "strava", name: "Strava", subtitle: "Runs, rides & workouts — incl. GPS routes", icon: <MapPin />, tone: "plum" },
  { key: "polar", name: "Polar", subtitle: "Heart rate, HRV, SpO₂, temperature, sleep and exercises", icon: <Watch />, tone: "steel" },
];

function WearableConnector({
  familyId,
  memberId,
  provider,
  integrations,
  offered,
}: {
  familyId: string;
  memberId: string;
  provider: (typeof OAUTH_PROVIDERS)[number];
  integrations: Integration[];
  offered: boolean;
}) {
  const betaOfferNote = offerBetaNote(provider.key, provider.name, offered);
  const retired = retiredConnectNote(provider.key, offered);
  const [busy, setBusy] = useState(false);
  const { canManage } = useUnitRole();
  const connected = integrations.filter(
    (i) => i.provider === provider.key && i.member_id === memberId,
  );

  const start = async () => {
    setBusy(true);
    try {
      const { authorize_url } = await api.oauthAuthorize(familyId, provider.key, memberId);
      const url = safeAuthorizeUrl(authorize_url);
      if (!url) throw new Error(AUTHORIZE_URL_REFUSED);
      // Stash the pending connect so /integrations/callback can finish it after the redirect.
      sessionStorage.setItem(
        "dm_oauth",
        JSON.stringify({ familyId, provider: provider.key, memberId }),
      );
      window.location.href = url;
    } catch (err) {
      setBusy(false);
      toast.error(
        err instanceof ApiError || (err instanceof Error && err.message === AUTHORIZE_URL_REFUSED)
          ? err.message
          : `Could not start connecting ${provider.name}.`,
      );
    }
  };

  return (
    <div className="rounded-xl border border-border bg-muted/40 p-3">
      <ConnectorHeader
        icon={provider.icon}
        tone={provider.tone}
        title={provider.name}
        beta={BETA_INTEGRATIONS.has(provider.key) && !retired}
        subtitle={provider.subtitle}
        action={canManage && offered && !retired ? (
          <Button variant="outline" size="sm" onClick={start} disabled={busy}>
            {busy && <Spinner className="size-4" />}
            {connectActionLabel(integrations, provider.key, memberId)}
          </Button>
        ) : undefined}
      />
      {!retired && connected.length === 0 && cloudPrecedenceNote(provider.key) && (
        <p className="mt-2 text-xs text-muted-foreground">{cloudPrecedenceNote(provider.key)}</p>
      )}
      {provider.key === "polar" && connected.length === 0 && (
        <p className="mt-2 text-xs text-muted-foreground">{POLAR_HISTORY_NOTE}</p>
      )}
      {betaOfferNote && <p className="mt-2 text-xs text-muted-foreground">{betaOfferNote}</p>}
      {retired && <p className="mt-2 text-xs text-muted-foreground">{retired}</p>}
      {connected.map((it) => (
        <div className="mt-3" key={it.id}>
          <IntegrationRow familyId={familyId} it={it} />
        </div>
      ))}
    </div>
  );
}

function IntegrationRow({ familyId, it }: { familyId: string; it: Integration }) {
  useFormatPreferences();
  const qc = useQueryClient();
  // Sync/remove hit admin-only endpoints (require_family_admin) — hide them below admin.
  const { canManage } = useUnitRole();
  const [confirm, setConfirm] = useState(false);
  const presentation = integrationStatus(it);
  const refresh = () => qc.invalidateQueries({ queryKey: ["integrations", familyId] });

  const sync = useMutation({
    mutationFn: () => api.syncIntegration(familyId, it.id),
    onSuccess: (res) => {
      refresh();
      qc.invalidateQueries({ queryKey: ["measurements", familyId] });
      // A row that came back in `error` is a failure whatever pulled it — never a green toast.
      if (res.status === DISCONTINUED_STATUS) {
        toast.message(integrationSyncMessage(res));
      } else if (res.last_error === "policy_denied") {
        toast.error(POLICY_DENIED_MESSAGE);
      } else if (res.status === "error") {
        toast.error(res.last_error ?? "Sync failed.");
      } else {
        toast.success(integrationSyncMessage(res));
      }
    },
    onError: (err) => toast.error(err instanceof ApiError && err.status === 404
      ? POLICY_DENIED_MESSAGE : "Sync failed."),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteIntegration(familyId, it.id),
    onSuccess: () => {
      refresh();
      toast.success("Integration removed");
    },
    onError: () => toast.error("Could not remove."),
  });

  return (
    <div className="flex items-center gap-3 rounded-xl border border-border bg-muted/40 p-3">
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <p className="text-sm font-semibold">{it.member_name ?? "Member"}</p>
          <Badge variant={it.status === "error" ? "destructive" : "default"}>
            {presentation.label}
          </Badge>
          {it.beta && <BetaBadge />}
          {it.reading_count > 0 && (
            <span className="text-xs text-muted-foreground">{it.reading_count} reading(s)</span>
          )}
        </div>
        <p className="text-xs text-muted-foreground">
          {it.last_synced_at
            ? `Last synced ${formatDateTime(it.last_synced_at)}`
            : "Not synced yet"}
          {it.last_error && !policyDeniedMessage(it.last_error) ? ` · ${it.last_error}` : ""}
        </p>
        {policyDeniedMessage(it.last_error) && <p className="text-xs text-muted-foreground">{POLICY_DENIED_MESSAGE}</p>}
        {cloudPrecedenceNote(it.provider, it.status) && (
          <p className="mt-2 text-xs text-muted-foreground">
            {cloudPrecedenceNote(it.provider, it.status)}
          </p>
        )}
        {cloudPrecedenceErrorNote(it.provider, it.status) && (
          <p className="mt-1 text-xs text-destructive">
            {cloudPrecedenceErrorNote(it.provider, it.status)}
          </p>
        )}
        {it.provider === "polar" && (
          <p className="mt-2 text-xs text-muted-foreground">{POLAR_HISTORY_NOTE}</p>
        )}
      </div>
      {canManage && (
        <>
          {presentation.canSync && (
            <Button variant="ghost" size="sm" onClick={() => sync.mutate()} disabled={sync.isPending}>
              <RefreshCw /> Sync now
            </Button>
          )}
          <Button variant="ghost" size="icon" aria-label="Remove" onClick={() => setConfirm(true)}>
            <Trash2 />
          </Button>
          <ConfirmDialog
            open={confirm}
            onOpenChange={setConfirm}
            destructive
            title="Remove this integration?"
            description="We'll stop pulling new readings. Readings already imported stay."
            confirmLabel="Remove"
            loading={remove.isPending}
            onConfirm={() => remove.mutate()}
          />
        </>
      )}
    </div>
  );
}

/** The icon + name + subtitle header shared by every connector card (the design's
 *  connector row). */
function ConnectorHeader({
  beta = false,
  icon,
  tone,
  title,
  subtitle,
  action,
}: {
  beta?: boolean;
  icon: React.ReactNode;
  tone: React.ComponentProps<typeof IconTile>["tone"];
  title: string;
  subtitle: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex items-center gap-3">
      <IconTile tone={tone} size={44} className="rounded-[13px] [&_svg]:size-[22px]">
        {icon}
      </IconTile>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <p className="text-[15px] font-semibold">{title}</p>
          {beta && <BetaBadge />}
        </div>
        <p className="text-[12px] font-medium text-muted-foreground">{subtitle}</p>
      </div>
      {action}
    </div>
  );
}

export function IntegrationsPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const familyId = activeUnit?.id;
  const { canManage } = useUnitRole();
  // Operators can disable/target an integration for a user cohort (admin → Integrations).
  // Off ⇒ hide the card. Keyed as `integration_<key>` (twin: lib/integrations.ts).
  const flag = useFeatureFlags();
  // Devices/integrations belong to a specific person — scope to the active person from the
  // header switcher (a CGM is one person's, not the whole family's).
  const { activeMemberId } = useActiveMember();

  const integrations = useQuery({
    queryKey: ["integrations", familyId],
    queryFn: () => api.listIntegrations(familyId!),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const healthSources = useQuery({
    queryKey: ["health-sources", familyId, activeMemberId],
    queryFn: () => api.listHealthSources(familyId!, activeMemberId || undefined),
    enabled: !!familyId && !!activeMemberId,
  });
  if (!activeUnit) return <LoadingScreen />;
  const memberId =
    activeMemberId ||
    members.data?.find((m) => m.user_id === user?.id)?.id ||
    members.data?.[0]?.id ||
    "";
  const selfName = members.data?.find((m) => m.id === memberId)?.display_name ?? "this person";
  const libre = (integrations.data ?? []).filter(
    (i) => i.provider === "libreview" && i.member_id === memberId,
  );
  const visibleOAuth = OAUTH_PROVIDERS.filter(
    (provider) =>
      flag(integrationFlagKey(provider.key)) ||
      (integrations.data ?? []).some(
        (integration) =>
          integration.provider === provider.key && integration.member_id === memberId,
      ),
  );

  const syncedReadings = (healthSources.data ?? []).reduce((sum, s) => sum + s.reading_count, 0);
  const syncDates = (healthSources.data ?? [])
    .map((s) => s.last_synced_at)
    .filter((d): d is string => !!d)
    .sort();
  const lastSync = syncDates[syncDates.length - 1];

  return (
    <div className="">
      <PageHeader
        title="Integrations"
        description="Ongoing, automated connections for the selected person (use the switcher top-right to change who) — wearables, CGMs and phone sync. Readings flow into your encrypted record; you can disconnect any source instantly."
      />

      {/* This page owns ONGOING connections only; one-off files live on /import-data.
          Someone who came here to import an export needs that pointer before they scroll. */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-muted/40 p-4">
        <p className="text-sm text-muted-foreground">
          Have a file to bring in — an Apple Health export, or a Garmin, Dexcom or LibreView CSV?
          Those are imported on the Import data page.
        </p>
        <Link to="/import-data" className={buttonVariants({ variant: "outline", size: "sm" })}>
          <Upload /> Go to Import data
        </Link>
      </div>

      <div className="space-y-4">
        {/* A failed read is not "nothing connected": every card below reads this list, and the
            LibreView card's existing connection is a live sync holding credentials. */}
        {integrations.isError && (
          <PollReadError
            message={
              integrations.data
                ? "Couldn't refresh connected apps and devices, so what's shown may be out of date. This check did not connect or disconnect anything."
                : "Couldn't check connected apps and devices. This check did not connect or disconnect anything."
            }
            onRetry={() => void integrations.refetch()}
            checking={integrations.isFetching}
          />
        )}

        {/* Health Connect / HealthKit — the phone apps read the hub on-device and push only
            readings, so on web this is set-up guidance rather than a connector. */}
        {flag(integrationFlagKey("health_connect")) && (
          <SectionCard>
            <ConnectorHeader
              icon={<Smartphone />}
              tone="steel"
              title="Sync from your phone"
              subtitle="via Health Connect / HealthKit"
            />
            {(syncedReadings > 0 || lastSync) && (
              <div className="mt-3 inline-flex items-center gap-1.5 rounded-full bg-sage-tint px-3 py-1 text-[11.5px] font-semibold text-sage">
                <CheckCircle2 className="size-3.5" /> Synced
                {/* A phone that shares only sleep has no readings, but it has synced. */}
                {syncedReadings > 0 &&
                  ` ${syncedReadings} reading${syncedReadings === 1 ? "" : "s"}`}
                {lastSync ? ` · ${formatDate(lastSync)}` : ""}
              </div>
            )}
            <p className="mt-3 text-sm text-muted-foreground">
              Install the DossierMD mobile app and tap <span className="font-medium">Sync</span> on
              the Health screen. Your phone reads the data on-device and sends only the readings — no
              credentials are stored on the server.
            </p>
          </SectionCard>
        )}

        {/* Samsung Health — reaches us through Health Connect; on-device sync is the Android app,
            so on web this is set-up guidance. */}
        {flag(integrationFlagKey("samsung_health")) && (
          <SectionCard>
            <ConnectorHeader
              icon={<Smartphone />}
              tone="steel"
              title="Samsung Health"
              subtitle="via Health Connect (Android)"
            />
            <p className="mt-3 text-sm text-muted-foreground">
              On a Samsung phone, install the DossierMD Android app and turn on Samsung Health →
              Health Connect sharing (in Samsung Health: Settings → Health Connect). Its readings
              then sync automatically and are labelled{" "}
              <span className="font-medium text-foreground">Samsung Health</span>.
            </p>
          </SectionCard>
        )}

        {/* LibreView CGM */}
        {flag(integrationFlagKey("libreview")) && (
        <SectionCard>
          <ConnectorHeader
            icon={<DropletIcon />}
            tone="teal"
            title="LibreView"
            subtitle="FreeStyle Libre CGM — sync runs in the DossierMD phone app"
          />
          <div className="mt-4 space-y-3">
            {/* A connection made before web dropped its connect form is a LIVE server-side sync
                holding this person's LibreView credentials. It stays listed here — with its Sync
                now / Remove controls — so nobody is stranded with a sync they can't switch off
                from the app they're looking at. */}
            {libre.length > 0 &&
              libre.map((it) => <IntegrationRow key={it.id} familyId={activeUnit.id} it={it} />)}
            <LibreViewOnDeviceNote />
            <div className="space-y-2 rounded-xl border border-border bg-muted/40 p-3">
              <p className="text-sm font-semibold">Need your past weeks of data?</p>
              <p className="text-xs text-muted-foreground">
                Live sync (in the app) only captures the most recent readings LibreView shares —
                about the last few hours — then keeps them flowing going forward. To load the full
                history you’ve already worn, download your data from{" "}
                <span className="font-mono text-xs">libreview.com</span> → account →{" "}
                <em>Download glucose data</em>, then import that CSV on the{" "}
                <Link to="/import-data" className="font-medium underline underline-offset-2">
                  Import data
                </Link>{" "}
                page.
              </p>
            </div>
          </div>
        </SectionCard>
        )}

        {/* OAuth wearables — only the providers the operator has enabled for this user */}
        {visibleOAuth.length > 0 && (
        <SectionCard label="Wearables & devices">
          <p className="text-[12px] font-medium leading-relaxed text-muted-foreground">
            Connect a wearable to pull readings automatically for{" "}
            <span className="font-semibold text-foreground">{selfName}</span>. You’ll be sent to the
            provider to approve, then back here. Each server enables the providers its
            operator has configured.
          </p>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {visibleOAuth
              .filter(
                (provider) =>
                  canManage ||
                  (integrations.data ?? []).some(
                    (integration) =>
                      integration.provider === provider.key && integration.member_id === memberId,
                  ),
              )
              .map((p) => (
                <WearableConnector
                  key={p.key}
                  familyId={activeUnit.id}
                  memberId={memberId}
                  provider={p}
                  integrations={integrations.data ?? []}
                  offered={flag(integrationFlagKey(p.key))}
                />
              ))}
          </div>
          {!canManage && (
            <p className="mt-3 text-sm text-muted-foreground">
              Only owners and admins can connect wearables.
            </p>
          )}
        </SectionCard>
        )}
      </div>
    </div>
  );
}

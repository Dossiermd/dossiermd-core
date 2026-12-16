-- Generated from the database the pre-split migration chain built.
-- The core baseline: see migrations/versions/0001_core_baseline.py. Do not edit by hand.

--
-- PostgreSQL database dump
--


--
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

--
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: -
--

--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--

--
-- Name: actortype; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.actortype AS ENUM (
    'user',
    'admin',
    'worker',
    'system'
);

--
-- Name: biologicalsex; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.biologicalsex AS ENUM (
    'female',
    'male',
    'intersex',
    'unknown'
);

--
-- Name: connectionstatus; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.connectionstatus AS ENUM (
    'pending',
    'accepted',
    'rejected',
    'revoked'
);

--
-- Name: documenttype; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.documenttype AS ENUM (
    'letter',
    'lab_report',
    'imaging',
    'sleep_study',
    'discharge_summary',
    'prescription',
    'vaccination_record',
    'insurance',
    'other',
    'email'
);

--
-- Name: eventstatus; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.eventstatus AS ENUM (
    'scheduled',
    'completed',
    'cancelled',
    'missed'
);

--
-- Name: eventtype; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.eventtype AS ENUM (
    'appointment',
    'test',
    'screening',
    'vaccination',
    'treatment',
    'review',
    'medication',
    'measurement',
    'supplement',
    'sleep',
    'cycle',
    'fitness_class',
    'assessment',
    'checkin',
    'journal',
    'other',
    'class'
);

--
-- Name: inheritancepattern; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.inheritancepattern AS ENUM (
    'autosomal_dominant',
    'autosomal_recessive',
    'x_linked',
    'mitochondrial',
    'multifactorial',
    'unknown'
);

--
-- Name: invitationstatus; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.invitationstatus AS ENUM (
    'pending',
    'accepted',
    'revoked'
);

--
-- Name: linkstatus; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.linkstatus AS ENUM (
    'pending',
    'confirmed',
    'removed'
);

--
-- Name: parsestatus; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.parsestatus AS ENUM (
    'pending',
    'processing',
    'parsed',
    'failed',
    'skipped'
);

--
-- Name: recordtype; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.recordtype AS ENUM (
    'condition',
    'medication',
    'allergy',
    'intolerance',
    'procedure',
    'visit',
    'incident',
    'lab_result',
    'immunization',
    'family_history',
    'note'
);

--
-- Name: recurrenceunit; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.recurrenceunit AS ENUM (
    'day',
    'week',
    'month',
    'year'
);

--
-- Name: relationtype; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.relationtype AS ENUM (
    'parent',
    'sibling',
    'partner'
);

--
-- Name: role; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.role AS ENUM (
    'owner',
    'admin',
    'member',
    'viewer'
);

--
-- Name: sharestatus; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.sharestatus AS ENUM (
    'active',
    'revoked'
);

--
-- Name: a5_document_privacy(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_document_privacy() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE private boolean;
BEGIN
  private := OLD.exclude_from_processing OR EXISTS
    (SELECT 1 FROM record_document_links l JOIN medical_records r ON r.id=l.record_id
      WHERE (l.document_id=OLD.id OR l.collection_id=OLD.collection_id)
        AND r.exclude_from_processing);
  IF TG_OP='UPDATE' THEN
    private := private OR NEW.exclude_from_processing;
    IF private THEN NEW.exclude_from_processing := true; END IF;
  END IF;
  IF private THEN PERFORM a5_retire_document(OLD.family_id, OLD.id); END IF;
  IF TG_OP='DELETE' THEN RETURN OLD; END IF;
  IF private AND NEW.collection_id IS NOT NULL THEN
    UPDATE document_share_links SET revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
      WHERE family_id=NEW.family_id AND collection_id=NEW.collection_id;
  END IF;
  RETURN NEW;
END $$;

--
-- Name: a5_hub_privacy(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_hub_privacy() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE inherited boolean; source_private boolean;
BEGIN
  inherited := COALESCE(NEW.inherited_private, false);
  IF TG_OP='UPDATE' THEN
    inherited := inherited OR OLD.inherited_private;
    IF OLD.record_id IS NOT NULL THEN
      SELECT exclude_from_processing INTO source_private FROM medical_records
      WHERE id=OLD.record_id FOR SHARE;
      inherited := inherited OR COALESCE(source_private, false);
    END IF;
  END IF;
  IF NEW.record_id IS NOT NULL THEN
    SELECT exclude_from_processing INTO source_private FROM medical_records
    WHERE id=NEW.record_id FOR SHARE;
    inherited := inherited OR COALESCE(source_private, false);
  END IF;
  NEW.inherited_private := inherited;
  RETURN NEW;
END $$;

--
-- Name: a5_hub_retire(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_hub_retire() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  IF NEW.inherited_private THEN
    UPDATE profile_share_links SET revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
    WHERE family_id=NEW.family_id AND (hub_ref=NEW.id::text OR hub_ref=NEW.record_id::text
      OR hub_ref LIKE 'r:' || NEW.record_id::text || ':%');
  END IF;
  RETURN NEW;
END $$;

--
-- Name: a5_link_privacy(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_link_privacy() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE link record; did uuid; private boolean;
BEGIN
  FOR link IN SELECT * FROM jsonb_to_recordset(
    CASE TG_OP WHEN 'INSERT' THEN jsonb_build_array(to_jsonb(NEW))
      WHEN 'DELETE' THEN jsonb_build_array(to_jsonb(OLD))
      ELSE jsonb_build_array(to_jsonb(OLD), to_jsonb(NEW)) END
  ) AS x(family_id uuid, record_id uuid, document_id uuid, collection_id uuid)
    ORDER BY record_id
  LOOP
    SELECT exclude_from_processing INTO private FROM medical_records
      WHERE id=link.record_id FOR SHARE;
    IF COALESCE(private, false) THEN
      FOR did IN SELECT id FROM documents WHERE family_id=link.family_id
        AND (id=link.document_id OR collection_id=link.collection_id) ORDER BY id
      LOOP
        UPDATE documents SET exclude_from_processing=true WHERE id=did;
        PERFORM a5_retire_document(link.family_id, did);
      END LOOP;
      UPDATE document_share_links SET revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
        WHERE family_id=link.family_id AND collection_id=link.collection_id;
    END IF;
  END LOOP;
  IF TG_OP='DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;

--
-- Name: a5_new_collection_dependency(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_new_collection_dependency() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('dm_family_crypto:' || NEW.family_id::text));
  IF TG_TABLE_NAME='documents' AND NEW.collection_id IS NOT NULL THEN
    PERFORM r.id FROM medical_records r
      WHERE r.family_id=NEW.family_id AND EXISTS (
        SELECT 1 FROM record_document_links l WHERE l.family_id=NEW.family_id
          AND l.collection_id=NEW.collection_id AND l.record_id=r.id)
      ORDER BY r.id FOR SHARE OF r;
    NEW.exclude_from_processing := NEW.exclude_from_processing OR EXISTS (
      SELECT 1 FROM record_document_links l JOIN medical_records r ON r.id=l.record_id
      WHERE l.family_id=NEW.family_id AND l.collection_id=NEW.collection_id
        AND r.exclude_from_processing);
    IF NEW.exclude_from_processing THEN
      UPDATE document_share_links SET revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
        WHERE family_id=NEW.family_id AND collection_id=NEW.collection_id;
    END IF;
  END IF;
  RETURN NEW;
END $$;

--
-- Name: a5_panel_privacy(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_panel_privacy() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE inherited boolean; private boolean;
BEGIN
  inherited := NEW.exclude_from_processing;
  IF TG_OP='UPDATE' AND OLD.document_id IS NOT NULL THEN
    SELECT exclude_from_processing INTO private FROM documents WHERE id=OLD.document_id FOR SHARE;
    inherited := inherited OR COALESCE(private, false);
  END IF;
  IF NEW.document_id IS NOT NULL THEN
    SELECT exclude_from_processing INTO private FROM documents WHERE id=NEW.document_id FOR SHARE;
    inherited := inherited OR COALESCE(private, false);
  END IF;
  NEW.exclude_from_processing := inherited;
  RETURN NEW;
END $$;

--
-- Name: a5_record_privacy(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_record_privacy() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  IF TG_OP='DELETE' THEN
    PERFORM a5_restrict_record(OLD.family_id, OLD.id, OLD.exclude_from_processing);
    RETURN OLD;
  END IF;
  IF NEW.exclude_from_processing OR (OLD.is_hereditary AND NOT NEW.is_hereditary) THEN
    PERFORM a5_restrict_record(OLD.family_id, OLD.id, NEW.exclude_from_processing);
  END IF;
  RETURN NEW;
END $$;

--
-- Name: a5_restrict_record(uuid, uuid, boolean); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_restrict_record(fid uuid, rid uuid, private boolean) RETURNS void
    LANGUAGE plpgsql
    AS $$
DECLARE did uuid;
BEGIN
  IF private THEN
    UPDATE hubs SET inherited_private=true WHERE family_id=fid AND record_id=rid;
    UPDATE profile_share_links SET revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
    WHERE family_id=fid AND ((',' || condition_ids || ',') LIKE '%,' || rid::text || ',%'
      OR hub_ref=rid::text OR hub_ref LIKE 'r:' || rid::text || ':%'
      OR hub_ref IN (SELECT id::text FROM hubs WHERE family_id=fid AND record_id=rid));
    FOR did IN SELECT d.id FROM documents d WHERE d.family_id=fid AND EXISTS
      (SELECT 1 FROM record_document_links l WHERE l.family_id=fid AND l.record_id=rid
        AND (l.document_id=d.id OR l.collection_id=d.collection_id)) ORDER BY d.id
    LOOP
      UPDATE documents SET exclude_from_processing=true WHERE id=did;
      PERFORM a5_retire_document(fid, did);
    END LOOP;
    UPDATE document_share_links SET revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
    WHERE family_id=fid AND collection_id IN
      (SELECT collection_id FROM record_document_links WHERE family_id=fid AND record_id=rid);
  END IF;
  UPDATE shared_records SET status='revoked', cek_wrapped_recipient=NULL
  WHERE owner_family_id=fid AND source_record_id=rid;
END $$;

--
-- Name: a5_retire_document(uuid, uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.a5_retire_document(fid uuid, did uuid) RETURNS void
    LANGUAGE plpgsql
    AS $$
BEGIN
  UPDATE document_share_links SET revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
  WHERE family_id=fid AND (document_id=did OR collection_id IN
    (SELECT collection_id FROM documents WHERE id=did AND family_id=fid));
  UPDATE lab_panels SET exclude_from_processing=true
  WHERE family_id=fid AND document_id=did AND NOT exclude_from_processing;
END $$;

--
-- Name: erasure_ledger_bump_revision(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.erasure_ledger_bump_revision() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    UPDATE erasure_ledger_checkpoints SET history_revision = history_revision + 1;
    RETURN NULL;
END;
$$;

--
-- Name: erasure_request_identity_changed(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.erasure_request_identity_changed() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF OLD.id IS DISTINCT FROM NEW.id OR OLD.scope IS DISTINCT FROM NEW.scope OR OLD.target_family_id IS DISTINCT FROM NEW.target_family_id OR OLD.target_member_id IS DISTINCT FROM NEW.target_member_id OR OLD.target_user_id IS DISTINCT FROM NEW.target_user_id OR OLD.accepted_at IS DISTINCT FROM NEW.accepted_at OR (OLD.options ->> 'stays') IS DISTINCT FROM (NEW.options ->> 'stays') THEN
        UPDATE erasure_ledger_checkpoints SET history_revision = history_revision + 1;
    END IF;
    RETURN NULL;
END;
$$;

--
-- Name: account_rescue_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_rescue_links (
    user_id uuid NOT NULL,
    purpose character varying(20) NOT NULL,
    token_hash character varying(64) NOT NULL,
    restore_email character varying(320),
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    id uuid NOT NULL
);

--
-- Name: admin_enrollment_capabilities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_enrollment_capabilities (
    admin_user_id uuid NOT NULL,
    secret_hash character varying(64) NOT NULL,
    token_version integer NOT NULL,
    deployment_epoch uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    revoked_at timestamp with time zone,
    id uuid NOT NULL
);

--
-- Name: admin_security_notices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_security_notices (
    admin_user_id uuid NOT NULL,
    session_id uuid,
    event_key character varying(128) NOT NULL,
    kind character varying(32) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    mail_attempted_at timestamp with time zone,
    id uuid NOT NULL
);

--
-- Name: admin_session_assurance; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_session_assurance (
    session_id uuid NOT NULL,
    admin_user_id uuid NOT NULL,
    credential_id uuid NOT NULL,
    token_version integer NOT NULL,
    uv_verified_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: admin_step_up_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_step_up_receipts (
    secret_hash character varying(64) NOT NULL,
    admin_user_id uuid NOT NULL,
    session_id uuid NOT NULL,
    browser_context_id uuid NOT NULL,
    context_epoch bigint NOT NULL,
    token_version integer NOT NULL,
    deployment_epoch uuid NOT NULL,
    purpose character varying(32) NOT NULL,
    target character varying(36) NOT NULL,
    verified_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    id uuid NOT NULL,
    CONSTRAINT ck_admin_receipt_epoch CHECK ((context_epoch >= 0)),
    CONSTRAINT ck_admin_receipt_purpose CHECK (((purpose)::text = ANY ((ARRAY['operator_manage'::character varying, 'operator_factor_reset'::character varying, 'retention_change'::character varying, 'audit_prune'::character varying, 'destructive'::character varying, 'security_response'::character varying, 'patient_erase'::character varying, 'agent_key'::character varying])::text[])))
);

--
-- Name: admin_users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_users (
    email character varying(320) NOT NULL,
    password_hash character varying(255) NOT NULL,
    display_name character varying(200) NOT NULL,
    role character varying(32) NOT NULL,
    is_active boolean NOT NULL,
    token_version integer DEFAULT 0 NOT NULL,
    last_login_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: admin_webauthn_challenges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_webauthn_challenges (
    admin_user_id uuid NOT NULL,
    purpose character varying(16) NOT NULL,
    challenge bytea NOT NULL,
    token_version integer NOT NULL,
    deployment_epoch uuid NOT NULL,
    browser_context_id uuid NOT NULL,
    context_epoch bigint NOT NULL,
    rp_id character varying(253) NOT NULL,
    origin character varying(512) NOT NULL,
    password_fingerprint character varying(64),
    capability_id uuid,
    session_id uuid,
    step_up_purpose character varying(32),
    step_up_target character varying(36),
    failed_attempts integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    id uuid NOT NULL,
    CONSTRAINT ck_admin_challenge_attempts CHECK (((failed_attempts >= 0) AND (failed_attempts <= 5))),
    CONSTRAINT ck_admin_challenge_binding CHECK (((((purpose)::text = 'enrollment'::text) AND (capability_id IS NOT NULL) AND (session_id IS NULL) AND (password_fingerprint IS NOT NULL) AND (step_up_purpose IS NULL) AND (step_up_target IS NULL)) OR (((purpose)::text = 'signin'::text) AND (capability_id IS NULL) AND (session_id IS NULL) AND (password_fingerprint IS NOT NULL) AND (step_up_purpose IS NULL) AND (step_up_target IS NULL)) OR (((purpose)::text = 'step_up'::text) AND (capability_id IS NULL) AND (session_id IS NOT NULL) AND (password_fingerprint IS NULL) AND (step_up_target IS NOT NULL) AND ((step_up_purpose)::text = ANY ((ARRAY['operator_manage'::character varying, 'operator_factor_reset'::character varying, 'retention_change'::character varying, 'audit_prune'::character varying, 'destructive'::character varying, 'security_response'::character varying, 'patient_erase'::character varying, 'agent_key'::character varying])::text[]))))),
    CONSTRAINT ck_admin_challenge_epoch CHECK ((context_epoch >= 0)),
    CONSTRAINT ck_admin_challenge_purpose CHECK (((purpose)::text = ANY ((ARRAY['signin'::character varying, 'enrollment'::character varying, 'step_up'::character varying])::text[])))
);

--
-- Name: admin_webauthn_credentials; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_webauthn_credentials (
    admin_user_id uuid NOT NULL,
    credential_id character varying(512) NOT NULL,
    public_key bytea NOT NULL,
    sign_count bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone,
    id uuid NOT NULL,
    CONSTRAINT ck_admin_credential_count CHECK ((sign_count >= 0))
);

--
-- Name: ai_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_jobs (
    family_id uuid NOT NULL,
    kind character varying(32) NOT NULL,
    payload json NOT NULL,
    dedup_key character varying(100),
    priority integer NOT NULL,
    status character varying(16) NOT NULL,
    attempts integer NOT NULL,
    error character varying(500),
    scheduled_at timestamp with time zone NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: api_usage_daily; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.api_usage_daily (
    key_id uuid NOT NULL,
    day date NOT NULL,
    requests integer NOT NULL,
    errors integer NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: archive_imports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.archive_imports (
    family_id uuid NOT NULL,
    fingerprint character varying(64) NOT NULL,
    filename character varying(255),
    requested_by uuid,
    last_imported_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: assessments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assessments (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    questionnaire_key character varying(40) NOT NULL,
    taken_on date NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: assistant_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assistant_messages (
    thread_id uuid NOT NULL,
    role character varying(16) NOT NULL,
    "position" integer NOT NULL,
    sent_at timestamp with time zone NOT NULL,
    content_ciphertext bytea NOT NULL,
    citations_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: assistant_thread_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assistant_thread_sources (
    family_id uuid NOT NULL,
    thread_id uuid NOT NULL,
    source_kind character varying(40) NOT NULL,
    source_id uuid NOT NULL,
    member_id uuid,
    id uuid NOT NULL
);

--
-- Name: assistant_thread_subjects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assistant_thread_subjects (
    family_id uuid NOT NULL,
    thread_id uuid NOT NULL,
    member_id uuid NOT NULL,
    id uuid NOT NULL
);

--
-- Name: assistant_threads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assistant_threads (
    family_id uuid NOT NULL,
    created_by uuid,
    member_id uuid,
    provenance_complete boolean DEFAULT false NOT NULL,
    title_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: audit_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_logs (
    actor_type public.actortype NOT NULL,
    actor_id character varying(200) NOT NULL,
    action character varying(40) NOT NULL,
    family_id uuid,
    resource character varying(200),
    reason character varying(500),
    retention_class character varying(20) DEFAULT 'standard'::character varying NOT NULL,
    evidence_ids json DEFAULT '[]'::json NOT NULL,
    format_version smallint DEFAULT '0'::smallint NOT NULL,
    ip character varying(64),
    client character varying(120),
    subject_key character varying(32),
    sink_pending boolean DEFAULT false NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: auth_security_notices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auth_security_notices (
    user_id uuid NOT NULL,
    session_id uuid,
    event_key character varying(160) NOT NULL,
    kind character varying(40) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    delivered_at timestamp with time zone,
    id uuid NOT NULL,
    CONSTRAINT ck_auth_security_notice_kind CHECK (((kind)::text = ANY ((ARRAY['session_reuse'::character varying, 'twofa_enable'::character varying, 'twofa_disable'::character varying, 'twofa_recovery_reissue'::character varying])::text[])))
);

--
-- Name: auth_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auth_sessions (
    realm character varying NOT NULL,
    user_id uuid,
    admin_user_id uuid,
    device_id uuid,
    device_epoch bigint,
    admin_install_hash character varying(64),
    token_version integer NOT NULL,
    issuer character varying NOT NULL,
    audience character varying NOT NULL,
    deployment_epoch uuid NOT NULL,
    transport character varying NOT NULL,
    browser_context_id uuid,
    browser_epoch bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    absolute_expires_at timestamp with time zone NOT NULL,
    last_refreshed_at timestamp with time zone NOT NULL,
    idle_expires_at timestamp with time zone NOT NULL,
    current_generation bigint DEFAULT '0'::bigint NOT NULL,
    revoked_at timestamp with time zone,
    revocation_reason character varying,
    reuse_alerted_at timestamp with time zone,
    id uuid NOT NULL,
    CONSTRAINT ck_auth_session_absolute CHECK ((absolute_expires_at >= created_at)),
    CONSTRAINT ck_auth_session_browser CHECK (((((transport)::text = 'browser'::text) AND (browser_context_id IS NOT NULL) AND (browser_epoch IS NOT NULL)) OR (((transport)::text = 'native'::text) AND (browser_context_id IS NULL) AND (browser_epoch IS NULL)))),
    CONSTRAINT ck_auth_session_browser_epoch CHECK ((browser_epoch >= 0)),
    CONSTRAINT ck_auth_session_device CHECK (((((realm)::text = 'user'::text) AND (device_id IS NOT NULL) AND (device_epoch IS NOT NULL) AND (admin_install_hash IS NULL)) OR (((realm)::text = 'admin'::text) AND (device_id IS NULL) AND (device_epoch IS NULL) AND (admin_install_hash IS NOT NULL)))),
    CONSTRAINT ck_auth_session_device_epoch CHECK ((device_epoch >= 0)),
    CONSTRAINT ck_auth_session_generation CHECK ((current_generation >= 0)),
    CONSTRAINT ck_auth_session_idle CHECK ((idle_expires_at <= absolute_expires_at)),
    CONSTRAINT ck_auth_session_principal CHECK (((((realm)::text = 'user'::text) AND (user_id IS NOT NULL) AND (admin_user_id IS NULL)) OR (((realm)::text = 'admin'::text) AND (admin_user_id IS NOT NULL) AND (user_id IS NULL)))),
    CONSTRAINT ck_auth_session_realm CHECK (((realm)::text = ANY ((ARRAY['user'::character varying, 'admin'::character varying])::text[]))),
    CONSTRAINT ck_auth_session_transport CHECK (((transport)::text = ANY ((ARRAY['native'::character varying, 'browser'::character varying])::text[])))
);

--
-- Name: break_glass_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.break_glass_grants (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    sections character varying(200) NOT NULL,
    delay_hours integer NOT NULL,
    include_private boolean NOT NULL,
    link_expires_days integer NOT NULL,
    active boolean NOT NULL,
    created_by_user_id uuid,
    wrapped_share_a bytea,
    wrapped_share_b bytea,
    wrapped_vault_bundle bytea,
    key_epoch integer DEFAULT 0 NOT NULL,
    epoch_released boolean DEFAULT false NOT NULL,
    wrapped_emergency_key bytea,
    sealed_approval bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: break_glass_requests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.break_glass_requests (
    grant_id uuid NOT NULL,
    family_id uuid NOT NULL,
    requested_by_user_id uuid,
    reason character varying(300),
    veto_deadline timestamp with time zone NOT NULL,
    status character varying(20) NOT NULL,
    vetoed_at timestamp with time zone,
    released_at timestamp with time zone,
    released_link_id uuid,
    release_epoch integer,
    member_name character varying(200),
    sections character varying(200),
    include_private boolean,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: browser_auth_contexts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.browser_auth_contexts (
    secret_hash character varying(64) NOT NULL,
    epoch bigint NOT NULL,
    state character varying NOT NULL,
    last_operation_id_hash character varying(64),
    last_operation_kind character varying,
    last_operation_result_epoch bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    id uuid NOT NULL,
    CONSTRAINT ck_browser_context_epoch CHECK ((epoch >= 0)),
    CONSTRAINT ck_browser_context_result_epoch CHECK ((last_operation_result_epoch >= 0)),
    CONSTRAINT ck_browser_context_state CHECK (((state)::text = ANY ((ARRAY['reserved'::character varying, 'active'::character varying, 'signed_out'::character varying])::text[])))
);

--
-- Name: calendar_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.calendar_events (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    record_id uuid,
    supplement_id uuid,
    treatment_cycle_id uuid,
    exclude_from_processing boolean DEFAULT false NOT NULL,
    event_type public.eventtype NOT NULL,
    metric_type character varying(40),
    custom_metric character varying(60),
    questionnaire_key character varying(40),
    schedule_active boolean DEFAULT true NOT NULL,
    scheduled_for date NOT NULL,
    scheduled_time character varying(5),
    timezone character varying(64),
    status public.eventstatus NOT NULL,
    completed_on date,
    recurrence_interval integer,
    recurrence_unit public.recurrenceunit,
    recurrence_weekdays character varying(20),
    recurrence_until date,
    recurrence_count integer,
    reminder_days_before integer NOT NULL,
    reminder_generated boolean NOT NULL,
    document_id uuid,
    external_uid_hash character varying(64),
    title_ciphertext bytea NOT NULL,
    notes_ciphertext bytea,
    location_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: care_provider_record_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.care_provider_record_links (
    family_id uuid NOT NULL,
    provider_id uuid NOT NULL,
    record_id uuid NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: care_providers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.care_providers (
    family_id uuid NOT NULL,
    member_id uuid,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: claim_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.claim_grants (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    issuer_user_id uuid NOT NULL,
    claimant_user_id uuid NOT NULL,
    token_hash character varying(64) NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    revoked_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_claim_grants_independent CHECK ((issuer_user_id <> claimant_user_id))
);

--
-- Name: clinical_data_repair_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.clinical_data_repair_state (
    family_id uuid NOT NULL,
    repair_key character varying(40) NOT NULL,
    phase character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    cursor uuid,
    registry_version integer DEFAULT 0 NOT NULL,
    processed_count integer DEFAULT 0 NOT NULL,
    ready_count integer DEFAULT 0 NOT NULL,
    unconvertible_count integer DEFAULT 0 NOT NULL,
    custom_count integer DEFAULT 0 NOT NULL,
    changed_count integer DEFAULT 0 NOT NULL,
    ambiguous_count integer DEFAULT 0 NOT NULL,
    private_skipped_count integer DEFAULT 0 NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_clinical_data_repair_catalog_counts CHECK (((changed_count >= 0) AND (ambiguous_count >= 0) AND (private_skipped_count >= 0))),
    CONSTRAINT ck_clinical_data_repair_counts CHECK (((processed_count >= 0) AND (ready_count >= 0) AND (unconvertible_count >= 0) AND (custom_count >= 0))),
    CONSTRAINT ck_clinical_data_repair_key CHECK (((repair_key)::text = ANY ((ARRAY['measurement_canonical_v1'::character varying, 'sleep_semantics_v1'::character varying, 'condition_catalog_tree_nut_v1'::character varying])::text[]))),
    CONSTRAINT ck_clinical_data_repair_phase CHECK (((phase)::text = ANY ((ARRAY['pending'::character varying, 'rows'::character varying, 'chunks'::character varying, 'rollups'::character varying, 'complete'::character varying, 'paused'::character varying])::text[])))
);

--
-- Name: code_source_status; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.code_source_status (
    source character varying(20) NOT NULL,
    status character varying(20) NOT NULL,
    schedule character varying(120),
    running_progress integer NOT NULL,
    last_import_at timestamp with time zone,
    last_import_seen integer NOT NULL,
    last_import_imported integer NOT NULL,
    last_import_skipped integer NOT NULL,
    last_error character varying(500),
    imported_release character varying(40),
    latest_release character varying(40),
    latest_release_url character varying(1000),
    release_checked_at timestamp with time zone,
    release_check_error character varying(500),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: connection_codes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.connection_codes (
    family_id uuid NOT NULL,
    token_hash character varying(64) NOT NULL,
    created_by_user_id uuid,
    created_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    id uuid NOT NULL
);

--
-- Name: cycle_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cycle_logs (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    logged_on date NOT NULL,
    exclude_from_processing boolean DEFAULT false NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cycle_preferences; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cycle_preferences (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    expected_cycle_length integer,
    expected_period_length integer,
    suppresses_ovulation boolean DEFAULT false NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: daily_checkins; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.daily_checkins (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    logged_on date NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: document_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_chunks (
    family_id uuid NOT NULL,
    document_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    content_version integer NOT NULL,
    embedder_id character varying,
    embedding_ciphertext bytea NOT NULL,
    chunk_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: document_collections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_collections (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    name character varying(400) NOT NULL,
    document_type character varying(40) NOT NULL,
    collection_date date,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: document_share_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_share_links (
    family_id uuid NOT NULL,
    document_id uuid,
    collection_id uuid,
    token character varying(64) NOT NULL,
    password_hash character varying(255),
    expires_at timestamp with time zone NOT NULL,
    created_by_user_id uuid,
    revoked_at timestamp with time zone,
    last_accessed_at timestamp with time zone,
    access_count integer NOT NULL,
    sealing character varying(8),
    blob_id uuid,
    auth_salt bytea,
    auth_verifier bytea,
    activated_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_document_share_links_one_target CHECK ((num_nonnulls(document_id, collection_id) = 1))
);

--
-- Name: documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.documents (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    collection_id uuid,
    filename character varying(400) NOT NULL,
    display_name character varying(400),
    filename_ciphertext bytea,
    content_type character varying(160) NOT NULL,
    size_bytes bigint NOT NULL,
    document_type public.documenttype NOT NULL,
    document_date date,
    tags json NOT NULL,
    content_ciphertext bytea NOT NULL,
    wrapped_file_dek bytea,
    storage_backend character varying(20) DEFAULT 'db'::character varying NOT NULL,
    storage_ref character varying(200),
    text_ciphertext bytea,
    extraction_metadata_ciphertext bytea,
    llm_candidates_ciphertext bytea,
    exclude_from_processing boolean NOT NULL,
    parse_status public.parsestatus NOT NULL,
    scan_status character varying(16) DEFAULT 'not_scanned'::character varying NOT NULL,
    file_available boolean DEFAULT true NOT NULL,
    extracted_count integer DEFAULT 0 NOT NULL,
    extraction_reviewed_at timestamp with time zone,
    extraction_review_method character varying(16),
    content_version integer NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_documents_review_method CHECK (((extraction_review_method IS NULL) OR ((extraction_review_method)::text = ANY ((ARRAY['explicit'::character varying, 'legacy_unknown'::character varying])::text[])))),
    CONSTRAINT ck_documents_size_nonnegative CHECK ((size_bytes >= 0))
);

--
-- Name: dose_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dose_logs (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    taken_at timestamp with time zone NOT NULL,
    kind character varying(20) NOT NULL,
    source character varying(20) NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: email_challenges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.email_challenges (
    purpose character varying(16) NOT NULL,
    email character varying(320) NOT NULL,
    user_id uuid,
    code_hmac character varying(64) NOT NULL,
    link_hash character varying(64) NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    payload json,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: emergency_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.emergency_snapshots (
    grant_id uuid NOT NULL,
    family_id uuid NOT NULL,
    blob_id uuid NOT NULL,
    epoch integer NOT NULL,
    as_of timestamp with time zone NOT NULL
);

--
-- Name: episodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.episodes (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: erasure_ledger_checkpoints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.erasure_ledger_checkpoints (
    id integer NOT NULL,
    ledger_id uuid NOT NULL,
    synced_sequence bigint NOT NULL,
    synced_hash character varying(64) NOT NULL,
    synced_count bigint NOT NULL,
    synced_last_entries integer NOT NULL,
    anchor_sequence bigint DEFAULT '0'::bigint NOT NULL,
    anchor_hash character varying(64),
    verify_sequence bigint NOT NULL,
    verify_offset integer NOT NULL,
    verify_page_entries integer NOT NULL,
    verified_count bigint NOT NULL,
    verified_revision bigint NOT NULL,
    history_revision bigint DEFAULT '0'::bigint NOT NULL,
    phase character varying(8) NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_erasure_ledger_checkpoint_phase CHECK (((phase)::text = ANY ((ARRAY['sync'::character varying, 'compare'::character varying, 'missing'::character varying, 'complete'::character varying])::text[]))),
    CONSTRAINT ck_erasure_ledger_checkpoint_singleton CHECK ((id = 1))
);

--
-- Name: erasure_ledger_checkpoints_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.erasure_ledger_checkpoints_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: erasure_ledger_checkpoints_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.erasure_ledger_checkpoints_id_seq OWNED BY public.erasure_ledger_checkpoints.id;

--
-- Name: erasure_ledger_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.erasure_ledger_entries (
    request_id uuid NOT NULL,
    sequence bigint NOT NULL,
    entry_offset integer NOT NULL,
    page_entries integer NOT NULL,
    page_hash character varying(64) NOT NULL,
    scope character varying(12) NOT NULL,
    target_family_id uuid,
    target_member_id uuid,
    target_user_id uuid,
    accepted_at character varying(40) NOT NULL,
    stays character varying(24),
    entry_digest character varying(64) NOT NULL
);

--
-- Name: erasure_requests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.erasure_requests (
    scope character varying(12) NOT NULL,
    target_family_id uuid,
    target_member_id uuid,
    target_user_id uuid,
    parent_id uuid,
    requested_by uuid,
    requested_via character varying(12) NOT NULL,
    options json NOT NULL,
    status character varying(12) NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone NOT NULL,
    heartbeat_at timestamp with time zone,
    last_error character varying(200),
    counts json NOT NULL,
    accepted_at timestamp with time zone NOT NULL,
    completed_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: erasure_side_effects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.erasure_side_effects (
    request_id uuid NOT NULL,
    kind character varying(16) NOT NULL,
    payload json NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone NOT NULL,
    completed_at timestamp with time zone,
    last_error character varying(200),
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: exercise_catalog_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.exercise_catalog_items (
    family_id uuid,
    name character varying(160) NOT NULL,
    measurement_type character varying(32) NOT NULL,
    category character varying(40) NOT NULL,
    primary_muscles json NOT NULL,
    secondary_muscles json NOT NULL,
    equipment character varying(32),
    mechanic character varying(20),
    force character varying(20),
    met double precision NOT NULL,
    default_unit character varying(12),
    is_distance_based boolean NOT NULL,
    instructions json NOT NULL,
    source character varying(20) DEFAULT 'custom'::character varying NOT NULL,
    external_id character varying(64),
    verified boolean NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: export_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.export_jobs (
    family_id uuid NOT NULL,
    requested_by uuid,
    request_session_id character varying(128),
    request_credential_epoch integer,
    request_credential_fingerprint character varying(64),
    recent_auth_audit_id uuid,
    request_device_id uuid,
    kind character varying(16) NOT NULL,
    status character varying(16) NOT NULL,
    filename character varying(255),
    byte_size integer,
    result json,
    error character varying(500),
    source_fingerprint character varying(64),
    suggested_self_member_id uuid,
    created_member_ids json,
    storage_backend character varying(8) NOT NULL,
    artifact_ref character varying(255),
    artifact_bytes bytea,
    expires_at timestamp with time zone,
    viewer_context json,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: families; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.families (
    name character varying(200) NOT NULL,
    is_personal boolean NOT NULL,
    erasure_requested_at timestamp with time zone,
    member_seats integer,
    user_seats integer,
    storage_quota_bytes bigint,
    preferred_taxonomy character varying(20) NOT NULL,
    nutrition_units character varying(10) DEFAULT 'metric'::character varying NOT NULL,
    default_private boolean NOT NULL,
    hide_past_reminders boolean NOT NULL,
    caregiver_digest_enabled boolean DEFAULT false NOT NULL,
    digest_email_enabled boolean DEFAULT false NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: family_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.family_keys (
    family_id uuid NOT NULL,
    wrapped_dek bytea DEFAULT '\x'::bytea NOT NULL,
    key_version integer NOT NULL,
    custody_mode character varying(20) DEFAULT 'legacy_kms'::character varying NOT NULL,
    key_epoch integer DEFAULT 1 NOT NULL,
    pub_vault bytea,
    pub_vault_sig bytea,
    pub_vault_private bytea,
    pub_vault_private_sig bytea,
    recovery_hsm_wrapped bytea,
    strict_tno boolean DEFAULT false NOT NULL,
    recovery_salt bytea,
    recovery_wrapped_dek bytea,
    recovery_holder_user_id uuid,
    recovery_phrase_disclosed boolean DEFAULT false NOT NULL,
    kc_std bytea,
    kc_priv bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: family_member_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.family_member_keys (
    family_id uuid NOT NULL,
    user_id uuid NOT NULL,
    key_epoch integer DEFAULT 1 NOT NULL,
    wrapped_vk bytea NOT NULL,
    signer_user_id uuid,
    signature bytea DEFAULT '\x'::bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: family_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.family_members (
    family_id uuid NOT NULL,
    user_id uuid,
    is_self boolean NOT NULL,
    erasure_requested_at timestamp with time zone,
    display_name character varying(200) NOT NULL,
    display_name_ciphertext bytea,
    relationship_label character varying(100),
    sex public.biologicalsex,
    birth_year integer,
    birth_date date,
    is_deceased boolean NOT NULL,
    deceased_on date,
    deceased_on_approximate boolean DEFAULT false NOT NULL,
    blood_type character varying(8),
    sleep_target_min integer,
    journal_visibility character varying(16) DEFAULT 'private'::character varying NOT NULL,
    journal_author_user_id uuid,
    has_photo boolean NOT NULL,
    photo_scan_status character varying(16),
    photo_content_type character varying(80),
    photo_ciphertext bytea,
    photo_storage_backend character varying(20) DEFAULT 'db'::character varying NOT NULL,
    photo_storage_ref character varying(200),
    photo_size_bytes integer DEFAULT 0 NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_family_members_photo_size_nonnegative CHECK ((photo_size_bytes >= 0))
);

--
-- Name: feature_flags; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.feature_flags (
    key character varying(100) NOT NULL,
    description character varying(500) NOT NULL,
    default_enabled boolean NOT NULL,
    rules json NOT NULL,
    updated_by character varying(64),
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: food_catalog_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.food_catalog_items (
    family_id uuid,
    name character varying(160) NOT NULL,
    brand character varying(120),
    serving_qty double precision NOT NULL,
    serving_unit character varying(40) NOT NULL,
    verified boolean NOT NULL,
    source character varying(20) DEFAULT 'custom'::character varying NOT NULL,
    external_id character varying(64),
    barcode character varying(32),
    popularity integer,
    calories double precision NOT NULL,
    protein_g double precision NOT NULL,
    carbs_g double precision NOT NULL,
    fat_g double precision NOT NULL,
    saturated_fat_g double precision NOT NULL,
    fiber_g double precision NOT NULL,
    sugar_g double precision NOT NULL,
    sodium_mg double precision NOT NULL,
    cholesterol_mg double precision NOT NULL,
    potassium_mg double precision NOT NULL,
    vitamin_a_ug double precision DEFAULT '0'::double precision NOT NULL,
    vitamin_c_mg double precision DEFAULT '0'::double precision NOT NULL,
    vitamin_d_iu double precision DEFAULT '0'::double precision NOT NULL,
    vitamin_b12_ug double precision DEFAULT '0'::double precision NOT NULL,
    folate_ug double precision DEFAULT '0'::double precision NOT NULL,
    iron_mg double precision DEFAULT '0'::double precision NOT NULL,
    calcium_mg double precision DEFAULT '0'::double precision NOT NULL,
    magnesium_mg double precision DEFAULT '0'::double precision NOT NULL,
    zinc_mg double precision DEFAULT '0'::double precision NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: food_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.food_entries (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    logged_on date NOT NULL,
    meal character varying(20) NOT NULL,
    "position" integer NOT NULL,
    source character varying(20) DEFAULT 'manual'::character varying NOT NULL,
    confidence double precision,
    meal_photo_id uuid,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: food_source_status; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.food_source_status (
    source character varying(20) NOT NULL,
    status character varying(20) NOT NULL,
    schedule character varying(120),
    running_progress integer NOT NULL,
    last_import_at timestamp with time zone,
    last_import_seen integer NOT NULL,
    last_import_imported integer NOT NULL,
    last_import_skipped integer NOT NULL,
    last_delta_at timestamp with time zone,
    last_delta_imported integer NOT NULL,
    last_error character varying(500),
    imported_release character varying(40),
    latest_release character varying(40),
    latest_release_url character varying(1000),
    release_checked_at timestamp with time zone,
    release_check_error character varying(500),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: genetic_variants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.genetic_variants (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    tested_on date,
    exclude_from_processing boolean NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: health_data_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.health_data_sources (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    kind character varying(20) NOT NULL,
    label character varying(120) NOT NULL,
    external_id character varying(200),
    last_synced_at timestamp with time zone,
    reading_count integer NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: hubs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.hubs (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    record_id uuid,
    inherited_private boolean DEFAULT false NOT NULL,
    "position" integer DEFAULT 0 NOT NULL,
    hidden boolean DEFAULT false NOT NULL,
    customized boolean DEFAULT false NOT NULL,
    version integer DEFAULT 0 NOT NULL,
    created_by_user_id uuid,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: idempotency_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.idempotency_keys (
    user_id uuid NOT NULL,
    key character varying(64) NOT NULL,
    endpoint character varying(64) NOT NULL,
    resource_id uuid NOT NULL,
    response_status integer NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: immunizations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.immunizations (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    vaccine_code character varying(40) NOT NULL,
    dose_number integer,
    given_on date,
    payload_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: import_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.import_runs (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    format character varying(30) NOT NULL,
    filename character varying(255) NOT NULL,
    status character varying(20) NOT NULL,
    rows integer NOT NULL,
    created integer NOT NULL,
    duplicates integer NOT NULL,
    skipped integer NOT NULL,
    truncated integer NOT NULL,
    rejected_count integer NOT NULL,
    source_id uuid,
    requested_by uuid,
    expires_at timestamp with time zone NOT NULL,
    completed_at timestamp with time zone,
    staged_ciphertext bytea,
    errors_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: inbound_addresses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.inbound_addresses (
    user_id uuid NOT NULL,
    family_id uuid NOT NULL,
    token_hash character varying(64) NOT NULL,
    token_wrapped character varying(255) NOT NULL,
    slug character varying(12) NOT NULL,
    enabled boolean NOT NULL,
    disabled_at timestamp with time zone,
    processor_consent_version character varying(64),
    processor_consented_at timestamp with time zone,
    processor_policy_digest character varying(64),
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: inbound_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.inbound_messages (
    family_id uuid NOT NULL,
    address_id uuid NOT NULL,
    owner_user_id uuid NOT NULL,
    received_at timestamp with time zone NOT NULL,
    via character varying(16) NOT NULL,
    dedup_hash character varying(64) NOT NULL,
    status character varying(16) NOT NULL,
    sender_trust character varying(16),
    is_private boolean NOT NULL,
    suggested_member_id uuid,
    accepted_at timestamp with time zone,
    attachment_count integer NOT NULL,
    proposal_count integer NOT NULL,
    lab_hint_count integer NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    terminal_at timestamp with time zone,
    raw_ciphertext bytea,
    raw_storage_backend character varying(20) DEFAULT 'db'::character varying NOT NULL,
    raw_storage_ref character varying(200),
    summary_ciphertext bytea,
    worker_staging_envelope bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: instance_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instance_settings (
    key character varying(100) NOT NULL,
    value json NOT NULL,
    updated_by character varying(64),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: insurance_claims; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.insurance_claims (
    family_id uuid NOT NULL,
    member_id uuid,
    policy_id uuid,
    document_id uuid,
    service_date date,
    status character varying(30) NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: insurance_policies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.insurance_policies (
    family_id uuid NOT NULL,
    member_id uuid,
    renewal_date date,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: intake_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.intake_links (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    token_hash character varying(64) NOT NULL,
    password_hash character varying(255),
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    use_count integer NOT NULL,
    max_uses integer DEFAULT 10 NOT NULL,
    last_used_at timestamp with time zone,
    created_by_user_id uuid,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_intake_links_max_uses_positive CHECK ((max_uses >= 1)),
    CONSTRAINT ck_intake_links_use_count_nonnegative CHECK ((use_count >= 0)),
    CONSTRAINT ck_intake_links_use_count_within_max CHECK ((use_count <= max_uses))
);

--
-- Name: intake_submissions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.intake_submissions (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    status character varying(20) DEFAULT 'pending'::character varying NOT NULL,
    source character varying(20) NOT NULL,
    applied_at timestamp with time zone,
    answers_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: intake_submit_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.intake_submit_receipts (
    link_id uuid NOT NULL,
    key character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: integration_dedup_ledger; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.integration_dedup_ledger (
    family_id uuid NOT NULL,
    integration_id uuid NOT NULL,
    sample_key_hmac character varying(64) NOT NULL,
    value_hmac character varying(64) NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: integrations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.integrations (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    provider character varying(40) NOT NULL,
    status character varying(20) NOT NULL,
    region character varying(10),
    last_synced_at timestamp with time zone,
    last_error character varying(300),
    unavailable character varying(200),
    connected_at timestamp with time zone DEFAULT now() NOT NULL,
    registration_confirmed_at timestamp with time zone,
    reading_count integer NOT NULL,
    last_attempt_at timestamp with time zone,
    credentials_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    connected_by_user_id uuid
);

--
-- Name: invitations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.invitations (
    family_id uuid NOT NULL,
    invited_by_user_id uuid,
    email character varying(320) NOT NULL,
    role public.role NOT NULL,
    member_id uuid,
    kind character varying(20) DEFAULT 'join'::character varying NOT NULL,
    moveout_retention character varying(20),
    moveout_connect boolean DEFAULT true NOT NULL,
    token character varying(64) NOT NULL,
    status public.invitationstatus NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    wrapped_graduation_bundle bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: journal_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.journal_entries (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    entry_date date NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: lab_panels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lab_panels (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    document_id uuid,
    panel_type character varying(60) NOT NULL,
    collected_on date NOT NULL,
    fasting boolean NOT NULL,
    source character varying(20) NOT NULL,
    exclude_from_processing boolean DEFAULT false NOT NULL,
    panel_name_ciphertext bytea NOT NULL,
    lab_name_ciphertext bytea,
    notes_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: lab_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lab_results (
    panel_id uuid NOT NULL,
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    analyte character varying(60) NOT NULL,
    collected_on date NOT NULL,
    data_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: legacy_refresh_exchanges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.legacy_refresh_exchanges (
    secret_hash character varying(64) NOT NULL,
    realm character varying NOT NULL,
    issuer character varying NOT NULL,
    source_expires_at timestamp with time zone NOT NULL,
    session_id uuid,
    exchanged_at timestamp with time zone NOT NULL,
    device_id uuid,
    device_epoch bigint,
    token_version integer NOT NULL,
    transport character varying NOT NULL,
    browser_context_id uuid,
    browser_epoch bigint,
    admin_install_hash character varying(64),
    accepted_request_id_hashes jsonb DEFAULT '[]'::jsonb NOT NULL,
    grace_until timestamp with time zone,
    retry_envelope bytea,
    id uuid NOT NULL,
    CONSTRAINT ck_legacy_exchange_accepted_limit CHECK (
CASE
    WHEN (jsonb_typeof(accepted_request_id_hashes) = 'array'::text) THEN (jsonb_array_length(accepted_request_id_hashes) <= 32)
    ELSE false
END),
    CONSTRAINT ck_legacy_exchange_browser_epoch CHECK ((browser_epoch >= 0)),
    CONSTRAINT ck_legacy_exchange_device_epoch CHECK ((device_epoch >= 0)),
    CONSTRAINT ck_legacy_exchange_realm CHECK (((realm)::text = ANY ((ARRAY['user'::character varying, 'admin'::character varying])::text[]))),
    CONSTRAINT ck_legacy_exchange_transport CHECK (((transport)::text = ANY ((ARRAY['native'::character varying, 'browser'::character varying])::text[])))
);

--
-- Name: mcp_clients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mcp_clients (
    client_id character varying(255) NOT NULL,
    kind character varying(8) NOT NULL,
    client_name character varying(120) NOT NULL,
    redirect_uris json NOT NULL,
    redirect_host character varying(255) NOT NULL,
    last_used_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_mcp_clients_kind CHECK (((kind)::text = ANY ((ARRAY['dcr'::character varying, 'cimd'::character varying])::text[])))
);

--
-- Name: mcp_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mcp_grants (
    user_id uuid NOT NULL,
    family_id uuid NOT NULL,
    client_id uuid,
    name character varying(120) NOT NULL,
    scope character varying(8) NOT NULL,
    revoked_at timestamp with time zone,
    last_used_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_mcp_grants_scope CHECK (((scope)::text = ANY ((ARRAY['read'::character varying, 'write'::character varying])::text[])))
);

--
-- Name: mcp_tokens; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mcp_tokens (
    grant_id uuid NOT NULL,
    family_id uuid NOT NULL,
    kind character varying(8) NOT NULL,
    token_hash character varying(64) NOT NULL,
    last_four character varying(4) NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    replaced_by uuid,
    used_at timestamp with time zone,
    wrapped_dk_standard bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_mcp_tokens_kind CHECK (((kind)::text = ANY ((ARRAY['connector'::character varying, 'access'::character varying, 'refresh'::character varying])::text[])))
);

--
-- Name: meal_photos; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.meal_photos (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    logged_on date NOT NULL,
    meal character varying(20) NOT NULL,
    image_content_type character varying(80) DEFAULT 'image/jpeg'::character varying NOT NULL,
    image_ciphertext bytea,
    image_storage_backend character varying(20) DEFAULT 'db'::character varying NOT NULL,
    image_storage_ref character varying(200),
    image_size_bytes integer DEFAULT 0 NOT NULL,
    uploaded_by_user_id uuid,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_meal_photos_image_size_nonnegative CHECK ((image_size_bytes >= 0))
);

--
-- Name: meal_presets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.meal_presets (
    family_id uuid NOT NULL,
    member_id uuid,
    name character varying(160) NOT NULL,
    meal character varying(20) NOT NULL,
    items character varying(500),
    nutrients json NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: measurement_annotations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.measurement_annotations (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    metric_type character varying(40) NOT NULL,
    custom_metric character varying(60),
    at timestamp with time zone NOT NULL,
    note_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: measurement_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.measurement_chunks (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    metric_type character varying(40) NOT NULL,
    custom_metric character varying(60),
    unit character varying(20),
    original_unit character varying(256),
    source character varying(20) NOT NULL,
    source_id uuid,
    source_app character varying(120),
    day date NOT NULL,
    start_at timestamp with time zone NOT NULL,
    end_at timestamp with time zone NOT NULL,
    count integer NOT NULL,
    canonical_version integer,
    payload_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: measurement_daily_rollups; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.measurement_daily_rollups (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    metric_type character varying(40) NOT NULL,
    custom_metric character varying(60),
    day date NOT NULL,
    grain character varying(8) NOT NULL,
    hour integer NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: measurement_rollup_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.measurement_rollup_state (
    family_id uuid NOT NULL,
    version integer NOT NULL,
    built_through date,
    built_at timestamp with time zone,
    rebuilding boolean NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: measurements; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.measurements (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    metric_type character varying(40) NOT NULL,
    custom_metric character varying(60),
    unit character varying(20),
    original_unit character varying(256),
    measured_at timestamp with time zone NOT NULL,
    source character varying(20) NOT NULL,
    source_id uuid,
    source_app character varying(120),
    origin_id uuid,
    written_by_user_id uuid,
    value_ciphertext bytea NOT NULL,
    notes_ciphertext bytea,
    canonical_value_ciphertext bytea,
    canonical_unit character varying(20),
    canonical_version integer,
    canonical_status character varying(20) DEFAULT 'pending'::character varying NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_measurements_canonical_status CHECK (((canonical_status)::text = ANY ((ARRAY['pending'::character varying, 'ready'::character varying, 'unconvertible'::character varying, 'custom'::character varying])::text[])))
);

--
-- Name: medical_codes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.medical_codes (
    system character varying(20) NOT NULL,
    code character varying(32) NOT NULL,
    display character varying(400) NOT NULL,
    category character varying(40),
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: medical_expenses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.medical_expenses (
    family_id uuid NOT NULL,
    member_id uuid,
    policy_id uuid,
    claim_id uuid,
    document_id uuid,
    expense_date date NOT NULL,
    category character varying(30) NOT NULL,
    reimbursable boolean NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: medical_records; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.medical_records (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    record_type public.recordtype NOT NULL,
    occurred_on date,
    ended_on date,
    occurred_on_approximate boolean NOT NULL,
    date_precision character varying(7) DEFAULT 'unknown'::character varying NOT NULL,
    occurred_year integer,
    title_ciphertext bytea NOT NULL,
    body_ciphertext bytea,
    code_system character varying(20),
    concept_ciphertext bytea,
    details_ciphertext bytea,
    exclude_from_processing boolean NOT NULL,
    is_hereditary boolean NOT NULL,
    inheritance_pattern public.inheritancepattern,
    content_version integer NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_records_day_shape CHECK ((((date_precision)::text = ANY ((ARRAY['day'::character varying, 'year'::character varying, 'unknown'::character varying])::text[])) AND (((date_precision)::text <> 'day'::text) OR ((occurred_on IS NOT NULL) AND (occurred_year IS NULL))))),
    CONSTRAINT ck_records_unknown_shape CHECK ((((date_precision)::text <> 'unknown'::text) OR ((occurred_on IS NULL) AND (occurred_year IS NULL) AND (occurred_on_approximate = false)))),
    CONSTRAINT ck_records_year_shape CHECK ((((date_precision)::text <> 'year'::text) OR ((occurred_on IS NULL) AND (occurred_year IS NOT NULL) AND ((occurred_year >= 1) AND (occurred_year <= 9999)))))
);

--
-- Name: member_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.member_links (
    connection_id uuid NOT NULL,
    a_family_id uuid NOT NULL,
    a_member_id uuid NOT NULL,
    b_family_id uuid NOT NULL,
    b_member_id uuid,
    suggested_b_member_id uuid,
    proposed_by_user_id uuid,
    confirmed_by_user_id uuid,
    status public.linkstatus NOT NULL,
    shared_label_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: member_relationships; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.member_relationships (
    family_id uuid NOT NULL,
    from_member_id uuid NOT NULL,
    to_member_id uuid NOT NULL,
    relation_type public.relationtype NOT NULL,
    note character varying(200),
    half boolean DEFAULT false NOT NULL,
    biological boolean DEFAULT true NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_relationship_distinct CHECK ((from_member_id <> to_member_id))
);

--
-- Name: memberships; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memberships (
    user_id uuid NOT NULL,
    family_id uuid NOT NULL,
    role public.role NOT NULL,
    pending_role public.role,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: metric_ranges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.metric_ranges (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    metric_type character varying(40) NOT NULL,
    custom_metric character varying(60),
    unit character varying(20),
    low double precision,
    high double precision,
    target double precision,
    value2_low double precision,
    value2_high double precision,
    favorite boolean DEFAULT false NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: metric_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.metric_snapshots (
    role character varying(16) NOT NULL,
    captured_at timestamp with time zone DEFAULT now() NOT NULL,
    payload json NOT NULL,
    id uuid NOT NULL
);

--
-- Name: newborn_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.newborn_logs (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    kind character varying(20) NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone,
    payload_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: notifications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notifications (
    family_id uuid NOT NULL,
    kind character varying(20) NOT NULL,
    event_id uuid,
    source_record_id uuid,
    user_id uuid,
    member_id uuid NOT NULL,
    due_on date NOT NULL,
    read_at timestamp with time zone,
    snoozed_until timestamp with time zone,
    due_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: nutrition_goals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nutrition_goals (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    calorie_target integer NOT NULL,
    protein_g integer NOT NULL,
    carbs_g integer NOT NULL,
    fat_g integer NOT NULL,
    water_target_ml integer DEFAULT 2000 NOT NULL,
    dri_preset character varying(20) DEFAULT ''::character varying NOT NULL,
    nutrient_targets json NOT NULL,
    meals json,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: outward_blobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.outward_blobs (
    id uuid NOT NULL,
    family_id uuid NOT NULL,
    purpose character varying(16) NOT NULL,
    subject_member_id uuid,
    state character varying(16) NOT NULL,
    storage_backend character varying(8),
    storage_ref character varying(200),
    ciphertext bytea,
    size_bytes bigint,
    ciphertext_sha256 bytea,
    flags smallint NOT NULL,
    include_private boolean NOT NULL,
    as_of timestamp with time zone NOT NULL,
    built_by_user_id uuid,
    lease_expires_at timestamp with time zone,
    expires_at timestamp with time zone NOT NULL,
    owner_id uuid,
    "position" integer,
    created_at timestamp with time zone NOT NULL
);

--
-- Name: outward_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.outward_sources (
    blob_id uuid NOT NULL,
    family_id uuid NOT NULL,
    kind character varying(32) NOT NULL,
    source_id uuid,
    member_id uuid,
    metric_type character varying(64),
    custom_metric character varying(120),
    id uuid NOT NULL
);

--
-- Name: password_reset_authorities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.password_reset_authorities (
    token_hash character varying(64) NOT NULL,
    user_id uuid NOT NULL,
    token_version integer NOT NULL,
    email_fingerprint character varying(64) NOT NULL,
    password_fingerprint character varying(64) NOT NULL,
    jti character varying(64) NOT NULL,
    issuer character varying(255) NOT NULL,
    audience character varying(255) NOT NULL,
    deployment_epoch uuid NOT NULL,
    issued_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    id uuid NOT NULL
);

--
-- Name: password_reset_holds; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.password_reset_holds (
    user_id uuid NOT NULL,
    password_hash character varying(255) NOT NULL,
    password_fingerprint character varying(64) NOT NULL,
    email_fingerprint character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    release_at timestamp with time zone NOT NULL,
    hsm_hold_id uuid,
    id uuid NOT NULL
);

--
-- Name: person_creation_daily; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.person_creation_daily (
    actor_user_id uuid NOT NULL,
    utc_day date NOT NULL,
    created_count integer NOT NULL,
    CONSTRAINT ck_person_creation_daily_count CHECK (((created_count >= 0) AND (created_count <= 20)))
);

--
-- Name: personal_access_tokens; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.personal_access_tokens (
    user_id uuid NOT NULL,
    family_id uuid NOT NULL,
    name character varying(120) NOT NULL,
    token_hash character varying(64) NOT NULL,
    last_four character varying(4) NOT NULL,
    scopes json NOT NULL,
    read_only boolean NOT NULL,
    write_only boolean DEFAULT false NOT NULL,
    expires_at timestamp with time zone,
    revoked_at timestamp with time zone,
    last_used_at timestamp with time zone,
    wrapped_dk_standard bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: pregnancies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.pregnancies (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    due_date date,
    last_period_date date,
    started_on date NOT NULL,
    active boolean NOT NULL,
    ended_on date,
    exclude_from_processing boolean DEFAULT false NOT NULL,
    notes_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: pregnancy_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.pregnancy_logs (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    pregnancy_id uuid NOT NULL,
    kind character varying(20) NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone,
    payload_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: profile_share_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.profile_share_links (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    token character varying(64) NOT NULL,
    password_hash character varying(255),
    sections character varying(200) NOT NULL,
    selection_policy_version character varying(32),
    label character varying(80),
    condition_ids character varying(2000) DEFAULT ''::character varying NOT NULL,
    include_tier2 boolean DEFAULT false NOT NULL,
    window_days integer,
    hub_ref character varying(80),
    format_preferences json,
    expires_at timestamp with time zone NOT NULL,
    created_by_user_id uuid,
    revoked_at timestamp with time zone,
    last_accessed_at timestamp with time zone,
    access_count integer NOT NULL,
    sealing character varying(8),
    blob_id uuid,
    auth_salt bytea,
    auth_verifier bytea,
    activated_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: record_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.record_chunks (
    family_id uuid NOT NULL,
    record_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    content_version integer NOT NULL,
    embedder_id character varying,
    embedding_ciphertext bytea NOT NULL,
    chunk_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: record_document_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.record_document_links (
    family_id uuid NOT NULL,
    record_id uuid NOT NULL,
    document_id uuid,
    collection_id uuid,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_record_document_links_one_target CHECK (((document_id IS NULL) <> (collection_id IS NULL)))
);

--
-- Name: record_explanation_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.record_explanation_sources (
    explanation_id uuid NOT NULL,
    family_id uuid NOT NULL,
    kind character varying(20) NOT NULL,
    source_id uuid NOT NULL,
    ordinal integer NOT NULL,
    id uuid NOT NULL
);

--
-- Name: record_explanations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.record_explanations (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    requested_by uuid,
    state character varying(20) NOT NULL,
    safe_reason character varying(40),
    generation_token uuid NOT NULL,
    inference_attempts integer NOT NULL,
    selection_key character varying(64) NOT NULL,
    schema_version integer NOT NULL,
    prompt_version character varying(100) NOT NULL,
    library_version character varying(100) NOT NULL,
    evidence_builder_version character varying(100) NOT NULL,
    request_ciphertext bytea NOT NULL,
    payload_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_record_explanation_attempts CHECK (((inference_attempts >= 0) AND (inference_attempts <= 2))),
    CONSTRAINT ck_record_explanation_state CHECK (((state)::text = ANY ((ARRAY['queued'::character varying, 'working'::character varying, 'ready'::character varying, 'basic'::character varying, 'historical'::character varying, 'stale'::character varying, 'failed'::character varying])::text[])))
);

--
-- Name: refresh_credentials; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.refresh_credentials (
    session_id uuid NOT NULL,
    generation bigint NOT NULL,
    secret_hash character varying(64) NOT NULL,
    issued_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    request_id_hash character varying(64),
    successor_id uuid,
    grace_until timestamp with time zone,
    retry_envelope bytea,
    accepted_request_id_hashes jsonb DEFAULT '[]'::jsonb NOT NULL,
    id uuid NOT NULL,
    CONSTRAINT ck_refresh_credential_accepted_limit CHECK (
CASE
    WHEN (jsonb_typeof(accepted_request_id_hashes) = 'array'::text) THEN (jsonb_array_length(accepted_request_id_hashes) <= 32)
    ELSE false
END),
    CONSTRAINT ck_refresh_credential_generation CHECK ((generation >= 0))
);

--
-- Name: reminder_work_cursors; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reminder_work_cursors (
    family_id uuid NOT NULL,
    phase character varying(10) NOT NULL,
    last_event_id uuid,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_reminder_work_cursors_phase CHECK (((phase)::text = ANY ((ARRAY['roll'::character varying, 'generate'::character varying])::text[])))
);

--
-- Name: report_schedule_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.report_schedule_runs (
    schedule_id uuid NOT NULL,
    family_id uuid NOT NULL,
    run_for timestamp with time zone NOT NULL,
    blob_id uuid,
    link_id uuid,
    state character varying(16) NOT NULL,
    sent_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: report_schedules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.report_schedules (
    family_id uuid NOT NULL,
    template_id uuid NOT NULL,
    recipient_email character varying(320) NOT NULL,
    display_fallback json,
    password_hash character varying(255),
    cadence character varying(16) NOT NULL,
    active boolean NOT NULL,
    next_run_at timestamp with time zone NOT NULL,
    last_run_at timestamp with time zone,
    last_status character varying(200) NOT NULL,
    sealing character varying(8),
    kdf_salt bytea,
    kdf_params character varying(32),
    auth_verifier bytea,
    wrapped_schedule_key bytea,
    not_prepared_since timestamp with time zone,
    created_by_user_id uuid,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: report_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.report_templates (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    name character varying(120) NOT NULL,
    sections character varying(200) NOT NULL,
    window_days integer,
    selection_policy_version character varying(32),
    created_by_user_id uuid,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: restore_replays; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.restore_replays (
    target_family_id uuid NOT NULL,
    generation uuid NOT NULL,
    state character varying(8) NOT NULL,
    checkpoint character varying(16) NOT NULL,
    last_error character varying(40),
    restored_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT ck_restore_replay_checkpoint CHECK (((checkpoint)::text = ANY ((ARRAY['restored'::character varying, 'replayed'::character varying, 'verified'::character varying])::text[]))),
    CONSTRAINT ck_restore_replay_error CHECK (((last_error IS NULL) OR ((last_error)::text = ANY ((ARRAY['replay_incomplete'::character varying, 'ledger_unavailable'::character varying, 'replay_failed'::character varying])::text[])))),
    CONSTRAINT ck_restore_replay_state CHECK (((state)::text = ANY ((ARRAY['pending'::character varying, 'running'::character varying, 'complete'::character varying, 'failed'::character varying])::text[])))
);

--
-- Name: secops_alerts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secops_alerts (
    rule_id character varying(48) NOT NULL,
    category character varying(16) NOT NULL,
    severity character varying(8) NOT NULL,
    mode character varying(8) NOT NULL,
    state character varying(12) NOT NULL,
    entity_type character varying(12) NOT NULL,
    entity_key character varying(80) NOT NULL,
    occurrences bigint NOT NULL,
    first_seen_at timestamp with time zone NOT NULL,
    last_seen_at timestamp with time zone NOT NULL,
    evidence json NOT NULL,
    assignee_admin_id uuid,
    disposition character varying(16),
    actions_taken json NOT NULL,
    checks_performed json NOT NULL,
    external_ref character varying(64),
    breach_assessment character varying(16),
    breach_aware_at timestamp with time zone,
    notify_state character varying(12) NOT NULL,
    notified_at timestamp with time zone,
    notified_severity character varying(8),
    resolved_at timestamp with time zone,
    resolved_by_admin_id uuid,
    entity_cleared_at timestamp with time zone,
    key_id character varying(16) NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_secops_alerts_breach CHECK (((breach_assessment IS NULL) OR ((breach_assessment)::text = ANY ((ARRAY['not_a_breach'::character varying, 'suspected'::character varying, 'confirmed'::character varying])::text[])))),
    CONSTRAINT ck_secops_alerts_category CHECK (((category)::text = ANY ((ARRAY['ato'::character varying, 'exfil'::character varying, 'database'::character varying, 'operator'::character varying, 'platform'::character varying])::text[]))),
    CONSTRAINT ck_secops_alerts_disposition CHECK (((disposition IS NULL) OR ((disposition)::text = ANY ((ARRAY['contained'::character varying, 'benign'::character varying, 'duplicate'::character varying, 'expected_change'::character varying, 'false_positive'::character varying, 'no_action'::character varying])::text[])))),
    CONSTRAINT ck_secops_alerts_entity_type CHECK (((entity_type)::text = ANY ((ARRAY['account'::character varying, 'subject'::character varying, 'network'::character varying, 'coarse'::character varying, 'token'::character varying, 'family'::character varying, 'operator'::character varying, 'instance'::character varying])::text[]))),
    CONSTRAINT ck_secops_alerts_mode CHECK (((mode)::text = ANY ((ARRAY['shadow'::character varying, 'live'::character varying])::text[]))),
    CONSTRAINT ck_secops_alerts_notified_severity CHECK (((notified_severity IS NULL) OR ((notified_severity)::text = ANY ((ARRAY['low'::character varying, 'medium'::character varying, 'high'::character varying, 'critical'::character varying])::text[])))),
    CONSTRAINT ck_secops_alerts_notify_state CHECK (((notify_state)::text = ANY ((ARRAY['none'::character varying, 'pending'::character varying, 'sent'::character varying, 'uncertain'::character varying, 'undelivered'::character varying])::text[]))),
    CONSTRAINT ck_secops_alerts_severity CHECK (((severity)::text = ANY ((ARRAY['low'::character varying, 'medium'::character varying, 'high'::character varying, 'critical'::character varying])::text[]))),
    CONSTRAINT ck_secops_alerts_state CHECK (((state)::text = ANY ((ARRAY['open'::character varying, 'acknowledged'::character varying, 'suppressed'::character varying, 'resolved'::character varying])::text[])))
);

--
-- Name: secops_blocks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secops_blocks (
    level character varying(8) NOT NULL,
    network_hash bytea NOT NULL,
    alert_id uuid,
    created_via character varying(8) NOT NULL,
    created_by_admin_id uuid,
    created_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    lifted_at timestamp with time zone,
    lifted_by_admin_id uuid,
    mac bytea NOT NULL,
    key_id character varying(16) NOT NULL,
    id uuid NOT NULL,
    CONSTRAINT ck_secops_blocks_level CHECK (((level)::text = ANY ((ARRAY['network'::character varying, 'coarse'::character varying])::text[]))),
    CONSTRAINT ck_secops_blocks_via CHECK (((created_via)::text = ANY ((ARRAY['console'::character varying, 'cli'::character varying])::text[])))
);

--
-- Name: secops_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secops_events (
    bucket timestamp with time zone NOT NULL,
    dedupe_key bytea NOT NULL,
    kind character varying(48) NOT NULL,
    category character varying(16) NOT NULL,
    user_id uuid,
    admin_id uuid,
    subject_hash bytea,
    network_hash bytea,
    coarse_hash bytea,
    token_hash bytea,
    target_hash bytea,
    route_class character varying(16),
    threat_tag character varying(8),
    attrs json NOT NULL,
    count bigint NOT NULL,
    first_seen_at timestamp with time zone NOT NULL,
    last_seen_at timestamp with time zone NOT NULL,
    key_id character varying(16) NOT NULL,
    source_audit_id uuid,
    CONSTRAINT ck_secops_events_category CHECK (((category)::text = ANY ((ARRAY['account'::character varying, 'data'::character varying, 'operator'::character varying, 'platform'::character varying])::text[]))),
    CONSTRAINT ck_secops_events_principal CHECK (((user_id IS NULL) OR (subject_hash IS NULL))),
    CONSTRAINT ck_secops_events_route_class CHECK (((route_class IS NULL) OR ((route_class)::text = ANY ((ARRAY['auth'::character varying, 'public_link'::character varying, 'family_read'::character varying, 'family_write'::character varying, 'api_v1'::character varying, 'admin'::character varying, 'other'::character varying])::text[])))),
    CONSTRAINT ck_secops_events_threat_tag CHECK (((threat_tag IS NULL) OR ((threat_tag)::text = ANY ((ARRAY['feodo'::character varying, 'drop'::character varying])::text[]))))
)
WITH (fillfactor='70', autovacuum_vacuum_scale_factor='0.01');

--
-- Name: secops_mutes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secops_mutes (
    rule_id character varying(48) NOT NULL,
    entity_type character varying(12),
    entity_key character varying(80),
    reason character varying(24) NOT NULL,
    created_by_admin_id uuid NOT NULL,
    created_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone,
    end_reason character varying(16),
    mac bytea NOT NULL,
    key_id character varying(16) NOT NULL,
    id uuid NOT NULL,
    CONSTRAINT ck_secops_mutes_end_reason CHECK (((end_reason IS NULL) OR ((end_reason)::text = ANY ((ARRAY['lifted'::character varying, 'expired'::character varying, 'creator_removed'::character varying])::text[])))),
    CONSTRAINT ck_secops_mutes_entity CHECK (((entity_type IS NULL) = (entity_key IS NULL))),
    CONSTRAINT ck_secops_mutes_entity_type CHECK (((entity_type IS NULL) OR ((entity_type)::text = ANY ((ARRAY['account'::character varying, 'subject'::character varying, 'network'::character varying, 'coarse'::character varying, 'token'::character varying, 'family'::character varying, 'operator'::character varying, 'instance'::character varying])::text[])))),
    CONSTRAINT ck_secops_mutes_reason CHECK (((reason)::text = ANY ((ARRAY['known_test'::character varying, 'noisy_rule'::character varying, 'planned_maintenance'::character varying, 'false_positive_pattern'::character varying])::text[])))
);

--
-- Name: secops_unwrap_hourly; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secops_unwrap_hourly (
    hour timestamp with time zone NOT NULL,
    actor_type character varying(8) NOT NULL,
    actor_id character varying(200) NOT NULL,
    scope_ref character varying(36) NOT NULL,
    requests bigint NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_secops_unwrap_actor_type CHECK (((actor_type)::text = ANY ((ARRAY['user'::character varying, 'admin'::character varying, 'worker'::character varying, 'system'::character varying])::text[])))
);

--
-- Name: shared_records; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.shared_records (
    source_record_id uuid NOT NULL,
    owner_family_id uuid NOT NULL,
    recipient_family_id uuid NOT NULL,
    source_member_id uuid NOT NULL,
    shared_by_user_id uuid,
    status public.sharestatus NOT NULL,
    payload_ciphertext bytea NOT NULL,
    cek_wrapped_owner bytea NOT NULL,
    cek_wrapped_recipient bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sharing_policies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sharing_policies (
    family_id uuid NOT NULL,
    enabled boolean NOT NULL,
    max_degree integer NOT NULL,
    only_hereditary boolean NOT NULL,
    receive_history_alerts boolean NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sleep_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sleep_entries (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    night_of date NOT NULL,
    source character varying(20) NOT NULL,
    source_app character varying(120),
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: social_histories; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.social_histories (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sse_tickets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sse_tickets (
    secret_hash character varying(64) NOT NULL,
    session_id uuid NOT NULL,
    user_id uuid NOT NULL,
    device_id uuid NOT NULL,
    device_epoch bigint NOT NULL,
    token_version integer NOT NULL,
    realm character varying(8) NOT NULL,
    region character varying(32) NOT NULL,
    issuer character varying(255) NOT NULL,
    audience character varying(255) NOT NULL,
    deployment_epoch uuid NOT NULL,
    browser_context_id uuid,
    browser_epoch bigint,
    scope character varying(16) NOT NULL,
    family_ids jsonb NOT NULL,
    issued_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone,
    id uuid NOT NULL,
    CONSTRAINT ck_sse_ticket_browser CHECK ((((browser_context_id IS NULL) AND (browser_epoch IS NULL)) OR ((browser_context_id IS NOT NULL) AND (browser_epoch IS NOT NULL)))),
    CONSTRAINT ck_sse_ticket_epochs CHECK (((device_epoch >= 0) AND (token_version >= 0) AND ((browser_epoch IS NULL) OR (browser_epoch >= 0)))),
    CONSTRAINT ck_sse_ticket_family_ids CHECK ((jsonb_typeof(family_ids) = 'array'::text)),
    CONSTRAINT ck_sse_ticket_realm CHECK (((realm)::text = 'user'::text)),
    CONSTRAINT ck_sse_ticket_scope CHECK (((scope)::text = 'events:read'::text)),
    CONSTRAINT ck_sse_ticket_window CHECK (((issued_at < expires_at) AND (expires_at <= (issued_at + '00:01:00'::interval))))
);

--
-- Name: stand_tests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stand_tests (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    taken_at timestamp with time zone NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: supplement_catalog_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.supplement_catalog_items (
    family_id uuid,
    kind character varying(20) DEFAULT 'supplement'::character varying NOT NULL,
    name character varying(160) NOT NULL,
    default_dose double precision,
    default_unit character varying(20),
    form character varying(30),
    category character varying(30),
    source character varying(20) DEFAULT 'seed'::character varying NOT NULL,
    external_id character varying(64),
    unii character varying(20),
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: supplement_intakes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.supplement_intakes (
    family_id uuid NOT NULL,
    supplement_id uuid NOT NULL,
    member_id uuid NOT NULL,
    taken_on date NOT NULL,
    taken_at timestamp with time zone,
    source character varying(20) NOT NULL,
    dose_ciphertext bytea,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: supplement_source_status; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.supplement_source_status (
    source character varying(20) NOT NULL,
    status character varying(20) NOT NULL,
    schedule character varying(120),
    running_progress integer NOT NULL,
    last_import_at timestamp with time zone,
    last_import_seen integer NOT NULL,
    last_import_imported integer NOT NULL,
    last_import_skipped integer NOT NULL,
    last_error character varying(500),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: supplement_spans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.supplement_spans (
    family_id uuid NOT NULL,
    supplement_id uuid NOT NULL,
    member_id uuid NOT NULL,
    started_on date NOT NULL,
    ended_on date,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: supplement_stock_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.supplement_stock_events (
    family_id uuid NOT NULL,
    supplement_id uuid NOT NULL,
    member_id uuid NOT NULL,
    kind character varying(10) NOT NULL,
    recorded_at timestamp with time zone NOT NULL,
    quantity_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_supplement_stock_events_kind CHECK (((kind)::text = ANY ((ARRAY['count'::character varying, 'refill'::character varying, 'dose_size'::character varying, 'rebase'::character varying])::text[])))
);

--
-- Name: supplements; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.supplements (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    kind character varying(20) DEFAULT 'supplement'::character varying NOT NULL,
    active boolean NOT NULL,
    frequency character varying(20) NOT NULL,
    schedule json,
    is_course boolean DEFAULT false NOT NULL,
    started_on date,
    ended_on date,
    supplement_class character varying(30),
    code_system character varying(20),
    exclude_from_processing boolean DEFAULT false NOT NULL,
    tracks_supply boolean DEFAULT false NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: totp_used_steps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.totp_used_steps (
    user_id uuid NOT NULL,
    factor_id character varying(64) NOT NULL,
    timestep bigint NOT NULL,
    consumed_at timestamp with time zone NOT NULL
);

--
-- Name: treatment_cycles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.treatment_cycles (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    started_on date NOT NULL,
    cycle_length_days integer NOT NULL,
    cycles_planned integer,
    status character varying(20) NOT NULL,
    payload_ciphertext bytea NOT NULL,
    exclude_from_processing boolean NOT NULL,
    reminders_armed boolean NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: trusted_senders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.trusted_senders (
    user_id uuid NOT NULL,
    address character varying(320) NOT NULL,
    origin character varying(16) NOT NULL,
    confirmed_at timestamp with time zone,
    confirm_token_hash character varying(64),
    confirm_expires_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: unit_connections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.unit_connections (
    requester_family_id uuid NOT NULL,
    addressee_family_id uuid NOT NULL,
    requested_by_user_id uuid,
    responded_by_user_id uuid,
    relationship_label character varying(100),
    status public.connectionstatus NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: user_devices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_devices (
    user_id uuid NOT NULL,
    client_device_id character varying(64) NOT NULL,
    label character varying(120) NOT NULL,
    platform character varying(10),
    last_seen_at timestamp with time zone NOT NULL,
    last_ip character varying(64),
    ip_source character varying(16),
    os_name character varying(32),
    browser_name character varying(32),
    revoked_at timestamp with time zone,
    reactivated_at timestamp with time zone,
    auth_epoch bigint DEFAULT '0'::bigint NOT NULL,
    legacy_refresh_allowed boolean DEFAULT false NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    email character varying(320) NOT NULL,
    email_verified_at timestamp with time zone,
    password_hash character varying(255) DEFAULT ''::character varying NOT NULL,
    opaque_record bytea,
    opaque_cred_version integer DEFAULT 1 NOT NULL,
    has_secret_key boolean DEFAULT false NOT NULL,
    pub_user_kem bytea,
    pub_user_sign bytea,
    wrapped_user_keys bytea,
    wrapped_vk_journal bytea,
    staged_credential json,
    pending_hsm_cancels json,
    rekeyed_family_wraps json,
    display_name character varying(200) NOT NULL,
    is_active boolean NOT NULL,
    token_version integer DEFAULT 0 NOT NULL,
    is_superuser boolean NOT NULL,
    is_demo boolean DEFAULT false NOT NULL,
    country character varying(2),
    age_confirmed_at timestamp with time zone,
    age_confirmed_minimum_age integer,
    age_statement text,
    terms_accepted_at timestamp with time zone,
    terms_version character varying(20),
    privacy_version character varying(20),
    terms_statement text,
    health_data_consent_at timestamp with time zone,
    health_consent_version character varying(20),
    health_consent_statement text,
    timezone character varying(64),
    date_style character varying(4),
    time_style character varying(4),
    temperature_unit character varying(1),
    unit_system character varying(10),
    location_cell character varying(32),
    hidden_features json NOT NULL,
    favorite_hubs json NOT NULL,
    onboarding json NOT NULL,
    goals json DEFAULT '[]'::json NOT NULL,
    totp_secret character varying(255),
    totp_enabled boolean DEFAULT false NOT NULL,
    totp_enabled_at timestamp with time zone,
    totp_pending_secret character varying(255),
    totp_pending_created_at timestamp with time zone,
    totp_recovery character varying(2000),
    totp_recovery_generation uuid,
    totp_recovery_acknowledged_at timestamp with time zone,
    disclaimer_acknowledged_at timestamp with time zone,
    ai_photo_consent_at timestamp with time zone,
    ai_photo_consent_version character varying(20),
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_users_date_style CHECK (((date_style IS NULL) OR ((date_style)::text = ANY ((ARRAY['auto'::character varying, 'dmy'::character varying, 'mdy'::character varying, 'ymd'::character varying, 'long'::character varying])::text[])))),
    CONSTRAINT ck_users_time_style CHECK (((time_style IS NULL) OR ((time_style)::text = ANY ((ARRAY['auto'::character varying, 'h12'::character varying, 'h24'::character varying])::text[]))))
);

--
-- Name: vault_batches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vault_batches (
    family_id uuid NOT NULL,
    member_id uuid,
    slot integer DEFAULT 1 NOT NULL,
    kem_capsule bytea NOT NULL,
    commit_tag bytea NOT NULL,
    outsider boolean DEFAULT false NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: weather_observations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.weather_observations (
    location_cell character varying(32) NOT NULL,
    observed_on date NOT NULL,
    pressure_hpa double precision,
    humidity_pct double precision,
    temp_c double precision,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: webauthn_credentials; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.webauthn_credentials (
    user_id uuid NOT NULL,
    credential_id character varying(512) NOT NULL,
    public_key bytea NOT NULL,
    sign_count integer NOT NULL,
    transports character varying(128),
    name character varying(100) NOT NULL,
    last_used_at timestamp with time zone,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: weight_goals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.weight_goals (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    target_value double precision NOT NULL,
    unit character varying(8) NOT NULL,
    start_value double precision,
    start_date date,
    target_date date,
    active boolean NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: workout_exercises; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workout_exercises (
    session_id uuid NOT NULL,
    catalog_item_id uuid,
    measurement_type character varying(32) NOT NULL,
    "position" integer NOT NULL,
    superset_group integer,
    rest_seconds integer,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: workout_goals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workout_goals (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    weekly_sessions_target integer NOT NULL,
    weekly_active_minutes_target integer NOT NULL,
    weekly_sets_target integer,
    weekly_distance_m_target integer,
    max_hr_override integer,
    resting_hr integer,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: workout_plans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workout_plans (
    family_id uuid NOT NULL,
    member_id uuid,
    name character varying(160) NOT NULL,
    notes character varying(1000),
    days json NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: workout_routines; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workout_routines (
    family_id uuid NOT NULL,
    member_id uuid,
    name character varying(160) NOT NULL,
    activity_type character varying(32) NOT NULL,
    notes character varying(1000),
    exercises json NOT NULL,
    shared boolean NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: workout_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workout_sessions (
    family_id uuid NOT NULL,
    member_id uuid NOT NULL,
    performed_on date NOT NULL,
    started_at timestamp with time zone,
    ended_at timestamp with time zone,
    status character varying(20) NOT NULL,
    activity_type character varying(32) NOT NULL,
    source character varying(20) NOT NULL,
    source_app character varying(120),
    external_id character varying(120),
    "position" integer NOT NULL,
    origin_id uuid,
    payload_ciphertext bytea NOT NULL,
    has_route boolean NOT NULL,
    total_distance_m double precision,
    elevation_gain_m double precision,
    elevation_loss_m double precision,
    moving_seconds integer,
    break_count integer,
    route_ciphertext bytea,
    route_storage_backend character varying(20) DEFAULT 'db'::character varying NOT NULL,
    route_storage_ref character varying(200),
    route_size_bytes integer DEFAULT 0 NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_workout_sessions_route_size_nonnegative CHECK ((route_size_bytes >= 0))
);

--
-- Name: workout_sets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workout_sets (
    exercise_id uuid NOT NULL,
    "position" integer NOT NULL,
    set_type character varying(20) NOT NULL,
    completed boolean NOT NULL,
    payload_ciphertext bytea NOT NULL,
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: erasure_ledger_checkpoints id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_ledger_checkpoints ALTER COLUMN id SET DEFAULT nextval('public.erasure_ledger_checkpoints_id_seq'::regclass);

--
-- Name: account_rescue_links account_rescue_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_rescue_links
    ADD CONSTRAINT account_rescue_links_pkey PRIMARY KEY (id);

--
-- Name: account_rescue_links account_rescue_links_token_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_rescue_links
    ADD CONSTRAINT account_rescue_links_token_hash_key UNIQUE (token_hash);

--
-- Name: admin_enrollment_capabilities admin_enrollment_capabilities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_enrollment_capabilities
    ADD CONSTRAINT admin_enrollment_capabilities_pkey PRIMARY KEY (id);

--
-- Name: admin_enrollment_capabilities admin_enrollment_capabilities_secret_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_enrollment_capabilities
    ADD CONSTRAINT admin_enrollment_capabilities_secret_hash_key UNIQUE (secret_hash);

--
-- Name: admin_security_notices admin_security_notices_event_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_security_notices
    ADD CONSTRAINT admin_security_notices_event_key_key UNIQUE (event_key);

--
-- Name: admin_security_notices admin_security_notices_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_security_notices
    ADD CONSTRAINT admin_security_notices_pkey PRIMARY KEY (id);

--
-- Name: admin_session_assurance admin_session_assurance_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_session_assurance
    ADD CONSTRAINT admin_session_assurance_pkey PRIMARY KEY (session_id);

--
-- Name: admin_step_up_receipts admin_step_up_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_step_up_receipts
    ADD CONSTRAINT admin_step_up_receipts_pkey PRIMARY KEY (id);

--
-- Name: admin_step_up_receipts admin_step_up_receipts_secret_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_step_up_receipts
    ADD CONSTRAINT admin_step_up_receipts_secret_hash_key UNIQUE (secret_hash);

--
-- Name: admin_users admin_users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_users
    ADD CONSTRAINT admin_users_pkey PRIMARY KEY (id);

--
-- Name: admin_webauthn_challenges admin_webauthn_challenges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_challenges
    ADD CONSTRAINT admin_webauthn_challenges_pkey PRIMARY KEY (id);

--
-- Name: admin_webauthn_credentials admin_webauthn_credentials_admin_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_credentials
    ADD CONSTRAINT admin_webauthn_credentials_admin_user_id_key UNIQUE (admin_user_id);

--
-- Name: admin_webauthn_credentials admin_webauthn_credentials_credential_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_credentials
    ADD CONSTRAINT admin_webauthn_credentials_credential_id_key UNIQUE (credential_id);

--
-- Name: admin_webauthn_credentials admin_webauthn_credentials_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_credentials
    ADD CONSTRAINT admin_webauthn_credentials_pkey PRIMARY KEY (id);

--
-- Name: ai_jobs ai_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_jobs
    ADD CONSTRAINT ai_jobs_pkey PRIMARY KEY (id);

--
-- Name: api_usage_daily api_usage_daily_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_usage_daily
    ADD CONSTRAINT api_usage_daily_pkey PRIMARY KEY (id);

--
-- Name: archive_imports archive_imports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.archive_imports
    ADD CONSTRAINT archive_imports_pkey PRIMARY KEY (id);

--
-- Name: assessments assessments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_pkey PRIMARY KEY (id);

--
-- Name: assistant_messages assistant_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_messages
    ADD CONSTRAINT assistant_messages_pkey PRIMARY KEY (id);

--
-- Name: assistant_thread_sources assistant_thread_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_sources
    ADD CONSTRAINT assistant_thread_sources_pkey PRIMARY KEY (id);

--
-- Name: assistant_thread_sources assistant_thread_sources_thread_id_source_kind_source_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_sources
    ADD CONSTRAINT assistant_thread_sources_thread_id_source_kind_source_id_key UNIQUE (thread_id, source_kind, source_id);

--
-- Name: assistant_thread_subjects assistant_thread_subjects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_subjects
    ADD CONSTRAINT assistant_thread_subjects_pkey PRIMARY KEY (id);

--
-- Name: assistant_thread_subjects assistant_thread_subjects_thread_id_member_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_subjects
    ADD CONSTRAINT assistant_thread_subjects_thread_id_member_id_key UNIQUE (thread_id, member_id);

--
-- Name: assistant_threads assistant_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_threads
    ADD CONSTRAINT assistant_threads_pkey PRIMARY KEY (id);

--
-- Name: audit_logs audit_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_logs
    ADD CONSTRAINT audit_logs_pkey PRIMARY KEY (id);

--
-- Name: auth_security_notices auth_security_notices_event_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_security_notices
    ADD CONSTRAINT auth_security_notices_event_key_key UNIQUE (event_key);

--
-- Name: auth_security_notices auth_security_notices_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_security_notices
    ADD CONSTRAINT auth_security_notices_pkey PRIMARY KEY (id);

--
-- Name: auth_sessions auth_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_sessions
    ADD CONSTRAINT auth_sessions_pkey PRIMARY KEY (id);

--
-- Name: break_glass_grants break_glass_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_grants
    ADD CONSTRAINT break_glass_grants_pkey PRIMARY KEY (id);

--
-- Name: break_glass_requests break_glass_requests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_requests
    ADD CONSTRAINT break_glass_requests_pkey PRIMARY KEY (id);

--
-- Name: browser_auth_contexts browser_auth_contexts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.browser_auth_contexts
    ADD CONSTRAINT browser_auth_contexts_pkey PRIMARY KEY (id);

--
-- Name: browser_auth_contexts browser_auth_contexts_secret_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.browser_auth_contexts
    ADD CONSTRAINT browser_auth_contexts_secret_hash_key UNIQUE (secret_hash);

--
-- Name: calendar_events calendar_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_pkey PRIMARY KEY (id);

--
-- Name: care_provider_record_links care_provider_record_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_provider_record_links
    ADD CONSTRAINT care_provider_record_links_pkey PRIMARY KEY (id);

--
-- Name: care_providers care_providers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_providers
    ADD CONSTRAINT care_providers_pkey PRIMARY KEY (id);

--
-- Name: claim_grants claim_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.claim_grants
    ADD CONSTRAINT claim_grants_pkey PRIMARY KEY (id);

--
-- Name: clinical_data_repair_state clinical_data_repair_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clinical_data_repair_state
    ADD CONSTRAINT clinical_data_repair_state_pkey PRIMARY KEY (id);

--
-- Name: code_source_status code_source_status_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.code_source_status
    ADD CONSTRAINT code_source_status_pkey PRIMARY KEY (source);

--
-- Name: connection_codes connection_codes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.connection_codes
    ADD CONSTRAINT connection_codes_pkey PRIMARY KEY (id);

--
-- Name: cycle_logs cycle_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_logs
    ADD CONSTRAINT cycle_logs_pkey PRIMARY KEY (id);

--
-- Name: cycle_preferences cycle_preferences_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_preferences
    ADD CONSTRAINT cycle_preferences_pkey PRIMARY KEY (id);

--
-- Name: daily_checkins daily_checkins_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.daily_checkins
    ADD CONSTRAINT daily_checkins_pkey PRIMARY KEY (id);

--
-- Name: document_chunks document_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_chunks
    ADD CONSTRAINT document_chunks_pkey PRIMARY KEY (id);

--
-- Name: document_collections document_collections_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_collections
    ADD CONSTRAINT document_collections_pkey PRIMARY KEY (id);

--
-- Name: document_share_links document_share_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_share_links
    ADD CONSTRAINT document_share_links_pkey PRIMARY KEY (id);

--
-- Name: documents documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);

--
-- Name: dose_logs dose_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dose_logs
    ADD CONSTRAINT dose_logs_pkey PRIMARY KEY (id);

--
-- Name: email_challenges email_challenges_link_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_challenges
    ADD CONSTRAINT email_challenges_link_hash_key UNIQUE (link_hash);

--
-- Name: email_challenges email_challenges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_challenges
    ADD CONSTRAINT email_challenges_pkey PRIMARY KEY (id);

--
-- Name: emergency_snapshots emergency_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.emergency_snapshots
    ADD CONSTRAINT emergency_snapshots_pkey PRIMARY KEY (grant_id);

--
-- Name: episodes episodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.episodes
    ADD CONSTRAINT episodes_pkey PRIMARY KEY (id);

--
-- Name: erasure_ledger_checkpoints erasure_ledger_checkpoints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_ledger_checkpoints
    ADD CONSTRAINT erasure_ledger_checkpoints_pkey PRIMARY KEY (id);

--
-- Name: erasure_ledger_entries erasure_ledger_entries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_ledger_entries
    ADD CONSTRAINT erasure_ledger_entries_pkey PRIMARY KEY (request_id);

--
-- Name: erasure_requests erasure_requests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_requests
    ADD CONSTRAINT erasure_requests_pkey PRIMARY KEY (id);

--
-- Name: erasure_side_effects erasure_side_effects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_side_effects
    ADD CONSTRAINT erasure_side_effects_pkey PRIMARY KEY (id);

--
-- Name: exercise_catalog_items exercise_catalog_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exercise_catalog_items
    ADD CONSTRAINT exercise_catalog_items_pkey PRIMARY KEY (id);

--
-- Name: export_jobs export_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.export_jobs
    ADD CONSTRAINT export_jobs_pkey PRIMARY KEY (id);

--
-- Name: families families_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.families
    ADD CONSTRAINT families_pkey PRIMARY KEY (id);

--
-- Name: family_keys family_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_keys
    ADD CONSTRAINT family_keys_pkey PRIMARY KEY (id);

--
-- Name: family_member_keys family_member_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_member_keys
    ADD CONSTRAINT family_member_keys_pkey PRIMARY KEY (id);

--
-- Name: family_members family_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_members
    ADD CONSTRAINT family_members_pkey PRIMARY KEY (id);

--
-- Name: feature_flags feature_flags_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.feature_flags
    ADD CONSTRAINT feature_flags_pkey PRIMARY KEY (id);

--
-- Name: food_catalog_items food_catalog_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.food_catalog_items
    ADD CONSTRAINT food_catalog_items_pkey PRIMARY KEY (id);

--
-- Name: food_entries food_entries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.food_entries
    ADD CONSTRAINT food_entries_pkey PRIMARY KEY (id);

--
-- Name: food_source_status food_source_status_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.food_source_status
    ADD CONSTRAINT food_source_status_pkey PRIMARY KEY (source);

--
-- Name: genetic_variants genetic_variants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.genetic_variants
    ADD CONSTRAINT genetic_variants_pkey PRIMARY KEY (id);

--
-- Name: health_data_sources health_data_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_data_sources
    ADD CONSTRAINT health_data_sources_pkey PRIMARY KEY (id);

--
-- Name: hubs hubs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hubs
    ADD CONSTRAINT hubs_pkey PRIMARY KEY (id);

--
-- Name: idempotency_keys idempotency_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.idempotency_keys
    ADD CONSTRAINT idempotency_keys_pkey PRIMARY KEY (id);

--
-- Name: immunizations immunizations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunizations
    ADD CONSTRAINT immunizations_pkey PRIMARY KEY (id);

--
-- Name: import_runs import_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_runs
    ADD CONSTRAINT import_runs_pkey PRIMARY KEY (id);

--
-- Name: inbound_addresses inbound_addresses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_addresses
    ADD CONSTRAINT inbound_addresses_pkey PRIMARY KEY (id);

--
-- Name: inbound_messages inbound_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_messages
    ADD CONSTRAINT inbound_messages_pkey PRIMARY KEY (id);

--
-- Name: instance_settings instance_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instance_settings
    ADD CONSTRAINT instance_settings_pkey PRIMARY KEY (key);

--
-- Name: insurance_claims insurance_claims_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_claims
    ADD CONSTRAINT insurance_claims_pkey PRIMARY KEY (id);

--
-- Name: insurance_policies insurance_policies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_policies
    ADD CONSTRAINT insurance_policies_pkey PRIMARY KEY (id);

--
-- Name: intake_links intake_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_links
    ADD CONSTRAINT intake_links_pkey PRIMARY KEY (id);

--
-- Name: intake_submissions intake_submissions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_submissions
    ADD CONSTRAINT intake_submissions_pkey PRIMARY KEY (id);

--
-- Name: intake_submit_receipts intake_submit_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_submit_receipts
    ADD CONSTRAINT intake_submit_receipts_pkey PRIMARY KEY (link_id, key);

--
-- Name: integration_dedup_ledger integration_dedup_ledger_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_dedup_ledger
    ADD CONSTRAINT integration_dedup_ledger_pkey PRIMARY KEY (id);

--
-- Name: integrations integrations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integrations
    ADD CONSTRAINT integrations_pkey PRIMARY KEY (id);

--
-- Name: invitations invitations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invitations
    ADD CONSTRAINT invitations_pkey PRIMARY KEY (id);

--
-- Name: journal_entries journal_entries_member_id_entry_date_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_entries
    ADD CONSTRAINT journal_entries_member_id_entry_date_key UNIQUE (member_id, entry_date);

--
-- Name: journal_entries journal_entries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_entries
    ADD CONSTRAINT journal_entries_pkey PRIMARY KEY (id);

--
-- Name: lab_panels lab_panels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_panels
    ADD CONSTRAINT lab_panels_pkey PRIMARY KEY (id);

--
-- Name: lab_results lab_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_results
    ADD CONSTRAINT lab_results_pkey PRIMARY KEY (id);

--
-- Name: legacy_refresh_exchanges legacy_refresh_exchanges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legacy_refresh_exchanges
    ADD CONSTRAINT legacy_refresh_exchanges_pkey PRIMARY KEY (id);

--
-- Name: legacy_refresh_exchanges legacy_refresh_exchanges_secret_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legacy_refresh_exchanges
    ADD CONSTRAINT legacy_refresh_exchanges_secret_hash_key UNIQUE (secret_hash);

--
-- Name: mcp_clients mcp_clients_client_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_clients
    ADD CONSTRAINT mcp_clients_client_id_key UNIQUE (client_id);

--
-- Name: mcp_clients mcp_clients_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_clients
    ADD CONSTRAINT mcp_clients_pkey PRIMARY KEY (id);

--
-- Name: mcp_grants mcp_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_grants
    ADD CONSTRAINT mcp_grants_pkey PRIMARY KEY (id);

--
-- Name: mcp_tokens mcp_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_tokens
    ADD CONSTRAINT mcp_tokens_pkey PRIMARY KEY (id);

--
-- Name: mcp_tokens mcp_tokens_token_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_tokens
    ADD CONSTRAINT mcp_tokens_token_hash_key UNIQUE (token_hash);

--
-- Name: meal_photos meal_photos_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meal_photos
    ADD CONSTRAINT meal_photos_pkey PRIMARY KEY (id);

--
-- Name: meal_presets meal_presets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meal_presets
    ADD CONSTRAINT meal_presets_pkey PRIMARY KEY (id);

--
-- Name: measurement_annotations measurement_annotations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_annotations
    ADD CONSTRAINT measurement_annotations_pkey PRIMARY KEY (id);

--
-- Name: measurement_chunks measurement_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_chunks
    ADD CONSTRAINT measurement_chunks_pkey PRIMARY KEY (id);

--
-- Name: measurement_daily_rollups measurement_daily_rollups_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_daily_rollups
    ADD CONSTRAINT measurement_daily_rollups_pkey PRIMARY KEY (id);

--
-- Name: measurement_rollup_state measurement_rollup_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_rollup_state
    ADD CONSTRAINT measurement_rollup_state_pkey PRIMARY KEY (id);

--
-- Name: measurements measurements_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurements
    ADD CONSTRAINT measurements_pkey PRIMARY KEY (id);

--
-- Name: medical_codes medical_codes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_codes
    ADD CONSTRAINT medical_codes_pkey PRIMARY KEY (id);

--
-- Name: medical_expenses medical_expenses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_expenses
    ADD CONSTRAINT medical_expenses_pkey PRIMARY KEY (id);

--
-- Name: medical_records medical_records_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_records
    ADD CONSTRAINT medical_records_pkey PRIMARY KEY (id);

--
-- Name: member_links member_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_pkey PRIMARY KEY (id);

--
-- Name: member_relationships member_relationships_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_relationships
    ADD CONSTRAINT member_relationships_pkey PRIMARY KEY (id);

--
-- Name: memberships memberships_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_pkey PRIMARY KEY (id);

--
-- Name: metric_ranges metric_ranges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.metric_ranges
    ADD CONSTRAINT metric_ranges_pkey PRIMARY KEY (id);

--
-- Name: metric_snapshots metric_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.metric_snapshots
    ADD CONSTRAINT metric_snapshots_pkey PRIMARY KEY (id);

--
-- Name: newborn_logs newborn_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.newborn_logs
    ADD CONSTRAINT newborn_logs_pkey PRIMARY KEY (id);

--
-- Name: notifications notifications_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_pkey PRIMARY KEY (id);

--
-- Name: nutrition_goals nutrition_goals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nutrition_goals
    ADD CONSTRAINT nutrition_goals_pkey PRIMARY KEY (id);

--
-- Name: outward_blobs outward_blobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outward_blobs
    ADD CONSTRAINT outward_blobs_pkey PRIMARY KEY (id);

--
-- Name: outward_sources outward_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outward_sources
    ADD CONSTRAINT outward_sources_pkey PRIMARY KEY (id);

--
-- Name: password_reset_authorities password_reset_authorities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.password_reset_authorities
    ADD CONSTRAINT password_reset_authorities_pkey PRIMARY KEY (id);

--
-- Name: password_reset_holds password_reset_holds_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.password_reset_holds
    ADD CONSTRAINT password_reset_holds_pkey PRIMARY KEY (id);

--
-- Name: password_reset_holds password_reset_holds_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.password_reset_holds
    ADD CONSTRAINT password_reset_holds_user_id_key UNIQUE (user_id);

--
-- Name: person_creation_daily person_creation_daily_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.person_creation_daily
    ADD CONSTRAINT person_creation_daily_pkey PRIMARY KEY (actor_user_id, utc_day);

--
-- Name: personal_access_tokens personal_access_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.personal_access_tokens
    ADD CONSTRAINT personal_access_tokens_pkey PRIMARY KEY (id);

--
-- Name: pregnancies pregnancies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pregnancies
    ADD CONSTRAINT pregnancies_pkey PRIMARY KEY (id);

--
-- Name: pregnancy_logs pregnancy_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pregnancy_logs
    ADD CONSTRAINT pregnancy_logs_pkey PRIMARY KEY (id);

--
-- Name: profile_share_links profile_share_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile_share_links
    ADD CONSTRAINT profile_share_links_pkey PRIMARY KEY (id);

--
-- Name: record_chunks record_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_chunks
    ADD CONSTRAINT record_chunks_pkey PRIMARY KEY (id);

--
-- Name: record_document_links record_document_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_document_links
    ADD CONSTRAINT record_document_links_pkey PRIMARY KEY (id);

--
-- Name: record_explanation_sources record_explanation_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanation_sources
    ADD CONSTRAINT record_explanation_sources_pkey PRIMARY KEY (id);

--
-- Name: record_explanations record_explanations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanations
    ADD CONSTRAINT record_explanations_pkey PRIMARY KEY (id);

--
-- Name: refresh_credentials refresh_credentials_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.refresh_credentials
    ADD CONSTRAINT refresh_credentials_pkey PRIMARY KEY (id);

--
-- Name: refresh_credentials refresh_credentials_secret_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.refresh_credentials
    ADD CONSTRAINT refresh_credentials_secret_hash_key UNIQUE (secret_hash);

--
-- Name: reminder_work_cursors reminder_work_cursors_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reminder_work_cursors
    ADD CONSTRAINT reminder_work_cursors_pkey PRIMARY KEY (family_id, phase);

--
-- Name: report_schedule_runs report_schedule_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedule_runs
    ADD CONSTRAINT report_schedule_runs_pkey PRIMARY KEY (id);

--
-- Name: report_schedules report_schedules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedules
    ADD CONSTRAINT report_schedules_pkey PRIMARY KEY (id);

--
-- Name: report_templates report_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_templates
    ADD CONSTRAINT report_templates_pkey PRIMARY KEY (id);

--
-- Name: restore_replays restore_replays_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restore_replays
    ADD CONSTRAINT restore_replays_pkey PRIMARY KEY (target_family_id);

--
-- Name: secops_alerts secops_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secops_alerts
    ADD CONSTRAINT secops_alerts_pkey PRIMARY KEY (id);

--
-- Name: secops_blocks secops_blocks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secops_blocks
    ADD CONSTRAINT secops_blocks_pkey PRIMARY KEY (id);

--
-- Name: secops_events secops_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secops_events
    ADD CONSTRAINT secops_events_pkey PRIMARY KEY (bucket, dedupe_key);

--
-- Name: secops_mutes secops_mutes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secops_mutes
    ADD CONSTRAINT secops_mutes_pkey PRIMARY KEY (id);

--
-- Name: secops_unwrap_hourly secops_unwrap_hourly_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secops_unwrap_hourly
    ADD CONSTRAINT secops_unwrap_hourly_pkey PRIMARY KEY (hour, actor_type, actor_id, scope_ref);

--
-- Name: shared_records shared_records_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shared_records
    ADD CONSTRAINT shared_records_pkey PRIMARY KEY (id);

--
-- Name: sharing_policies sharing_policies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sharing_policies
    ADD CONSTRAINT sharing_policies_pkey PRIMARY KEY (id);

--
-- Name: sleep_entries sleep_entries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sleep_entries
    ADD CONSTRAINT sleep_entries_pkey PRIMARY KEY (id);

--
-- Name: social_histories social_histories_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_histories
    ADD CONSTRAINT social_histories_pkey PRIMARY KEY (id);

--
-- Name: sse_tickets sse_tickets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sse_tickets
    ADD CONSTRAINT sse_tickets_pkey PRIMARY KEY (id);

--
-- Name: sse_tickets sse_tickets_secret_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sse_tickets
    ADD CONSTRAINT sse_tickets_secret_hash_key UNIQUE (secret_hash);

--
-- Name: stand_tests stand_tests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stand_tests
    ADD CONSTRAINT stand_tests_pkey PRIMARY KEY (id);

--
-- Name: supplement_catalog_items supplement_catalog_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_catalog_items
    ADD CONSTRAINT supplement_catalog_items_pkey PRIMARY KEY (id);

--
-- Name: supplement_intakes supplement_intakes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_intakes
    ADD CONSTRAINT supplement_intakes_pkey PRIMARY KEY (id);

--
-- Name: supplement_source_status supplement_source_status_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_source_status
    ADD CONSTRAINT supplement_source_status_pkey PRIMARY KEY (source);

--
-- Name: supplement_spans supplement_spans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_spans
    ADD CONSTRAINT supplement_spans_pkey PRIMARY KEY (id);

--
-- Name: supplement_stock_events supplement_stock_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_stock_events
    ADD CONSTRAINT supplement_stock_events_pkey PRIMARY KEY (id);

--
-- Name: supplements supplements_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplements
    ADD CONSTRAINT supplements_pkey PRIMARY KEY (id);

--
-- Name: totp_used_steps totp_used_steps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.totp_used_steps
    ADD CONSTRAINT totp_used_steps_pkey PRIMARY KEY (user_id, factor_id, timestep);

--
-- Name: treatment_cycles treatment_cycles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.treatment_cycles
    ADD CONSTRAINT treatment_cycles_pkey PRIMARY KEY (id);

--
-- Name: trusted_senders trusted_senders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trusted_senders
    ADD CONSTRAINT trusted_senders_pkey PRIMARY KEY (id);

--
-- Name: unit_connections unit_connections_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unit_connections
    ADD CONSTRAINT unit_connections_pkey PRIMARY KEY (id);

--
-- Name: archive_imports uq_archive_import_fingerprint; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.archive_imports
    ADD CONSTRAINT uq_archive_import_fingerprint UNIQUE (family_id, fingerprint);

--
-- Name: auth_sessions uq_auth_session_device_epoch; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_sessions
    ADD CONSTRAINT uq_auth_session_device_epoch UNIQUE (device_id, device_epoch);

--
-- Name: care_provider_record_links uq_care_provider_record; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_provider_record_links
    ADD CONSTRAINT uq_care_provider_record UNIQUE (provider_id, record_id);

--
-- Name: daily_checkins uq_checkin_member_day; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.daily_checkins
    ADD CONSTRAINT uq_checkin_member_day UNIQUE (member_id, logged_on);

--
-- Name: clinical_data_repair_state uq_clinical_data_repair_family_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clinical_data_repair_state
    ADD CONSTRAINT uq_clinical_data_repair_family_key UNIQUE (family_id, repair_key);

--
-- Name: connection_codes uq_connection_codes_family; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.connection_codes
    ADD CONSTRAINT uq_connection_codes_family UNIQUE (family_id);

--
-- Name: connection_codes uq_connection_codes_hash; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.connection_codes
    ADD CONSTRAINT uq_connection_codes_hash UNIQUE (token_hash);

--
-- Name: cycle_logs uq_cycle_member_day; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_logs
    ADD CONSTRAINT uq_cycle_member_day UNIQUE (member_id, logged_on);

--
-- Name: cycle_preferences uq_cycle_pref_member; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_preferences
    ADD CONSTRAINT uq_cycle_pref_member UNIQUE (member_id);

--
-- Name: erasure_ledger_entries uq_erasure_ledger_entries_position; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_ledger_entries
    ADD CONSTRAINT uq_erasure_ledger_entries_position UNIQUE (sequence, entry_offset);

--
-- Name: family_member_keys uq_family_member_keys_epoch; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_member_keys
    ADD CONSTRAINT uq_family_member_keys_epoch UNIQUE (family_id, user_id, key_epoch);

--
-- Name: idempotency_keys uq_idempotency_user_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.idempotency_keys
    ADD CONSTRAINT uq_idempotency_user_key UNIQUE (user_id, key);

--
-- Name: inbound_messages uq_inbound_messages_family_dedup; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_messages
    ADD CONSTRAINT uq_inbound_messages_family_dedup UNIQUE (family_id, dedup_hash);

--
-- Name: integration_dedup_ledger uq_integration_dedup_sample; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_dedup_ledger
    ADD CONSTRAINT uq_integration_dedup_sample UNIQUE (integration_id, sample_key_hmac);

--
-- Name: measurement_daily_rollups uq_measurement_rollup_member_metric_bucket; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_daily_rollups
    ADD CONSTRAINT uq_measurement_rollup_member_metric_bucket UNIQUE (member_id, metric_type, custom_metric, day, grain, hour);

--
-- Name: measurement_rollup_state uq_measurement_rollup_state_family; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_rollup_state
    ADD CONSTRAINT uq_measurement_rollup_state_family UNIQUE (family_id);

--
-- Name: metric_ranges uq_metric_range_member_metric; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.metric_ranges
    ADD CONSTRAINT uq_metric_range_member_metric UNIQUE (member_id, metric_type, custom_metric);

--
-- Name: record_document_links uq_record_document; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_document_links
    ADD CONSTRAINT uq_record_document UNIQUE (record_id, document_id);

--
-- Name: record_explanation_sources uq_record_explanation_source; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanation_sources
    ADD CONSTRAINT uq_record_explanation_source UNIQUE (explanation_id, kind, source_id);

--
-- Name: refresh_credentials uq_refresh_credential_generation; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.refresh_credentials
    ADD CONSTRAINT uq_refresh_credential_generation UNIQUE (session_id, generation);

--
-- Name: member_relationships uq_relationship_edge; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_relationships
    ADD CONSTRAINT uq_relationship_edge UNIQUE (from_member_id, to_member_id, relation_type);

--
-- Name: sleep_entries uq_sleep_member_night; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sleep_entries
    ADD CONSTRAINT uq_sleep_member_night UNIQUE (member_id, night_of);

--
-- Name: trusted_senders uq_trusted_senders_user_address; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trusted_senders
    ADD CONSTRAINT uq_trusted_senders_user_address UNIQUE (user_id, address);

--
-- Name: user_devices uq_user_device; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_devices
    ADD CONSTRAINT uq_user_device UNIQUE (user_id, client_device_id);

--
-- Name: memberships uq_user_family; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT uq_user_family UNIQUE (user_id, family_id);

--
-- Name: weather_observations uq_weather_cell_day; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.weather_observations
    ADD CONSTRAINT uq_weather_cell_day UNIQUE (location_cell, observed_on);

--
-- Name: user_devices user_devices_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_devices
    ADD CONSTRAINT user_devices_pkey PRIMARY KEY (id);

--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);

--
-- Name: vault_batches vault_batches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_batches
    ADD CONSTRAINT vault_batches_pkey PRIMARY KEY (id);

--
-- Name: weather_observations weather_observations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.weather_observations
    ADD CONSTRAINT weather_observations_pkey PRIMARY KEY (id);

--
-- Name: webauthn_credentials webauthn_credentials_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webauthn_credentials
    ADD CONSTRAINT webauthn_credentials_pkey PRIMARY KEY (id);

--
-- Name: weight_goals weight_goals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.weight_goals
    ADD CONSTRAINT weight_goals_pkey PRIMARY KEY (id);

--
-- Name: workout_exercises workout_exercises_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_exercises
    ADD CONSTRAINT workout_exercises_pkey PRIMARY KEY (id);

--
-- Name: workout_goals workout_goals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_goals
    ADD CONSTRAINT workout_goals_pkey PRIMARY KEY (id);

--
-- Name: workout_plans workout_plans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_plans
    ADD CONSTRAINT workout_plans_pkey PRIMARY KEY (id);

--
-- Name: workout_routines workout_routines_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_routines
    ADD CONSTRAINT workout_routines_pkey PRIMARY KEY (id);

--
-- Name: workout_sessions workout_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_sessions
    ADD CONSTRAINT workout_sessions_pkey PRIMARY KEY (id);

--
-- Name: workout_sets workout_sets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_sets
    ADD CONSTRAINT workout_sets_pkey PRIMARY KEY (id);

--
-- Name: ix_account_rescue_links_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_account_rescue_links_expires_at ON public.account_rescue_links USING btree (expires_at);

--
-- Name: ix_account_rescue_links_restore_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_account_rescue_links_restore_email ON public.account_rescue_links USING btree (restore_email);

--
-- Name: ix_account_rescue_links_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_account_rescue_links_user_id ON public.account_rescue_links USING btree (user_id);

--
-- Name: ix_admin_enrollment_capabilities_admin_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_enrollment_capabilities_admin_user_id ON public.admin_enrollment_capabilities USING btree (admin_user_id);

--
-- Name: ix_admin_enrollment_capabilities_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_enrollment_capabilities_expires_at ON public.admin_enrollment_capabilities USING btree (expires_at);

--
-- Name: ix_admin_security_notices_admin_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_security_notices_admin_created ON public.admin_security_notices USING btree (admin_user_id, created_at);

--
-- Name: ix_admin_session_assurance_admin_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_session_assurance_admin_user_id ON public.admin_session_assurance USING btree (admin_user_id);

--
-- Name: ix_admin_session_assurance_credential_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_session_assurance_credential_id ON public.admin_session_assurance USING btree (credential_id);

--
-- Name: ix_admin_step_up_receipts_admin_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_step_up_receipts_admin_user_id ON public.admin_step_up_receipts USING btree (admin_user_id);

--
-- Name: ix_admin_step_up_receipts_browser_context_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_step_up_receipts_browser_context_id ON public.admin_step_up_receipts USING btree (browser_context_id);

--
-- Name: ix_admin_step_up_receipts_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_step_up_receipts_expires_at ON public.admin_step_up_receipts USING btree (expires_at);

--
-- Name: ix_admin_step_up_receipts_session_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_step_up_receipts_session_id ON public.admin_step_up_receipts USING btree (session_id);

--
-- Name: ix_admin_users_email; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_admin_users_email ON public.admin_users USING btree (email);

--
-- Name: ix_admin_webauthn_challenges_admin_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_webauthn_challenges_admin_user_id ON public.admin_webauthn_challenges USING btree (admin_user_id);

--
-- Name: ix_admin_webauthn_challenges_browser_context_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_webauthn_challenges_browser_context_id ON public.admin_webauthn_challenges USING btree (browser_context_id);

--
-- Name: ix_admin_webauthn_challenges_capability_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_webauthn_challenges_capability_id ON public.admin_webauthn_challenges USING btree (capability_id);

--
-- Name: ix_admin_webauthn_challenges_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_webauthn_challenges_expires_at ON public.admin_webauthn_challenges USING btree (expires_at);

--
-- Name: ix_admin_webauthn_challenges_session_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_admin_webauthn_challenges_session_id ON public.admin_webauthn_challenges USING btree (session_id);

--
-- Name: ix_ai_jobs_claim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_jobs_claim ON public.ai_jobs USING btree (status, priority, created_at);

--
-- Name: ix_ai_jobs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_jobs_family_id ON public.ai_jobs USING btree (family_id);

--
-- Name: ix_ai_jobs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_jobs_status ON public.ai_jobs USING btree (status);

--
-- Name: ix_api_usage_daily_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_usage_daily_day ON public.api_usage_daily USING btree (day);

--
-- Name: ix_api_usage_daily_key_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_usage_daily_key_id ON public.api_usage_daily USING btree (key_id);

--
-- Name: ix_archive_imports_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_archive_imports_family_id ON public.archive_imports USING btree (family_id);

--
-- Name: ix_assessments_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assessments_family_id ON public.assessments USING btree (family_id);

--
-- Name: ix_assessments_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assessments_member_id ON public.assessments USING btree (member_id);

--
-- Name: ix_assessments_questionnaire_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assessments_questionnaire_key ON public.assessments USING btree (questionnaire_key);

--
-- Name: ix_assessments_taken_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assessments_taken_on ON public.assessments USING btree (taken_on);

--
-- Name: ix_assistant_messages_sent_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_messages_sent_at ON public.assistant_messages USING btree (sent_at);

--
-- Name: ix_assistant_messages_thread_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_messages_thread_id ON public.assistant_messages USING btree (thread_id);

--
-- Name: ix_assistant_thread_sources_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_thread_sources_family_id ON public.assistant_thread_sources USING btree (family_id);

--
-- Name: ix_assistant_thread_sources_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_thread_sources_member_id ON public.assistant_thread_sources USING btree (member_id);

--
-- Name: ix_assistant_thread_sources_source_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_thread_sources_source_id ON public.assistant_thread_sources USING btree (source_id);

--
-- Name: ix_assistant_thread_sources_thread_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_thread_sources_thread_id ON public.assistant_thread_sources USING btree (thread_id);

--
-- Name: ix_assistant_thread_subjects_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_thread_subjects_family_id ON public.assistant_thread_subjects USING btree (family_id);

--
-- Name: ix_assistant_thread_subjects_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_thread_subjects_member_id ON public.assistant_thread_subjects USING btree (member_id);

--
-- Name: ix_assistant_thread_subjects_thread_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_thread_subjects_thread_id ON public.assistant_thread_subjects USING btree (thread_id);

--
-- Name: ix_assistant_threads_created_by; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_threads_created_by ON public.assistant_threads USING btree (created_by);

--
-- Name: ix_assistant_threads_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_threads_family_id ON public.assistant_threads USING btree (family_id);

--
-- Name: ix_assistant_threads_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_assistant_threads_member_id ON public.assistant_threads USING btree (member_id);

--
-- Name: ix_audit_logs_action; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_action ON public.audit_logs USING btree (action);

--
-- Name: ix_audit_logs_action_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_action_created ON public.audit_logs USING btree (action, created_at);

--
-- Name: ix_audit_logs_actor_security; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_actor_security ON public.audit_logs USING btree (actor_id, created_at) WHERE ((action)::text = ANY ((ARRAY['login'::character varying, 'login_unknown_device'::character varying, 'login_failed'::character varying, 'twofa_verify_failed'::character varying, 'twofa_enable'::character varying, 'twofa_disable'::character varying, 'twofa_recovery_reissue'::character varying, 'passkey_create'::character varying, 'passkey_delete'::character varying, 'logout'::character varying, 'device_revoke'::character varying, 'session_reuse'::character varying, 'password_change'::character varying, 'email_change'::character varying, 'password_reset_held'::character varying, 'password_reset_hold_released'::character varying, 'password_reset_hold_cancelled'::character varying, 'account_rescued'::character varying, 'api_token_create'::character varying, 'api_token_revoke'::character varying, 'invitation_create'::character varying, 'invitation_resend'::character varying, 'share_link_create'::character varying, 'report_link_create'::character varying, 'intake_link_create'::character varying, 'report_schedule_create'::character varying, 'share_create'::character varying, 'connection_request'::character varying, 'connection_respond'::character varying, 'claim_grant_create'::character varying, 'break_glass_grant'::character varying])::text[]));

--
-- Name: ix_audit_logs_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_created_at ON public.audit_logs USING btree (created_at);

--
-- Name: ix_audit_logs_family_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_family_created ON public.audit_logs USING btree (family_id, created_at);

--
-- Name: ix_audit_logs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_family_id ON public.audit_logs USING btree (family_id);

--
-- Name: ix_audit_logs_family_retention_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_family_retention_created ON public.audit_logs USING btree (family_id, retention_class, created_at);

--
-- Name: ix_audit_logs_pending_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_pending_id ON public.audit_logs USING btree (id) WHERE (format_version <> 1);

--
-- Name: ix_audit_logs_security_signal; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_security_signal ON public.audit_logs USING btree (action, created_at) WHERE ((action)::text = ANY ((ARRAY['login_failed'::character varying, 'password_reset_requested'::character varying])::text[]));

--
-- Name: ix_audit_logs_sink_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_logs_sink_pending ON public.audit_logs USING btree (created_at) WHERE sink_pending;

--
-- Name: ix_auth_security_notices_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_auth_security_notices_pending ON public.auth_security_notices USING btree (created_at) WHERE (delivered_at IS NULL);

--
-- Name: ix_auth_security_notices_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_auth_security_notices_user_id ON public.auth_security_notices USING btree (user_id);

--
-- Name: ix_auth_sessions_absolute_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_auth_sessions_absolute_expires_at ON public.auth_sessions USING btree (absolute_expires_at);

--
-- Name: ix_auth_sessions_admin_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_auth_sessions_admin_user_id ON public.auth_sessions USING btree (admin_user_id);

--
-- Name: ix_auth_sessions_device_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_auth_sessions_device_id ON public.auth_sessions USING btree (device_id);

--
-- Name: ix_auth_sessions_idle_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_auth_sessions_idle_expires_at ON public.auth_sessions USING btree (idle_expires_at);

--
-- Name: ix_auth_sessions_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_auth_sessions_user_id ON public.auth_sessions USING btree (user_id);

--
-- Name: ix_break_glass_grants_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_break_glass_grants_active ON public.break_glass_grants USING btree (active);

--
-- Name: ix_break_glass_grants_connection_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_break_glass_grants_connection_id ON public.break_glass_grants USING btree (connection_id);

--
-- Name: ix_break_glass_grants_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_break_glass_grants_family_id ON public.break_glass_grants USING btree (family_id);

--
-- Name: ix_break_glass_grants_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_break_glass_grants_member_id ON public.break_glass_grants USING btree (member_id);

--
-- Name: ix_break_glass_requests_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_break_glass_requests_family_id ON public.break_glass_requests USING btree (family_id);

--
-- Name: ix_break_glass_requests_grant_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_break_glass_requests_grant_id ON public.break_glass_requests USING btree (grant_id);

--
-- Name: ix_break_glass_requests_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_break_glass_requests_status ON public.break_glass_requests USING btree (status);

--
-- Name: ix_calendar_events_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_document_id ON public.calendar_events USING btree (document_id);

--
-- Name: ix_calendar_events_event_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_event_type ON public.calendar_events USING btree (event_type);

--
-- Name: ix_calendar_events_external_uid_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_external_uid_hash ON public.calendar_events USING btree (external_uid_hash);

--
-- Name: ix_calendar_events_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_family_id ON public.calendar_events USING btree (family_id);

--
-- Name: ix_calendar_events_family_scheduled; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_family_scheduled ON public.calendar_events USING btree (family_id, scheduled_for);

--
-- Name: ix_calendar_events_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_member_id ON public.calendar_events USING btree (member_id);

--
-- Name: ix_calendar_events_reminder_generated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_reminder_generated ON public.calendar_events USING btree (reminder_generated);

--
-- Name: ix_calendar_events_scheduled_for; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_scheduled_for ON public.calendar_events USING btree (scheduled_for);

--
-- Name: ix_calendar_events_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_status ON public.calendar_events USING btree (status);

--
-- Name: ix_calendar_events_supplement; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_supplement ON public.calendar_events USING btree (supplement_id);

--
-- Name: ix_calendar_events_supplement_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_calendar_events_supplement_id ON public.calendar_events USING btree (supplement_id);

--
-- Name: ix_care_provider_record_links_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_care_provider_record_links_family_id ON public.care_provider_record_links USING btree (family_id);

--
-- Name: ix_care_provider_record_links_provider_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_care_provider_record_links_provider_id ON public.care_provider_record_links USING btree (provider_id);

--
-- Name: ix_care_provider_record_links_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_care_provider_record_links_record_id ON public.care_provider_record_links USING btree (record_id);

--
-- Name: ix_care_providers_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_care_providers_family_id ON public.care_providers USING btree (family_id);

--
-- Name: ix_care_providers_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_care_providers_history ON public.care_providers USING btree (family_id, created_at, id);

--
-- Name: ix_care_providers_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_care_providers_member_id ON public.care_providers USING btree (member_id);

--
-- Name: ix_claim_grants_claimant_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_claim_grants_claimant_user_id ON public.claim_grants USING btree (claimant_user_id);

--
-- Name: ix_claim_grants_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_claim_grants_expires_at ON public.claim_grants USING btree (expires_at);

--
-- Name: ix_claim_grants_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_claim_grants_family_id ON public.claim_grants USING btree (family_id);

--
-- Name: ix_claim_grants_issuer_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_claim_grants_issuer_user_id ON public.claim_grants USING btree (issuer_user_id);

--
-- Name: ix_claim_grants_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_claim_grants_member_id ON public.claim_grants USING btree (member_id);

--
-- Name: ix_claim_grants_token_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_claim_grants_token_hash ON public.claim_grants USING btree (token_hash);

--
-- Name: ix_clinical_data_repair_state_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_clinical_data_repair_state_family_id ON public.clinical_data_repair_state USING btree (family_id);

--
-- Name: ix_connection_codes_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_connection_codes_expires_at ON public.connection_codes USING btree (expires_at);

--
-- Name: ix_cycle_logs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cycle_logs_family_id ON public.cycle_logs USING btree (family_id);

--
-- Name: ix_cycle_logs_logged_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cycle_logs_logged_on ON public.cycle_logs USING btree (logged_on);

--
-- Name: ix_cycle_logs_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cycle_logs_member_id ON public.cycle_logs USING btree (member_id);

--
-- Name: ix_cycle_preferences_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cycle_preferences_family_id ON public.cycle_preferences USING btree (family_id);

--
-- Name: ix_cycle_preferences_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cycle_preferences_member_id ON public.cycle_preferences USING btree (member_id);

--
-- Name: ix_daily_checkins_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_daily_checkins_family_id ON public.daily_checkins USING btree (family_id);

--
-- Name: ix_daily_checkins_logged_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_daily_checkins_logged_on ON public.daily_checkins USING btree (logged_on);

--
-- Name: ix_daily_checkins_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_daily_checkins_member_id ON public.daily_checkins USING btree (member_id);

--
-- Name: ix_document_chunks_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_chunks_document_id ON public.document_chunks USING btree (document_id);

--
-- Name: ix_document_chunks_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_chunks_family_id ON public.document_chunks USING btree (family_id);

--
-- Name: ix_document_collections_collection_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_collections_collection_date ON public.document_collections USING btree (collection_date);

--
-- Name: ix_document_collections_document_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_collections_document_type ON public.document_collections USING btree (document_type);

--
-- Name: ix_document_collections_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_collections_family_id ON public.document_collections USING btree (family_id);

--
-- Name: ix_document_collections_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_collections_member_id ON public.document_collections USING btree (member_id);

--
-- Name: ix_document_share_links_collection_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_share_links_collection_id ON public.document_share_links USING btree (collection_id);

--
-- Name: ix_document_share_links_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_share_links_document_id ON public.document_share_links USING btree (document_id);

--
-- Name: ix_document_share_links_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_share_links_family_id ON public.document_share_links USING btree (family_id);

--
-- Name: ix_document_share_links_token; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_document_share_links_token ON public.document_share_links USING btree (token);

--
-- Name: ix_documents_collection_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_collection_id ON public.documents USING btree (collection_id);

--
-- Name: ix_documents_document_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_document_date ON public.documents USING btree (document_date);

--
-- Name: ix_documents_document_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_document_type ON public.documents USING btree (document_type);

--
-- Name: ix_documents_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_family_id ON public.documents USING btree (family_id);

--
-- Name: ix_documents_filename_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_filename_trgm ON public.documents USING gin (lower((filename)::text) public.gin_trgm_ops);

--
-- Name: ix_documents_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_member_id ON public.documents USING btree (member_id);

--
-- Name: ix_documents_parse_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_parse_status ON public.documents USING btree (parse_status);

--
-- Name: ix_documents_scan_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_documents_scan_pending ON public.documents USING btree (updated_at) WHERE ((scan_status)::text = 'pending'::text);

--
-- Name: ix_dose_logs_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_dose_logs_family ON public.dose_logs USING btree (family_id);

--
-- Name: ix_dose_logs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_dose_logs_family_id ON public.dose_logs USING btree (family_id);

--
-- Name: ix_dose_logs_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_dose_logs_kind ON public.dose_logs USING btree (kind);

--
-- Name: ix_dose_logs_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_dose_logs_member ON public.dose_logs USING btree (member_id);

--
-- Name: ix_dose_logs_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_dose_logs_member_id ON public.dose_logs USING btree (member_id);

--
-- Name: ix_dose_logs_taken_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_dose_logs_taken_at ON public.dose_logs USING btree (taken_at);

--
-- Name: ix_email_challenges_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_challenges_email ON public.email_challenges USING btree (email);

--
-- Name: ix_email_challenges_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_challenges_user_id ON public.email_challenges USING btree (user_id);

--
-- Name: ix_emergency_snapshots_blob_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_emergency_snapshots_blob_id ON public.emergency_snapshots USING btree (blob_id);

--
-- Name: ix_emergency_snapshots_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_emergency_snapshots_family_id ON public.emergency_snapshots USING btree (family_id);

--
-- Name: ix_episodes_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_episodes_family_id ON public.episodes USING btree (family_id);

--
-- Name: ix_episodes_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_episodes_history ON public.episodes USING btree (family_id, started_at, id);

--
-- Name: ix_episodes_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_episodes_member_id ON public.episodes USING btree (member_id);

--
-- Name: ix_episodes_started_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_episodes_started_at ON public.episodes USING btree (started_at);

--
-- Name: ix_erasure_ledger_entries_scope_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_ledger_entries_scope_family ON public.erasure_ledger_entries USING btree (scope, target_family_id);

--
-- Name: ix_erasure_requests_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_requests_due ON public.erasure_requests USING btree (status, next_attempt_at);

--
-- Name: ix_erasure_requests_parent_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_requests_parent_id ON public.erasure_requests USING btree (parent_id);

--
-- Name: ix_erasure_requests_target_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_requests_target_family_id ON public.erasure_requests USING btree (target_family_id);

--
-- Name: ix_erasure_requests_target_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_requests_target_member_id ON public.erasure_requests USING btree (target_member_id);

--
-- Name: ix_erasure_requests_target_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_requests_target_user_id ON public.erasure_requests USING btree (target_user_id);

--
-- Name: ix_erasure_side_effects_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_side_effects_due ON public.erasure_side_effects USING btree (completed_at, next_attempt_at);

--
-- Name: ix_erasure_side_effects_request_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_erasure_side_effects_request_id ON public.erasure_side_effects USING btree (request_id);

--
-- Name: ix_exercise_catalog_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exercise_catalog_category ON public.exercise_catalog_items USING btree (category);

--
-- Name: ix_exercise_catalog_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exercise_catalog_family ON public.exercise_catalog_items USING btree (family_id);

--
-- Name: ix_exercise_catalog_items_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exercise_catalog_items_category ON public.exercise_catalog_items USING btree (category);

--
-- Name: ix_exercise_catalog_items_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exercise_catalog_items_family_id ON public.exercise_catalog_items USING btree (family_id);

--
-- Name: ix_exercise_catalog_items_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exercise_catalog_items_name ON public.exercise_catalog_items USING btree (name);

--
-- Name: ix_exercise_catalog_items_seed_suggest; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exercise_catalog_items_seed_suggest ON public.exercise_catalog_items USING btree (name, id) WHERE ((source)::text = 'seed'::text);

--
-- Name: ix_exercise_catalog_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exercise_catalog_name_trgm ON public.exercise_catalog_items USING gin (lower((name)::text) public.gin_trgm_ops);

--
-- Name: ix_export_jobs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_export_jobs_family_id ON public.export_jobs USING btree (family_id);

--
-- Name: ix_export_jobs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_export_jobs_status ON public.export_jobs USING btree (status);

--
-- Name: ix_family_keys_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_family_keys_family_id ON public.family_keys USING btree (family_id);

--
-- Name: ix_family_member_keys_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_family_member_keys_family_id ON public.family_member_keys USING btree (family_id);

--
-- Name: ix_family_member_keys_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_family_member_keys_user_id ON public.family_member_keys USING btree (user_id);

--
-- Name: ix_family_members_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_family_members_family_id ON public.family_members USING btree (family_id);

--
-- Name: ix_family_members_photo_scan_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_family_members_photo_scan_pending ON public.family_members USING btree (updated_at) WHERE ((photo_scan_status)::text = 'pending'::text);

--
-- Name: ix_family_members_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_family_members_user_id ON public.family_members USING btree (user_id);

--
-- Name: ix_feature_flags_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_feature_flags_key ON public.feature_flags USING btree (key);

--
-- Name: ix_food_catalog_barcode; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_barcode ON public.food_catalog_items USING btree (barcode);

--
-- Name: ix_food_catalog_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_family ON public.food_catalog_items USING btree (family_id);

--
-- Name: ix_food_catalog_items_barcode; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_items_barcode ON public.food_catalog_items USING btree (barcode);

--
-- Name: ix_food_catalog_items_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_items_family_id ON public.food_catalog_items USING btree (family_id);

--
-- Name: ix_food_catalog_items_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_items_name ON public.food_catalog_items USING btree (name);

--
-- Name: ix_food_catalog_items_seed_suggest; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_items_seed_suggest ON public.food_catalog_items USING btree (name, id) WHERE ((source)::text = 'seed'::text);

--
-- Name: ix_food_catalog_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_name ON public.food_catalog_items USING btree (name);

--
-- Name: ix_food_catalog_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_catalog_name_trgm ON public.food_catalog_items USING gin (lower((name)::text) public.gin_trgm_ops);

--
-- Name: ix_food_entries_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_family ON public.food_entries USING btree (family_id);

--
-- Name: ix_food_entries_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_family_id ON public.food_entries USING btree (family_id);

--
-- Name: ix_food_entries_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_history ON public.food_entries USING btree (family_id, logged_on, id);

--
-- Name: ix_food_entries_logged; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_logged ON public.food_entries USING btree (logged_on);

--
-- Name: ix_food_entries_logged_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_logged_on ON public.food_entries USING btree (logged_on);

--
-- Name: ix_food_entries_meal_photo_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_meal_photo_id ON public.food_entries USING btree (meal_photo_id);

--
-- Name: ix_food_entries_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_member ON public.food_entries USING btree (member_id);

--
-- Name: ix_food_entries_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_food_entries_member_id ON public.food_entries USING btree (member_id);

--
-- Name: ix_genetic_variants_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_genetic_variants_family_id ON public.genetic_variants USING btree (family_id);

--
-- Name: ix_genetic_variants_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_genetic_variants_history ON public.genetic_variants USING btree (family_id, created_at, id);

--
-- Name: ix_genetic_variants_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_genetic_variants_member_id ON public.genetic_variants USING btree (member_id);

--
-- Name: ix_health_data_sources_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_health_data_sources_family_id ON public.health_data_sources USING btree (family_id);

--
-- Name: ix_health_data_sources_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_health_data_sources_member_id ON public.health_data_sources USING btree (member_id);

--
-- Name: ix_hubs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_hubs_family_id ON public.hubs USING btree (family_id);

--
-- Name: ix_hubs_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_hubs_member_id ON public.hubs USING btree (member_id);

--
-- Name: ix_hubs_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_hubs_record_id ON public.hubs USING btree (record_id);

--
-- Name: ix_idempotency_keys_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_idempotency_keys_user_id ON public.idempotency_keys USING btree (user_id);

--
-- Name: ix_immunizations_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_immunizations_family_id ON public.immunizations USING btree (family_id);

--
-- Name: ix_immunizations_given_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_immunizations_given_on ON public.immunizations USING btree (given_on);

--
-- Name: ix_immunizations_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_immunizations_member_id ON public.immunizations USING btree (member_id);

--
-- Name: ix_immunizations_vaccine_code; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_immunizations_vaccine_code ON public.immunizations USING btree (vaccine_code);

--
-- Name: ix_import_runs_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_import_runs_expires_at ON public.import_runs USING btree (expires_at);

--
-- Name: ix_import_runs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_import_runs_family_id ON public.import_runs USING btree (family_id);

--
-- Name: ix_import_runs_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_import_runs_member_id ON public.import_runs USING btree (member_id);

--
-- Name: ix_import_runs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_import_runs_status ON public.import_runs USING btree (status);

--
-- Name: ix_inbound_addresses_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_inbound_addresses_family_id ON public.inbound_addresses USING btree (family_id);

--
-- Name: ix_inbound_addresses_token_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_inbound_addresses_token_hash ON public.inbound_addresses USING btree (token_hash);

--
-- Name: ix_inbound_addresses_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_inbound_addresses_user_id ON public.inbound_addresses USING btree (user_id);

--
-- Name: ix_inbound_messages_address_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_inbound_messages_address_id ON public.inbound_messages USING btree (address_id);

--
-- Name: ix_inbound_messages_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_inbound_messages_expires_at ON public.inbound_messages USING btree (expires_at);

--
-- Name: ix_inbound_messages_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_inbound_messages_family_id ON public.inbound_messages USING btree (family_id);

--
-- Name: ix_inbound_messages_owner_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_inbound_messages_owner_user_id ON public.inbound_messages USING btree (owner_user_id);

--
-- Name: ix_inbound_messages_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_inbound_messages_status ON public.inbound_messages USING btree (status);

--
-- Name: ix_insurance_claims_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_claims_family_id ON public.insurance_claims USING btree (family_id);

--
-- Name: ix_insurance_claims_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_claims_history ON public.insurance_claims USING btree (family_id, service_date, id);

--
-- Name: ix_insurance_claims_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_claims_member_id ON public.insurance_claims USING btree (member_id);

--
-- Name: ix_insurance_claims_policy_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_claims_policy_id ON public.insurance_claims USING btree (policy_id);

--
-- Name: ix_insurance_claims_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_claims_status ON public.insurance_claims USING btree (status);

--
-- Name: ix_insurance_policies_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_policies_family_id ON public.insurance_policies USING btree (family_id);

--
-- Name: ix_insurance_policies_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_policies_history ON public.insurance_policies USING btree (family_id, created_at, id);

--
-- Name: ix_insurance_policies_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_insurance_policies_member_id ON public.insurance_policies USING btree (member_id);

--
-- Name: ix_intake_links_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_links_family_id ON public.intake_links USING btree (family_id);

--
-- Name: ix_intake_links_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_links_member_id ON public.intake_links USING btree (member_id);

--
-- Name: ix_intake_links_token_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_intake_links_token_hash ON public.intake_links USING btree (token_hash);

--
-- Name: ix_intake_submissions_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_submissions_family_id ON public.intake_submissions USING btree (family_id);

--
-- Name: ix_intake_submissions_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_submissions_history ON public.intake_submissions USING btree (family_id, created_at, id);

--
-- Name: ix_intake_submissions_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_submissions_member_id ON public.intake_submissions USING btree (member_id);

--
-- Name: ix_intake_submissions_pending_admission; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_submissions_pending_admission ON public.intake_submissions USING btree (family_id, status, id);

--
-- Name: ix_intake_submissions_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_submissions_status ON public.intake_submissions USING btree (status);

--
-- Name: ix_intake_submit_receipts_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_intake_submit_receipts_created_at ON public.intake_submit_receipts USING btree (created_at);

--
-- Name: ix_integration_dedup_ledger_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_dedup_ledger_family_id ON public.integration_dedup_ledger USING btree (family_id);

--
-- Name: ix_integration_dedup_ledger_integration_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_dedup_ledger_integration_id ON public.integration_dedup_ledger USING btree (integration_id);

--
-- Name: ix_integrations_connected_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integrations_connected_by_user_id ON public.integrations USING btree (connected_by_user_id);

--
-- Name: ix_integrations_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integrations_family_id ON public.integrations USING btree (family_id);

--
-- Name: ix_integrations_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integrations_member_id ON public.integrations USING btree (member_id);

--
-- Name: ix_integrations_provider; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integrations_provider ON public.integrations USING btree (provider);

--
-- Name: ix_invitations_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_invitations_email ON public.invitations USING btree (email);

--
-- Name: ix_invitations_token; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_invitations_token ON public.invitations USING btree (token);

--
-- Name: ix_journal_entries_entry_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_journal_entries_entry_date ON public.journal_entries USING btree (entry_date);

--
-- Name: ix_journal_entries_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_journal_entries_family_id ON public.journal_entries USING btree (family_id);

--
-- Name: ix_journal_entries_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_journal_entries_member_id ON public.journal_entries USING btree (member_id);

--
-- Name: ix_lab_panels_collected_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_panels_collected_on ON public.lab_panels USING btree (collected_on);

--
-- Name: ix_lab_panels_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_panels_family_id ON public.lab_panels USING btree (family_id);

--
-- Name: ix_lab_panels_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_panels_history ON public.lab_panels USING btree (family_id, collected_on, id);

--
-- Name: ix_lab_panels_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_panels_member_id ON public.lab_panels USING btree (member_id);

--
-- Name: ix_lab_panels_panel_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_panels_panel_type ON public.lab_panels USING btree (panel_type);

--
-- Name: ix_lab_panels_type_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_panels_type_trgm ON public.lab_panels USING gin (lower((panel_type)::text) public.gin_trgm_ops);

--
-- Name: ix_lab_results_analyte; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_results_analyte ON public.lab_results USING btree (analyte);

--
-- Name: ix_lab_results_collected_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_results_collected_on ON public.lab_results USING btree (collected_on);

--
-- Name: ix_lab_results_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_results_family_id ON public.lab_results USING btree (family_id);

--
-- Name: ix_lab_results_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_results_history ON public.lab_results USING btree (family_id, collected_on, id);

--
-- Name: ix_lab_results_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_results_member_id ON public.lab_results USING btree (member_id);

--
-- Name: ix_lab_results_panel_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lab_results_panel_id ON public.lab_results USING btree (panel_id);

--
-- Name: ix_mcp_grants_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mcp_grants_family_id ON public.mcp_grants USING btree (family_id);

--
-- Name: ix_mcp_grants_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mcp_grants_user_id ON public.mcp_grants USING btree (user_id);

--
-- Name: ix_mcp_tokens_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mcp_tokens_family_id ON public.mcp_tokens USING btree (family_id);

--
-- Name: ix_mcp_tokens_grant_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mcp_tokens_grant_id ON public.mcp_tokens USING btree (grant_id);

--
-- Name: ix_meal_photos_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_meal_photos_family_id ON public.meal_photos USING btree (family_id);

--
-- Name: ix_meal_photos_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_meal_photos_member_id ON public.meal_photos USING btree (member_id);

--
-- Name: ix_meal_photos_uploaded_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_meal_photos_uploaded_by_user_id ON public.meal_photos USING btree (uploaded_by_user_id);

--
-- Name: ix_meal_presets_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_meal_presets_family ON public.meal_presets USING btree (family_id);

--
-- Name: ix_meal_presets_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_meal_presets_family_id ON public.meal_presets USING btree (family_id);

--
-- Name: ix_meal_presets_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_meal_presets_member ON public.meal_presets USING btree (member_id);

--
-- Name: ix_meal_presets_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_meal_presets_member_id ON public.meal_presets USING btree (member_id);

--
-- Name: ix_measurement_annotations_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_annotations_at ON public.measurement_annotations USING btree (at);

--
-- Name: ix_measurement_annotations_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_annotations_family ON public.measurement_annotations USING btree (family_id);

--
-- Name: ix_measurement_annotations_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_annotations_family_id ON public.measurement_annotations USING btree (family_id);

--
-- Name: ix_measurement_annotations_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_annotations_member ON public.measurement_annotations USING btree (member_id);

--
-- Name: ix_measurement_annotations_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_annotations_member_id ON public.measurement_annotations USING btree (member_id);

--
-- Name: ix_measurement_annotations_metric; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_annotations_metric ON public.measurement_annotations USING btree (metric_type);

--
-- Name: ix_measurement_annotations_metric_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_annotations_metric_type ON public.measurement_annotations USING btree (metric_type);

--
-- Name: ix_measurement_chunks_canonical_candidates; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_chunks_canonical_candidates ON public.measurement_chunks USING btree (family_id, canonical_version, id);

--
-- Name: ix_measurement_chunks_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_chunks_family_id ON public.measurement_chunks USING btree (family_id);

--
-- Name: ix_measurement_chunks_member_metric_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_chunks_member_metric_day ON public.measurement_chunks USING btree (member_id, metric_type, day);

--
-- Name: ix_measurement_daily_rollups_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_daily_rollups_day ON public.measurement_daily_rollups USING btree (day);

--
-- Name: ix_measurement_daily_rollups_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_daily_rollups_family_id ON public.measurement_daily_rollups USING btree (family_id);

--
-- Name: ix_measurement_daily_rollups_grain; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_daily_rollups_grain ON public.measurement_daily_rollups USING btree (grain);

--
-- Name: ix_measurement_daily_rollups_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_daily_rollups_member_id ON public.measurement_daily_rollups USING btree (member_id);

--
-- Name: ix_measurement_daily_rollups_metric_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_daily_rollups_metric_type ON public.measurement_daily_rollups USING btree (metric_type);

--
-- Name: ix_measurement_rollup_state_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurement_rollup_state_family_id ON public.measurement_rollup_state USING btree (family_id);

--
-- Name: ix_measurements_canonical_candidates; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_canonical_candidates ON public.measurements USING btree (family_id, canonical_status, canonical_version, id);

--
-- Name: ix_measurements_custom_metric; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_custom_metric ON public.measurements USING btree (custom_metric);

--
-- Name: ix_measurements_custom_metric_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_custom_metric_trgm ON public.measurements USING gin (lower((custom_metric)::text) public.gin_trgm_ops);

--
-- Name: ix_measurements_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_family_id ON public.measurements USING btree (family_id);

--
-- Name: ix_measurements_measured_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_measured_at ON public.measurements USING btree (measured_at);

--
-- Name: ix_measurements_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_member_id ON public.measurements USING btree (member_id);

--
-- Name: ix_measurements_member_metric_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_member_metric_time ON public.measurements USING btree (member_id, metric_type, measured_at);

--
-- Name: ix_measurements_metric_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_metric_type ON public.measurements USING btree (metric_type);

--
-- Name: ix_measurements_origin_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_origin_id ON public.measurements USING btree (origin_id);

--
-- Name: ix_measurements_source_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_source_id ON public.measurements USING btree (source_id);

--
-- Name: ix_measurements_written_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_measurements_written_by_user_id ON public.measurements USING btree (written_by_user_id);

--
-- Name: ix_medical_codes_code; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_codes_code ON public.medical_codes USING btree (code);

--
-- Name: ix_medical_codes_display_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_codes_display_trgm ON public.medical_codes USING gin (lower((display)::text) public.gin_trgm_ops);

--
-- Name: ix_medical_codes_system; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_codes_system ON public.medical_codes USING btree (system);

--
-- Name: ix_medical_expenses_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_expenses_category ON public.medical_expenses USING btree (category);

--
-- Name: ix_medical_expenses_claim_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_expenses_claim_id ON public.medical_expenses USING btree (claim_id);

--
-- Name: ix_medical_expenses_expense_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_expenses_expense_date ON public.medical_expenses USING btree (expense_date);

--
-- Name: ix_medical_expenses_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_expenses_family_id ON public.medical_expenses USING btree (family_id);

--
-- Name: ix_medical_expenses_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_expenses_history ON public.medical_expenses USING btree (family_id, expense_date, id);

--
-- Name: ix_medical_expenses_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_expenses_member_id ON public.medical_expenses USING btree (member_id);

--
-- Name: ix_medical_expenses_policy_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_expenses_policy_id ON public.medical_expenses USING btree (policy_id);

--
-- Name: ix_medical_records_code_system; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_records_code_system ON public.medical_records USING btree (code_system);

--
-- Name: ix_medical_records_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_records_family_id ON public.medical_records USING btree (family_id);

--
-- Name: ix_medical_records_is_hereditary; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_records_is_hereditary ON public.medical_records USING btree (is_hereditary);

--
-- Name: ix_medical_records_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_records_member_id ON public.medical_records USING btree (member_id);

--
-- Name: ix_medical_records_member_type_occurred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_medical_records_member_type_occurred ON public.medical_records USING btree (member_id, record_type, occurred_on);

--
-- Name: ix_member_links_a_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_links_a_family_id ON public.member_links USING btree (a_family_id);

--
-- Name: ix_member_links_a_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_links_a_member_id ON public.member_links USING btree (a_member_id);

--
-- Name: ix_member_links_b_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_links_b_family_id ON public.member_links USING btree (b_family_id);

--
-- Name: ix_member_links_b_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_links_b_member_id ON public.member_links USING btree (b_member_id);

--
-- Name: ix_member_links_connection_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_links_connection_id ON public.member_links USING btree (connection_id);

--
-- Name: ix_member_links_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_links_status ON public.member_links USING btree (status);

--
-- Name: ix_member_relationships_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_relationships_family_id ON public.member_relationships USING btree (family_id);

--
-- Name: ix_member_relationships_from_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_relationships_from_member_id ON public.member_relationships USING btree (from_member_id);

--
-- Name: ix_member_relationships_to_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_member_relationships_to_member_id ON public.member_relationships USING btree (to_member_id);

--
-- Name: ix_memberships_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_memberships_family_id ON public.memberships USING btree (family_id);

--
-- Name: ix_metric_ranges_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_ranges_family ON public.metric_ranges USING btree (family_id);

--
-- Name: ix_metric_ranges_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_ranges_family_id ON public.metric_ranges USING btree (family_id);

--
-- Name: ix_metric_ranges_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_ranges_member ON public.metric_ranges USING btree (member_id);

--
-- Name: ix_metric_ranges_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_ranges_member_id ON public.metric_ranges USING btree (member_id);

--
-- Name: ix_metric_ranges_metric; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_ranges_metric ON public.metric_ranges USING btree (metric_type);

--
-- Name: ix_metric_ranges_metric_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_ranges_metric_type ON public.metric_ranges USING btree (metric_type);

--
-- Name: ix_metric_snapshots_role; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_snapshots_role ON public.metric_snapshots USING btree (role);

--
-- Name: ix_metric_snapshots_role_captured; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_metric_snapshots_role_captured ON public.metric_snapshots USING btree (role, captured_at);

--
-- Name: ix_newborn_logs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_newborn_logs_family_id ON public.newborn_logs USING btree (family_id);

--
-- Name: ix_newborn_logs_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_newborn_logs_history ON public.newborn_logs USING btree (family_id, started_at, id);

--
-- Name: ix_newborn_logs_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_newborn_logs_kind ON public.newborn_logs USING btree (kind);

--
-- Name: ix_newborn_logs_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_newborn_logs_member_id ON public.newborn_logs USING btree (member_id);

--
-- Name: ix_newborn_logs_started_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_newborn_logs_started_at ON public.newborn_logs USING btree (started_at);

--
-- Name: ix_notifications_due_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_due_at ON public.notifications USING btree (due_at);

--
-- Name: ix_notifications_event_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_event_id ON public.notifications USING btree (event_id);

--
-- Name: ix_notifications_family_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_family_due ON public.notifications USING btree (family_id, due_on);

--
-- Name: ix_notifications_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_family_id ON public.notifications USING btree (family_id);

--
-- Name: ix_notifications_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_kind ON public.notifications USING btree (kind);

--
-- Name: ix_notifications_source_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_source_record_id ON public.notifications USING btree (source_record_id);

--
-- Name: ix_notifications_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_user_id ON public.notifications USING btree (user_id);

--
-- Name: ix_nutrition_goals_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_nutrition_goals_family_id ON public.nutrition_goals USING btree (family_id);

--
-- Name: ix_nutrition_goals_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_nutrition_goals_member ON public.nutrition_goals USING btree (member_id);

--
-- Name: ix_nutrition_goals_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_nutrition_goals_member_id ON public.nutrition_goals USING btree (member_id);

--
-- Name: ix_outward_blobs_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_blobs_expires_at ON public.outward_blobs USING btree (expires_at);

--
-- Name: ix_outward_blobs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_blobs_family_id ON public.outward_blobs USING btree (family_id);

--
-- Name: ix_outward_blobs_owner_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_blobs_owner_id ON public.outward_blobs USING btree (owner_id);

--
-- Name: ix_outward_blobs_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_blobs_state ON public.outward_blobs USING btree (state);

--
-- Name: ix_outward_blobs_subject_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_blobs_subject_member_id ON public.outward_blobs USING btree (subject_member_id);

--
-- Name: ix_outward_sources_blob_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_sources_blob_id ON public.outward_sources USING btree (blob_id);

--
-- Name: ix_outward_sources_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_sources_family_id ON public.outward_sources USING btree (family_id);

--
-- Name: ix_outward_sources_kind_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_sources_kind_source ON public.outward_sources USING btree (kind, source_id);

--
-- Name: ix_outward_sources_member_metric; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outward_sources_member_metric ON public.outward_sources USING btree (member_id, metric_type);

--
-- Name: ix_password_reset_authorities_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_password_reset_authorities_expires_at ON public.password_reset_authorities USING btree (expires_at);

--
-- Name: ix_password_reset_authorities_token_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_password_reset_authorities_token_hash ON public.password_reset_authorities USING btree (token_hash);

--
-- Name: ix_password_reset_authorities_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_password_reset_authorities_user_id ON public.password_reset_authorities USING btree (user_id);

--
-- Name: ix_password_reset_holds_release_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_password_reset_holds_release_at ON public.password_reset_holds USING btree (release_at);

--
-- Name: ix_personal_access_tokens_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_personal_access_tokens_family_id ON public.personal_access_tokens USING btree (family_id);

--
-- Name: ix_personal_access_tokens_token_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_personal_access_tokens_token_hash ON public.personal_access_tokens USING btree (token_hash);

--
-- Name: ix_personal_access_tokens_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_personal_access_tokens_user_id ON public.personal_access_tokens USING btree (user_id);

--
-- Name: ix_pregnancies_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancies_active ON public.pregnancies USING btree (active);

--
-- Name: ix_pregnancies_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancies_family_id ON public.pregnancies USING btree (family_id);

--
-- Name: ix_pregnancies_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancies_history ON public.pregnancies USING btree (family_id, started_on, id);

--
-- Name: ix_pregnancies_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancies_member_id ON public.pregnancies USING btree (member_id);

--
-- Name: ix_pregnancy_logs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancy_logs_family_id ON public.pregnancy_logs USING btree (family_id);

--
-- Name: ix_pregnancy_logs_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancy_logs_history ON public.pregnancy_logs USING btree (family_id, started_at, id);

--
-- Name: ix_pregnancy_logs_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancy_logs_kind ON public.pregnancy_logs USING btree (kind);

--
-- Name: ix_pregnancy_logs_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancy_logs_member_id ON public.pregnancy_logs USING btree (member_id);

--
-- Name: ix_pregnancy_logs_parent_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancy_logs_parent_history ON public.pregnancy_logs USING btree (family_id, pregnancy_id, started_at, id);

--
-- Name: ix_pregnancy_logs_pregnancy_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancy_logs_pregnancy_id ON public.pregnancy_logs USING btree (pregnancy_id);

--
-- Name: ix_pregnancy_logs_started_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_pregnancy_logs_started_at ON public.pregnancy_logs USING btree (started_at);

--
-- Name: ix_profile_share_links_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_profile_share_links_family ON public.profile_share_links USING btree (family_id);

--
-- Name: ix_profile_share_links_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_profile_share_links_family_id ON public.profile_share_links USING btree (family_id);

--
-- Name: ix_profile_share_links_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_profile_share_links_member ON public.profile_share_links USING btree (member_id);

--
-- Name: ix_profile_share_links_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_profile_share_links_member_id ON public.profile_share_links USING btree (member_id);

--
-- Name: ix_profile_share_links_token; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_profile_share_links_token ON public.profile_share_links USING btree (token);

--
-- Name: ix_record_chunks_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_chunks_family_id ON public.record_chunks USING btree (family_id);

--
-- Name: ix_record_chunks_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_chunks_record_id ON public.record_chunks USING btree (record_id);

--
-- Name: ix_record_document_links_collection_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_document_links_collection_id ON public.record_document_links USING btree (collection_id);

--
-- Name: ix_record_document_links_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_document_links_document_id ON public.record_document_links USING btree (document_id);

--
-- Name: ix_record_document_links_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_document_links_family_id ON public.record_document_links USING btree (family_id);

--
-- Name: ix_record_document_links_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_document_links_record_id ON public.record_document_links USING btree (record_id);

--
-- Name: ix_record_explanation_selection; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_explanation_selection ON public.record_explanations USING btree (family_id, selection_key, created_at);

--
-- Name: ix_record_explanation_source_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_explanation_source_lookup ON public.record_explanation_sources USING btree (family_id, kind, source_id);

--
-- Name: ix_record_explanations_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_explanations_family_id ON public.record_explanations USING btree (family_id);

--
-- Name: ix_record_explanations_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_explanations_member_id ON public.record_explanations USING btree (member_id);

--
-- Name: ix_record_explanations_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_record_explanations_state ON public.record_explanations USING btree (state);

--
-- Name: ix_refresh_credentials_session_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_refresh_credentials_session_id ON public.refresh_credentials USING btree (session_id);

--
-- Name: ix_report_schedule_runs_blob_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_schedule_runs_blob_id ON public.report_schedule_runs USING btree (blob_id);

--
-- Name: ix_report_schedule_runs_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_schedule_runs_family_id ON public.report_schedule_runs USING btree (family_id);

--
-- Name: ix_report_schedule_runs_link_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_schedule_runs_link_id ON public.report_schedule_runs USING btree (link_id);

--
-- Name: ix_report_schedule_runs_schedule_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_schedule_runs_schedule_id ON public.report_schedule_runs USING btree (schedule_id);

--
-- Name: ix_report_schedules_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_schedules_family_id ON public.report_schedules USING btree (family_id);

--
-- Name: ix_report_schedules_next_run_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_schedules_next_run_at ON public.report_schedules USING btree (next_run_at);

--
-- Name: ix_report_schedules_template_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_schedules_template_id ON public.report_schedules USING btree (template_id);

--
-- Name: ix_report_templates_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_templates_family_id ON public.report_templates USING btree (family_id);

--
-- Name: ix_report_templates_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_templates_member_id ON public.report_templates USING btree (member_id);

--
-- Name: ix_restore_replays_incomplete; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_restore_replays_incomplete ON public.restore_replays USING btree (target_family_id) WHERE (((state)::text <> 'complete'::text) OR ((checkpoint)::text <> 'verified'::text) OR (completed_at IS NULL));

--
-- Name: ix_secops_alerts_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_alerts_entity ON public.secops_alerts USING btree (entity_type, entity_key);

--
-- Name: ix_secops_alerts_notify; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_alerts_notify ON public.secops_alerts USING btree (notify_state) WHERE ((notify_state)::text = 'pending'::text);

--
-- Name: ix_secops_alerts_rule_resolved; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_alerts_rule_resolved ON public.secops_alerts USING btree (rule_id, entity_type, entity_key, resolved_at);

--
-- Name: ix_secops_alerts_state_severity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_alerts_state_severity ON public.secops_alerts USING btree (state, severity, last_seen_at);

--
-- Name: ix_secops_blocks_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_blocks_active ON public.secops_blocks USING btree (expires_at) WHERE (lifted_at IS NULL);

--
-- Name: ix_secops_events_admin_bucket; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_events_admin_bucket ON public.secops_events USING btree (admin_id, bucket) WHERE (admin_id IS NOT NULL);

--
-- Name: ix_secops_events_coarse_bucket; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_events_coarse_bucket ON public.secops_events USING btree (coarse_hash, bucket) WHERE (coarse_hash IS NOT NULL);

--
-- Name: ix_secops_events_kind_bucket; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_events_kind_bucket ON public.secops_events USING btree (kind, bucket);

--
-- Name: ix_secops_events_network_bucket; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_events_network_bucket ON public.secops_events USING btree (network_hash, bucket) WHERE (network_hash IS NOT NULL);

--
-- Name: ix_secops_events_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_events_subject ON public.secops_events USING btree (subject_hash) WHERE (subject_hash IS NOT NULL);

--
-- Name: ix_secops_events_token_bucket; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_events_token_bucket ON public.secops_events USING btree (token_hash, bucket) WHERE (token_hash IS NOT NULL);

--
-- Name: ix_secops_events_user_bucket; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_events_user_bucket ON public.secops_events USING btree (user_id, bucket) WHERE (user_id IS NOT NULL);

--
-- Name: ix_secops_mutes_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_mutes_active ON public.secops_mutes USING btree (rule_id, expires_at) WHERE (ended_at IS NULL);

--
-- Name: ix_secops_unwrap_actor_hour; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_secops_unwrap_actor_hour ON public.secops_unwrap_hourly USING btree (actor_id, hour);

--
-- Name: ix_shared_records_owner_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_shared_records_owner_family_id ON public.shared_records USING btree (owner_family_id);

--
-- Name: ix_shared_records_recipient_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_shared_records_recipient_family_id ON public.shared_records USING btree (recipient_family_id);

--
-- Name: ix_shared_records_source_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_shared_records_source_record_id ON public.shared_records USING btree (source_record_id);

--
-- Name: ix_shared_records_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_shared_records_status ON public.shared_records USING btree (status);

--
-- Name: ix_sharing_policies_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_sharing_policies_family_id ON public.sharing_policies USING btree (family_id);

--
-- Name: ix_sleep_entries_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sleep_entries_family_id ON public.sleep_entries USING btree (family_id);

--
-- Name: ix_sleep_entries_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sleep_entries_member_id ON public.sleep_entries USING btree (member_id);

--
-- Name: ix_sleep_entries_night_of; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sleep_entries_night_of ON public.sleep_entries USING btree (night_of);

--
-- Name: ix_social_histories_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_social_histories_family_id ON public.social_histories USING btree (family_id);

--
-- Name: ix_social_histories_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_social_histories_member_id ON public.social_histories USING btree (member_id);

--
-- Name: ix_sse_tickets_device_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sse_tickets_device_id ON public.sse_tickets USING btree (device_id);

--
-- Name: ix_sse_tickets_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sse_tickets_expires_at ON public.sse_tickets USING btree (expires_at, id);

--
-- Name: ix_sse_tickets_session_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sse_tickets_session_id ON public.sse_tickets USING btree (session_id);

--
-- Name: ix_sse_tickets_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sse_tickets_user_id ON public.sse_tickets USING btree (user_id);

--
-- Name: ix_stand_tests_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_stand_tests_family_id ON public.stand_tests USING btree (family_id);

--
-- Name: ix_stand_tests_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_stand_tests_member_id ON public.stand_tests USING btree (member_id);

--
-- Name: ix_stand_tests_taken_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_stand_tests_taken_at ON public.stand_tests USING btree (taken_at);

--
-- Name: ix_supp_catalog_extid; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_catalog_extid ON public.supplement_catalog_items USING btree (external_id);

--
-- Name: ix_supp_catalog_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_catalog_family ON public.supplement_catalog_items USING btree (family_id);

--
-- Name: ix_supp_catalog_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_catalog_name ON public.supplement_catalog_items USING btree (name);

--
-- Name: ix_supp_catalog_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_catalog_name_trgm ON public.supplement_catalog_items USING gin (lower((name)::text) public.gin_trgm_ops);

--
-- Name: ix_supp_catalog_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_catalog_source ON public.supplement_catalog_items USING btree (source);

--
-- Name: ix_supp_catalog_unii; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_catalog_unii ON public.supplement_catalog_items USING btree (unii);

--
-- Name: ix_supp_intake_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_intake_day ON public.supplement_intakes USING btree (taken_on);

--
-- Name: ix_supp_intake_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_intake_family ON public.supplement_intakes USING btree (family_id);

--
-- Name: ix_supp_intake_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_intake_member ON public.supplement_intakes USING btree (member_id);

--
-- Name: ix_supp_intake_supp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supp_intake_supp ON public.supplement_intakes USING btree (supplement_id);

--
-- Name: ix_supplement_catalog_items_external_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_catalog_items_external_id ON public.supplement_catalog_items USING btree (external_id);

--
-- Name: ix_supplement_catalog_items_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_catalog_items_family_id ON public.supplement_catalog_items USING btree (family_id);

--
-- Name: ix_supplement_catalog_items_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_catalog_items_kind ON public.supplement_catalog_items USING btree (kind);

--
-- Name: ix_supplement_catalog_items_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_catalog_items_name ON public.supplement_catalog_items USING btree (name);

--
-- Name: ix_supplement_catalog_items_seed_suggest; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_catalog_items_seed_suggest ON public.supplement_catalog_items USING btree (name, id) WHERE ((source)::text = 'seed'::text);

--
-- Name: ix_supplement_catalog_items_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_catalog_items_source ON public.supplement_catalog_items USING btree (source);

--
-- Name: ix_supplement_catalog_items_unii; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_catalog_items_unii ON public.supplement_catalog_items USING btree (unii);

--
-- Name: ix_supplement_intakes_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_intakes_family_id ON public.supplement_intakes USING btree (family_id);

--
-- Name: ix_supplement_intakes_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_intakes_member_id ON public.supplement_intakes USING btree (member_id);

--
-- Name: ix_supplement_intakes_supplement_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_intakes_supplement_id ON public.supplement_intakes USING btree (supplement_id);

--
-- Name: ix_supplement_intakes_taken_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_intakes_taken_on ON public.supplement_intakes USING btree (taken_on);

--
-- Name: ix_supplement_spans_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_spans_family_id ON public.supplement_spans USING btree (family_id);

--
-- Name: ix_supplement_spans_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_spans_member_id ON public.supplement_spans USING btree (member_id);

--
-- Name: ix_supplement_spans_started_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_spans_started_on ON public.supplement_spans USING btree (started_on);

--
-- Name: ix_supplement_spans_supplement_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_spans_supplement_id ON public.supplement_spans USING btree (supplement_id);

--
-- Name: ix_supplement_stock_events_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_stock_events_family_id ON public.supplement_stock_events USING btree (family_id);

--
-- Name: ix_supplement_stock_events_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_stock_events_member_id ON public.supplement_stock_events USING btree (member_id);

--
-- Name: ix_supplement_stock_events_supplement_id_recorded_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplement_stock_events_supplement_id_recorded_at ON public.supplement_stock_events USING btree (supplement_id, recorded_at);

--
-- Name: ix_supplements_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_active ON public.supplements USING btree (active);

--
-- Name: ix_supplements_class; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_class ON public.supplements USING btree (supplement_class);

--
-- Name: ix_supplements_code_system; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_code_system ON public.supplements USING btree (code_system);

--
-- Name: ix_supplements_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_family ON public.supplements USING btree (family_id);

--
-- Name: ix_supplements_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_family_id ON public.supplements USING btree (family_id);

--
-- Name: ix_supplements_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_kind ON public.supplements USING btree (kind);

--
-- Name: ix_supplements_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_member ON public.supplements USING btree (member_id);

--
-- Name: ix_supplements_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_member_id ON public.supplements USING btree (member_id);

--
-- Name: ix_supplements_supplement_class; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_supplements_supplement_class ON public.supplements USING btree (supplement_class);

--
-- Name: ix_totp_used_steps_consumed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_totp_used_steps_consumed_at ON public.totp_used_steps USING btree (consumed_at);

--
-- Name: ix_treatment_cycles_exclude_from_processing; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_treatment_cycles_exclude_from_processing ON public.treatment_cycles USING btree (exclude_from_processing);

--
-- Name: ix_treatment_cycles_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_treatment_cycles_family_id ON public.treatment_cycles USING btree (family_id);

--
-- Name: ix_treatment_cycles_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_treatment_cycles_member_id ON public.treatment_cycles USING btree (member_id);

--
-- Name: ix_treatment_cycles_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_treatment_cycles_status ON public.treatment_cycles USING btree (status);

--
-- Name: ix_trusted_senders_confirm_token_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_trusted_senders_confirm_token_hash ON public.trusted_senders USING btree (confirm_token_hash);

--
-- Name: ix_trusted_senders_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_trusted_senders_user_id ON public.trusted_senders USING btree (user_id);

--
-- Name: ix_unit_connections_addressee_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_unit_connections_addressee_family_id ON public.unit_connections USING btree (addressee_family_id);

--
-- Name: ix_unit_connections_requester_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_unit_connections_requester_family_id ON public.unit_connections USING btree (requester_family_id);

--
-- Name: ix_unit_connections_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_unit_connections_status ON public.unit_connections USING btree (status);

--
-- Name: ix_user_devices_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_user_devices_user_id ON public.user_devices USING btree (user_id);

--
-- Name: ix_users_email; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_users_email ON public.users USING btree (email);

--
-- Name: ix_vault_batches_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_vault_batches_family_id ON public.vault_batches USING btree (family_id);

--
-- Name: ix_vault_batches_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_vault_batches_member_id ON public.vault_batches USING btree (member_id);

--
-- Name: ix_weather_observations_location_cell; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_weather_observations_location_cell ON public.weather_observations USING btree (location_cell);

--
-- Name: ix_weather_observations_observed_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_weather_observations_observed_on ON public.weather_observations USING btree (observed_on);

--
-- Name: ix_webauthn_credentials_credential_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_webauthn_credentials_credential_id ON public.webauthn_credentials USING btree (credential_id);

--
-- Name: ix_webauthn_credentials_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_webauthn_credentials_user_id ON public.webauthn_credentials USING btree (user_id);

--
-- Name: ix_weight_goals_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_weight_goals_family_id ON public.weight_goals USING btree (family_id);

--
-- Name: ix_weight_goals_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_weight_goals_member_id ON public.weight_goals USING btree (member_id);

--
-- Name: ix_workout_exercises_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_exercises_session ON public.workout_exercises USING btree (session_id);

--
-- Name: ix_workout_exercises_session_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_exercises_session_id ON public.workout_exercises USING btree (session_id);

--
-- Name: ix_workout_goals_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_goals_family ON public.workout_goals USING btree (family_id);

--
-- Name: ix_workout_goals_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_goals_family_id ON public.workout_goals USING btree (family_id);

--
-- Name: ix_workout_goals_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_workout_goals_member_id ON public.workout_goals USING btree (member_id);

--
-- Name: ix_workout_plans_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_plans_family ON public.workout_plans USING btree (family_id);

--
-- Name: ix_workout_plans_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_plans_family_id ON public.workout_plans USING btree (family_id);

--
-- Name: ix_workout_plans_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_plans_member ON public.workout_plans USING btree (member_id);

--
-- Name: ix_workout_plans_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_plans_member_id ON public.workout_plans USING btree (member_id);

--
-- Name: ix_workout_routines_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_routines_family ON public.workout_routines USING btree (family_id);

--
-- Name: ix_workout_routines_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_routines_family_id ON public.workout_routines USING btree (family_id);

--
-- Name: ix_workout_routines_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_routines_member ON public.workout_routines USING btree (member_id);

--
-- Name: ix_workout_routines_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_routines_member_id ON public.workout_routines USING btree (member_id);

--
-- Name: ix_workout_sessions_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_family ON public.workout_sessions USING btree (family_id);

--
-- Name: ix_workout_sessions_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_family_id ON public.workout_sessions USING btree (family_id);

--
-- Name: ix_workout_sessions_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_history ON public.workout_sessions USING btree (family_id, performed_on, id);

--
-- Name: ix_workout_sessions_member; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_member ON public.workout_sessions USING btree (member_id);

--
-- Name: ix_workout_sessions_member_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_member_id ON public.workout_sessions USING btree (member_id);

--
-- Name: ix_workout_sessions_origin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_origin ON public.workout_sessions USING btree (origin_id);

--
-- Name: ix_workout_sessions_origin_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_origin_id ON public.workout_sessions USING btree (origin_id);

--
-- Name: ix_workout_sessions_performed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_performed ON public.workout_sessions USING btree (performed_on);

--
-- Name: ix_workout_sessions_performed_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sessions_performed_on ON public.workout_sessions USING btree (performed_on);

--
-- Name: ix_workout_sets_exercise; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sets_exercise ON public.workout_sets USING btree (exercise_id);

--
-- Name: ix_workout_sets_exercise_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_workout_sets_exercise_id ON public.workout_sets USING btree (exercise_id);

--
-- Name: uq_active_connection_pair; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_active_connection_pair ON public.unit_connections USING btree (requester_family_id, addressee_family_id) WHERE (status = ANY (ARRAY['pending'::public.connectionstatus, 'accepted'::public.connectionstatus]));

--
-- Name: uq_admin_enrollment_capability_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_admin_enrollment_capability_live ON public.admin_enrollment_capabilities USING btree (admin_user_id) WHERE ((consumed_at IS NULL) AND (revoked_at IS NULL));

--
-- Name: uq_ai_jobs_dedup_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_ai_jobs_dedup_key ON public.ai_jobs USING btree (dedup_key);

--
-- Name: uq_calendar_events_treatment_cycle; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_calendar_events_treatment_cycle ON public.calendar_events USING btree (treatment_cycle_id) WHERE ((treatment_cycle_id IS NOT NULL) AND (status = 'scheduled'::public.eventstatus));

--
-- Name: uq_email_challenges_link_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_email_challenges_link_hash ON public.email_challenges USING btree (link_hash);

--
-- Name: uq_erasure_requests_open_family; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_erasure_requests_open_family ON public.erasure_requests USING btree (scope, target_family_id) WHERE ((completed_at IS NULL) AND ((scope)::text = 'family'::text) AND ((requested_via)::text <> 'reapply'::text));

--
-- Name: uq_erasure_requests_open_family_reapply; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_erasure_requests_open_family_reapply ON public.erasure_requests USING btree (scope, target_family_id) WHERE ((completed_at IS NULL) AND ((scope)::text = 'family'::text) AND ((requested_via)::text = 'reapply'::text));

--
-- Name: uq_erasure_requests_open_login_reapply; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_erasure_requests_open_login_reapply ON public.erasure_requests USING btree (scope, target_user_id) WHERE ((completed_at IS NULL) AND ((scope)::text = 'login'::text) AND ((requested_via)::text = 'reapply'::text));

--
-- Name: uq_erasure_requests_open_person; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_erasure_requests_open_person ON public.erasure_requests USING btree (scope, target_member_id) WHERE ((completed_at IS NULL) AND ((scope)::text = 'person'::text) AND ((requested_via)::text <> 'reapply'::text));

--
-- Name: uq_erasure_requests_open_person_reapply; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_erasure_requests_open_person_reapply ON public.erasure_requests USING btree (scope, target_member_id) WHERE ((completed_at IS NULL) AND ((scope)::text = 'person'::text) AND ((requested_via)::text = 'reapply'::text) AND ((options ->> 'stays'::text) = 'nothing'::text));

--
-- Name: uq_food_catalog_source_extid; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_food_catalog_source_extid ON public.food_catalog_items USING btree (source, external_id) WHERE (external_id IS NOT NULL);

--
-- Name: uq_inbound_addresses_user_enabled; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_inbound_addresses_user_enabled ON public.inbound_addresses USING btree (user_id) WHERE enabled;

--
-- Name: uq_medical_codes_system_code; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_medical_codes_system_code ON public.medical_codes USING btree (system, code);

--
-- Name: uq_notifications_share_used_unread; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_notifications_share_used_unread ON public.notifications USING btree (user_id, source_record_id) WHERE (((kind)::text = 'share_used'::text) AND (read_at IS NULL));

--
-- Name: uq_record_collection; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_record_collection ON public.record_document_links USING btree (record_id, collection_id) WHERE (collection_id IS NOT NULL);

--
-- Name: uq_secops_alerts_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_secops_alerts_active ON public.secops_alerts USING btree (rule_id, entity_type, entity_key) WHERE ((state)::text = ANY ((ARRAY['open'::character varying, 'acknowledged'::character varying, 'suppressed'::character varying])::text[]));

--
-- Name: uq_secops_events_source_audit; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_secops_events_source_audit ON public.secops_events USING btree (source_audit_id) WHERE (source_audit_id IS NOT NULL);

--
-- Name: uq_supp_catalog_source_extid; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_supp_catalog_source_extid ON public.supplement_catalog_items USING btree (source, external_id) WHERE (external_id IS NOT NULL);

--
-- Name: uq_users_email_lower; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_users_email_lower ON public.users USING btree (lower((email)::text));

--
-- Name: uq_workout_sessions_member_source_external; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_workout_sessions_member_source_external ON public.workout_sessions USING btree (member_id, source, external_id) WHERE (external_id IS NOT NULL);

--
-- Name: documents a5_0_insert_freeze; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_0_insert_freeze BEFORE INSERT ON public.documents FOR EACH ROW EXECUTE FUNCTION public.a5_new_collection_dependency();

--
-- Name: record_document_links a5_0_insert_freeze; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_0_insert_freeze BEFORE INSERT ON public.record_document_links FOR EACH ROW EXECUTE FUNCTION public.a5_new_collection_dependency();

--
-- Name: documents a5_document_privacy; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_document_privacy BEFORE DELETE OR UPDATE ON public.documents FOR EACH ROW EXECUTE FUNCTION public.a5_document_privacy();

--
-- Name: hubs a5_hub_latch; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_hub_latch BEFORE INSERT OR UPDATE ON public.hubs FOR EACH ROW EXECUTE FUNCTION public.a5_hub_privacy();

--
-- Name: hubs a5_hub_retire; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_hub_retire AFTER INSERT OR UPDATE ON public.hubs FOR EACH ROW EXECUTE FUNCTION public.a5_hub_retire();

--
-- Name: record_document_links a5_link_privacy; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_link_privacy BEFORE INSERT OR DELETE OR UPDATE ON public.record_document_links FOR EACH ROW EXECUTE FUNCTION public.a5_link_privacy();

--
-- Name: lab_panels a5_panel_privacy; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_panel_privacy BEFORE INSERT OR UPDATE ON public.lab_panels FOR EACH ROW EXECUTE FUNCTION public.a5_panel_privacy();

--
-- Name: medical_records a5_record_privacy; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER a5_record_privacy BEFORE DELETE OR UPDATE ON public.medical_records FOR EACH ROW EXECUTE FUNCTION public.a5_record_privacy();

--
-- Name: erasure_ledger_entries trg_erasure_ledger_entries_change; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_erasure_ledger_entries_change AFTER DELETE OR UPDATE ON public.erasure_ledger_entries FOR EACH ROW EXECUTE FUNCTION public.erasure_ledger_bump_revision();

--
-- Name: erasure_ledger_entries trg_erasure_ledger_entries_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_erasure_ledger_entries_truncate AFTER TRUNCATE ON public.erasure_ledger_entries FOR EACH STATEMENT EXECUTE FUNCTION public.erasure_ledger_bump_revision();

--
-- Name: erasure_requests trg_erasure_requests_ledger_delete; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_erasure_requests_ledger_delete AFTER DELETE ON public.erasure_requests FOR EACH ROW EXECUTE FUNCTION public.erasure_ledger_bump_revision();

--
-- Name: erasure_requests trg_erasure_requests_ledger_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_erasure_requests_ledger_truncate AFTER TRUNCATE ON public.erasure_requests FOR EACH STATEMENT EXECUTE FUNCTION public.erasure_ledger_bump_revision();

--
-- Name: erasure_requests trg_erasure_requests_ledger_update; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_erasure_requests_ledger_update AFTER UPDATE ON public.erasure_requests FOR EACH ROW EXECUTE FUNCTION public.erasure_request_identity_changed();

--
-- Name: account_rescue_links account_rescue_links_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_rescue_links
    ADD CONSTRAINT account_rescue_links_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: admin_enrollment_capabilities admin_enrollment_capabilities_admin_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_enrollment_capabilities
    ADD CONSTRAINT admin_enrollment_capabilities_admin_user_id_fkey FOREIGN KEY (admin_user_id) REFERENCES public.admin_users(id) ON DELETE CASCADE;

--
-- Name: admin_security_notices admin_security_notices_admin_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_security_notices
    ADD CONSTRAINT admin_security_notices_admin_user_id_fkey FOREIGN KEY (admin_user_id) REFERENCES public.admin_users(id) ON DELETE CASCADE;

--
-- Name: admin_security_notices admin_security_notices_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_security_notices
    ADD CONSTRAINT admin_security_notices_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE SET NULL;

--
-- Name: admin_session_assurance admin_session_assurance_admin_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_session_assurance
    ADD CONSTRAINT admin_session_assurance_admin_user_id_fkey FOREIGN KEY (admin_user_id) REFERENCES public.admin_users(id) ON DELETE CASCADE;

--
-- Name: admin_session_assurance admin_session_assurance_credential_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_session_assurance
    ADD CONSTRAINT admin_session_assurance_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES public.admin_webauthn_credentials(id) ON DELETE CASCADE;

--
-- Name: admin_session_assurance admin_session_assurance_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_session_assurance
    ADD CONSTRAINT admin_session_assurance_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE CASCADE;

--
-- Name: admin_step_up_receipts admin_step_up_receipts_admin_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_step_up_receipts
    ADD CONSTRAINT admin_step_up_receipts_admin_user_id_fkey FOREIGN KEY (admin_user_id) REFERENCES public.admin_users(id) ON DELETE CASCADE;

--
-- Name: admin_step_up_receipts admin_step_up_receipts_browser_context_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_step_up_receipts
    ADD CONSTRAINT admin_step_up_receipts_browser_context_id_fkey FOREIGN KEY (browser_context_id) REFERENCES public.browser_auth_contexts(id) ON DELETE CASCADE;

--
-- Name: admin_step_up_receipts admin_step_up_receipts_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_step_up_receipts
    ADD CONSTRAINT admin_step_up_receipts_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE CASCADE;

--
-- Name: admin_webauthn_challenges admin_webauthn_challenges_admin_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_challenges
    ADD CONSTRAINT admin_webauthn_challenges_admin_user_id_fkey FOREIGN KEY (admin_user_id) REFERENCES public.admin_users(id) ON DELETE CASCADE;

--
-- Name: admin_webauthn_challenges admin_webauthn_challenges_browser_context_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_challenges
    ADD CONSTRAINT admin_webauthn_challenges_browser_context_id_fkey FOREIGN KEY (browser_context_id) REFERENCES public.browser_auth_contexts(id) ON DELETE CASCADE;

--
-- Name: admin_webauthn_challenges admin_webauthn_challenges_capability_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_challenges
    ADD CONSTRAINT admin_webauthn_challenges_capability_id_fkey FOREIGN KEY (capability_id) REFERENCES public.admin_enrollment_capabilities(id) ON DELETE CASCADE;

--
-- Name: admin_webauthn_challenges admin_webauthn_challenges_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_challenges
    ADD CONSTRAINT admin_webauthn_challenges_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE CASCADE;

--
-- Name: admin_webauthn_credentials admin_webauthn_credentials_admin_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_webauthn_credentials
    ADD CONSTRAINT admin_webauthn_credentials_admin_user_id_fkey FOREIGN KEY (admin_user_id) REFERENCES public.admin_users(id) ON DELETE CASCADE;

--
-- Name: ai_jobs ai_jobs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_jobs
    ADD CONSTRAINT ai_jobs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: api_usage_daily api_usage_daily_key_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_usage_daily
    ADD CONSTRAINT api_usage_daily_key_id_fkey FOREIGN KEY (key_id) REFERENCES public.personal_access_tokens(id) ON DELETE CASCADE;

--
-- Name: archive_imports archive_imports_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.archive_imports
    ADD CONSTRAINT archive_imports_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: archive_imports archive_imports_requested_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.archive_imports
    ADD CONSTRAINT archive_imports_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: assessments assessments_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: assessments assessments_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: assistant_messages assistant_messages_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_messages
    ADD CONSTRAINT assistant_messages_thread_id_fkey FOREIGN KEY (thread_id) REFERENCES public.assistant_threads(id) ON DELETE CASCADE;

--
-- Name: assistant_thread_sources assistant_thread_sources_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_sources
    ADD CONSTRAINT assistant_thread_sources_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: assistant_thread_sources assistant_thread_sources_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_sources
    ADD CONSTRAINT assistant_thread_sources_thread_id_fkey FOREIGN KEY (thread_id) REFERENCES public.assistant_threads(id) ON DELETE CASCADE;

--
-- Name: assistant_thread_subjects assistant_thread_subjects_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_subjects
    ADD CONSTRAINT assistant_thread_subjects_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: assistant_thread_subjects assistant_thread_subjects_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_thread_subjects
    ADD CONSTRAINT assistant_thread_subjects_thread_id_fkey FOREIGN KEY (thread_id) REFERENCES public.assistant_threads(id) ON DELETE CASCADE;

--
-- Name: assistant_threads assistant_threads_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_threads
    ADD CONSTRAINT assistant_threads_created_by_fkey FOREIGN KEY (created_by) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: assistant_threads assistant_threads_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_threads
    ADD CONSTRAINT assistant_threads_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: assistant_threads assistant_threads_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assistant_threads
    ADD CONSTRAINT assistant_threads_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: auth_security_notices auth_security_notices_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_security_notices
    ADD CONSTRAINT auth_security_notices_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE SET NULL;

--
-- Name: auth_security_notices auth_security_notices_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_security_notices
    ADD CONSTRAINT auth_security_notices_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: auth_sessions auth_sessions_admin_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_sessions
    ADD CONSTRAINT auth_sessions_admin_user_id_fkey FOREIGN KEY (admin_user_id) REFERENCES public.admin_users(id) ON DELETE CASCADE;

--
-- Name: auth_sessions auth_sessions_browser_context_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_sessions
    ADD CONSTRAINT auth_sessions_browser_context_id_fkey FOREIGN KEY (browser_context_id) REFERENCES public.browser_auth_contexts(id) ON DELETE CASCADE;

--
-- Name: auth_sessions auth_sessions_device_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_sessions
    ADD CONSTRAINT auth_sessions_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.user_devices(id) ON DELETE CASCADE;

--
-- Name: auth_sessions auth_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_sessions
    ADD CONSTRAINT auth_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: break_glass_grants break_glass_grants_connection_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_grants
    ADD CONSTRAINT break_glass_grants_connection_id_fkey FOREIGN KEY (connection_id) REFERENCES public.unit_connections(id) ON DELETE CASCADE;

--
-- Name: break_glass_grants break_glass_grants_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_grants
    ADD CONSTRAINT break_glass_grants_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: break_glass_grants break_glass_grants_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_grants
    ADD CONSTRAINT break_glass_grants_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: break_glass_grants break_glass_grants_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_grants
    ADD CONSTRAINT break_glass_grants_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: break_glass_requests break_glass_requests_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_requests
    ADD CONSTRAINT break_glass_requests_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: break_glass_requests break_glass_requests_grant_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_requests
    ADD CONSTRAINT break_glass_requests_grant_id_fkey FOREIGN KEY (grant_id) REFERENCES public.break_glass_grants(id) ON DELETE CASCADE;

--
-- Name: break_glass_requests break_glass_requests_released_link_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_requests
    ADD CONSTRAINT break_glass_requests_released_link_id_fkey FOREIGN KEY (released_link_id) REFERENCES public.profile_share_links(id) ON DELETE SET NULL;

--
-- Name: break_glass_requests break_glass_requests_requested_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.break_glass_requests
    ADD CONSTRAINT break_glass_requests_requested_by_user_id_fkey FOREIGN KEY (requested_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: calendar_events calendar_events_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE SET NULL;

--
-- Name: calendar_events calendar_events_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: calendar_events calendar_events_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: calendar_events calendar_events_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_record_id_fkey FOREIGN KEY (record_id) REFERENCES public.medical_records(id) ON DELETE SET NULL;

--
-- Name: calendar_events calendar_events_supplement_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_supplement_id_fkey FOREIGN KEY (supplement_id) REFERENCES public.supplements(id) ON DELETE CASCADE;

--
-- Name: calendar_events calendar_events_treatment_cycle_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_treatment_cycle_id_fkey FOREIGN KEY (treatment_cycle_id) REFERENCES public.treatment_cycles(id) ON DELETE CASCADE;

--
-- Name: care_provider_record_links care_provider_record_links_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_provider_record_links
    ADD CONSTRAINT care_provider_record_links_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: care_provider_record_links care_provider_record_links_provider_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_provider_record_links
    ADD CONSTRAINT care_provider_record_links_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES public.care_providers(id) ON DELETE CASCADE;

--
-- Name: care_provider_record_links care_provider_record_links_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_provider_record_links
    ADD CONSTRAINT care_provider_record_links_record_id_fkey FOREIGN KEY (record_id) REFERENCES public.medical_records(id) ON DELETE CASCADE;

--
-- Name: care_providers care_providers_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_providers
    ADD CONSTRAINT care_providers_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: care_providers care_providers_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.care_providers
    ADD CONSTRAINT care_providers_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: claim_grants claim_grants_claimant_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.claim_grants
    ADD CONSTRAINT claim_grants_claimant_user_id_fkey FOREIGN KEY (claimant_user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: claim_grants claim_grants_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.claim_grants
    ADD CONSTRAINT claim_grants_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: claim_grants claim_grants_issuer_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.claim_grants
    ADD CONSTRAINT claim_grants_issuer_user_id_fkey FOREIGN KEY (issuer_user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: claim_grants claim_grants_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.claim_grants
    ADD CONSTRAINT claim_grants_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: clinical_data_repair_state clinical_data_repair_state_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clinical_data_repair_state
    ADD CONSTRAINT clinical_data_repair_state_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: connection_codes connection_codes_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.connection_codes
    ADD CONSTRAINT connection_codes_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: connection_codes connection_codes_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.connection_codes
    ADD CONSTRAINT connection_codes_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: cycle_logs cycle_logs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_logs
    ADD CONSTRAINT cycle_logs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: cycle_logs cycle_logs_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_logs
    ADD CONSTRAINT cycle_logs_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: cycle_preferences cycle_preferences_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_preferences
    ADD CONSTRAINT cycle_preferences_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: cycle_preferences cycle_preferences_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cycle_preferences
    ADD CONSTRAINT cycle_preferences_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: daily_checkins daily_checkins_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.daily_checkins
    ADD CONSTRAINT daily_checkins_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: daily_checkins daily_checkins_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.daily_checkins
    ADD CONSTRAINT daily_checkins_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: document_chunks document_chunks_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_chunks
    ADD CONSTRAINT document_chunks_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;

--
-- Name: document_collections document_collections_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_collections
    ADD CONSTRAINT document_collections_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: document_collections document_collections_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_collections
    ADD CONSTRAINT document_collections_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: document_share_links document_share_links_collection_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_share_links
    ADD CONSTRAINT document_share_links_collection_id_fkey FOREIGN KEY (collection_id) REFERENCES public.document_collections(id) ON DELETE CASCADE;

--
-- Name: document_share_links document_share_links_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_share_links
    ADD CONSTRAINT document_share_links_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: document_share_links document_share_links_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_share_links
    ADD CONSTRAINT document_share_links_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;

--
-- Name: document_share_links document_share_links_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_share_links
    ADD CONSTRAINT document_share_links_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: documents documents_collection_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_collection_id_fkey FOREIGN KEY (collection_id) REFERENCES public.document_collections(id) ON DELETE SET NULL;

--
-- Name: documents documents_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: documents documents_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: dose_logs dose_logs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dose_logs
    ADD CONSTRAINT dose_logs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: dose_logs dose_logs_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dose_logs
    ADD CONSTRAINT dose_logs_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: email_challenges email_challenges_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_challenges
    ADD CONSTRAINT email_challenges_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: emergency_snapshots emergency_snapshots_blob_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.emergency_snapshots
    ADD CONSTRAINT emergency_snapshots_blob_id_fkey FOREIGN KEY (blob_id) REFERENCES public.outward_blobs(id) ON DELETE CASCADE;

--
-- Name: emergency_snapshots emergency_snapshots_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.emergency_snapshots
    ADD CONSTRAINT emergency_snapshots_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: emergency_snapshots emergency_snapshots_grant_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.emergency_snapshots
    ADD CONSTRAINT emergency_snapshots_grant_id_fkey FOREIGN KEY (grant_id) REFERENCES public.break_glass_grants(id) ON DELETE CASCADE;

--
-- Name: episodes episodes_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.episodes
    ADD CONSTRAINT episodes_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: episodes episodes_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.episodes
    ADD CONSTRAINT episodes_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: erasure_requests erasure_requests_parent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_requests
    ADD CONSTRAINT erasure_requests_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.erasure_requests(id);

--
-- Name: erasure_side_effects erasure_side_effects_request_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.erasure_side_effects
    ADD CONSTRAINT erasure_side_effects_request_id_fkey FOREIGN KEY (request_id) REFERENCES public.erasure_requests(id);

--
-- Name: exercise_catalog_items exercise_catalog_items_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exercise_catalog_items
    ADD CONSTRAINT exercise_catalog_items_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: export_jobs export_jobs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.export_jobs
    ADD CONSTRAINT export_jobs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: export_jobs export_jobs_requested_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.export_jobs
    ADD CONSTRAINT export_jobs_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: export_jobs export_jobs_suggested_self_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.export_jobs
    ADD CONSTRAINT export_jobs_suggested_self_member_id_fkey FOREIGN KEY (suggested_self_member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: family_keys family_keys_recovery_holder_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_keys
    ADD CONSTRAINT family_keys_recovery_holder_user_id_fkey FOREIGN KEY (recovery_holder_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: family_member_keys family_member_keys_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_member_keys
    ADD CONSTRAINT family_member_keys_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: family_member_keys family_member_keys_signer_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_member_keys
    ADD CONSTRAINT family_member_keys_signer_user_id_fkey FOREIGN KEY (signer_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: family_member_keys family_member_keys_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_member_keys
    ADD CONSTRAINT family_member_keys_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: family_members family_members_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_members
    ADD CONSTRAINT family_members_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: family_members family_members_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.family_members
    ADD CONSTRAINT family_members_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: calendar_events fk_calendar_events_treatment_cycle; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT fk_calendar_events_treatment_cycle FOREIGN KEY (treatment_cycle_id) REFERENCES public.treatment_cycles(id) ON DELETE CASCADE;

--
-- Name: document_share_links fk_document_share_links_created_by_user; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_share_links
    ADD CONSTRAINT fk_document_share_links_created_by_user FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: integrations fk_integrations_connected_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integrations
    ADD CONSTRAINT fk_integrations_connected_by FOREIGN KEY (connected_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: profile_share_links fk_profile_share_links_created_by_user; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile_share_links
    ADD CONSTRAINT fk_profile_share_links_created_by_user FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: food_catalog_items food_catalog_items_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.food_catalog_items
    ADD CONSTRAINT food_catalog_items_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: food_entries food_entries_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.food_entries
    ADD CONSTRAINT food_entries_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: food_entries food_entries_meal_photo_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.food_entries
    ADD CONSTRAINT food_entries_meal_photo_id_fkey FOREIGN KEY (meal_photo_id) REFERENCES public.meal_photos(id) ON DELETE SET NULL;

--
-- Name: food_entries food_entries_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.food_entries
    ADD CONSTRAINT food_entries_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: genetic_variants genetic_variants_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.genetic_variants
    ADD CONSTRAINT genetic_variants_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: genetic_variants genetic_variants_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.genetic_variants
    ADD CONSTRAINT genetic_variants_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: health_data_sources health_data_sources_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_data_sources
    ADD CONSTRAINT health_data_sources_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: health_data_sources health_data_sources_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_data_sources
    ADD CONSTRAINT health_data_sources_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: hubs hubs_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hubs
    ADD CONSTRAINT hubs_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: hubs hubs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hubs
    ADD CONSTRAINT hubs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: hubs hubs_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hubs
    ADD CONSTRAINT hubs_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: hubs hubs_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hubs
    ADD CONSTRAINT hubs_record_id_fkey FOREIGN KEY (record_id) REFERENCES public.medical_records(id) ON DELETE SET NULL;

--
-- Name: idempotency_keys idempotency_keys_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.idempotency_keys
    ADD CONSTRAINT idempotency_keys_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: immunizations immunizations_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunizations
    ADD CONSTRAINT immunizations_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: immunizations immunizations_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunizations
    ADD CONSTRAINT immunizations_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: import_runs import_runs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_runs
    ADD CONSTRAINT import_runs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: import_runs import_runs_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_runs
    ADD CONSTRAINT import_runs_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: import_runs import_runs_requested_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_runs
    ADD CONSTRAINT import_runs_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: import_runs import_runs_source_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_runs
    ADD CONSTRAINT import_runs_source_id_fkey FOREIGN KEY (source_id) REFERENCES public.health_data_sources(id) ON DELETE SET NULL;

--
-- Name: inbound_addresses inbound_addresses_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_addresses
    ADD CONSTRAINT inbound_addresses_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: inbound_addresses inbound_addresses_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_addresses
    ADD CONSTRAINT inbound_addresses_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: inbound_messages inbound_messages_address_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_messages
    ADD CONSTRAINT inbound_messages_address_id_fkey FOREIGN KEY (address_id) REFERENCES public.inbound_addresses(id) ON DELETE CASCADE;

--
-- Name: inbound_messages inbound_messages_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_messages
    ADD CONSTRAINT inbound_messages_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: inbound_messages inbound_messages_owner_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_messages
    ADD CONSTRAINT inbound_messages_owner_user_id_fkey FOREIGN KEY (owner_user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: inbound_messages inbound_messages_suggested_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbound_messages
    ADD CONSTRAINT inbound_messages_suggested_member_id_fkey FOREIGN KEY (suggested_member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: insurance_claims insurance_claims_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_claims
    ADD CONSTRAINT insurance_claims_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE SET NULL;

--
-- Name: insurance_claims insurance_claims_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_claims
    ADD CONSTRAINT insurance_claims_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: insurance_claims insurance_claims_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_claims
    ADD CONSTRAINT insurance_claims_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: insurance_claims insurance_claims_policy_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_claims
    ADD CONSTRAINT insurance_claims_policy_id_fkey FOREIGN KEY (policy_id) REFERENCES public.insurance_policies(id) ON DELETE SET NULL;

--
-- Name: insurance_policies insurance_policies_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_policies
    ADD CONSTRAINT insurance_policies_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: insurance_policies insurance_policies_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.insurance_policies
    ADD CONSTRAINT insurance_policies_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: intake_links intake_links_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_links
    ADD CONSTRAINT intake_links_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: intake_links intake_links_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_links
    ADD CONSTRAINT intake_links_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: intake_links intake_links_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_links
    ADD CONSTRAINT intake_links_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: intake_submissions intake_submissions_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_submissions
    ADD CONSTRAINT intake_submissions_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: intake_submissions intake_submissions_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_submissions
    ADD CONSTRAINT intake_submissions_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: intake_submit_receipts intake_submit_receipts_link_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intake_submit_receipts
    ADD CONSTRAINT intake_submit_receipts_link_id_fkey FOREIGN KEY (link_id) REFERENCES public.intake_links(id) ON DELETE CASCADE;

--
-- Name: integration_dedup_ledger integration_dedup_ledger_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_dedup_ledger
    ADD CONSTRAINT integration_dedup_ledger_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: integration_dedup_ledger integration_dedup_ledger_integration_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_dedup_ledger
    ADD CONSTRAINT integration_dedup_ledger_integration_id_fkey FOREIGN KEY (integration_id) REFERENCES public.integrations(id) ON DELETE CASCADE;

--
-- Name: integrations integrations_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integrations
    ADD CONSTRAINT integrations_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: integrations integrations_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integrations
    ADD CONSTRAINT integrations_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: invitations invitations_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invitations
    ADD CONSTRAINT invitations_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: invitations invitations_invited_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invitations
    ADD CONSTRAINT invitations_invited_by_user_id_fkey FOREIGN KEY (invited_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: invitations invitations_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invitations
    ADD CONSTRAINT invitations_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: journal_entries journal_entries_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_entries
    ADD CONSTRAINT journal_entries_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: journal_entries journal_entries_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_entries
    ADD CONSTRAINT journal_entries_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: lab_panels lab_panels_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_panels
    ADD CONSTRAINT lab_panels_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE SET NULL;

--
-- Name: lab_panels lab_panels_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_panels
    ADD CONSTRAINT lab_panels_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: lab_panels lab_panels_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_panels
    ADD CONSTRAINT lab_panels_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: lab_results lab_results_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_results
    ADD CONSTRAINT lab_results_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: lab_results lab_results_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_results
    ADD CONSTRAINT lab_results_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: lab_results lab_results_panel_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lab_results
    ADD CONSTRAINT lab_results_panel_id_fkey FOREIGN KEY (panel_id) REFERENCES public.lab_panels(id) ON DELETE CASCADE;

--
-- Name: legacy_refresh_exchanges legacy_refresh_exchanges_browser_context_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legacy_refresh_exchanges
    ADD CONSTRAINT legacy_refresh_exchanges_browser_context_id_fkey FOREIGN KEY (browser_context_id) REFERENCES public.browser_auth_contexts(id) ON DELETE SET NULL;

--
-- Name: legacy_refresh_exchanges legacy_refresh_exchanges_device_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legacy_refresh_exchanges
    ADD CONSTRAINT legacy_refresh_exchanges_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.user_devices(id) ON DELETE SET NULL;

--
-- Name: legacy_refresh_exchanges legacy_refresh_exchanges_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legacy_refresh_exchanges
    ADD CONSTRAINT legacy_refresh_exchanges_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE SET NULL;

--
-- Name: mcp_grants mcp_grants_client_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_grants
    ADD CONSTRAINT mcp_grants_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.mcp_clients(id) ON DELETE CASCADE;

--
-- Name: mcp_grants mcp_grants_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_grants
    ADD CONSTRAINT mcp_grants_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: mcp_grants mcp_grants_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_grants
    ADD CONSTRAINT mcp_grants_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: mcp_tokens mcp_tokens_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_tokens
    ADD CONSTRAINT mcp_tokens_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: mcp_tokens mcp_tokens_grant_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mcp_tokens
    ADD CONSTRAINT mcp_tokens_grant_id_fkey FOREIGN KEY (grant_id) REFERENCES public.mcp_grants(id) ON DELETE CASCADE;

--
-- Name: meal_photos meal_photos_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meal_photos
    ADD CONSTRAINT meal_photos_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: meal_photos meal_photos_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meal_photos
    ADD CONSTRAINT meal_photos_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: meal_photos meal_photos_uploaded_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meal_photos
    ADD CONSTRAINT meal_photos_uploaded_by_user_id_fkey FOREIGN KEY (uploaded_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: meal_presets meal_presets_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meal_presets
    ADD CONSTRAINT meal_presets_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: meal_presets meal_presets_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meal_presets
    ADD CONSTRAINT meal_presets_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: measurement_annotations measurement_annotations_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_annotations
    ADD CONSTRAINT measurement_annotations_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: measurement_annotations measurement_annotations_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_annotations
    ADD CONSTRAINT measurement_annotations_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: measurement_chunks measurement_chunks_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_chunks
    ADD CONSTRAINT measurement_chunks_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: measurement_chunks measurement_chunks_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_chunks
    ADD CONSTRAINT measurement_chunks_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: measurement_chunks measurement_chunks_source_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_chunks
    ADD CONSTRAINT measurement_chunks_source_id_fkey FOREIGN KEY (source_id) REFERENCES public.health_data_sources(id) ON DELETE SET NULL;

--
-- Name: measurement_daily_rollups measurement_daily_rollups_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_daily_rollups
    ADD CONSTRAINT measurement_daily_rollups_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: measurement_daily_rollups measurement_daily_rollups_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_daily_rollups
    ADD CONSTRAINT measurement_daily_rollups_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: measurement_rollup_state measurement_rollup_state_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurement_rollup_state
    ADD CONSTRAINT measurement_rollup_state_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: measurements measurements_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurements
    ADD CONSTRAINT measurements_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: measurements measurements_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurements
    ADD CONSTRAINT measurements_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: measurements measurements_origin_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurements
    ADD CONSTRAINT measurements_origin_id_fkey FOREIGN KEY (origin_id) REFERENCES public.measurements(id) ON DELETE CASCADE;

--
-- Name: measurements measurements_source_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurements
    ADD CONSTRAINT measurements_source_id_fkey FOREIGN KEY (source_id) REFERENCES public.health_data_sources(id) ON DELETE SET NULL;

--
-- Name: measurements measurements_written_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.measurements
    ADD CONSTRAINT measurements_written_by_user_id_fkey FOREIGN KEY (written_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: medical_expenses medical_expenses_claim_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_expenses
    ADD CONSTRAINT medical_expenses_claim_id_fkey FOREIGN KEY (claim_id) REFERENCES public.insurance_claims(id) ON DELETE SET NULL;

--
-- Name: medical_expenses medical_expenses_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_expenses
    ADD CONSTRAINT medical_expenses_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE SET NULL;

--
-- Name: medical_expenses medical_expenses_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_expenses
    ADD CONSTRAINT medical_expenses_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: medical_expenses medical_expenses_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_expenses
    ADD CONSTRAINT medical_expenses_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: medical_expenses medical_expenses_policy_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_expenses
    ADD CONSTRAINT medical_expenses_policy_id_fkey FOREIGN KEY (policy_id) REFERENCES public.insurance_policies(id) ON DELETE SET NULL;

--
-- Name: medical_records medical_records_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_records
    ADD CONSTRAINT medical_records_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: medical_records medical_records_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_records
    ADD CONSTRAINT medical_records_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: member_links member_links_a_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_a_family_id_fkey FOREIGN KEY (a_family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: member_links member_links_a_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_a_member_id_fkey FOREIGN KEY (a_member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: member_links member_links_b_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_b_family_id_fkey FOREIGN KEY (b_family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: member_links member_links_b_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_b_member_id_fkey FOREIGN KEY (b_member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: member_links member_links_confirmed_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_confirmed_by_user_id_fkey FOREIGN KEY (confirmed_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: member_links member_links_connection_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_connection_id_fkey FOREIGN KEY (connection_id) REFERENCES public.unit_connections(id) ON DELETE CASCADE;

--
-- Name: member_links member_links_proposed_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_proposed_by_user_id_fkey FOREIGN KEY (proposed_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: member_links member_links_suggested_b_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_links
    ADD CONSTRAINT member_links_suggested_b_member_id_fkey FOREIGN KEY (suggested_b_member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: member_relationships member_relationships_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_relationships
    ADD CONSTRAINT member_relationships_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: member_relationships member_relationships_from_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_relationships
    ADD CONSTRAINT member_relationships_from_member_id_fkey FOREIGN KEY (from_member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: member_relationships member_relationships_to_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.member_relationships
    ADD CONSTRAINT member_relationships_to_member_id_fkey FOREIGN KEY (to_member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: memberships memberships_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: memberships memberships_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: metric_ranges metric_ranges_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.metric_ranges
    ADD CONSTRAINT metric_ranges_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: metric_ranges metric_ranges_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.metric_ranges
    ADD CONSTRAINT metric_ranges_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: newborn_logs newborn_logs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.newborn_logs
    ADD CONSTRAINT newborn_logs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: newborn_logs newborn_logs_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.newborn_logs
    ADD CONSTRAINT newborn_logs_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: notifications notifications_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.calendar_events(id) ON DELETE CASCADE;

--
-- Name: notifications notifications_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: notifications notifications_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: notifications notifications_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: nutrition_goals nutrition_goals_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nutrition_goals
    ADD CONSTRAINT nutrition_goals_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: nutrition_goals nutrition_goals_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nutrition_goals
    ADD CONSTRAINT nutrition_goals_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: outward_blobs outward_blobs_built_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outward_blobs
    ADD CONSTRAINT outward_blobs_built_by_user_id_fkey FOREIGN KEY (built_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: outward_blobs outward_blobs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outward_blobs
    ADD CONSTRAINT outward_blobs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: outward_blobs outward_blobs_subject_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outward_blobs
    ADD CONSTRAINT outward_blobs_subject_member_id_fkey FOREIGN KEY (subject_member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: outward_sources outward_sources_blob_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outward_sources
    ADD CONSTRAINT outward_sources_blob_id_fkey FOREIGN KEY (blob_id) REFERENCES public.outward_blobs(id) ON DELETE CASCADE;

--
-- Name: outward_sources outward_sources_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outward_sources
    ADD CONSTRAINT outward_sources_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: password_reset_authorities password_reset_authorities_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.password_reset_authorities
    ADD CONSTRAINT password_reset_authorities_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: password_reset_holds password_reset_holds_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.password_reset_holds
    ADD CONSTRAINT password_reset_holds_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: personal_access_tokens personal_access_tokens_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.personal_access_tokens
    ADD CONSTRAINT personal_access_tokens_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: personal_access_tokens personal_access_tokens_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.personal_access_tokens
    ADD CONSTRAINT personal_access_tokens_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: pregnancies pregnancies_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pregnancies
    ADD CONSTRAINT pregnancies_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: pregnancies pregnancies_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pregnancies
    ADD CONSTRAINT pregnancies_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: pregnancy_logs pregnancy_logs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pregnancy_logs
    ADD CONSTRAINT pregnancy_logs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: pregnancy_logs pregnancy_logs_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pregnancy_logs
    ADD CONSTRAINT pregnancy_logs_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: pregnancy_logs pregnancy_logs_pregnancy_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pregnancy_logs
    ADD CONSTRAINT pregnancy_logs_pregnancy_id_fkey FOREIGN KEY (pregnancy_id) REFERENCES public.pregnancies(id) ON DELETE CASCADE;

--
-- Name: profile_share_links profile_share_links_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile_share_links
    ADD CONSTRAINT profile_share_links_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: profile_share_links profile_share_links_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile_share_links
    ADD CONSTRAINT profile_share_links_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: profile_share_links profile_share_links_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profile_share_links
    ADD CONSTRAINT profile_share_links_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: record_chunks record_chunks_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_chunks
    ADD CONSTRAINT record_chunks_record_id_fkey FOREIGN KEY (record_id) REFERENCES public.medical_records(id) ON DELETE CASCADE;

--
-- Name: record_document_links record_document_links_collection_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_document_links
    ADD CONSTRAINT record_document_links_collection_id_fkey FOREIGN KEY (collection_id) REFERENCES public.document_collections(id) ON DELETE CASCADE;

--
-- Name: record_document_links record_document_links_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_document_links
    ADD CONSTRAINT record_document_links_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;

--
-- Name: record_document_links record_document_links_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_document_links
    ADD CONSTRAINT record_document_links_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: record_document_links record_document_links_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_document_links
    ADD CONSTRAINT record_document_links_record_id_fkey FOREIGN KEY (record_id) REFERENCES public.medical_records(id) ON DELETE CASCADE;

--
-- Name: record_explanation_sources record_explanation_sources_explanation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanation_sources
    ADD CONSTRAINT record_explanation_sources_explanation_id_fkey FOREIGN KEY (explanation_id) REFERENCES public.record_explanations(id) ON DELETE CASCADE;

--
-- Name: record_explanation_sources record_explanation_sources_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanation_sources
    ADD CONSTRAINT record_explanation_sources_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: record_explanations record_explanations_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanations
    ADD CONSTRAINT record_explanations_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: record_explanations record_explanations_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanations
    ADD CONSTRAINT record_explanations_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: record_explanations record_explanations_requested_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_explanations
    ADD CONSTRAINT record_explanations_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: refresh_credentials refresh_credentials_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.refresh_credentials
    ADD CONSTRAINT refresh_credentials_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE CASCADE;

--
-- Name: refresh_credentials refresh_credentials_successor_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.refresh_credentials
    ADD CONSTRAINT refresh_credentials_successor_id_fkey FOREIGN KEY (successor_id) REFERENCES public.refresh_credentials(id) ON DELETE SET NULL;

--
-- Name: reminder_work_cursors reminder_work_cursors_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reminder_work_cursors
    ADD CONSTRAINT reminder_work_cursors_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: report_schedule_runs report_schedule_runs_blob_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedule_runs
    ADD CONSTRAINT report_schedule_runs_blob_id_fkey FOREIGN KEY (blob_id) REFERENCES public.outward_blobs(id) ON DELETE CASCADE;

--
-- Name: report_schedule_runs report_schedule_runs_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedule_runs
    ADD CONSTRAINT report_schedule_runs_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: report_schedule_runs report_schedule_runs_link_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedule_runs
    ADD CONSTRAINT report_schedule_runs_link_id_fkey FOREIGN KEY (link_id) REFERENCES public.profile_share_links(id) ON DELETE SET NULL;

--
-- Name: report_schedule_runs report_schedule_runs_schedule_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedule_runs
    ADD CONSTRAINT report_schedule_runs_schedule_id_fkey FOREIGN KEY (schedule_id) REFERENCES public.report_schedules(id) ON DELETE CASCADE;

--
-- Name: report_schedules report_schedules_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedules
    ADD CONSTRAINT report_schedules_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: report_schedules report_schedules_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedules
    ADD CONSTRAINT report_schedules_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: report_schedules report_schedules_template_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_schedules
    ADD CONSTRAINT report_schedules_template_id_fkey FOREIGN KEY (template_id) REFERENCES public.report_templates(id) ON DELETE CASCADE;

--
-- Name: report_templates report_templates_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_templates
    ADD CONSTRAINT report_templates_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: report_templates report_templates_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_templates
    ADD CONSTRAINT report_templates_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: report_templates report_templates_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_templates
    ADD CONSTRAINT report_templates_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: shared_records shared_records_owner_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shared_records
    ADD CONSTRAINT shared_records_owner_family_id_fkey FOREIGN KEY (owner_family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: shared_records shared_records_recipient_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shared_records
    ADD CONSTRAINT shared_records_recipient_family_id_fkey FOREIGN KEY (recipient_family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: shared_records shared_records_shared_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shared_records
    ADD CONSTRAINT shared_records_shared_by_user_id_fkey FOREIGN KEY (shared_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: shared_records shared_records_source_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shared_records
    ADD CONSTRAINT shared_records_source_member_id_fkey FOREIGN KEY (source_member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: shared_records shared_records_source_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shared_records
    ADD CONSTRAINT shared_records_source_record_id_fkey FOREIGN KEY (source_record_id) REFERENCES public.medical_records(id) ON DELETE CASCADE;

--
-- Name: sharing_policies sharing_policies_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sharing_policies
    ADD CONSTRAINT sharing_policies_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: sleep_entries sleep_entries_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sleep_entries
    ADD CONSTRAINT sleep_entries_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: sleep_entries sleep_entries_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sleep_entries
    ADD CONSTRAINT sleep_entries_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: social_histories social_histories_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_histories
    ADD CONSTRAINT social_histories_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: social_histories social_histories_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_histories
    ADD CONSTRAINT social_histories_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: sse_tickets sse_tickets_device_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sse_tickets
    ADD CONSTRAINT sse_tickets_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.user_devices(id) ON DELETE CASCADE;

--
-- Name: sse_tickets sse_tickets_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sse_tickets
    ADD CONSTRAINT sse_tickets_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.auth_sessions(id) ON DELETE CASCADE;

--
-- Name: sse_tickets sse_tickets_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sse_tickets
    ADD CONSTRAINT sse_tickets_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: stand_tests stand_tests_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stand_tests
    ADD CONSTRAINT stand_tests_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: stand_tests stand_tests_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stand_tests
    ADD CONSTRAINT stand_tests_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: supplement_catalog_items supplement_catalog_items_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_catalog_items
    ADD CONSTRAINT supplement_catalog_items_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: supplement_intakes supplement_intakes_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_intakes
    ADD CONSTRAINT supplement_intakes_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: supplement_intakes supplement_intakes_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_intakes
    ADD CONSTRAINT supplement_intakes_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: supplement_intakes supplement_intakes_supplement_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_intakes
    ADD CONSTRAINT supplement_intakes_supplement_id_fkey FOREIGN KEY (supplement_id) REFERENCES public.supplements(id) ON DELETE CASCADE;

--
-- Name: supplement_spans supplement_spans_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_spans
    ADD CONSTRAINT supplement_spans_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: supplement_spans supplement_spans_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_spans
    ADD CONSTRAINT supplement_spans_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: supplement_spans supplement_spans_supplement_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_spans
    ADD CONSTRAINT supplement_spans_supplement_id_fkey FOREIGN KEY (supplement_id) REFERENCES public.supplements(id) ON DELETE CASCADE;

--
-- Name: supplement_stock_events supplement_stock_events_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_stock_events
    ADD CONSTRAINT supplement_stock_events_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: supplement_stock_events supplement_stock_events_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_stock_events
    ADD CONSTRAINT supplement_stock_events_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: supplement_stock_events supplement_stock_events_supplement_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplement_stock_events
    ADD CONSTRAINT supplement_stock_events_supplement_id_fkey FOREIGN KEY (supplement_id) REFERENCES public.supplements(id) ON DELETE CASCADE;

--
-- Name: supplements supplements_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplements
    ADD CONSTRAINT supplements_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: supplements supplements_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.supplements
    ADD CONSTRAINT supplements_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: totp_used_steps totp_used_steps_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.totp_used_steps
    ADD CONSTRAINT totp_used_steps_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: treatment_cycles treatment_cycles_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.treatment_cycles
    ADD CONSTRAINT treatment_cycles_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: treatment_cycles treatment_cycles_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.treatment_cycles
    ADD CONSTRAINT treatment_cycles_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: trusted_senders trusted_senders_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trusted_senders
    ADD CONSTRAINT trusted_senders_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: unit_connections unit_connections_addressee_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unit_connections
    ADD CONSTRAINT unit_connections_addressee_family_id_fkey FOREIGN KEY (addressee_family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: unit_connections unit_connections_requested_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unit_connections
    ADD CONSTRAINT unit_connections_requested_by_user_id_fkey FOREIGN KEY (requested_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: unit_connections unit_connections_requester_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unit_connections
    ADD CONSTRAINT unit_connections_requester_family_id_fkey FOREIGN KEY (requester_family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: unit_connections unit_connections_responded_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unit_connections
    ADD CONSTRAINT unit_connections_responded_by_user_id_fkey FOREIGN KEY (responded_by_user_id) REFERENCES public.users(id) ON DELETE SET NULL;

--
-- Name: user_devices user_devices_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_devices
    ADD CONSTRAINT user_devices_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: vault_batches vault_batches_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_batches
    ADD CONSTRAINT vault_batches_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: vault_batches vault_batches_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_batches
    ADD CONSTRAINT vault_batches_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: webauthn_credentials webauthn_credentials_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webauthn_credentials
    ADD CONSTRAINT webauthn_credentials_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

--
-- Name: weight_goals weight_goals_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.weight_goals
    ADD CONSTRAINT weight_goals_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: weight_goals weight_goals_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.weight_goals
    ADD CONSTRAINT weight_goals_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: workout_exercises workout_exercises_catalog_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_exercises
    ADD CONSTRAINT workout_exercises_catalog_item_id_fkey FOREIGN KEY (catalog_item_id) REFERENCES public.exercise_catalog_items(id) ON DELETE SET NULL;

--
-- Name: workout_exercises workout_exercises_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_exercises
    ADD CONSTRAINT workout_exercises_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.workout_sessions(id) ON DELETE CASCADE;

--
-- Name: workout_goals workout_goals_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_goals
    ADD CONSTRAINT workout_goals_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: workout_goals workout_goals_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_goals
    ADD CONSTRAINT workout_goals_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: workout_plans workout_plans_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_plans
    ADD CONSTRAINT workout_plans_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: workout_plans workout_plans_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_plans
    ADD CONSTRAINT workout_plans_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: workout_routines workout_routines_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_routines
    ADD CONSTRAINT workout_routines_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: workout_routines workout_routines_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_routines
    ADD CONSTRAINT workout_routines_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE SET NULL;

--
-- Name: workout_sessions workout_sessions_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_sessions
    ADD CONSTRAINT workout_sessions_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.families(id) ON DELETE CASCADE;

--
-- Name: workout_sessions workout_sessions_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_sessions
    ADD CONSTRAINT workout_sessions_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.family_members(id) ON DELETE CASCADE;

--
-- Name: workout_sessions workout_sessions_origin_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_sessions
    ADD CONSTRAINT workout_sessions_origin_id_fkey FOREIGN KEY (origin_id) REFERENCES public.workout_sessions(id) ON DELETE SET NULL;

--
-- Name: workout_sets workout_sets_exercise_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workout_sets
    ADD CONSTRAINT workout_sets_exercise_id_fkey FOREIGN KEY (exercise_id) REFERENCES public.workout_exercises(id) ON DELETE CASCADE;

--
-- Name: assessments; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.assessments ENABLE ROW LEVEL SECURITY;

--
-- Name: break_glass_grants; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.break_glass_grants ENABLE ROW LEVEL SECURITY;

--
-- Name: documents; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.documents ENABLE ROW LEVEL SECURITY;

--
-- Name: immunizations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.immunizations ENABLE ROW LEVEL SECURITY;

--
-- Name: inbound_messages; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.inbound_messages ENABLE ROW LEVEL SECURITY;

--
-- Name: integration_dedup_ledger; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.integration_dedup_ledger ENABLE ROW LEVEL SECURITY;

--
-- Name: lab_panels; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.lab_panels ENABLE ROW LEVEL SECURITY;

--
-- Name: measurement_chunks; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.measurement_chunks ENABLE ROW LEVEL SECURITY;

--
-- Name: measurements; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.measurements ENABLE ROW LEVEL SECURITY;

--
-- Name: assessments tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.assessments USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: break_glass_grants tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.break_glass_grants USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: documents tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.documents USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: immunizations tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.immunizations USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: inbound_messages tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.inbound_messages USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: integration_dedup_ledger tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.integration_dedup_ledger USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: lab_panels tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.lab_panels USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: measurement_chunks tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.measurement_chunks USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: measurements tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.measurements USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: vault_batches tenant_family_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_family_isolation ON public.vault_batches USING (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text)))) WITH CHECK (((family_id)::text = ANY (string_to_array(COALESCE(current_setting('app.allowed_family_ids'::text, true), ''::text), ','::text))));

--
-- Name: vault_batches; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.vault_batches ENABLE ROW LEVEL SECURITY;

--
-- PostgreSQL database dump complete
--


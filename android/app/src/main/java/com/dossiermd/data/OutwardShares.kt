package com.dossiermd.data

import com.dossiermd.security.OutwardSeal
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * Device-sealed outward sharing (ADR-0061):
 * prepare → seal on this device → upload → activate, for a family whose keys this device holds
 * (`tno_v3`). A server-custody family keeps its one-shot mint; [sealsOnDevice] decides.
 *
 * Secrets: the link key, the password and every derived key live in local variables of one call
 * and are zeroized before it returns. The link key leaves only inside the URL fragment of the
 * result, which the person copies or shares themselves; the password only in the result, shown
 * once. Neither is ever in a request, a log, a preference, the offline vault or the write queue —
 * nothing here is queued: a share needs the server now.
 *
 * TWINS: web `lib/outwardSeal.ts` + the dialogs' flows ↔ iOS `Security/OutwardSeal.swift`.
 */
object OutwardShares {
    private val OCTET = "application/octet-stream".toMediaType()
    const val REPORT_CONTENT_TYPE = "application/json"

    /** Whether shares from [familyId] are sealed on this device: it holds the family's vault keys.
     *  A server-custody family never has a bundle here, and its prepare would answer 409
     *  `sealing_not_available`; a device-held family's legacy mint answers 409
     *  `sealed_mint_required`. */
    fun sealsOnDevice(familyId: String): Boolean = VaultCustody.hasBundle(familyId)

    /** The web origin a capability opens on: the API base without its `/api` suffix (the same
     *  rule [com.dossiermd.ui.invitationLink] uses). */
    fun webOrigin(): String = ApiEnvironment.baseUrl.trimEnd('/').removeSuffix("/api")

    /**
     * A sealed share failed BEFORE its activate was sent: no live link exists, so a retry is
     * safe and the unknown-outcome latch must not engage. DossierMD's own 4xx refusals of the
     * prepare are NOT wrapped (the flows map them as before); a transport failure, a deadline, a
     * 5xx or a local sealing failure is.
     */
    class NotActivatedException(cause: Throwable) : Exception(null, cause)

    /**
     * The server's reservation does not match what this device asked to share (another person's
     * or file's copy, an extra, missing or repeated file, the wrong kind of copy). The server is
     * not trusted to choose what is shared: nothing is read, sealed, uploaded or activated, and
     * the reserved copy simply expires. No message: the flow shows its own fallback copy.
     */
    class PreparedMismatchException : SecurityException()

    /** What a flow shows for a sealed-share failure: the server's own refusal or the transport
     *  failure under a [NotActivatedException]; otherwise the error itself (whose null message
     *  makes `friendlyWriteError` use the flow's fallback copy). */
    fun userFacing(error: Throwable): Throwable {
        val cause = (error as? NotActivatedException)?.cause ?: return error
        return if (cause is retrofit2.HttpException || cause is java.io.IOException) cause else error
    }

    private fun mismatch(): Nothing = throw PreparedMismatchException()

    /** What this device asked a prepare to reserve. TWIN: web `outwardSeal.ts` PreparedExpectation. */
    sealed interface PreparedExpectation {
        /** A report link about [memberId]; [sections] as asked (null = the server's defaults). */
        data class Report(val memberId: String, val sections: List<String>?) : PreparedExpectation
        /** A run of exactly this schedule. */
        data class Schedule(val scheduleId: String) : PreparedExpectation
        /** A snapshot for exactly this grant. */
        data class Emergency(val grantId: String) : PreparedExpectation
        /** One document: exactly this one ([memberId] its person, when this device knows it). */
        data class Document(val documentId: String, val memberId: String? = null) : PreparedExpectation
        /** A collection: exactly the files the person was SHOWN (never a fresh read). */
        data class Collection(val documentIds: List<String>, val memberId: String? = null) : PreparedExpectation
    }

    private fun same(a: String?, b: String?): Boolean = a != null && b != null && a.equals(b, ignoreCase = true)

    /**
     * The server is not trusted to choose what is shared (ADR-0061): a prepare answer must name
     * exactly what this device asked for before anything is read or sealed. A document comes back
     * as exactly `[documentId]` with one blob; a collection as exactly the files the person was
     * shown (same set, same count, no duplicates), one blob per file; a report, run or snapshot as
     * one blob with its own handle (link, run or epoch) and a report (a report link's sections
     * within those asked for). Returns the blob ids paired with the document ids, in the server's
     * order. Throws [PreparedMismatchException]. TWIN: web `outwardSeal.ts` checkPreparedTargets.
     */
    fun checkPreparedTargets(prepared: OutwardPrepared, expect: PreparedExpectation): List<Pair<String, String?>> {
        val blobIds = prepared.blob_ids.ifEmpty { listOf(prepared.blob_id) }.map { it.lowercase() }
        val documentIds = prepared.document_ids.map { it.lowercase() }
        if (blobIds.toSet().size != blobIds.size || prepared.blob_id.lowercase() !in blobIds) mismatch()
        // The kind of copy and its person / owner, as the server echoes them.
        val purpose = when (expect) {
            is PreparedExpectation.Report -> "report"
            is PreparedExpectation.Schedule -> "schedule"
            is PreparedExpectation.Emergency -> "emergency"
            is PreparedExpectation.Document, is PreparedExpectation.Collection -> "document"
        }
        if (prepared.purpose != purpose) mismatch()
        when (expect) {
            is PreparedExpectation.Report -> if (!same(prepared.member_id, expect.memberId)) mismatch()
            is PreparedExpectation.Schedule ->
                if (!same(prepared.schedule_id, expect.scheduleId) || prepared.grant_id != null) mismatch()
            is PreparedExpectation.Emergency ->
                if (!same(prepared.grant_id, expect.grantId) || prepared.schedule_id != null) mismatch()
            is PreparedExpectation.Document -> if (expect.memberId != null && !same(prepared.member_id, expect.memberId)) mismatch()
            is PreparedExpectation.Collection -> if (expect.memberId != null && !same(prepared.member_id, expect.memberId)) mismatch()
        }
        if (expect !is PreparedExpectation.Schedule && expect !is PreparedExpectation.Emergency &&
            (prepared.schedule_id != null || prepared.grant_id != null)
        ) mismatch()
        fun oneReport(handle: Boolean) {
            if (!handle || prepared.report == null || blobIds.size != 1 || documentIds.isNotEmpty()) mismatch()
        }
        when (expect) {
            is PreparedExpectation.Report -> {
                oneReport(prepared.link_id != null && prepared.run_id == null && prepared.epoch == null && prepared.wrapped_key == null)
                if (expect.sections != null) {
                    val got = runCatching { prepared.report!!.getAsJsonArray("sections")?.map { it.asString } }.getOrNull() ?: mismatch()
                    if (!expect.sections.containsAll(got)) mismatch()
                }
            }
            is PreparedExpectation.Schedule ->
                oneReport(prepared.run_id != null && prepared.wrapped_key != null && prepared.link_id == null && prepared.epoch == null)
            is PreparedExpectation.Emergency ->
                oneReport(prepared.epoch != null && prepared.wrapped_key != null && prepared.link_id == null && prepared.run_id == null)
            is PreparedExpectation.Document ->
                if (prepared.link_id == null || prepared.report != null || blobIds.size != 1 ||
                    documentIds != listOf(expect.documentId.lowercase())
                ) mismatch()
            is PreparedExpectation.Collection -> {
                val shown = expect.documentIds.map { it.lowercase() }
                if (prepared.link_id == null || prepared.report != null || documentIds.isEmpty() ||
                    documentIds.size != shown.size || shown.toSet().size != shown.size ||
                    documentIds.toSet().size != documentIds.size || !shown.containsAll(documentIds) ||
                    blobIds.size != documentIds.size
                ) mismatch()
            }
        }
        return blobIds.mapIndexed { i, b -> b to documentIds.getOrNull(i) }
    }

    /**
     * A collection's files changed between what the person was shown and the moment they pressed
     * Share. Nothing was prepared: show [current] and ask them to confirm again.
     */
    class CollectionChangedException(val current: List<DocumentOut>) : Exception()

    /** Run the steps before an activate: nothing they do can leave a live link, so any failure
     *  but DossierMD's own 4xx refusal is reported as [NotActivatedException]. */
    private suspend fun <T> beforeActivate(block: suspend () -> T): T = try {
        block()
    } catch (e: kotlinx.coroutines.CancellationException) {
        throw e
    } catch (e: retrofit2.HttpException) {
        if (e.code() < 500) throw e else throw NotActivatedException(e)
    } catch (e: NotActivatedException) {
        throw e
    } catch (e: CollectionChangedException) {
        throw e
    } catch (e: Exception) {
        throw NotActivatedException(e)
    }

    /** PUT one envelope after checking its header against the reservation (refuse an
     *  envelope whose header doesn't match — it never goes on the wire). */
    private suspend fun upload(api: ApiService, familyId: String, purpose: String, flags: Int, blobId: String, envelope: ByteArray) {
        OutwardSeal.requireHeader(envelope, purpose, flags, blobId)
        val response = api.uploadOutwardBlob(familyId, blobId, envelope.toRequestBody(OCTET))
        if (!response.isSuccessful) throw retrofit2.HttpException(response)
    }

    /** The report frame: compact meta then the report JSON exactly as the server sent it. */
    internal fun reportFrame(prepared: OutwardPrepared, subjectLabel: String?): ByteArray {
        val report = prepared.report ?: throw OutwardSeal.EnvelopeException("the prepare carried no report")
        return OutwardSeal.frame(
            OutwardSeal.metaJson(prepared.as_of, REPORT_CONTENT_TYPE, null, subjectLabel),
            report.toString().toByteArray(Charsets.UTF_8),
        )
    }

    /** The password layer of a link: a fresh 12-character password, its own Argon2 salt. */
    /** One device-sealed link, shown once. [password] is null for a link-key-only link. */
    class SealedLink(
        val linkId: String,
        val url: String,
        val password: String?,
        val expiresAt: String,
        val asOf: String,
    )

    private class LinkPassword(val password: String, val salt: ByteArray, val keys: OutwardSeal.PasswordKeys)

    private fun newLinkPassword(): LinkPassword {
        val password = OutwardSeal.generatePassword()
        val salt = OutwardSeal.random(OutwardSeal.SALT_LEN)
        return LinkPassword(password, salt, OutwardSeal.passwordKeys(password, salt))
    }

    /**
     * A doctor report link. [onActivating] runs just before the activate is sent: from then
     * on an unanswered request may have created a live link (the flow's latch), before it nothing
     * can have.
     */
    suspend fun shareReport(
        api: ApiService,
        familyId: String,
        memberId: String,
        body: ReportLinkPrepare,
        subjectLabel: String?,
        stepUp: String?,
        origin: String = webOrigin(),
        onActivating: () -> Unit = {},
    ): SealedLink {
        val prepared = beforeActivate { api.prepareReportLink(familyId, memberId, body, stepUp) }
        beforeActivate { checkPreparedTargets(prepared, PreparedExpectation.Report(memberId, body.sections)) }
        val linkId = requireNotNull(prepared.link_id)
        val kLink = OutwardSeal.random(OutwardSeal.KEY_LEN)
        val pw = if (body.password) beforeActivate { newLinkPassword() } else null
        try {
            beforeActivate {
                val frame = reportFrame(prepared, subjectLabel)
                val envelope = try {
                    OutwardSeal.seal("report", prepared.blob_id, frame, kLink, pw?.keys?.pwRoot)
                } finally {
                    TnoCrypto.zeroize(frame)
                }
                upload(api, familyId, "report", OutwardSeal.flagsFor(true, pw != null), prepared.blob_id, envelope)
            }
            onActivating()
            val created = api.activateReportLink(familyId, linkId, activateBody(pw))
            if (!created.link_id.equals(linkId, ignoreCase = true)) mismatch()
            return SealedLink(
                created.link_id,
                keyedUrl(created.url, created.token, OutwardSeal.LANDING_REPORT, kLink, origin),
                pw?.password,
                created.expires_at,
                created.as_of,
            )
        } finally {
            TnoCrypto.zeroize(kLink)
            pw?.keys?.zeroize()
        }
    }

    /**
     * The recipient URL, ALWAYS built on this device's own web [origin] — the key is never
     * appended to a server-chosen origin. The server's [pageUrl] (token in its fragment, no key)
     * is only a consistency check: it must be an http(s) URL whose path is [landing], with no
     * query or userinfo, and whose fragment is exactly this token escaped as every capability
     * link is; anything else is [PreparedMismatchException]. When only its origin differs (a
     * self-hoster with split hosts) it is ignored. TWIN: web / iOS keyed recipient URL.
     */
    internal fun keyedUrl(pageUrl: String?, token: String, landing: String, kLink: ByteArray, origin: String): String {
        if (pageUrl != null) {
            val page = pageUrl.substringBefore('#')
            val uri = runCatching { java.net.URI(page) }.getOrNull()
            if (uri == null || (uri.scheme != "https" && uri.scheme != "http") || uri.host.isNullOrEmpty() ||
                uri.rawPath != landing || uri.rawQuery != null || uri.rawUserInfo != null ||
                pageUrl != "$page#${com.dossiermd.ui.capabilityFragment(token)}"
            ) mismatch()
        }
        return OutwardSeal.recipientUrl(origin, landing, token, kLink)
    }

    private fun activateBody(pw: LinkPassword?): SealedLinkActivate =
        if (pw == null) SealedLinkActivate()
        else SealedLinkActivate(TnoCrypto.b64uEncode(pw.salt), TnoCrypto.b64uEncode(pw.keys.verifier))

    /** One file of a document link: its bytes and the metadata the recipient page shows. */
    class SealedFile(val bytes: ByteArray, val filename: String?, val contentType: String)

    /**
     * A document or collection link: every reserved file, in `document_ids` order, sealed
     * under one link key (and one password). [expect] is what this device means to share — the
     * one document, or the collection's files exactly as the person was shown them — and the
     * reservation must match it before anything is read ([checkPreparedTargets]). [beforePrepare]
     * runs first (a collection checks its files still match what was shown). [readFile] reads a
     * file as the server clears it for sharing. [prepare] is the document or collection prepare.
     */
    suspend fun shareDocuments(
        api: ApiService,
        familyId: String,
        expect: PreparedExpectation,
        prepare: suspend () -> OutwardPrepared,
        password: Boolean,
        readFile: suspend (documentId: String) -> SealedFile,
        origin: String = webOrigin(),
        beforePrepare: suspend () -> Unit = {},
        onActivating: () -> Unit = {},
    ): SealedLink {
        require(expect is PreparedExpectation.Document || expect is PreparedExpectation.Collection)
        beforeActivate { beforePrepare() }
        val prepared = beforeActivate { prepare() }
        val pairs = beforeActivate { checkPreparedTargets(prepared, expect) }
        val linkId = requireNotNull(prepared.link_id)
        val kLink = OutwardSeal.random(OutwardSeal.KEY_LEN)
        val pw = if (password) beforeActivate { newLinkPassword() } else null
        try {
            beforeActivate {
                val flags = OutwardSeal.flagsFor(true, pw != null)
                pairs.forEach { (blobId, documentId) ->
                    val file = readFile(requireNotNull(documentId))
                    val frame = OutwardSeal.frame(
                        OutwardSeal.metaJson(prepared.as_of, file.contentType, file.filename, null),
                        file.bytes,
                    )
                    TnoCrypto.zeroize(file.bytes)
                    val envelope = try {
                        OutwardSeal.seal("document", blobId, frame, kLink, pw?.keys?.pwRoot)
                    } finally {
                        TnoCrypto.zeroize(frame)
                    }
                    upload(api, familyId, "document", flags, blobId, envelope)
                }
            }
            onActivating()
            val created = api.activateShareLink(familyId, linkId, activateBody(pw))
            if (!created.link_id.equals(linkId, ignoreCase = true)) mismatch()
            return SealedLink(
                created.link_id,
                keyedUrl(created.url, created.token, OutwardSeal.LANDING_DOCUMENT, kLink, origin),
                pw?.password,
                created.expires_at,
                created.as_of,
            )
        } finally {
            TnoCrypto.zeroize(kLink)
            pw?.keys?.zeroize()
        }
    }

    /** A collection's files a link can carry, as this device reads them — the list the share
     *  dialog SHOWS the person: those the server will serve, in the collection's order. */
    suspend fun collectionShareableFiles(api: ApiService, familyId: String, collectionId: String): List<DocumentOut> =
        api.collection(familyId, collectionId).documents
            .filter { com.dossiermd.ui.isFileServable(it.scan_status, it.file_available) }

    /** Whether a fresh read of the collection still holds exactly the files that were shown. */
    fun sameFiles(shown: List<String>, current: List<String>): Boolean {
        val a = shown.map { it.lowercase() }
        val b = current.map { it.lowercase() }
        return a.size == b.size && a.toSet() == b.toSet() && a.toSet().size == a.size
    }

    /**
     * A collection link over exactly the files the person was shown ([shownDocumentIds]). Re-read
     * the collection first: when it no longer holds those files nothing is prepared and
     * [CollectionChangedException] carries the new list to show for a fresh confirmation.
     */
    suspend fun shareCollection(
        api: ApiService,
        familyId: String,
        collectionId: String,
        shownDocumentIds: List<String>,
        prepare: suspend () -> OutwardPrepared,
        password: Boolean,
        readFile: suspend (documentId: String) -> SealedFile,
        origin: String = webOrigin(),
        onActivating: () -> Unit = {},
        shownMemberId: String? = null,
    ): SealedLink = shareDocuments(
        api, familyId, PreparedExpectation.Collection(shownDocumentIds, shownMemberId), prepare, password, readFile, origin,
        beforePrepare = {
            val now = collectionShareableFiles(api, familyId, collectionId)
            if (!sameFiles(shownDocumentIds, now.map { it.id })) throw CollectionChangedException(now)
        },
        onActivating = onActivating,
    )

    /** A document's metadata and the bytes the server clears for sharing. */
    suspend fun readDocument(api: ApiService, familyId: String, documentId: String): SealedFile {
        val doc = api.document(familyId, documentId)
        val bytes = api.documentContentForSharing(familyId, documentId).use { it.bytes() }
        return SealedFile(bytes, doc.filename, doc.content_type)
    }

    // --- scheduled reports -----------------------------------------------------------------

    /**
     * A schedule password made on this device and its per-schedule Argon2 salt, held in
     * memory only until it is shown once. Its keys are bound to the schedule id, so they are
     * derived only for a real id ([scheduleKeys]) — never for a placeholder.
     */
    class ScheduleSecret(val password: String, val salt: ByteArray)

    fun newScheduleSecret(): ScheduleSecret =
        ScheduleSecret(OutwardSeal.generatePassword(), OutwardSeal.random(OutwardSeal.SALT_LEN))

    /** The keys the server keeps for [secret]: the verifier, and `pw_root` sealed under
     *  DK_Standard with this schedule's AAD. Argon2id: call off the main thread. */
    fun scheduleKeys(familyId: String, scheduleId: String, secret: ScheduleSecret): SealedScheduleKeys {
        val keys = VaultCustody.outwardFamilyKeys(familyId) ?: throw IllegalStateException("This device can't unlock this family's keys right now.")
        val pk = OutwardSeal.passwordKeys(secret.password, secret.salt)
        try {
            val wrapped = OutwardSeal.wrapUnderFamilyKey(
                keys.dkStandard, OutwardSeal.SLOT_STANDARD, pk.pwRoot, OutwardSeal.scheduleKeyAad(familyId, scheduleId),
            )
            return SealedScheduleKeys(
                kdf_salt = TnoCrypto.b64uEncode(secret.salt),
                auth_verifier = TnoCrypto.b64uEncode(pk.verifier),
                wrapped_schedule_key = TnoCrypto.b64uEncode(wrapped),
            )
        } finally {
            pk.zeroize()
            keys.zeroize()
        }
    }

    /** Set an existing schedule's password from [secret] (PATCH `sealed_keys`; no step-up: the
     *  recipient is unchanged). A new schedule is created with no keys and bound here after. */
    suspend fun bindScheduleKeys(api: ApiService, familyId: String, scheduleId: String, secret: ScheduleSecret) {
        val keys = withContext(Dispatchers.Default) { scheduleKeys(familyId, scheduleId, secret) }
        api.updateReportSchedule(familyId, scheduleId, ReportScheduleUpdate(sealed_keys = keys))
    }

    /** Prepare one run of a sealed schedule: seal the report under the schedule key. */
    suspend fun prepareScheduleRun(api: ApiService, familyId: String, scheduleId: String) {
        val prepared = api.prepareScheduleRun(familyId, scheduleId)
        // The schedule itself is bound by its key's AAD: a key wrapped for another schedule fails
        // to unwrap below, before anything is sealed.
        checkPreparedTargets(prepared, PreparedExpectation.Schedule(scheduleId))
        val runId = requireNotNull(prepared.run_id)
        val wrapped = requireNotNull(prepared.wrapped_key)
        val fk = VaultCustody.outwardFamilyKeys(familyId) ?: throw IllegalStateException("no family keys")
        val pwRoot = try {
            OutwardSeal.unwrapUnderFamilyKey(fk.dkStandard, TnoCrypto.b64uDecode(wrapped), OutwardSeal.scheduleKeyAad(familyId, scheduleId)).second
        } finally {
            fk.zeroize()
        }
        try {
            val frame = reportFrame(prepared, null)
            val envelope = try {
                OutwardSeal.seal("schedule", prepared.blob_id, frame, null, pwRoot)
            } finally {
                TnoCrypto.zeroize(frame)
            }
            upload(api, familyId, "schedule", OutwardSeal.FLAG_PASSWORD, prepared.blob_id, envelope)
        } finally {
            TnoCrypto.zeroize(pwRoot)
        }
        val done = api.activateScheduleRun(familyId, scheduleId, runId)
        if (!done.isSuccessful) throw retrofit2.HttpException(done)
    }

    // --- emergency -------------------------------------------------------------------------

    /** Refresh a grant's emergency snapshot: seal under K_emergency, then activate it for
     *  the epoch it was sealed under. A private grant needs DK_Private, which a standard-only
     *  request grant never carries (the server answers 409 `private_keys_required`).
     *  With [userId] known, an epoch below the one this device remembers for (user, grant)
     *  ([EmergencyApprovalSeqs.rememberedEpoch]) makes nothing ([EmergencyReviewRequiredException]
     *  with reason `stale_epoch`, TWIN: web `EmergencyReviewRequired("stale_epoch")`):
     *  a server that kept an older epoch's wrapped key cannot have fresh data sealed under it. An
     *  accepted epoch is remembered. TWIN: iOS `refreshEmergencySnapshot`. */
    suspend fun refreshEmergencySnapshot(
        api: ApiService,
        familyId: String,
        grantId: String,
        userId: String? = null,
        context: android.content.Context? = null,
    ) {
        val prepared = api.prepareEmergencySnapshot(familyId, grantId)
        // The grant and epoch are bound by the emergency key's AAD (it fails to unwrap otherwise).
        checkPreparedTargets(prepared, PreparedExpectation.Emergency(grantId))
        val epoch = requireNotNull(prepared.epoch)
        if (userId != null) {
            if (epoch < EmergencyApprovalSeqs.rememberedEpoch(context, userId, grantId)) throw EmergencyReviewRequiredException(STALE_EPOCH)
            EmergencyApprovalSeqs.rememberEpoch(context, userId, grantId, epoch)
        }
        val wrapped = TnoCrypto.b64uDecode(requireNotNull(prepared.wrapped_key))
        val fk = VaultCustody.outwardFamilyKeys(familyId) ?: throw IllegalStateException("no family keys")
        val kEmergency = try {
            val dk = when (wrapped.firstOrNull()?.toInt()) {
                OutwardSeal.SLOT_PRIVATE -> fk.dkPrivate ?: throw IllegalStateException("no private key on this device")
                else -> fk.dkStandard
            }
            OutwardSeal.unwrapUnderFamilyKey(dk, wrapped, OutwardSeal.emergencyKeyAad(grantId, epoch)).second
        } finally {
            fk.zeroize()
        }
        try {
            val frame = reportFrame(prepared, null)
            val envelope = try {
                OutwardSeal.seal("emergency", prepared.blob_id, frame, kEmergency, null)
            } finally {
                TnoCrypto.zeroize(frame)
            }
            upload(api, familyId, "emergency", OutwardSeal.FLAG_LINK_KEY, prepared.blob_id, envelope)
        } finally {
            TnoCrypto.zeroize(kEmergency)
        }
        val done = api.activateEmergencySnapshot(familyId, grantId, EmergencySnapshotActivate(prepared.blob_id, epoch))
        if (!done.isSuccessful) throw retrofit2.HttpException(done)
    }

    /**
     * The contact's side of a release: unwrap both shares with this family's vault
     * seed, derive K_emergency and build the page URL with it in the fragment. Null when the
     * release carries no snapshot (the owner never prepared one) or this device holds no seed.
     * [ownerFamilyId] is the family that made the grant.
     */
    fun contactReleaseUrl(
        myFamilyId: String,
        ownerFamilyId: String,
        grantId: String,
        release: EmergencyReleaseOut,
        origin: String = webOrigin(),
    ): String? {
        val snapshot = release.snapshot ?: return null
        val epoch = release.epoch ?: return null
        val shareA = release.wrapped_share_a ?: return null
        val shareB = release.wrapped_share_b_release ?: return null
        // The owner family is part of K_emergency's derivation; it must be named, and be the
        // grant's own (TWIN: web `emergencyReleaseUrl`, iOS `releaseOwnerMatches`).
        if (release.owner_family_id == null || !release.owner_family_id.equals(ownerFamilyId, ignoreCase = true)) return null
        val keys = VaultCustody.outwardFamilyKeys(myFamilyId) ?: return null
        try {
            val seed = keys.vaultSeed ?: return null
            val kp = TnoCrypto.xwingKeygenDerand(seed)
            val k = try {
                OutwardSeal.contactEmergencyKey(
                    kp, ownerFamilyId, grantId, release.request_id, epoch,
                    TnoCrypto.b64uDecode(shareA), TnoCrypto.b64uDecode(shareB),
                )
            } finally {
                kp.zeroize()
            }
            return try {
                keyedUrl(snapshot.url, snapshot.token, OutwardSeal.LANDING_REPORT, k, origin)
            } catch (_: PreparedMismatchException) {
                null
            } finally {
                TnoCrypto.zeroize(k)
            }
        } finally {
            keys.zeroize()
        }
    }

    /** Who owns a grant's keys: the signed-in login (Share B's frame names it). */
    class GrantOwner(val userId: String, val email: String)

    /**
     * What emergency keys may be made against. Keys are made only for settings a
     * person approved on a device: the server could otherwise name its own key as the contact's,
     * or a shorter delay, and later join both shares.
     */
    sealed interface EmergencyApprovalSource {
        /** A person just saved these settings in the grant form: the grant the server returned
         *  must carry exactly them, and they become the new approval. [shownContactKeySha256] is
         *  the hex SHA-256 of the contact key whose safety code the form showed:
         *  keys are made for that key only, never for one fetched afresh that differs. */
        data class Submitted(
            val memberId: String,
            val connectionId: String,
            val delayHours: Int,
            val includePrivate: Boolean,
            val shownContactKeySha256: String,
        ) : EmergencyApprovalSource

        /** The automatic pass (foreground, reminder worker): the grant's stored approval must
         *  open under this device's family key and match the grant and contact key as they are. */
        data object Stored : EmergencyApprovalSource
    }

    /** The settings or contact key do not match what a person approved: no keys were made, the
     *  grant stays `rekey_required`. A form shows `EMERGENCY_SETTINGS_MISMATCH`. */
    class EmergencySettingsMismatchException : SecurityException()

    /** The automatic path refused before making anything; [reason] names why (web
     *  `EmergencyApprovalMismatch`): [STALE_EPOCH] for a snapshot prepare at an epoch older than
     *  this device remembers. */
    class EmergencyReviewRequiredException(val reason: String) : SecurityException("emergency approval refused: $reason")

    const val STALE_EPOCH = "stale_epoch"

    /** This family's own safety code, from the vault public key this device holds (never a key
     *  the server names); null when the keys are not held here. */
    fun ownSafetyCode(familyId: String): String? {
        val keys = VaultCustody.outwardFamilyKeys(familyId) ?: return null
        try {
            val seed = keys.vaultSeed ?: return null
            val kp = TnoCrypto.xwingKeygenDerand(seed)
            return try {
                OutwardSeal.safetyCode(familyId, kp.publicKey)
            } finally {
                kp.zeroize()
            }
        } finally {
            keys.zeroize()
        }
    }

    /** A contact family's safety code from a fetched key answer, only when that answer names the
     *  connection's other family as this device knows it ([knownContactFamilyId]). */
    fun contactSafetyCode(contact: EmergencyContactKeyOut, knownContactFamilyId: String): String? {
        if (!contact.family_id.equals(knownContactFamilyId, ignoreCase = true)) return null
        val pub = runCatching { TnoCrypto.b64uDecode(contact.pub_vault) }.getOrNull() ?: return null
        if (pub.size != TnoCrypto.XWING_PK_LEN) return null
        return OutwardSeal.safetyCode(contact.family_id, pub)
    }

    /** The grant's stored approval opened under this device's family key; null when there is
     *  none, it does not open here, or it is not a v1 approval. */
    fun openStoredApproval(familyId: String, grant: BreakGlassGrantOut): OutwardSeal.EmergencyApproval? {
        val sealed = grant.sealed_approval?.let { runCatching { TnoCrypto.b64uDecode(it) }.getOrNull() } ?: return null
        val fk = VaultCustody.outwardFamilyKeys(familyId) ?: return null
        return try {
            OutwardSeal.openEmergencyApproval(sealed, familyId, grant.id) { slot ->
                when (slot) {
                    OutwardSeal.SLOT_STANDARD -> fk.dkStandard
                    OutwardSeal.SLOT_PRIVATE -> fk.dkPrivate
                    else -> null
                }
            }
        } finally {
            fk.zeroize()
        }
    }

    /**
     * Whether a grant's row asks for its owner's Review (`EMERGENCY_REVIEW_REQUIRED`): it needs
     * keys and the automatic pass would refuse — no stored approval that opens here, one older
     * than this device has seen ([remembered]), or one that does not match the grant as it stands
     * and the contact key ([contact], when read). A grant whose approval still matches waits for
     * the automatic pass instead. TWIN: iOS `OutwardShares.needsReview`.
     */
    fun needsReview(
        grant: BreakGlassGrantOut,
        familyId: String,
        contact: EmergencyContactKeyOut?,
        knownContactFamilyId: String,
        remembered: Int = 0,
    ): Boolean {
        if (!grant.rekey_required) return false
        val approval = openStoredApproval(familyId, grant) ?: return true
        val asGranted = OutwardSeal.GrantSettings(grant.id, grant.connection_id, grant.member_id, grant.delay_hours, grant.include_private)
        val pub = contact?.let { runCatching { TnoCrypto.b64uDecode(it.pub_vault) }.getOrNull() }
        if (contact == null || pub == null) {
            return approval.seq < remembered ||
                !approval.grantId.equals(grant.id, ignoreCase = true) ||
                !approval.connectionId.equals(grant.connection_id, ignoreCase = true) ||
                !approval.memberId.equals(grant.member_id, ignoreCase = true) ||
                approval.delayHours != grant.delay_hours || approval.includePrivate != grant.include_private ||
                !approval.contactFamilyId.equals(knownContactFamilyId, ignoreCase = true)
        }
        return !OutwardSeal.checkEmergencyApproval(
            familyId, knownContactFamilyId, contact.family_id, pub, asGranted, approval, minSeq = remembered,
        )
    }

    /**
     * New emergency keys for a grant: the next epoch, bound to
     * THIS grant's id and sent with the grant update (a new grant is created with none). Nothing
     * is made unless [approval] holds ([OutwardSeal.checkEmergencyApproval]): the contact key
     * answer names [knownContactFamilyId] (the connection's other family as this device knows it,
     * never this family) and the grant's settings are the ones a person approved — just submitted,
     * or sealed earlier on a device. Otherwise [EmergencySettingsMismatchException] and no keys.
     * Share A is wrapped to the contact family's vault key, Share B to the server's recovery key
     * once it is checked against this device's pin ([pinOrigin]), and K_emergency and the sealed
     * approval under the family key (the private one for a private grant). Every secret is wiped
     * here; the snapshot is sealed later by [refreshEmergencySnapshot]. TWIN: web `outwardFlows.ts`
     * rekeyEmergencyGrant.
     *
     * A human save makes keys only for the contact key the form showed
     * ([EmergencyApprovalSource.Submitted.shownContactKeySha256]) and seals `seq` = one more than
     * the stored approval's (when it opens) and this device's remembered seq for the grant
     * ([EmergencyApprovalSeqs], under [owner]'s id). The automatic pass refuses a stored approval
     * older than the remembered seq, sends it on verbatim otherwise, and remembers it.
     */
    suspend fun rekeyEmergencyGrant(
        api: ApiService,
        familyId: String,
        current: BreakGlassGrantOut,
        owner: GrantOwner,
        pinOrigin: String,
        knownContactFamilyId: String?,
        approval: EmergencyApprovalSource,
        context: android.content.Context? = null,
        settings: BreakGlassGrantUpdate? = null,
        stepUp: String? = null,
    ): BreakGlassGrantOut {
        // An edit that changes the delay or private scope must carry its new keys in the same
        // update (the server refuses the change without them), so the keys are made for the
        // settings as they will be.
        val grant = if (settings == null) current else current.copy(
            delay_hours = settings.delay_hours ?: current.delay_hours,
            include_private = settings.include_private ?: current.include_private,
        )
        val contact = api.emergencyContactKey(familyId, grant.connection_id)
        val contactPub = runCatching { TnoCrypto.b64uDecode(contact.pub_vault) }.getOrNull()
        if (contactPub == null || contactPub.size != TnoCrypto.XWING_PK_LEN) throw EmergencySettingsMismatchException()
        val contactSha = OutwardSeal.contactKeySha256(contactPub)
        // The key shown is the key used: a different key than the form displayed makes nothing.
        if (approval is EmergencyApprovalSource.Submitted && !approval.shownContactKeySha256.equals(contactSha, ignoreCase = true)) {
            throw EmergencySettingsMismatchException()
        }
        val asGranted = OutwardSeal.GrantSettings(grant.id, grant.connection_id, grant.member_id, grant.delay_hours, grant.include_private)
        val remembered = EmergencyApprovalSeqs.remembered(context, owner.userId, grant.id)
        val stored = withContext(Dispatchers.Default) { openStoredApproval(familyId, current) }
        val record = when (approval) {
            is EmergencyApprovalSource.Submitted -> {
                val seq = maxOf(stored?.seq ?: 0, remembered, 0).toLong() + 1
                if (seq > OutwardSeal.EmergencyApproval.MAX_APPROVAL_SEQ) throw EmergencySettingsMismatchException()
                OutwardSeal.EmergencyApproval(
                    seq.toInt(), grant.id, approval.connectionId, contact.family_id, contactSha,
                    approval.memberId, approval.delayHours, approval.includePrivate,
                )
            }
            EmergencyApprovalSource.Stored -> stored
        }
        val minSeq = if (approval is EmergencyApprovalSource.Stored) remembered else 0
        if (!OutwardSeal.checkEmergencyApproval(familyId, knownContactFamilyId, contact.family_id, contactPub, asGranted, record, minSeq)) {
            throw EmergencySettingsMismatchException()
        }
        val approved = requireNotNull(record)
        val pubRecovery = TnoCrypto.b64uDecode(api.vaultEpoch().pub_recovery ?: throw IllegalStateException("no recovery key"))
        VaultCustody.verifyRecoveryKeyAgainstPin(pinOrigin, pubRecovery, context)
        // Never below an epoch this device already keyed or accepted: a server reporting an older
        // `key_epoch` could otherwise hold two keys at one epoch and serve the old one.
        val epoch = maxOf(grant.key_epoch, EmergencyApprovalSeqs.rememberedEpoch(context, owner.userId, grant.id)) + 1
        val keys = withContext(Dispatchers.Default) {
            val fk = VaultCustody.outwardFamilyKeys(familyId) ?: throw IllegalStateException("This device can't unlock this family's keys right now.")
            val shareA = OutwardSeal.random(OutwardSeal.KEY_LEN)
            val shareB = OutwardSeal.random(OutwardSeal.KEY_LEN)
            var framedB: ByteArray? = null
            var k: ByteArray? = null
            try {
                k = OutwardSeal.emergencyKey(shareA, shareB, familyId, grant.id, epoch)
                val wrappedA = TnoCrypto.wrapKeyToXwing(contactPub, shareA, OutwardSeal.shareAAad(grant.id, epoch).toByteArray(Charsets.US_ASCII))
                framedB = OutwardSeal.shareBFrameV5(
                    grant.id, owner.userId, TnoCrypto.recoveryContactHash(owner.email), grant.delay_hours * 3600, epoch, shareB,
                )
                val wrappedB = TnoCrypto.wrapKeyToXwing(pubRecovery, framedB, OutwardSeal.shareBAad(grant.id, epoch).toByteArray(Charsets.US_ASCII))
                val (dk, slot) = if (grant.include_private) {
                    (fk.dkPrivate ?: throw IllegalStateException("no private key on this device")) to OutwardSeal.SLOT_PRIVATE
                } else fk.dkStandard to OutwardSeal.SLOT_STANDARD
                val wrappedK = OutwardSeal.wrapUnderFamilyKey(dk, slot, k, OutwardSeal.emergencyKeyAad(grant.id, epoch))
                // The person's stored approval travels verbatim (it binds no epoch); a human save
                // seals its new one under the key that wraps K_emergency.
                val sealedApproval = if (approval is EmergencyApprovalSource.Stored) {
                    TnoCrypto.b64uDecode(requireNotNull(current.sealed_approval))
                } else OutwardSeal.sealEmergencyApproval(dk, slot, familyId, approved)
                EmergencyKeys(
                    epoch, TnoCrypto.b64uEncode(wrappedA), TnoCrypto.b64uEncode(wrappedB), TnoCrypto.b64uEncode(wrappedK),
                    TnoCrypto.b64uEncode(sealedApproval),
                )
            } finally {
                TnoCrypto.zeroize(shareA); TnoCrypto.zeroize(shareB); TnoCrypto.zeroize(framedB); TnoCrypto.zeroize(k)
                fk.zeroize()
            }
        }
        val saved = api.updateBreakGlassGrant(
            familyId, grant.id, settings?.copy(emergency_keys = keys) ?: BreakGlassGrantUpdate(emergency_keys = keys), stepUp,
        )
        // Sealed (or accepted) and saved: from now on this device refuses an older approval or an
        // older key epoch for the grant. Remembered only after the save, so a failed save never
        // leaves the stored approval below the remembered seq (TWIN: web `rekeyEmergencyGrant`).
        EmergencyApprovalSeqs.remember(context, owner.userId, grant.id, approved.seq)
        EmergencyApprovalSeqs.rememberEpoch(context, owner.userId, grant.id, epoch)
        // A human save: the grant the server answers with must be the one the person submitted.
        // Its keys already bind the submitted delay (Share B's frame) and private scope (the
        // wrap's slot), and the sealed approval names them, so a server that saved other
        // settings holds keys the automatic pass will never renew; the form says so.
        if (approval is EmergencyApprovalSource.Submitted &&
            !OutwardSeal.checkEmergencyApproval(
                familyId, knownContactFamilyId, contact.family_id, contactPub,
                OutwardSeal.GrantSettings(saved.id, saved.connection_id, saved.member_id, saved.delay_hours, saved.include_private),
                approved,
            )
        ) throw EmergencySettingsMismatchException()
        return saved
    }

    // --- pending work -------------------------------------------------------------

    /**
     * Work through `/outward/pending` one item at a time: prepare each listed schedule run and
     * refresh each listed emergency snapshot. Declares `private_keys` when this device holds the
     * family's private key, so grants that include private items are listed too; their prepare
     * answers the typed 428 and is sent again with that key. A `rekey_required`
     * grant gets its next key epoch first when [owner] is known, and only against the approval a
     * person sealed for it ([rekeyEmergencyGrant] with [EmergencyApprovalSource.Stored], the
     * contact family taken from this family's accepted connections); any mismatch makes no keys
     * and leaves the grant for its owner's Review. A `rekey_required` schedule waits for its
     * owner's "New password". Returns how many items were
     * done; one item's failure does not stop the rest, and nothing is queued.
     */
    suspend fun processPending(
        api: ApiService,
        familyId: String,
        owner: GrantOwner? = null,
        pinOrigin: String? = null,
        context: android.content.Context? = null,
    ): Int {
        if (!sealsOnDevice(familyId)) return 0
        val keys = VaultCustody.outwardFamilyKeys(familyId)
        val privateKeys = keys?.dkPrivate != null
        keys?.zeroize()
        val pending = api.outwardPending(familyId, privateKeys)
        var done = 0
        for (s in pending.schedules) {
            if (s.reason == "rekey_required") continue
            if (attempt { prepareScheduleRun(api, familyId, s.schedule_id) }) done++
        }
        var grants: List<BreakGlassGrantOut>? = null
        var connections: List<ConnectionOut>? = null
        for (e in pending.emergency) {
            if (e.reason == "rekey_required") {
                if (owner == null || pinOrigin == null) continue
                val ok = attempt {
                    val all = grants ?: api.breakGlassGrants(familyId).also { grants = it }
                    val grant = all.firstOrNull { it.id.equals(e.grant_id, ignoreCase = true) } ?: throw NoSuchElementException()
                    val known = (connections ?: api.connections(familyId).also { connections = it })
                        .firstOrNull { it.id.equals(grant.connection_id, ignoreCase = true) && it.status == "accepted" }
                        ?.other_family_id
                    rekeyEmergencyGrant(api, familyId, grant, owner, pinOrigin, known, EmergencyApprovalSource.Stored, context)
                }
                if (!ok) continue
            }
            if (attempt { refreshEmergencySnapshot(api, familyId, e.grant_id, owner?.userId, context) }) done++
        }
        return done
    }

    private suspend fun attempt(block: suspend () -> Unit): Boolean = try {
        block(); true
    } catch (e: kotlinx.coroutines.CancellationException) {
        throw e
    } catch (_: Exception) {
        // Another device may hold the lease, the item may have gone; the next trigger retries.
        false
    }
}

package com.dossiermd.ui

import android.content.Context
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import java.nio.ByteBuffer

/** What the server answers while this device seals and activates one document link (ADR-0061). */
internal object SealedShareFixture {
    const val LINK_ID = "3f0b7c1e-5a52-4c0e-9f43-0d6f6a1b2c01"
    const val BLOB_ID = "3f0b7c1e-5a52-4c0e-9f43-0d6f6a1b2c02"
}

/** Stub the whole sealed document link flow for [documentId]: prepare, file bytes, upload, activate. */
internal fun FakeApi.sealsDocumentLink(familyBase: String, documentId: String, memberId: String, token: String) = apply {
    onMethod("$familyBase/documents/$documentId/share-links/prepare", "POST",
        """{"purpose":"document","member_id":"$memberId","link_id":"${SealedShareFixture.LINK_ID}","blob_id":"${SealedShareFixture.BLOB_ID}",
            "blob_ids":["${SealedShareFixture.BLOB_ID}"],"document_ids":["$documentId"],
            "as_of":"2026-09-08T10:00:00Z","expires_at":"2026-09-15T10:00:00Z"}""")
    onBytes("$familyBase/documents/$documentId/content", "fixture file".toByteArray())
    onMethod("$familyBase/outward-blobs/${SealedShareFixture.BLOB_ID}", "PUT", "", statusCode = 204)
    onMethod("$familyBase/share-links/${SealedShareFixture.LINK_ID}/activate", "POST",
        """{"link_id":"${SealedShareFixture.LINK_ID}","token":"$token","as_of":"2026-09-08T10:00:00Z","expires_at":"2026-09-15T10:00:00Z"}""")
}

/** Unlock one family's keys on this device, under a pinned test server key. */
internal fun storeTestFamilyKeys(
    context: Context,
    familyId: String,
    dkStandard: ByteArray = ByteArray(32) { 0x11 },
    dkPrivate: ByteArray? = null,
    vaultSeed: ByteArray = ByteArray(32) { 0x33 },
    recoveryPublicKey: ByteArray = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x44 }).publicKey,
) {
    val nowSec = System.currentTimeMillis() / 1000L
    val issuerSeed = ByteArray(32) { (it + 11).toByte() }
    val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
    val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 22).toByte() }).publicKey
    val kid = "epout00000000001"
    val msg = TnoCrypto.concat(
        "dm-grant-epoch-v1|".toByteArray(Charsets.US_ASCII), kid.toByteArray(Charsets.US_ASCII),
        ByteBuffer.allocate(8).putLong(nowSec - 60).array(), ByteBuffer.allocate(8).putLong(nowSec + 3600).array(), epochPk,
    )
    val epoch = TnoCrypto.SignedGrantEpochWire(kid, nowSec - 60, nowSec + 3600, TnoCrypto.b64uEncode(epochPk),
        TnoCrypto.b64uEncode(issuerPub), TnoCrypto.b64uEncode(TnoCrypto.ed25519Sign(issuerSeed, msg)))
    VaultCustody.confirmServerKeyPin("https://outward.example.test", TnoCrypto.b64uEncode(issuerPub),
        TnoCrypto.b64uEncode(recoveryPublicKey), context)
    VaultCustody.storeBundles(listOf(TnoCrypto.VaultKeyBundle(familyId, 1, dkStandard.copyOf(), dkPrivate?.copyOf(), vaultSeed.copyOf(), null)), epoch, context)
}

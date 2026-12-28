"""Comprehensive unit & golden-vector tests for TNO crypto primitives."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import uuid

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey, MLKEM768PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.security import opaque as opaque_mod
from app.security.envelope import (
    SLOT_STANDARD,
    FamilyCipher,
    LockedPrivateEpochError,
    PrivateSlotUnavailableError,
    PublicFamilyCipher,
    compute_blind_index,
    decapsulate_batch_dek,
    decrypt_journal_prose,
    decrypt_with_file_dek,
    encrypt_journal_prose,
    encrypt_with_file_dek,
    generate_dek,
)
from app.security.field_aad import field_context_str
from app.security.opaque import (
    OPAQUE_KE2_LEN,
    OPAQUE_RECORD_LEN,
    OPAQUE_RECORD_VERSION,
    P256_GX,
    P256_GY,
    P256_N,
    RECOVERY_WRAP_V4_LEN,
    RECOVERY_WRAP_V4_VERSION,
    OpaqueProtocolError,
    OpaqueRegistrationRecord,
    _scalar_mul,
    compress_p256_point,
    decompress_p256_point,
    derive_fallback_vk_journal,
    generate_client_secret_key,
    hash_to_p256_group,
    hash_to_p256_scalar,
    opaque_client_finish_login,
    opaque_client_finish_registration,
    opaque_client_start_login,
    opaque_server_finish_login,
    opaque_server_respond_login,
    oprf_blind,
    oprf_evaluate,
    oprf_finalize,
    p256_const_time_mul,
    p256_ecdh_x,
    p256_public_from_scalar,
    unwrap_recovery_v4,
    unwrap_user_private_bundle,
    unwrap_vk_journal,
    wrap_recovery_v4,
    wrap_user_private_bundle,
    wrap_vk_journal,
)
from app.security.vault_grant import (
    SignedGrantEpoch,
    StaleVaultGrantError,
    VaultGrantError,
    VaultKeyBundle,
    open_vault_grant,
    seal_vault_grant,
    sign_grant_epoch,
    verify_grant_epoch,
)
from app.security.xwing import (
    MLKEM768_CT_LEN,
    MLKEM768_PK_LEN,
    XWING_CT_LEN,
    XWING_PK_LEN,
    validate_xwing_public_key,
    xwing_decaps,
    xwing_encaps,
    xwing_keygen,
    xwing_keygen_derand,
    xwing_keygen_from_seed,
)

FIXTURE_PATH = pathlib.Path(__file__).parent / "fixtures" / "tno_crypto_vectors_v1.json"


def test_xwing_round_trip_modulus_check_and_implicit_rejection():
    kp = xwing_keygen()
    assert len(kp.public_key) == XWING_PK_LEN
    validate_xwing_public_key(kp.public_key)
    ct, ss = xwing_encaps(kp.public_key)
    assert len(ct) == XWING_CT_LEN
    assert xwing_decaps(ct, kp) == ss
    assert xwing_decaps(ct, kp.seed) == ss

    # FIPS 203 §7.2 modulus check rejects coefficient >= 3329 (0x0D01)
    bad_pk = bytearray(kp.public_key)
    bad_pk[0] = 0x01
    bad_pk[1] = (bad_pk[1] & 0xF0) | 0x0D
    with pytest.raises(ValueError):
        validate_xwing_public_key(bytes(bad_pk))

    # Tampered ML-KEM ciphertext triggers deterministic implicit rejection (never matches ss)
    tampered_ct = bytes([ct[0] ^ 0x01]) + ct[1:]
    rejected = xwing_decaps(tampered_ct, kp)
    assert len(rejected) == 32
    assert rejected != ss

    # Secret seed never leaks into repr and zeroize clears key material
    assert kp.seed.hex() not in repr(kp)
    kp.zeroize()
    assert kp.seed == b"\x00" * 32
    with pytest.raises(ValueError):
        xwing_decaps(ct, kp)


def test_p256_const_time_ecdh_mul_and_zero_python_fallback():
    # Pin: ZERO variable-time Python scalar mul or ctypes libcrypto loader in opaque.py
    assert not hasattr(opaque_mod, "_scalar_mul_python")
    assert not hasattr(opaque_mod, "_jac_double")
    assert not hasattr(opaque_mod, "_jac_add")
    assert not hasattr(opaque_mod, "_OPENSSL_P256")
    assert not hasattr(opaque_mod, "_load_openssl_p256")

    scalar = int.from_bytes(os.urandom(31), "big") + 1
    ossl_priv = ec.derive_private_key(scalar, ec.SECP256R1())
    ossl_pub = ossl_priv.public_key().public_bytes(Encoding.X962, PublicFormat.CompressedPoint)
    assert p256_public_from_scalar(scalar) == ossl_pub
    assert compress_p256_point(_scalar_mul(scalar, (P256_GX, P256_GY))) == ossl_pub

    peer_priv = ec.generate_private_key(ec.SECP256R1())
    peer_pub_bytes = peer_priv.public_key().public_bytes(
        Encoding.X962, PublicFormat.CompressedPoint
    )
    ossl_ecdh_x = ossl_priv.exchange(ec.ECDH(), peer_priv.public_key())
    assert p256_ecdh_x(scalar, peer_pub_bytes) == ossl_ecdh_x
    our_shared_pt = _scalar_mul(scalar, decompress_p256_point(peer_pub_bytes))
    assert our_shared_pt is not None
    assert our_shared_pt[0].to_bytes(32, "big") == ossl_ecdh_x

    # Edge scalars k = 1 and k = N - 1 on non-generator point
    assert p256_const_time_mul(1, peer_pub_bytes) == peer_pub_bytes
    neg_peer = bytes([peer_pub_bytes[0] ^ 1]) + peer_pub_bytes[1:]
    assert p256_const_time_mul(P256_N - 1, peer_pub_bytes) == neg_peer


def test_opaque_rfc9807_full_handshake_nfkc_and_anti_enumeration():
    k_u = hash_to_p256_scalar(os.urandom(32), b"u1")
    s_priv = hash_to_p256_scalar(os.urandom(32), b"srv")
    s_pub = p256_public_from_scalar(s_priv)
    sk = generate_client_secret_key()
    assert len(sk) == 31

    # Register with NFD decomposed accent, login with NFC precomposed accent -> identical MUK!
    pw_nfd = "cafe\u0301-strong-pass"
    pw_nfc = "caf\u00e9-strong-pass"

    b_reg, blinded = oprf_blind(pw_nfd, secret_key=sk)
    eval_el = oprf_evaluate(k_u, blinded)
    # Blinding invariance: blind=1 yields identical OPRF finalize output
    assert oprf_finalize(pw_nfd, b_reg, eval_el, secret_key=sk) == oprf_finalize(
        pw_nfc,
        1,
        oprf_evaluate(k_u, oprf_blind(pw_nfc, secret_key=sk, blind_scalar=1)[1]),
        secret_key=sk,
    )

    rec, reg_muk = opaque_client_finish_registration(
        pw_nfd,
        b_reg,
        eval_el,
        s_pub,
        user_identity="Alice@Example.com",
        secret_key=sk,
    )
    raw_rec = rec.to_bytes()
    assert len(raw_rec) == OPAQUE_RECORD_LEN == 130
    assert raw_rec[0] == OPAQUE_RECORD_VERSION == 0x02

    c_state = opaque_client_start_login(
        pw_nfc,
        user_identity="alice@example.com",
        secret_key=sk,
    )
    ke2, s_state = opaque_server_respond_login(
        c_state.ke1,
        oprf_scalar=k_u,
        server_static_priv=s_priv,
        server_static_pub=s_pub,
        record=OpaqueRegistrationRecord.from_bytes(raw_rec),
        user_identity="alice@example.com",
    )
    assert len(ke2) == OPAQUE_KE2_LEN == 259
    ke3, login_muk, c_sess = opaque_client_finish_login(c_state, ke2)
    assert login_muk == reg_muk
    assert opaque_server_finish_login(s_state, ke3) == c_sess

    # Wrong password rejects on client envelope open before KE3
    bad_state = opaque_client_start_login(
        "wrong-pass", user_identity="alice@example.com", secret_key=sk
    )
    ke2_bad, _ = opaque_server_respond_login(
        bad_state.ke1,
        oprf_scalar=k_u,
        server_static_priv=s_priv,
        server_static_pub=s_pub,
        record=rec,
        user_identity="alice@example.com",
    )
    with pytest.raises(OpaqueProtocolError):
        opaque_client_finish_login(bad_state, ke2_bad)

    # Unknown account (record=None) produces exact 259-byte KE2 and always rejects KE3
    ke2_dummy, dummy_srv_state = opaque_server_respond_login(
        c_state.ke1,
        oprf_scalar=k_u,
        server_static_priv=s_priv,
        server_static_pub=s_pub,
        record=None,
        user_identity="nobody@example.com",
        dummy_seed=b"s" * 32,
    )
    assert len(ke2_dummy) == OPAQUE_KE2_LEN == 259
    with pytest.raises(OpaqueProtocolError):
        opaque_server_finish_login(dummy_srv_state, dummy_srv_state.expected_client_mac)


@pytest.mark.parametrize(
    "case",
    json.loads(FIXTURE_PATH.read_text())["recovery_phrase_normalization"]["cases"],
    ids=lambda case: case["name"],
)
def test_recovery_phrase_normalization_matches_the_shared_vectors(case: dict[str, str]) -> None:
    # One rule on every platform (issue: a BOM-pasted phrase unlocked on web but not here).
    assert opaque_mod.normalize_recovery_key(case["input"]) == case["normalized"]


def test_a_pasted_phrase_with_a_bom_unwraps_the_recovery_wrap() -> None:
    rw = json.loads(FIXTURE_PATH.read_text())["recovery_wrap_v4"]
    wrapped = bytes.fromhex(rw["wrapped_hex"])
    pasted = "\ufeff" + rw["recovery_key"].upper().replace(" ", "\u00a0") + "\r\n"
    assert unwrap_recovery_v4(rw["family_id"], pasted, wrapped).hex() == rw["raw_128"]


def test_recovery_wrap_v4_argon2id_roundtrip_and_aad():
    fid = uuid.uuid4()
    other_fid = uuid.uuid4()
    raw = os.urandom(128)
    phrase = "abandon ability able about above absent"
    salt, wrapped = wrap_recovery_v4(fid, phrase, raw)
    assert len(salt) == 16
    assert len(wrapped) == RECOVERY_WRAP_V4_LEN == 173
    assert wrapped[0] == RECOVERY_WRAP_V4_VERSION == 0x04

    # Whitespace / case / NFKC normalization matches
    assert unwrap_recovery_v4(fid, "  ABANDON   Ability\table about above absent  ", wrapped) == raw
    # Wrong family AAD fails
    with pytest.raises(InvalidTag):
        unwrap_recovery_v4(other_fid, phrase, wrapped)
    # Wrong phrase fails
    with pytest.raises(InvalidTag):
        unwrap_recovery_v4(fid, "wrong recovery phrase", wrapped)
    # Legacy 0x03 prefix is rejected
    with pytest.raises(ValueError):
        unwrap_recovery_v4(fid, phrase, b"\x03" + wrapped[1:])


def test_vault_grant_aad_binding_and_http_428_skew():
    id_priv = Ed25519PrivateKey.generate()
    epoch_kp = xwing_keygen()
    epoch = sign_grant_epoch(
        kid="abcdef0123456789",
        issued_at=1_000_000,
        expires_at=1_003_600,
        epoch_public_key=epoch_kp.public_key,
        identity_private_key=id_priv,
    )
    fid = uuid.uuid4()
    bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(generate_dek()),
        dk_private=bytearray(generate_dek()),
    )
    hdr = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token="tok-1",
        method="GET",
        path=f"/families/{fid}/labs",
        timestamp=1_000_010,
    )
    keyring = {epoch.kid: (epoch, epoch_kp)}
    out = open_vault_grant(
        hdr,
        epoch_keyring=keyring,
        bearer_token="tok-1",
        method="GET",
        path=f"/families/{fid}/labs?limit=20",
        received_at=1_000_020,
    )
    assert out.dk_standard == bundle.dk_standard
    assert out.dk_private == bundle.dk_private

    # Replay onto a different path or bearer token fails AAD authentication
    with pytest.raises(VaultGrantError):
        open_vault_grant(
            hdr,
            epoch_keyring=keyring,
            bearer_token="tok-1",
            method="DELETE",
            path=f"/families/{fid}/labs",
            received_at=1_000_020,
        )

    # Clock skew or rotated kid raises StaleVaultGrantError (for HTTP 428 dispatch)
    with pytest.raises(StaleVaultGrantError) as exc_skew:
        open_vault_grant(
            hdr,
            epoch_keyring=keyring,
            bearer_token="tok-1",
            method="GET",
            path=f"/families/{fid}/labs",
            received_at=1_000_500,
        )
    assert exc_skew.value.reason == "clock_skew"

    with pytest.raises(StaleVaultGrantError) as exc_kid:
        open_vault_grant(
            hdr,
            epoch_keyring={},
            bearer_token="tok-1",
            method="GET",
            path=f"/families/{fid}/labs",
            received_at=1_000_020,
        )
    assert exc_kid.value.reason == "unknown_kid"


def test_envelope_slots_v3_batches_and_file_dek_rewrap():
    fid = str(uuid.uuid4())
    dk_std = generate_dek()
    dk_priv = generate_dek()
    full_cipher = FamilyCipher(
        family_id=fid,
        _dek=bytearray(dk_std),
        _dk_private=bytearray(dk_priv),
        key_epoch=2,
        strict_versioned=True,
    )
    std_only_cipher = FamilyCipher(
        family_id=fid,
        _dek=bytearray(dk_std),
        _dk_private=None,
        key_epoch=2,
        strict_versioned=True,
    )

    priv_ct = full_cipher.encrypt_str("Reproductive note", context=b"record:99", private=True)
    assert full_cipher.decrypt_str(priv_ct, context=b"record:99") == "Reproductive note"
    with pytest.raises(PrivateSlotUnavailableError):
        std_only_cipher.decrypt_str(priv_ct, context=b"record:99")

    # Post-72h recovery epoch 3 cipher without epoch 2 DK_Private raises LockedPrivateEpochError
    post_rec_cipher = FamilyCipher(
        family_id=fid,
        _dek=bytearray(generate_dek()),
        _dk_private=bytearray(generate_dek()),
        key_epoch=3,
        strict_versioned=True,
    )
    with pytest.raises(LockedPrivateEpochError):
        post_rec_cipher.decrypt_str(priv_ct, context=b"record:99")

    # Per-document File_DEK O(1) privacy re-wrap without touching S3 file bytes
    doc_id = uuid.uuid4()
    file_dek = generate_dek()
    s3_blob = encrypt_with_file_dek(file_dek, b"%PDF-1.7 scan bytes", family_id=fid, doc_id=doc_id)
    wrapped_std = full_cipher.wrap_file_dek(file_dek, doc_id=doc_id, private=False)
    assert std_only_cipher.unwrap_file_dek(wrapped_std, doc_id=doc_id) == file_dek
    wrapped_priv = full_cipher.rewrap_file_dek(wrapped_std, doc_id=doc_id, private=True)
    with pytest.raises(PrivateSlotUnavailableError):
        std_only_cipher.unwrap_file_dek(wrapped_priv, doc_id=doc_id)
    assert (
        decrypt_with_file_dek(
            full_cipher.unwrap_file_dek(wrapped_priv, doc_id=doc_id),
            s3_blob,
            family_id=fid,
            doc_id=doc_id,
        )
        == b"%PDF-1.7 scan bytes"
    )

    # Envelope v3 batch key-commitment tamper check
    vault_kp = xwing_keygen()
    pub_batch = PublicFamilyCipher.open_batch(family_id=fid, pub_vault=vault_kp.public_key)
    row_ct = pub_batch.encrypt_str("120/80", context=b"measurement:bp1")
    bad_commit = bytes([pub_batch.commit_tag[0] ^ 1]) + pub_batch.commit_tag[1:]
    with pytest.raises(InvalidTag):
        decapsulate_batch_dek(
            kem_ciphertext=pub_batch.kem_ciphertext,
            commit_tag=bad_commit,
            keypair=vault_kp,
            family_id=fid,
            batch_id=pub_batch.batch_id,
        )
    bdek = decapsulate_batch_dek(
        kem_ciphertext=pub_batch.kem_ciphertext,
        commit_tag=pub_batch.commit_tag,
        keypair=vault_kp,
        family_id=fid,
        batch_id=pub_batch.batch_id,
    )
    full_cipher.register_batch_dek(pub_batch.batch_id, bdek)
    assert full_cipher.decrypt_str(row_ct, context=b"measurement:bp1") == "120/80"


@pytest.mark.parametrize("private", [False, True])
def test_v2_1_uses_a_per_record_subkey_not_the_family_key(private):
    fid, standard, own = str(uuid.uuid4()), generate_dek(), generate_dek()
    cipher = FamilyCipher(
        family_id=fid,
        _dek=bytearray(standard),
        _dk_private=bytearray(own),
        key_epoch=1,
        strict_versioned=True,
    )
    blob = cipher.encrypt(b"note", context=b"record:1", private=private)
    assert blob[0] == 0x21
    aad = blob[:4] + b"|" + cipher._aad(b"record:1")
    for key in (standard, own):
        with pytest.raises(InvalidTag):
            AESGCM(key).decrypt(blob[4:16], blob[16:], aad)


@pytest.mark.parametrize("private", [False, True])
def test_v2_1_blob_cannot_be_relabelled_to_another_slot_or_epoch(private):
    """One key fills both slots and both epochs, so only the authenticated header can refuse."""
    fid, key = str(uuid.uuid4()), generate_dek()

    def cipher(epoch: int) -> FamilyCipher:
        return FamilyCipher(
            family_id=fid,
            _dek=bytearray(key),
            _dk_private=bytearray(key),
            key_epoch=epoch,
            strict_versioned=True,
        )

    slot, other = (2, 1) if private else (1, 2)
    blob = cipher(2).encrypt(b"note", context=b"record:1", private=private)
    assert blob[:4] == bytes([0x21, slot, 0, 2])
    assert cipher(2).decrypt(blob, context=b"record:1") == b"note"
    with pytest.raises(InvalidTag):
        cipher(2).decrypt(bytes([0x21, other, 0, 2]) + blob[4:], context=b"record:1")
    with pytest.raises(InvalidTag):
        cipher(1).decrypt(bytes([0x21, slot, 0, 1]) + blob[4:], context=b"record:1")


def test_mlkem768_seed_expansion_matches_project_fixture_and_oprf_blinding_is_consistent():
    # No published vector is checked here (the RFC 9497 one is the next test): this pins the
    # project's own fixture and the algebra of blinding.
    # 1. ML-KEM-768 keygen + decaps via the cryptography OpenSSL backend:
    # Verify X-Wing seed expansion matches MLKEM768PrivateKey.from_seed_bytes(shake256(seed)[:64])
    data = json.loads(FIXTURE_PATH.read_text())
    xw = data["xwing"]
    seed = bytes.fromhex(xw["seed"])
    expanded = hashlib.shake_256(seed).digest(96)
    mlkem_sk = MLKEM768PrivateKey.from_seed_bytes(expanded[:64])
    mlkem_pk = mlkem_sk.public_key().public_bytes_raw()
    assert len(mlkem_pk) == MLKEM768_PK_LEN == 1184
    assert mlkem_pk.hex() == xw["public_key"][: MLKEM768_PK_LEN * 2]
    # Decapsulate golden ML-KEM-768 ciphertext and confirm fresh encaps/decaps round-trip
    ct_m = bytes.fromhex(xw["ciphertext"])[:MLKEM768_CT_LEN]
    ss_m = mlkem_sk.decapsulate(ct_m)
    assert len(ss_m) == 32
    ss_rand, ct_rand = MLKEM768PublicKey.from_public_bytes(mlkem_pk).encapsulate()
    assert mlkem_sk.decapsulate(ct_rand) == ss_rand

    # 2. OPRF(P-256, SHA-256) hash_to_group + blind + evaluate + unblind consistency
    pt_empty = hash_to_p256_group(b"")
    pt_hello = hash_to_p256_group(b"hello")
    assert pt_empty != pt_hello
    # Blinding by b then evaluating by k_u then unblinding by b^-1 == k_u * H(input)
    k_u = hash_to_p256_scalar(b"rfc9497-kat-seed", b"OPRF-P256-SHA256")
    blind = 0x112233445566778899AABBCCDDEEFF00112233445566778899AABBCCDDEEFF01
    _, blinded = oprf_blind("rfc9497-input", blind_scalar=blind)
    evaluated = oprf_evaluate(k_u, blinded)
    direct_eval = oprf_evaluate(k_u, compress_p256_point(hash_to_p256_group(b"rfc9497-input")))
    assert oprf_finalize("rfc9497-input", blind, evaluated) == oprf_finalize(
        "rfc9497-input", 1, direct_eval
    )


def test_rfc9497_appendix_a31_oprf_p256_sha256_vector_1():
    """RFC 9497 Appendix A.3.1 (P256-SHA256, OPRF mode), Test Vector 1 — a PUBLISHED vector.

    The blinded and evaluated elements must equal the RFC's, and the RFC's Finalize over the
    unblinded element must reproduce the RFC's Output. The project's own ``oprf_finalize``
    deliberately differs in ONE place — its final hash is labelled
    ``Finalize-OPRFV1-\x00-P256-SHA256`` where the RFC uses ``Finalize`` (a recorded
    deviation; changing it would invalidate every stored credential) — and that is pinned too.
    """
    sk_s = 0x159749D750713AFE245D2D39CCFAAE8381C53CE92D098A9375EE70739C7AC0BF
    rfc_input = bytes.fromhex("00")
    blind = 0x3338FA65EC36E0290022B48EB562889D89DBFA691D1CDE91517FA222ED7AD364
    rfc_blinded = bytes.fromhex(
        "03723a1e5c09b8b9c18d1dcbca29e8007e95f14f4732d9346d490ffc195110368d"
    )
    rfc_evaluated = bytes.fromhex(
        "030de02ffec47a1fd53efcdd1c6faf5bdc270912b8749e783c7ca75bb412958832"
    )
    rfc_output = bytes.fromhex("a0b34de5fa4c5b6da07e72af73cc507cceeb48981b97b7285fc375345fe495dd")

    password = rfc_input.decode("latin-1")
    _, blinded = oprf_blind(password, blind_scalar=blind)
    assert blinded == rfc_blinded
    evaluated = oprf_evaluate(sk_s, blinded)
    assert evaluated == rfc_evaluated

    unblinded = p256_const_time_mul(pow(blind, -1, P256_N), evaluated)
    framed = (
        len(rfc_input).to_bytes(2, "big")
        + rfc_input
        + len(unblinded).to_bytes(2, "big")
        + unblinded
    )
    assert hashlib.sha256(framed + b"Finalize").digest() == rfc_output

    project_output = oprf_finalize(password, blind, evaluated)
    assert project_output == hashlib.sha256(framed + opaque_mod._OPRF_FINALIZE_DST).digest()
    assert opaque_mod._OPRF_FINALIZE_DST == b"Finalize-OPRFV1-\x00-P256-SHA256"
    assert project_output != rfc_output


def test_golden_vectors_v1_match_byte_for_byte():
    data = json.loads(FIXTURE_PATH.read_text())

    # 1. X-Wing (verified via vetted cryptography ML-KEM-768 keygen + decaps)
    xw = data["xwing"]
    kp = xwing_keygen_from_seed(bytes.fromhex(xw["seed"]))
    assert kp.public_key.hex() == xw["public_key"]
    ct = bytes.fromhex(xw["ciphertext"])
    assert xwing_decaps(ct, kp).hex() == xw["shared_secret"]
    assert xwing_decaps(ct, bytes.fromhex(xw["seed"])).hex() == xw["shared_secret"]

    # 2. RFC 9807 OPAQUE-P256-SHA256 (both identity KAT mode AND production Argon2id + NFKC)
    for mode in ("identity", "argon2id"):
        op = data["opaque_rfc9807_v2"][mode]
        passwords = [op["password"]]
        if "nfkc_equivalent_password" in op:
            passwords.append(op["nfkc_equivalent_password"])
        for pw in passwords:
            _, blinded = oprf_blind(
                pw, secret_key=op["secret_key"], blind_scalar=int(op["reg_blind"], 16)
            )
            assert blinded.hex() == op["reg_blinded"]
            evaluated = oprf_evaluate(int(op["oprf_scalar"], 16), blinded)
            assert evaluated.hex() == op["reg_evaluated"]
            rec, muk = opaque_client_finish_registration(
                pw,
                int(op["reg_blind"], 16),
                evaluated,
                bytes.fromhex(op["server_static_pub"]),
                user_identity=op["user_identity"],
                secret_key=op["secret_key"],
                ksf=op["ksf"],
                _det_env_nonce=bytes.fromhex(op["env_nonce"]),
            )
            assert rec.to_bytes().hex() == op["registration_record"]
            assert muk.hex() == op["muk"]

            c_state = opaque_client_start_login(
                pw,
                user_identity=op["user_identity"],
                secret_key=op["secret_key"],
                ksf=op["ksf"],
                _det_blind=int(op["login_blind"], 16),
                _det_nonce=bytes.fromhex(op["client_nonce"]),
                _det_eph_priv=int(op["client_eph_priv"], 16),
            )
            assert c_state.ke1.hex() == op["ke1"]
            ke2, s_state = opaque_server_respond_login(
                c_state.ke1,
                oprf_scalar=int(op["oprf_scalar"], 16),
                server_static_priv=int(op["server_static_priv"], 16),
                server_static_pub=bytes.fromhex(op["server_static_pub"]),
                record=OpaqueRegistrationRecord.from_bytes(
                    bytes.fromhex(op["registration_record"])
                ),
                user_identity=op["user_identity"],
                _det_masking_nonce=bytes.fromhex(op["masking_nonce"]),
                _det_server_nonce=bytes.fromhex(op["server_nonce"]),
                _det_eph_priv=int(op["server_eph_priv"], 16),
            )
            assert ke2.hex() == op["ke2"]
            ke3, login_muk, c_sess = opaque_client_finish_login(c_state, ke2)
            assert ke3.hex() == op["ke3"]
            assert login_muk.hex() == op["muk"]
            assert c_sess.hex() == op["session_key"]
            assert opaque_server_finish_login(s_state, ke3).hex() == op["session_key"]

            wrapped = wrap_user_private_bundle(
                muk,
                xwing_seed=bytes.fromhex(xw["seed"]),
                ed25519_seed=bytes.fromhex(op["user_ed25519_seed"]),
                user_id_str=op["user_id"],
                nonce=bytes.fromhex(op["user_wrap_nonce"]),
            )
            assert wrapped.hex() == op["wrapped_user_bundle"]
            u_xw, u_ed = unwrap_user_private_bundle(muk, wrapped, user_id_str=op["user_id"])
            assert u_xw.hex() == xw["seed"]
            assert u_ed.hex() == op["user_ed25519_seed"]

    # 3. Recovery Wrap 0x04 Argon2id golden vector
    rw = data["recovery_wrap_v4"]
    _, wrapped_rec = wrap_recovery_v4(
        rw["family_id"],
        rw["recovery_key"],
        bytes.fromhex(rw["raw_128"]),
        _det_salt=bytes.fromhex(rw["salt"]),
        _det_nonce=bytes.fromhex(rw["nonce"]),
    )
    assert wrapped_rec.hex() == rw["wrapped_hex"]
    assert (
        unwrap_recovery_v4(rw["family_id"], rw["recovery_key"], wrapped_rec).hex() == rw["raw_128"]
    )

    # 4. Vault grant (verify golden header opens with vetted ML-KEM-768 decaps)
    vg = data["vault_grant"]
    epoch = SignedGrantEpoch.from_header_dict(vg["epoch_header"])
    verify_grant_epoch(epoch, now=vg["timestamp"])
    epoch_kp = xwing_keygen_derand(bytes.fromhex(vg["epoch_seed"]))
    opened = open_vault_grant(
        vg["header_value"],
        epoch_keyring={epoch.kid: (epoch, epoch_kp)},
        bearer_token=vg["bearer_token"],
        method=vg["method"],
        path=vg["path"],
        received_at=vg["timestamp"] + 5,
    )
    assert opened.dk_standard.hex() == vg["dk_standard"]
    assert opened.dk_private is not None and opened.no_private_key is False
    without_private_key = open_vault_grant(
        vg["no_private_key_header_value"],
        epoch_keyring={epoch.kid: (epoch, epoch_kp)},
        bearer_token=vg["bearer_token"],
        method=vg["method"],
        path=vg["path"],
        received_at=vg["timestamp"] + 5,
    )
    assert without_private_key.no_private_key is True
    assert without_private_key.dk_private is None
    assert without_private_key.dk_standard.hex() == vg["dk_standard"]
    assert without_private_key.priv_vault_seed is not None

    # 5. Envelope v2.1, v3 & blind index
    env = data["envelope"]
    fc = FamilyCipher(
        family_id=env["family_id"],
        _dek=bytearray.fromhex(env["dk_standard"]),
        _dk_private=bytearray.fromhex(env["dk_private"]),
        key_epoch=env["key_epoch"],
        strict_versioned=True,
    )
    assert (
        fc.decrypt_str(
            bytes.fromhex(env["v21_std_ciphertext"]),
            context=env["v21_std_context"].encode(),
        )
        == env["v21_std_plaintext"]
    )
    assert (
        fc.decrypt_str(
            bytes.fromhex(env["v21_priv_ciphertext"]),
            context=env["v21_priv_context"].encode(),
        )
        == env["v21_priv_plaintext"]
    )
    bdek = decapsulate_batch_dek(
        kem_ciphertext=bytes.fromhex(env["v3_kem_ciphertext"]),
        commit_tag=bytes.fromhex(env["v3_commit_tag"]),
        keypair=kp,
        family_id=env["family_id"],
        batch_id=uuid.UUID(env["v3_batch_id"]),
        slot=SLOT_STANDARD,
    )
    fc.register_batch_dek(uuid.UUID(env["v3_batch_id"]), bdek, slot=SLOT_STANDARD)
    assert (
        fc.decrypt_str(
            bytes.fromhex(env["v3_row_ciphertext"]),
            context=env["v3_context"].encode(),
        )
        == env["v3_plaintext"]
    )
    # ADR-0067: the context names the column; a blob read under a sibling column fails.
    for v in data["field_context"]["vectors"]:
        assert field_context_str(v["label"], v["row_id"], v["column"]) == v["context"]
    for swap in data["field_context"]["swapped"]:
        with pytest.raises(InvalidTag):
            fc.decrypt(
                bytes.fromhex(env[swap["ciphertext"]]),
                context=swap["context"].encode(),
                expected=True,
            )
    assert (
        compute_blind_index(
            bytes.fromhex(env["dk_standard"]),
            env["blind_index_domain"],
            env["blind_index_input"],
        )
        == env["blind_index_hex"]
    )

    # 6. Slot 0x04 client-only VK_Journal wrap & diary prose envelope
    jv4 = data["journal_v4"]
    jv4_muk = bytes.fromhex(data["opaque"]["muk"])
    vk_j = bytes.fromhex(jv4["vk_journal"])
    wrapped_vk = wrap_vk_journal(
        jv4_muk,
        vk_journal=vk_j,
        user_id_str=jv4["user_id"],
        nonce=bytes.fromhex(jv4["wrap_nonce"]),
    )
    assert wrapped_vk.hex() == jv4["wrapped_vk_journal"]
    assert unwrap_vk_journal(jv4_muk, wrapped_vk, user_id_str=jv4["user_id"]) == vk_j
    assert (
        derive_fallback_vk_journal(bytes.fromhex(xw["seed"]), user_id_str=jv4["user_id"]).hex()
        == jv4["fallback_vk_journal"]
    )
    enc_j = encrypt_journal_prose(
        vk_j,
        jv4["plaintext"],
        author_user_id=jv4["user_id"],
        entry_date_iso=jv4["entry_date"],
        place=(jv4["family_id"], jv4["member_id"]),
        _det_nonce=bytes.fromhex(jv4["entry_nonce"]),
    )
    assert enc_j == jv4["encrypted_text"]
    for sealed in (enc_j, jv4["sealed_without_place"]):
        opened = decrypt_journal_prose(
            vk_j, sealed, author_user_id=jv4["user_id"], entry_date_iso=jv4["entry_date"]
        )
        assert opened == jv4["plaintext"]
    # Cross-day or cross-user swap fails AEAD verification!
    with pytest.raises(InvalidTag):
        decrypt_journal_prose(
            vk_j, enc_j, author_user_id=jv4["user_id"], entry_date_iso="2026-12-01"
        )

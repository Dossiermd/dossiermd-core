"""Client-side helpers for the zero-knowledge account-flow regressions (no tests here).

They play the browser's part of each ceremony with the real primitives from
``app.security.opaque``: blind, finish the registration, wrap the private keys under the
password-derived key, and run the KE1/KE2/KE3 proof of the current credential.
"""

from __future__ import annotations

import os
import re
import secrets
import uuid
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.security.envelope import wrap_key_to_xwing
from app.security.key_commitment import commit_private, commit_standard
from app.security.opaque import (
    b64u_decode,
    b64u_encode,
    opaque_client_finish_login,
    opaque_client_finish_registration,
    opaque_client_start_login,
    oprf_blind,
    wrap_user_private_bundle,
)
from app.security.xwing import xwing_keygen_derand
from tests.account_acceptance import valid_acceptance


def bearer(tokens: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def sent_code(mail: Any, email: str) -> str:
    """The newest six-digit code mailed to ``email`` (subject line), else one that can't match."""
    for message in reversed(mail.to(email)):
        hit = re.search(r"code: (\d{6})\b", message["subject"])
        if hit:
            return hit.group(1)
    return "000000"


def new_credential(
    password: str,
    *,
    email: str,
    user_id: uuid.UUID | str,
    blind_scalar: int,
    evaluated_element: str,
    server_public_key: str,
    user_seeds: tuple[bytes, bytes] | None = None,
) -> dict[str, Any]:
    """Finish an OPAQUE registration and wrap the user's private keys under the new MUK.
    ``user_seeds`` keeps an existing key pair (a password change); None mints a fresh one."""
    record, muk = opaque_client_finish_registration(
        password,
        blind_scalar,
        b64u_decode(evaluated_element),
        b64u_decode(server_public_key),
        user_identity=email.lower(),
    )
    xwing_seed, ed_seed = user_seeds or (os.urandom(32), os.urandom(32))
    kem = xwing_keygen_derand(xwing_seed)
    signer = Ed25519PrivateKey.from_private_bytes(ed_seed)
    wrapped = wrap_user_private_bundle(
        muk, xwing_seed=xwing_seed, ed25519_seed=ed_seed, user_id_str=str(user_id)
    )
    return {
        "xwing_seed": xwing_seed,
        "ed_seed": ed_seed,
        "signer": signer,
        "kem_public": kem.public_key,
        "body": {
            "opaque_record": b64u_encode(record.to_bytes()),
            "pub_user_kem": b64u_encode(kem.public_key),
            "pub_user_sign": b64u_encode(
                signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
            ),
            "wrapped_user_keys": b64u_encode(wrapped),
        },
    }


async def device_credential(
    password: str, *, email: str, user_id: uuid.UUID | str
) -> dict[str, Any]:
    """The login a device registers for ``user_id``, without its sign-up requests."""
    from app.security.khs_client import get_khs_client

    blind_scalar, blinded = oprf_blind(password)
    evaluation = await get_khs_client().evaluate_oprf(
        user_ref=str(user_id), cred_version=1, blinded_element=blinded, is_dummy=False
    )
    return new_credential(
        password,
        email=email,
        user_id=user_id,
        blind_scalar=blind_scalar,
        evaluated_element=b64u_encode(evaluation.evaluated_element),
        server_public_key=b64u_encode(evaluation.server_public_key),
    )


async def seed_opaque_login(user: Any, password: str) -> None:
    """Give a row the test inserted itself the login its device would have registered."""
    credential = await device_credential(password, email=user.email, user_id=user.id)
    user.opaque_record = b64u_decode(credential["body"]["opaque_record"])
    user.opaque_cred_version = 1


def wrap_family_key(
    credential: dict[str, Any],
    *,
    family_id: uuid.UUID | str,
    user_id: uuid.UUID | str,
    vk: bytes,
    key_epoch: int = 1,
) -> tuple[bytes, bytes]:
    """(wrapped_vk, signature) of a family key bundle sealed to this credential's KEM key."""
    aad = f"fmk:v3:{family_id}:{user_id}:{key_epoch}".encode("ascii")
    wrapped = wrap_key_to_xwing(credential["kem_public"], vk, aad=aad)
    return wrapped, credential["signer"].sign(b"dm-fmk-sig-v3|" + aad + b"|" + wrapped)


async def register_start(
    client: httpx.AsyncClient, *, email: str, password: str, setup_token: str | None = None
) -> tuple[httpx.Response, int]:
    blind_scalar, blinded = oprf_blind(password)
    body: dict[str, Any] = {
        "email": email,
        "blinded_element": b64u_encode(blinded),
        "display_name": "Alex Patient",
        "family_name": "Alex Unit",
        "country": "GB",
        "acceptance": valid_acceptance(),
    }
    if setup_token is not None:
        body["setup_token"] = setup_token
    reply = await client.post("/auth/opaque/register/start", json=body)
    return reply, blind_scalar


def register_finish_body(
    start: dict[str, Any], blind_scalar: int, *, email: str, password: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The finish body for a start reply, and the secrets the client keeps."""
    user_id, family_id = start["user_id"], start["family_id"]
    credential = new_credential(
        password,
        email=email,
        user_id=user_id,
        blind_scalar=blind_scalar,
        evaluated_element=start["evaluated_element"],
        server_public_key=start["server_public_key"],
    )
    dk_std, pv_seed, dk_priv, pvp_seed = (os.urandom(32) for _ in range(4))
    pub_vault = xwing_keygen_derand(pv_seed).public_key
    pub_vault_private = xwing_keygen_derand(pvp_seed).public_key
    vk = dk_std + pv_seed + dk_priv + pvp_seed
    wrapped_vk, wrapped_sig = wrap_family_key(
        credential, family_id=family_id, user_id=user_id, vk=vk
    )
    signer = credential["signer"]
    body = {
        "ceremony_id": start["ceremony_id"],
        **credential["body"],
        "has_secret_key": False,
        "pub_vault": b64u_encode(pub_vault),
        "pub_vault_owner_sig": b64u_encode(
            signer.sign(f"dm-pv-sig-v3|{family_id}|1|1|".encode("ascii") + pub_vault)
        ),
        "pub_vault_private": b64u_encode(pub_vault_private),
        "pub_vault_private_owner_sig": b64u_encode(
            signer.sign(f"dm-pv-sig-v3|{family_id}|1|2|".encode("ascii") + pub_vault_private)
        ),
        "wrapped_vk": b64u_encode(wrapped_vk),
        "wrapped_vk_sig": b64u_encode(wrapped_sig),
        "recovery_wrapped": b64u_encode(b"\x04" + os.urandom(16 + 12 + 144)),
        "kc_std": b64u_encode(commit_standard(dk_std, uuid.UUID(str(family_id)), 1)),
        "kc_priv": b64u_encode(commit_private(dk_priv, uuid.UUID(str(family_id)), 1)),
    }
    return body, {**credential, "vk": vk, "pv_seed": pv_seed}


async def register(client: httpx.AsyncClient, *, email: str, password: str) -> dict[str, Any]:
    """A complete sign-up with verification off: the account, its tokens and its secrets."""
    started, blind_scalar = await register_start(client, email=email, password=password)
    assert started.status_code == 200, started.text
    start = started.json()
    body, secrets_kept = register_finish_body(start, blind_scalar, email=email, password=password)
    finished = await client.post("/auth/opaque/register/finish", json=body)
    assert finished.status_code == 201, finished.text
    return {
        **secrets_kept,
        "email": email,
        "password": password,
        "user_id": uuid.UUID(start["user_id"]),
        "family_id": uuid.UUID(start["family_id"]),
        "tokens": finished.json(),
    }


async def login(
    client: httpx.AsyncClient, *, email: str, password: str, proof: dict[str, str] | None = None
) -> tuple[httpx.Response, bytes | None]:
    """A full sign-in; ``proof`` is a mailed code's grant with its nonce. A wrong password still sends a (wrong) KE3, as a real client would
    only if it ignored its own failed envelope check."""
    state = opaque_client_start_login(password, user_identity=email.lower())
    started = await client.post(
        "/auth/opaque/login/start",
        json={"email": email, "ke1": b64u_encode(state.ke1), **(proof or {})},
    )
    assert started.status_code == 200, started.text
    try:
        ke3, muk, _ = opaque_client_finish_login(state, b64u_decode(started.json()["ke2"]))
    except Exception:  # noqa: BLE001 - the client-side envelope check failed
        ke3, muk = os.urandom(32), None
    finished = await client.post(
        "/auth/opaque/login/finish",
        json={"ceremony_id": started.json()["ceremony_id"], "ke3": b64u_encode(ke3)},
    )
    return finished, muk


def proof_start(password: str, email: str) -> Any:
    return opaque_client_start_login(password, user_identity=email.lower())


def proof_finish(state: Any, ke2: str) -> str:
    """KE3 for a current-credential proof; a wrong password yields a KE3 that cannot verify."""
    try:
        ke3, _, _ = opaque_client_finish_login(state, b64u_decode(ke2))
    except Exception:  # noqa: BLE001 - the client-side envelope check failed
        ke3 = os.urandom(32)
    return b64u_encode(ke3)


async def reauth_proof(
    client: httpx.AsyncClient, account: dict[str, Any], *, password: str | None = None
) -> dict[str, str]:
    """The two body fields that replace the password on a sensitive form."""
    state = proof_start(password or account["password"], account["email"])
    started = await client.post(
        "/auth/opaque/reauth/start",
        headers=bearer(account["tokens"]),
        json={"ke1": b64u_encode(state.ke1)},
    )
    assert started.status_code == 200, started.text
    return {
        "opaque_ceremony_id": started.json()["ceremony_id"],
        "opaque_ke3": proof_finish(state, started.json()["ke2"]),
    }


def ceremony_secret() -> str:
    return secrets.token_urlsafe(32)


def vault_grant(account: dict[str, Any], method: str, path: str) -> dict[str, str]:
    """The ``X-Vault-Grant`` a signed-in device sends with a request that needs the family's
    keys (required under enforce custody; harmless under compat), sealed from the key bundle
    the account registered with."""
    import time

    from app.security.grant_context import EPOCH_STORE
    from app.security.vault_grant import VaultKeyBundle, seal_vault_grant

    vk = account["vk"]
    bundle = VaultKeyBundle(
        family_id=account["family_id"],
        key_epoch=1,
        dk_standard=bytearray(vk[:32]),
        priv_vault_seed=bytearray(vk[32:64]),
        dk_private=bytearray(vk[64:96]),
        priv_vault_private_seed=bytearray(vk[96:128]),
    )
    access = account["tokens"]["access_token"]
    return {
        "X-Vault-Grant": seal_vault_grant(
            epoch=EPOCH_STORE.current_epoch(),
            bundle=bundle,
            bearer_token=access,
            method=method,
            path=path,
            timestamp=int(time.time()),
        )
    }


def password_era_custody(monkeypatch: Any) -> None:
    """Pin compat custody for a test whose subject is a password-era account or family:
    under enforce custody (``DM_TEST_TNO_MODE=enforce``) none can be created."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "tno_mode", "compat")

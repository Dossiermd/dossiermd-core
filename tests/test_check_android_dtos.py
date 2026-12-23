"""The Android DTO drift guard (`scripts/check_android_dtos.py`) compares WIRE names only."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "check_android_dtos", ROOT / "scripts/check_android_dtos.py"
)
assert _spec is not None and _spec.loader is not None
check_android_dtos = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_android_dtos)


def _fields(tmp_path: Path, kotlin: str) -> dict[str, set[str]]:
    path = tmp_path / "Models.kt"
    path.write_text(kotlin)
    return check_android_dtos._classes(path)


def test_a_transient_property_is_not_a_wire_field(tmp_path: Path) -> None:
    # Gson never serializes a @Transient property, so it can't drift from the contract.
    # InboxFileAppointment.edited is one: it only tells the adapter to send cleared fields.
    fields = _fields(
        tmp_path,
        "data class Appt(\n"
        "    val proposal_id: String,\n"
        "    @Transient val edited: Boolean = false,\n"
        "    @kotlin.jvm.Transient val draft: Boolean = false,\n"
        ")\n",
    )
    assert fields == {"Appt": {"proposal_id"}}


def test_the_serialized_name_is_the_one_compared(tmp_path: Path) -> None:
    fields = _fields(
        tmp_path,
        'data class Req(\n    @SerializedName("keep_email") val keepEmail: Boolean,\n    val member_id: String,\n)\n',
    )
    assert fields == {"Req": {"keep_email", "member_id"}}


_LOGIN_UNION = (
    "data class PasskeyFactorChallengeOut(val passkey_required: Boolean)\n"
    "data class TwofaChallengeOut(val totp_required: Boolean)\n"
)


def _check_models(tmp_path: Path, handwritten: str, contract: str) -> int:
    return check_android_dtos.main(*_write_pair(tmp_path, handwritten, contract))


@pytest.mark.parametrize("name", ["TokenPair", "LoginResult"])
@pytest.mark.parametrize("field", ["session_id", "future_metadata"])
def test_native_session_bridge_accepts_generated_wire_fields(
    tmp_path: Path, name: str, field: str
) -> None:
    assert (
        _check_models(
            tmp_path,
            f"data class {name}(val access_token: String, "
            f'@SerializedName("{field}") val metadata: String?)\n',
            f"data class {name}(val access_token: String)\n"
            f'data class NativeSessionOut(@SerializedName("{field}") val nativeMetadata: String)\n',
        )
        == 0
    )


@pytest.mark.parametrize("name", ["TokenPair", "LoginResult"])
def test_native_session_bridge_still_rejects_stale_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    assert (
        _check_models(
            tmp_path,
            f"data class {name}(val access_token: String, val session_id: String?, "
            "val stale_field: String?)\n",
            f"data class {name}(val access_token: String)\n"
            "data class NativeSessionOut(val session_id: String)\n",
        )
        == 1
    )
    assert f"  {name}: ['stale_field']" in capsys.readouterr().out


def test_login_result_may_declare_every_login_union_member(tmp_path: Path) -> None:
    # /auth/login answers a session or a factor challenge; Android folds them into one DTO.
    assert (
        _check_models(
            tmp_path,
            "data class LoginResult(val access_token: String?, val totp_required: Boolean, "
            "val passkey_required: Boolean)\n",
            "data class NativeSessionOut(val access_token: String)\n",
        )
        == 0
    )


def test_token_pair_may_not_declare_the_login_union_member(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _check_models(
            tmp_path,
            "data class TokenPair(val access_token: String, val passkey_required: Boolean)\n",
            "data class TokenPair(val access_token: String)\n"
            "data class NativeSessionOut(val session_id: String)\n",
        )
        == 1
    )
    assert "  TokenPair: ['passkey_required']" in capsys.readouterr().out


def test_native_session_bridge_does_not_allow_fields_on_other_classes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _check_models(
            tmp_path,
            "data class OtherResult(val access_token: String, val session_id: String?)\n",
            "data class OtherResult(val access_token: String)\n"
            "data class NativeSessionOut(val session_id: String)\n",
        )
        == 1
    )
    assert "  OtherResult: ['session_id']" in capsys.readouterr().out


def test_native_session_bridge_requires_its_generated_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _check_models(
            tmp_path,
            "data class TokenPair(val access_token: String)\n",
            "data class TokenPair(val access_token: String)\n",
        )
        == 1
    )
    output = capsys.readouterr().out
    assert "NativeSessionOut" in output
    assert "missing" in output


@pytest.mark.parametrize("name", ["TokenPair", "LoginResult"])
@pytest.mark.parametrize("native_field", ["renamed_session_id", "access_token"])
def test_native_session_bridge_rejects_fields_renamed_or_removed_from_its_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, native_field: str
) -> None:
    assert (
        _check_models(
            tmp_path,
            f"data class {name}(val access_token: String, val session_id: String?)\n",
            f"data class {name}(val access_token: String)\n"
            f"data class NativeSessionOut(val {native_field}: String)\n",
        )
        == 1
    )
    assert f"  {name}: ['session_id']" in capsys.readouterr().out


def test_the_shipped_android_dtos_match_the_contract() -> None:
    assert check_android_dtos.main() == 0


def test_a_handwritten_dto_with_no_contract_schema_fails(tmp_path: Path, capsys) -> None:
    """A class the contract no longer has (renamed or moved out) must not lose its guard."""
    assert (
        check_android_dtos.main(
            *_write_pair(tmp_path, "data class GoneOut(val id: String)\n", ""), None
        )
        == 1
    )
    assert "GoneOut" in capsys.readouterr().out


def test_hosted_dtos_are_checked_against_the_full_contract(tmp_path: Path, capsys) -> None:
    hand = "data class SupportTicketOut(val id: String, val subject: String)\n"
    full = tmp_path / "full.json"
    full.write_text(
        json.dumps({"components": {"schemas": {"SupportTicketOut": {"properties": {"id": {}}}}}})
    )
    assert (
        check_android_dtos.main(
            *_write_pair(tmp_path, hand, "data class NativeSessionOut(val x: String)\n"), full
        )
        == 1
    )
    assert "SupportTicketOut: ['subject']" in capsys.readouterr().out
    # With no extension tree named, only the extension's DTOs are skipped, by name.
    assert (
        check_android_dtos.main(
            *_write_pair(tmp_path, hand, "data class NativeSessionOut(val x: String)\n"), None
        )
        == 0
    )


def _write_pair(tmp_path: Path, handwritten: str, contract: str) -> tuple[Path, Path]:
    """The hand-written file, and an OpenAPI document with the classes ``contract`` declares."""
    hand_path = tmp_path / "ApiModels.kt"
    spec_path = tmp_path / "openapi.json"
    schemas = {
        name: {"properties": {field: {} for field in fields}}
        for name, fields in _fields(tmp_path, contract + _LOGIN_UNION).items()
    }
    hand_path.write_text(handwritten)
    spec_path.write_text(json.dumps({"components": {"schemas": schemas}}))
    return hand_path, spec_path

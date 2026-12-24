"""What a refused password reads as, and that a bad request never echoes one.

The server never sees a patient's password, so each app checks it before the sign-up, change or
reset starts, with this shared list of refusals."""

import json
from pathlib import Path


def test_password_policy_client_fixture_matches_service_copy():
    from app.services import password_screening as screening

    vectors = json.loads(
        (Path(__file__).parent / "fixtures/password_policy_errors.json").read_text()
    )
    assert vectors["hint"] == screening.PASSWORD_HINT
    combinations = set()
    for vector in vectors["cases"]:
        if vector["expected"] is None:
            continue
        detail = vector["detail"]
        combinations.add((detail["code"], detail["field"]))
        assert vector["status"] == 422
        assert vector["expected"] == {
            "field": detail["field"],
            "message": screening.PASSWORD_LENGTH_MESSAGE
            if detail["code"] == "password_length"
            else screening.PASSWORD_PREDICTABLE_MESSAGE,
        }
        assert detail["message"] == vector["expected"]["message"]
    assert combinations == {
        (code, field)
        for code in ("password_too_common", "password_contains_context", "password_length")
        for field in ("password", "new_password")
    }


async def test_nonpassword_body_errors_keep_safe_validation_array(client):
    response = await client.post(
        "/auth/opaque/register/start", json={"email": "invalid", "password": "sentinel-secret"}
    )
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    assert all("input" not in issue for issue in response.json()["detail"])
    assert "sentinel-secret" not in response.text

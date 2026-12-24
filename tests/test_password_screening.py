"""What a refused password reads as, and that a bad request never echoes one.

The server never sees a patient's password, so each app checks it before the sign-up, change or
reset starts, with this shared list of refusals."""

import json
from pathlib import Path


def test_the_client_copy_matches_the_operator_console():
    from app.services import password_screening as screening

    copy = json.loads((Path(__file__).parent / "fixtures/auth_messages_v1.json").read_text())[
        "constants"
    ]
    assert copy["PASSWORD_HINT"] == screening.PASSWORD_HINT
    assert copy["PASSWORD_LENGTH_MESSAGE"] == screening.PASSWORD_LENGTH_MESSAGE


async def test_nonpassword_body_errors_keep_safe_validation_array(client):
    response = await client.post(
        "/auth/opaque/register/start", json={"email": "invalid", "password": "sentinel-secret"}
    )
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    assert all("input" not in issue for issue in response.json()["detail"])
    assert "sentinel-secret" not in response.text

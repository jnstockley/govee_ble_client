"""Exercise Govee Home sign-in and verification with synthetic HTTP replies."""

import io
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from govee_ble_client import GoveeAccountLogin, _cloud_http, fetch_h702a_diy_scenes
from govee_ble_client.exceptions import (
    GoveeAccountLoginError,
    GoveeVerificationRequiredError,
)


@pytest.fixture
def respond(monkeypatch):
    def stub(*documents):
        opener = Mock()
        opener.open.side_effect = [
            io.BytesIO(json.dumps(document).encode()) for document in documents
        ]
        monkeypatch.setattr(_cloud_http, "build_opener", Mock(return_value=opener))
        return opener.open

    return stub


def test_account_verification_and_diy_fetch(run_async, respond):
    http = respond(
        {"status": 454},
        {"status": 200},
        {"status": 454},
        {"status": 200, "client": {"token": "test-token"}},
        {"status": 200, "data": {"diys": []}},
    )

    async def flow():
        login = GoveeAccountLogin(timeout=7)
        email = "example@example.com"
        with pytest.raises(GoveeVerificationRequiredError):
            await login.login(email, " password ")
        await login.request_verification(email)
        with pytest.raises(GoveeVerificationRequiredError):
            await login.login(email, " password ", code="123456")
        credentials = await login.login(email, " password ", code=" 001234 ")
        assert credentials.account_token == "test-token"
        assert credentials.client_id == login.client_id
        assert UUID(credentials.client_id).version == 4
        assert credentials.account_token not in repr(credentials)
        assert (
            await fetch_h702a_diy_scenes(
                "test-device",
                account_token=credentials.account_token,
                client_id=credentials.client_id,
            )
            == ()
        )
        return credentials.client_id

    client_id = run_async(flow())
    first, verify, rejected, completed, diy = (
        call.args[0] for call in http.call_args_list
    )
    for request in (first, verify, rejected, completed):
        assert request.get_method() == "POST"
        assert request.get_header("Content-type") == "application/json"
        assert request.get_header("Clientid") == client_id
        assert request.get_header("Iotversion") == "0"
        assert request.get_header("Authorization") is None
    for request in (first, rejected, completed):
        assert request.full_url == (
            "https://app2.govee.com/account/rest/account/v2/login"
        )
    assert verify.full_url == (
        "https://app2.govee.com/account/rest/account/v1/verification"
    )
    initial_body = {
        "email": "example@example.com",
        "password": " password ",
        "client": client_id,
    }
    assert json.loads(first.data) == initial_body
    assert json.loads(verify.data) == {"email": "example@example.com", "type": 8}
    assert json.loads(rejected.data) == {**initial_body, "code": "123456"}
    assert json.loads(completed.data) == {**initial_body, "code": "001234"}
    assert http.call_args_list[0].kwargs == {"timeout": 7}
    assert diy.get_header("Authorization") == "Bearer test-token"
    assert diy.get_header("Clientid") == client_id


def test_account_login_without_verification(run_async, respond):
    http = respond({"status": "200", "client": {"token": "test-token"}})
    login = GoveeAccountLogin(client_id=" saved-id ")
    result = run_async(login.login(" user@example.com ", "password"))
    assert result.client_id == "saved-id"
    assert result.refresh_token is None
    assert result.expires_at is None
    http.assert_called_once()
    assert json.loads(http.call_args.args[0].data)["email"] == "user@example.com"


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ({"status": 401, "message": "example-secret"}, "status 401"),
        ({"status": "example-secret"}, "rejected the account request"),
        ({"status": 200}, "missing an account token"),
        ({"status": 200, "client": {"token": " "}}, "missing an account token"),
    ],
)
def test_account_login_redacts_failures(run_async, respond, reply, message):
    respond(reply)
    with pytest.raises(GoveeAccountLoginError, match=message) as error:
        run_async(GoveeAccountLogin().login("test@example.com", "example-secret"))
    assert "example-secret" not in str(error.value)


def test_verification_rejection_is_a_login_error(run_async, respond):
    respond({"status": 454})
    with pytest.raises(GoveeAccountLoginError) as error:
        run_async(GoveeAccountLogin().request_verification("test@example.com"))
    assert type(error.value) is GoveeAccountLoginError


def test_invalid_sign_in_input_never_sends_a_request(run_async, respond):
    http = respond()
    with pytest.raises(ValueError, match="timeout"):
        GoveeAccountLogin(timeout=True)
    with pytest.raises(ValueError, match="Client ID"):
        GoveeAccountLogin(client_id="id\nmore")
    login = GoveeAccountLogin()
    with pytest.raises(ValueError, match="email"):
        run_async(login.request_verification(" "))
    with pytest.raises(ValueError, match="password"):
        run_async(login.login("test@example.com", ""))
    with pytest.raises(ValueError, match="refresh token"):
        run_async(login.refresh(" "))
    http.assert_not_called()


def test_refresh_rotates_tokens_without_email_verification(run_async, respond):
    http = respond(
        {
            "status": 200,
            "client": {
                "token": "first-access",
                "refreshToken": "first-refresh",
                "tokenExpireTime": 1796073640,
            },
        },
        {
            "status": 200,
            "data": {
                "token": "second-access",
                "refreshToken": "second-refresh",
                "tokenExpireTime": 1796678440,
            },
        },
        {
            "status": "200",
            "data": {
                "token": "third-access",
                "refreshToken": "third-refresh",
                "tokenExpireTime": True,
            },
        },
    )
    login = GoveeAccountLogin()
    first = run_async(login.login("test@example.com", "password", code="123456"))
    assert first.refresh_token == "first-refresh"
    assert first.expires_at == 1796073640

    restored = GoveeAccountLogin(client_id=first.client_id)
    second = run_async(
        restored.refresh(first.refresh_token, account_token=first.account_token)
    )
    assert second.client_id == first.client_id
    assert second.account_token == "second-access"
    assert second.refresh_token == "second-refresh"
    assert second.expires_at == 1796678440
    assert "second-access" not in repr(second)
    assert "second-refresh" not in repr(second)
    third = run_async(restored.refresh(second.refresh_token))
    assert third.refresh_token == "third-refresh"
    assert third.expires_at is None

    assert http.call_count == 3
    for call, token, bearer in zip(
        http.call_args_list[1:],
        ("first-refresh", "second-refresh"),
        ("Bearer first-access", None),
        strict=True,
    ):
        request = call.args[0]
        assert request.get_method() == "POST"
        assert (
            request.full_url
            == "https://app2.govee.com/bff-app/v2/account/refresh-token"
        )
        assert request.get_header("Clientid") == first.client_id
        assert request.get_header("Iotversion") == "6"
        assert request.get_header("Authorization") == bearer
        assert json.loads(request.data) == {"refreshToken": token, "type": 0}


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ({"status": 401, "message": "test-refresh"}, "status 401"),
        ({"status": 454}, "status 454"),
        (
            {"status": 200, "data": {"token": "test-access"}},
            "replacement refresh token",
        ),
        ({"status": 200, "data": {"refreshToken": "test-refresh"}}, "account token"),
    ],
)
def test_refresh_failure_stops_without_sign_in(run_async, respond, reply, message):
    http = respond(reply)
    with pytest.raises(GoveeAccountLoginError, match=message) as error:
        run_async(GoveeAccountLogin().refresh("test-refresh"))
    assert type(error.value) is GoveeAccountLoginError
    assert "test-refresh" not in str(error.value)
    http.assert_called_once()

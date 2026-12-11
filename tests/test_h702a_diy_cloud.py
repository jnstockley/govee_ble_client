"""Verify the opt-in cloud DIY catalog without using an account or Bluetooth."""

import io
import json
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from govee_ble_client import (
    H702ACloudDiyScene,
    H702ADiySyncError,
    fetch_h702a_diy_scenes,
)
from govee_ble_client.profiles import h702a_diy_cloud as cloud


def test_absent_credentials_do_not_use_network(monkeypatch, run_async):
    opener = Mock(side_effect=AssertionError("No HTTP opener expected"))
    monkeypatch.setattr(cloud, "build_opener", opener)
    monkeypatch.setenv("GOVEE_API_KEY", "ambient-key")

    assert run_async(fetch_h702a_diy_scenes()) is None
    assert run_async(fetch_h702a_diy_scenes(api_key="  ", account_token="")) is None
    with pytest.raises(ValueError, match="device ID"):
        run_async(fetch_h702a_diy_scenes(api_key="explicit-key"))
    with pytest.raises(ValueError, match="timeout"):
        run_async(fetch_h702a_diy_scenes("device", api_key="key", timeout=0))
    opener.assert_not_called()


def stub_response(monkeypatch, document):
    payload = io.BytesIO(json.dumps(document).encode())
    opener = Mock()
    opener.open.return_value = payload
    monkeypatch.setattr(cloud, "build_opener", Mock(return_value=opener))
    return opener


def test_developer_key_fetches_names_and_cloud_ids(monkeypatch, run_async):
    opener = stub_response(
        monkeypatch,
        {
            "code": 200,
            "payload": {
                "capabilities": [
                    {"instance": "lightScene"},
                    {
                        "instance": "diyScene",
                        "parameters": {
                            "options": [
                                {"name": "Porch", "value": 8216931},
                                {"name": "Porch", "value": "8216931"},
                                {"name": "Bad", "value": True},
                                {"name": "Bad", "value": "invalid"},
                            ],
                        },
                    },
                ]
            },
        },
    )

    assert run_async(fetch_h702a_diy_scenes("device", api_key="example-key")) == (
        H702ACloudDiyScene("Porch", cloud_id=8216931),
    )
    request = opener.open.call_args.args[0]
    assert request.get_method() == "POST"
    assert request.full_url == (
        "https://openapi.api.govee.com/router/api/v1/device/diy-scenes"
    )
    assert request.get_header("Govee-api-key") == "example-key"
    assert json.loads(request.data)["payload"] == {"sku": "H702A", "device": "device"}


def test_account_token_fetches_group_and_stored_animation(monkeypatch, run_async):
    row = {
        "diyName": "Porch",
        "diyId": 8216931,
        "diyCode": "27",
        "effectStr": ["AA==", "AQ=="],
        "diyOpCodeBase64": "Ag==",
    }
    opener = stub_response(
        monkeypatch,
        {
            "data": {
                "diys": {
                    "diyGroups": [
                        {"groupName": "Default", "diys": [row, row]},
                        {"name": "Unnamed group", "code": 19, "effectStr": "AA=="},
                        {"name": "", "code": 88},
                    ]
                },
            }
        },
    )

    assert run_async(
        fetch_h702a_diy_scenes(
            "example/device",
            account_token="example-token",
            client_id="matching-client",
            api_key="unused",
        )
    ) == (
        H702ACloudDiyScene(
            "Porch",
            cloud_id=8216931,
            diy_code=27,
            group="Default",
            effect_str=("AA==", "AQ=="),
            opcode_base64="Ag==",
        ),
        H702ACloudDiyScene("Unnamed group", diy_code=19, effect_str="AA=="),
    )
    opener.open.assert_called_once()
    request = opener.open.call_args.args[0]
    url = urlsplit(request.full_url)
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "app2.govee.com",
        "/appsku/v1/diys/groups-diys",
    )
    assert request.get_method() == "GET"
    assert parse_qs(url.query) == {
        "sku": ["H702A"],
        "goodsType": ["316"],
        "device": ["example/device"],
    }
    assert request.get_header("Authorization") == "Bearer example-token"
    assert request.get_header("Clientid") == "matching-client"
    assert request.get_header("Govee-api-key") is None


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"status": 401, "message": "secret token"}, "status 401"),
        ({"status": "unexpected secret"}, "Govee rejected the DIY request"),
        ({"data": {}}, "missing a scene list"),
        ([], "unexpected structure"),
    ],
)
def test_invalid_response_is_distinct_from_empty(
    monkeypatch, run_async, document, message
):
    stub_response(monkeypatch, document)
    with pytest.raises(H702ADiySyncError, match=message) as error:
        run_async(fetch_h702a_diy_scenes("device", account_token="secret token"))
    assert "secret" not in str(error.value)


def test_empty_catalog_is_a_successful_cloud_response(monkeypatch, run_async):
    stub_response(monkeypatch, {"status": 200, "data": {"diys": []}})
    assert run_async(fetch_h702a_diy_scenes("device", account_token="key")) == ()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (URLError("secret error"), "Could not reach Govee"),
        (
            HTTPError("https://example.com", 403, "secret error", {}, io.BytesIO()),
            "HTTP 403",
        ),
    ],
)
def test_http_failures_do_not_leak_secrets(monkeypatch, run_async, error, message):
    opener = Mock()
    opener.open.side_effect = error
    monkeypatch.setattr(cloud, "build_opener", Mock(return_value=opener))
    with pytest.raises(H702ADiySyncError, match=message) as raised:
        run_async(fetch_h702a_diy_scenes("device", api_key="secret"))
    assert "secret" not in str(raised.value)


@pytest.mark.parametrize(
    ("body", "limit", "message"),
    [
        (b"not JSON", 100, "not valid JSON"),
        (b"too large", 1, "size limit"),
    ],
)
def test_rejects_bad_http_reply_body(monkeypatch, run_async, body, limit, message):
    opener = Mock()
    opener.open.return_value = io.BytesIO(body)
    monkeypatch.setattr(cloud, "build_opener", Mock(return_value=opener))
    monkeypatch.setattr(cloud, "_MAX_RESPONSE_BYTES", limit)
    with pytest.raises(H702ADiySyncError, match=message):
        run_async(fetch_h702a_diy_scenes("device", api_key="example-key"))

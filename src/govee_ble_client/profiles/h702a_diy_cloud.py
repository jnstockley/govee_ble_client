"""Opt-in H702A DIY catalog reads from Govee's HTTP APIs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from ..exceptions import GoveeBLEError

_DEVELOPER_URL = "https://openapi.api.govee.com/router/api/v1/device/diy-scenes"
_ACCOUNT_URL = "https://app2.govee.com/appsku/v1/diys/groups-diys"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class H702ADiySyncError(GoveeBLEError):
    """The optional cloud catalog could not be read."""


@dataclass(frozen=True, slots=True)
class H702ACloudDiyScene:
    """A saved scene with the identifiers and animation fields Govee returned."""

    name: str
    cloud_id: int | None = None
    diy_code: int | None = None
    group: str | None = None
    effect_str: str | tuple[str, ...] | None = None
    opcode_base64: str | None = None


async def fetch_h702a_diy_scenes(
    device_id: str | None = None,
    *,
    api_key: str | None = None,
    account_token: str | None = None,
    client_id: str | None = None,
    timeout: float = 10.0,
) -> tuple[H702ACloudDiyScene, ...] | None:
    """Read a cloud DIY catalog, returning None when credentials are absent.

    Use the Govee account device ID. An account token takes precedence and can
    return animation data. A Developer API key returns names and cloud IDs.
    """
    token = account_token.strip() if account_token else ""
    key = api_key.strip() if api_key else ""
    if not token and not key:
        return None
    if not device_id or not device_id.strip():
        raise ValueError("A Govee account device ID is required for DIY sync")
    if isinstance(timeout, bool) or not isfinite(timeout) or timeout <= 0:
        raise ValueError("DIY sync timeout must be finite and positive")

    headers = {"Accept": "application/json"}
    if token:
        headers.update(
            {
                "Authorization": f"Bearer {token}",
                "appVersion": "7.4.10",
                "clientType": "1",
                "iotVersion": "0",
            }
        )
        if client_id:
            headers["clientId"] = client_id
        # govee-ble-local 1.10.0 identifies H702A as goods type 316.
        query = urlencode(
            {"sku": "H702A", "goodsType": 316, "device": device_id.strip()}
        )
        request = Request(f"{_ACCOUNT_URL}?{query}", headers=headers)
    else:
        headers.update({"Govee-API-Key": key, "Content-Type": "application/json"})
        body = {
            "requestId": str(uuid4()),
            "payload": {"sku": "H702A", "device": device_id.strip()},
        }
        request = Request(
            _DEVELOPER_URL, data=json.dumps(body).encode("utf-8"), headers=headers
        )

    async with asyncio.timeout(timeout):
        document = await asyncio.to_thread(_request_json, request, timeout)
    if token:
        _check_status(document.get("status", 200))
        return _account_scenes(document.get("data"))
    _check_status(document.get("code"))
    return _developer_scenes(document.get("payload"))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request_json(request: Request, timeout: float) -> Mapping[str, object]:
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            data = response.read(_MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        status = error.code
        error.close()
        raise H702ADiySyncError(f"Govee DIY request failed (HTTP {status})") from None
    except (OSError, ValueError):
        raise H702ADiySyncError("Could not reach Govee for DIY sync") from None
    if len(data) > _MAX_RESPONSE_BYTES:
        raise H702ADiySyncError("Govee DIY response exceeded the size limit")
    try:
        document = json.loads(data)
    except ValueError:
        raise H702ADiySyncError("Govee DIY response was not valid JSON") from None
    return _object(document)


def _check_status(status: object) -> None:
    if status not in (200, "200"):
        suffix = f" (status {status})" if type(status) is int else ""
        raise H702ADiySyncError("Govee rejected the DIY request" + suffix)


def _object(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise H702ADiySyncError("Govee DIY response had an unexpected structure")
    return value


def _items(value: object) -> list[object]:
    if not isinstance(value, list):
        raise H702ADiySyncError("Govee DIY response was missing a scene list")
    return value


def _number(value: object) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
    return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _developer_scenes(payload: object) -> tuple[H702ACloudDiyScene, ...]:
    scenes = {}
    for value in _items(_object(payload).get("capabilities")):
        capability = _object(value)
        if capability.get("instance") != "diyScene":
            continue
        for value in _items(_object(capability.get("parameters")).get("options")):
            item = _object(value)
            name = _text(item.get("name"))
            cloud_id = _number(item.get("value"))
            if name is not None and cloud_id is not None:
                scenes.setdefault(cloud_id, H702ACloudDiyScene(name, cloud_id=cloud_id))
    return tuple(scenes.values())


def _account_scenes(data: object) -> tuple[H702ACloudDiyScene, ...]:
    values = _object(data).get("diys")
    if isinstance(values, Mapping):
        values = values.get("diyGroups")
    scenes = {}
    for value in _items(values):
        item = _object(value)
        children = item.get("diys")
        group = _text(item.get("groupName")) if isinstance(children, list) else None
        for entry in children if isinstance(children, list) else (item,):
            scene = _account_scene(_object(entry), group)
            if scene is not None:
                identity = (scene.cloud_id, scene.diy_code, scene.name, scene.group)
                scenes.setdefault(identity, scene)
    return tuple(scenes.values())


def _account_scene(
    entry: Mapping[str, object], group: str | None
) -> H702ACloudDiyScene | None:
    name = _text(entry.get("name")) or _text(entry.get("diyName"))
    if name is None:
        return None
    code = _number(entry.get("code"))
    if code is None:
        code = _number(entry.get("diyCode"))
    effects = entry.get("effectStr")
    effect_str: str | tuple[str, ...] | None = _text(effects)
    if isinstance(effects, list) and all(isinstance(item, str) for item in effects):
        effect_str = tuple(effects)
    return H702ACloudDiyScene(
        name,
        cloud_id=_number(entry.get("diyId")),
        diy_code=code,
        group=group,
        effect_str=effect_str,
        opcode_base64=_text(entry.get("diyOpCodeBase64")),
    )

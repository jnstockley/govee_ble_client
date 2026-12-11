"""Bounded JSON requests for the opt-in Govee cloud APIs."""

import asyncio
import json
from collections.abc import Mapping
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .exceptions import GoveeBLEError

_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


async def request_json(
    request: Request, timeout: float, operation: str, error_type: type[GoveeBLEError]
) -> Mapping[str, object]:
    """Run one request with an overall deadline and redact transport failures."""
    async with asyncio.timeout(timeout):
        return await asyncio.to_thread(
            _request_json, request, timeout, operation, error_type
        )


def _request_json(
    request: Request, timeout: float, operation: str, error_type: type[GoveeBLEError]
) -> Mapping[str, object]:
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            data = response.read(_MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        status = error.code
        error.close()
        raise error_type(f"Govee {operation} request failed (HTTP {status})") from None
    except (OSError, HTTPException, ValueError):
        raise error_type(f"Could not reach Govee for {operation}") from None
    if len(data) > _MAX_RESPONSE_BYTES:
        raise error_type(f"Govee {operation} response exceeded the size limit")
    try:
        document = json.loads(data)
    except ValueError:
        raise error_type(f"Govee {operation} response was not valid JSON") from None
    if not isinstance(document, Mapping):
        raise error_type(f"Govee {operation} response had an unexpected structure")
    return document

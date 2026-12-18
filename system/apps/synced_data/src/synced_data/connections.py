"""Files' Add connection backend, brought into Synced data (system/apps/files/src/files_app/connect.py and accounts.py).

The accounts this workspace may reach, read from the latchkey gateway's ``permissions/self``; the services it can be
connected to, from the gateway's ``services list`` and each service's ``permissions/available/<service>``; and the
permission request that connects one, which Imbue Studio holds for the user to approve. No credential enters the
workspace. Reached with the standard library, so the app needs no new dependency.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Final

from imbue.imbue_common.frozen_model import FrozenModel
from loguru import logger

_ENV_GATEWAY: Final[str] = "LATCHKEY_GATEWAY"
_ENV_GATEWAY_PASSWORD: Final[str] = "LATCHKEY_GATEWAY_PASSWORD"
_ENV_GATEWAY_PERMISSIONS_OVERRIDE: Final[str] = "LATCHKEY_GATEWAY_PERMISSIONS_OVERRIDE"
_HEADER_GATEWAY_PASSWORD: Final[str] = "X-Latchkey-Gateway-Password"
_HEADER_GATEWAY_PERMISSIONS_OVERRIDE: Final[str] = "X-Latchkey-Gateway-Permissions-Override"
_HEADER_DEVICE: Final[str] = "X-Latchkey-Device"
_TIMEOUT_SECONDS: Final[float] = 8.0
_CATALOG_READERS: Final[int] = 8


class GatewayError(Exception):
    """The gateway could not be reached, refused, or answered something unreadable."""


class ServiceInfo(FrozenModel):
    name: str
    data_type: str | None


# As Files names each known service, by the service name a scope starts with.
KNOWN_SERVICES: Final[Mapping[str, ServiceInfo]] = {
    "slack": ServiceInfo(name="Slack", data_type="slack"),
    "google-gmail": ServiceInfo(name="Gmail", data_type="email"),
    "google-calendar": ServiceInfo(name="Google Calendar", data_type="calendar"),
    "google-drive": ServiceInfo(name="Google Drive", data_type="drive"),
    "strava": ServiceInfo(name="Strava", data_type="strava"),
    "github": ServiceInfo(name="GitHub", data_type="github"),
    "linear": ServiceInfo(name="Linear", data_type="linear"),
    "notion": ServiceInfo(name="Notion", data_type="notion"),
    "discord": ServiceInfo(name="Discord", data_type="discord"),
}
_PLUMBING_PREFIXES: Final[tuple[str, ...]] = ("latchkey-self", "minds-", "desktop-egress")
_SCOPE_SUFFIXES: Final[tuple[str, ...]] = ("-api", "-mcp")


class ConnectedAccount(FrozenModel):
    key: str
    scope: str
    service: str
    account: str | None
    access: str
    permissions: tuple[str, ...]
    data_type: str | None = None


class ConnectedAccounts(FrozenModel):
    accounts: tuple[ConnectedAccount, ...]


class ServiceOffer(FrozenModel):
    service: str
    name: str
    scopes: tuple[str, ...]
    scope: str
    permission: str


class ServiceCatalog(FrozenModel):
    services: tuple[ServiceOffer, ...]


class ConnectionRequest(FrozenModel):
    service: str
    account: str | None = None


class FiledConnectionRequest(FrozenModel):
    request_id: str


def _gateway_call(method: str, path: str, body: object | None = None, device: str | None = None) -> object:
    base = os.environ.get(_ENV_GATEWAY, "").rstrip("/")
    if base == "":
        raise GatewayError("this workspace isn't connected to Imbue Studio")
    headers = {_HEADER_GATEWAY_PASSWORD: os.environ.get(_ENV_GATEWAY_PASSWORD, "")}
    override = os.environ.get(_ENV_GATEWAY_PERMISSIONS_OVERRIDE)
    if override:
        headers[_HEADER_GATEWAY_PERMISSIONS_OVERRIDE] = override
    if device is not None:
        headers[_HEADER_DEVICE] = device
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    request = urllib.request.Request(f"{base}/{path.lstrip('/')}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode() or "null")
    except urllib.error.HTTPError as error:
        raise GatewayError(f"the gateway answered {error.code}") from error
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise GatewayError(str(error)) from error


def _service_of(scope: str) -> ServiceInfo:
    parts = scope.split("-")
    for count in range(len(parts), 0, -1):
        known = KNOWN_SERVICES.get("-".join(parts[:count]))
        if known is not None:
            return known
    name = scope
    for suffix in _SCOPE_SUFFIXES:
        name = name.removesuffix(suffix)
    return ServiceInfo(name=" ".join(part.capitalize() for part in name.split("-")), data_type=None)


def _access_of(permissions: tuple[str, ...]) -> str:
    if "any" in permissions:
        return "Full access"
    if any(permission.endswith("-write-all") for permission in permissions):
        return "Read and change everything"
    if all(permission.endswith("-read-all") for permission in permissions):
        return "Read everything"
    return "Limited access"


def accounts_of(permissions: object) -> ConnectedAccounts:
    """The accounts a ``permissions/self`` answer grants, one per service and account, ordered by name."""
    merged: dict[tuple[str, str | None], tuple[str, ServiceInfo, list[str]]] = {}
    rules = permissions.get("rules", []) if isinstance(permissions, dict) else []
    for rule in rules if isinstance(rules, list) else []:
        for scope, granted in rule.items() if isinstance(rule, dict) else []:
            if not isinstance(scope, str) or ":" not in scope or scope.startswith(_PLUMBING_PREFIXES):
                continue
            service_scope, _colon, account = scope.partition(":")
            if service_scope == "" or "/" in account:
                continue
            info = _service_of(service_scope)
            held = merged.setdefault((info.name, account or None), (service_scope, info, []))
            for permission in granted if isinstance(granted, list) else []:
                if isinstance(permission, str) and permission not in held[2]:
                    held[2].append(permission)
    accounts = [
        ConnectedAccount(
            key=f"{name}:{account or ''}",
            scope=service_scope,
            service=name,
            account=account,
            access=_access_of(tuple(granted)),
            permissions=tuple(granted),
            data_type=info.data_type,
        )
        for (name, account), (service_scope, info, granted) in merged.items()
    ]
    accounts.sort(key=lambda listed: (listed.service.casefold(), listed.account or ""))
    return ConnectedAccounts(accounts=tuple(accounts))


def read_accounts() -> ConnectedAccounts:
    return accounts_of(_gateway_call("GET", "permissions/self"))


def _permission_of(permissions: object) -> str | None:
    names = [
        entry["name"]
        for entry in (permissions if isinstance(permissions, list) else [])
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    ]
    reading = [name for name in names if name.endswith("-read-all")]
    if reading:
        return reading[0]
    return "any" if "any" in names else (names[0] if names else None)


def offer_of(service: str, available: object) -> ServiceOffer | None:
    scopes = [scope for scope in (available if isinstance(available, list) else []) if isinstance(scope, dict)]
    names = tuple(scope["scope"] for scope in scopes if isinstance(scope.get("scope"), str))
    if not scopes or not names or not isinstance(scopes[0].get("scope"), str):
        return None
    permission = _permission_of(scopes[0].get("permissions"))
    if permission is None:
        return None
    known = KNOWN_SERVICES.get(service)
    display_name = scopes[0].get("display_name")
    name = known.name if known is not None else display_name if isinstance(display_name, str) else service
    return ServiceOffer(service=service, name=name, scopes=names, scope=scopes[0]["scope"], permission=permission)


def _read_offer(service: str) -> ServiceOffer | None:
    try:
        return offer_of(service, _gateway_call("GET", f"permissions/available/{urllib.parse.quote(service, safe='')}"))
    except GatewayError as error:
        logger.warning("Couldn't read what {} offers through the gateway: {}", service, error)
        return None


def read_catalog() -> ServiceCatalog:
    listed = _gateway_call("POST", "latchkey", {"command": "services list", "params": {}})
    services = listed.get("result") if isinstance(listed, dict) else None
    if not isinstance(services, list):
        raise GatewayError(f"the gateway listed the services as {listed!r}")
    names = [service for service in services if isinstance(service, str)]
    with ThreadPoolExecutor(max_workers=_CATALOG_READERS) as readers:
        offers = [offer for offer in readers.map(_read_offer, names) if offer is not None]
    return ServiceCatalog(services=tuple(sorted(offers, key=_offer_order)))


def _offer_order(offer: ServiceOffer) -> str:
    return offer.name.casefold()


def file_connection_request(offer: ServiceOffer, account: str | None) -> FiledConnectionRequest:
    payload: dict[str, object] = {"scope": offer.scope, "permissions": [offer.permission]}
    if account:
        payload["account"] = account
    body = {
        "agent_id": os.environ.get("MNGR_AGENT_ID", ""),
        "type": "predefined",
        "payload": payload,
        "rationale": f"Connect {offer.name} from Synced data, so this workspace can use your {offer.name} data.",
    }
    answer = _gateway_call("POST", "permission-requests", body, device="*")
    request_id = answer.get("request_id") if isinstance(answer, dict) else None
    if not isinstance(request_id, str) or request_id == "":
        raise GatewayError(f"the gateway filed the request as {answer!r}")
    return FiledConnectionRequest(request_id=request_id)

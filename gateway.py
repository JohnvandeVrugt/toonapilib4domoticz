"""Read-only Toon API gateway client and private credential storage (Linux)."""

import json
import math
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class GatewayError(Exception):
    """Error safe to show in Domoticz logs."""


class RateLimited(GatewayError):
    def __init__(self, retry_after):
        super().__init__("Toon gateway rate limited the request (HTTP 429)")
        try:
            delay = int(retry_after)
        except (ValueError, TypeError):
            try:
                delay = parsedate_to_datetime(retry_after).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                delay = 300
        self.delay = max(60, delay)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Profile:
    host: str
    tenant: str
    browser_params: dict
    token_fields: dict
    token_headers: dict


PROFILES = {
    "production": Profile(
        "https://api.toon.eu", "eneco", {"issuer": "identity.toon.eu"},
        {"issuer": "identity.toon.eu"}, {"issuer": "identity.toon.eu"},
    ),
    "acceptance": Profile(
        "https://api-acc.toon.eu", "eneco-acc", {"x_token_provider": "iWelcome"},
        {}, {"X-Token-Provider": "iWelcome"},
    ),
}


def authorize_url(environment, client_id, callback, state):
    profile = PROFILES[environment]
    query = urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": callback,
        "state": state, "tenant_id": profile.tenant, **profile.browser_params,
    })
    return profile.host + "/authorize?" + query


def request_json(stage, url, headers, *, fields=None):
    data = urlencode(fields).encode("ascii") if fields is not None else None
    request = Request(url, data=data, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            if response.status != 200:
                raise GatewayError(f"{stage} returned HTTP {response.status}")
            return json.load(response)
    except HTTPError as exc:
        exc.close()
        if exc.code == 429:
            raise RateLimited(exc.headers.get("Retry-After")) from None
        raise GatewayError(f"{stage} returned HTTP {exc.code}") from None
    except (URLError, OSError):
        raise GatewayError(f"{stage} connection failed") from None
    except (ValueError, UnicodeError):
        raise GatewayError(f"{stage} did not return valid JSON") from None


def required_text(value):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid text field")
    return value


def token_request(credentials, grant, **fields):
    profile = PROFILES[credentials["environment"]]
    payload = request_json(grant, profile.host + "/token", {
        "Content-Type": "application/x-www-form-urlencoded", **profile.token_headers,
    }, fields={
        "grant_type": grant, "client_id": credentials["client_id"],
        "client_secret": credentials["client_secret"], "tenant_id": profile.tenant,
        **profile.token_fields, **fields,
    })
    try:
        if not isinstance(payload, dict) or isinstance(payload.get("expires_in"), bool):
            raise ValueError
        lifetime = float(payload["expires_in"])
        if not math.isfinite(lifetime) or lifetime <= 0:
            raise ValueError
        return {
            "access_token": required_text(payload["access_token"]),
            "refresh_token": required_text(payload.get("refresh_token", fields.get("refresh_token"))),
            "expires_at": time.time() + lifetime,
        }
    except (KeyError, ValueError, TypeError, OverflowError):
        raise GatewayError(f"{grant} returned invalid token fields") from None


def api_get(credentials, path, *, agreement=None):
    headers = {"Authorization": "Bearer " + credentials["access_token"], "Accept": "application/json"}
    if agreement is not None:
        headers.update({"X-Agreement-ID": agreement["id"], "X-Common-Name": agreement["name"]})
    return request_json(
        "Toon " + ("status" if agreement else "agreements"),
        PROFILES[credentials["environment"]].host + "/toon/v3/" + path, headers,
    )


def agreements(credentials):
    entries = api_get(credentials, "agreements")
    if not isinstance(entries, list) or not entries:
        raise GatewayError("Toon returned no agreements")
    try:
        return [
            {"id": required_text(item["agreementId"]), "name": required_text(item["displayCommonName"])}
            for item in entries
        ]
    except (KeyError, TypeError, ValueError):
        raise GatewayError("Toon returned an invalid agreement") from None


@contextmanager
def locked_store(path):
    try:
        import fcntl
    except ImportError:
        raise GatewayError("Toon gateway token storage requires POSIX file locking") from None
    lock_fd = os.open(path.with_suffix(path.suffix + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save_store(path, credentials):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".toon-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(credentials, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_store(path, environment):
    with path.open(encoding="utf-8") as file:
        credentials = json.load(file)
    try:
        if credentials["environment"] != environment:
            raise GatewayError("Toon token store belongs to a different environment")
        for field in ("client_id", "client_secret", "access_token", "refresh_token"):
            required_text(credentials[field])
        for field in ("id", "name"):
            required_text(credentials["agreement"][field])
        if not math.isfinite(credentials["expires_at"]):
            raise ValueError
    except (KeyError, ValueError, TypeError, OverflowError):
        raise GatewayError("Invalid Toon token store; authorize again") from None
    return credentials


def poll(path, environment):
    try:
        with locked_store(path):
            credentials = load_store(path, environment)
            if credentials["expires_at"] <= time.time() + 60:
                credentials.update(token_request(
                    credentials, "refresh_token", refresh_token=credentials["refresh_token"],
                ))
                save_store(path, credentials)
    except FileNotFoundError:
        raise GatewayError("Toon token store missing; run the authorization helper") from None
    except (OSError, ValueError):
        raise GatewayError("Cannot read or update private Toon token store") from None
    agreement = credentials["agreement"]
    return api_get(credentials, quote(agreement["id"], safe="") + "/status", agreement=agreement)


def thermostat_readings(status):
    try:
        info = status["thermostatInfo"]
        values = (info["currentDisplayTemp"], info["currentSetpoint"])
        if any(isinstance(value, bool) for value in values):
            raise ValueError
        temperature, setpoint = (float(value) / 100 for value in values)
        if not all(math.isfinite(value) for value in (temperature, setpoint)):
            raise ValueError
        return temperature, setpoint
    except (KeyError, TypeError, ValueError, OverflowError):
        raise GatewayError("Toon status did not include valid thermostat readings") from None


def meter_readings(status, section, *fields):
    if not isinstance(status, dict):
        raise GatewayError("Toon status was not a JSON object")
    usage = status.get(section)
    if usage is None or usage == {}:
        return None
    try:
        values = tuple(Decimal(str(usage[field])) for field in fields)
        if any(not value.is_finite() or not 0 <= value <= 2**63 - 1 or
               value != value.to_integral_value() for value in values):
            raise ValueError
        return tuple(int(value) for value in values)
    except (KeyError, TypeError, InvalidOperation, ValueError):
        raise GatewayError(f"Toon status did not include valid {section} meter readings") from None

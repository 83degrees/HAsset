"""Bounded reads from the Home Assistant Core proxy on Supervisor."""

from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import logging
import os
import re
import socket
import threading
import time

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as websocket_connect

_CORE_HOST = "supervisor"
_CORE_PORT = 80
_WEBSOCKET_URL = "ws://supervisor/core/websocket"
_SINGLE_REPLY_BYTES = 8 * 1024 * 1024
_GROUP_REPLY_BYTES = 256 * 1024
_REQUEST_TIMEOUT = 8
_ATTEMPT_REQUESTS = 2048
_ATTEMPT_BYTES = 96 * 1024 * 1024
BATCH_SIZE = 128
_GROUP_DOMAINS = frozenset({
    "binary_sensor", "button", "calendar", "cover", "event", "fan", "group",
    "light", "lock", "media_player", "notify", "sensor", "switch", "valve",
})
_DOMAIN = re.compile(r"(?!.*__)[a-z0-9](?:[a-z0-9_]{0,126}[a-z0-9])?")
_ENTITY_ID = re.compile(r"[a-z0-9](?:[a-z0-9_]{0,253}[a-z0-9])?")
_CORE_VERSION = re.compile(r"2026\.(?:11|12)\.(?:0|[1-9][0-9]*)")
_READ_WITHOUT_PARAMETERS = frozenset({
    "config_entries/get", "config/device_registry/list", "config/entity_registry/list",
    "config/area_registry/list", "entity/source",
})
_SOCKET_LOG = logging.Logger("hasset.observation.socket", level=logging.CRITICAL + 1)


class CaptureError(Exception):
    """A refresh failure with a fixed, safe category suitable for persistence."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class GroupEvidence:
    members: tuple[str, ...] | None
    source: str
    friendly_name: str | None = None
    members_supplied: bool = False


def valid_domain(value):
    return isinstance(value, str) and _DOMAIN.fullmatch(value) is not None


def valid_entity_id(value):
    if not isinstance(value, str):
        return False
    domain, _, object_id = value.partition(".")
    return valid_domain(domain) and _ENTITY_ID.fullmatch(object_id) is not None


def native_group(entity_id, source):
    return valid_entity_id(entity_id) and source == "group" and entity_id.partition(".")[0] in _GROUP_DOMAINS


def member_ids(value):
    if not isinstance(value, list) or not all(valid_entity_id(item) for item in value):
        raise CaptureError("invalid_group_members")
    return tuple(sorted(set(value)))


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise CaptureError("malformed_reply")
    return result


def _invalid_constant(_value):
    raise CaptureError("malformed_reply")


def _document(value):
    try:
        parsed = json.loads(value, object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise CaptureError("malformed_reply") from None
    if not isinstance(parsed, dict):
        raise CaptureError("malformed_reply")
    return parsed


def _safe_batch(values, validator):
    return (
        isinstance(values, (tuple, list))
        and 0 < len(values) <= BATCH_SIZE
        and all(validator(value) for value in values)
        and len(set(values)) == len(values)
    )


def _shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class CoreReads:
    """A single authenticated socket and a shared time, byte and request budget."""

    def __init__(self, *, time_limit=90):
        self._deadline = time.monotonic() + time_limit
        self._request_count = 0
        self._received_bytes = 0
        self._token = None
        self._socket = None
        self._groups = frozenset()
        self._group_requests = set()
        self._reported_groups = {}
        self.version = None

    def _remaining(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureError("timeout")
        return min(remaining, _REQUEST_TIMEOUT)

    @contextmanager
    def _connect_socket(self, *, protect_request):
        try:
            with socket.create_connection((_CORE_HOST, _CORE_PORT), timeout=self._remaining()) as sock:
                cap = self._remaining() if protect_request else self._deadline - time.monotonic()
                timer = threading.Timer(max(0, cap), _shutdown, (sock,))
                timer.daemon = True
                timer.start()
                try:
                    yield sock
                finally:
                    timer.cancel()
        except TimeoutError:
            raise CaptureError("timeout") from None
        except OSError:
            self._remaining()
            raise CaptureError("transport") from None

    @contextmanager
    def session(self):
        self._token = os.environ.get("SUPERVISOR_TOKEN")
        if not self._token or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", self._token):
            self._token = None
            raise CaptureError("authentication")
        try:
            with self._connect_socket(protect_request=False) as sock:
                # A preconnected socket prevents the client from following redirects.
                # Disable ambient proxies and frame logging, including from debug handlers.
                with websocket_connect(
                    _WEBSOCKET_URL, sock=sock, proxy=None, compression=None,
                    open_timeout=self._remaining(), close_timeout=1, ping_interval=None,
                    max_size=_SINGLE_REPLY_BYTES, max_queue=2, logger=_SOCKET_LOG,
                ) as connection:
                    self._socket = connection
                    hello = self._receive()
                    version = hello.get("ha_version")
                    if hello.get("type") != "auth_required":
                        raise CaptureError("authentication")
                    if not isinstance(version, str) or not _CORE_VERSION.fullmatch(version):
                        raise CaptureError("unsupported_core_version")
                    self.version = version
                    self._send({"type": "auth", "access_token": self._token})
                    authentication = self._receive()
                    if authentication.get("type") != "auth_ok" or authentication.get("ha_version") != version:
                        raise CaptureError("authentication")
                    yield self
        except TimeoutError:
            raise CaptureError("timeout") from None
        except (WebSocketException, UnicodeError, ValueError, EOFError):
            self._remaining()
            raise CaptureError("transport") from None
        finally:
            self._socket = None
            self._token = None

    def _consume_request(self):
        self._remaining()
        self._request_count += 1
        if self._request_count > _ATTEMPT_REQUESTS:
            raise CaptureError("request_limit")
        return self._request_count

    def _receive(self):
        payload = self._socket.recv(timeout=self._remaining())
        if not isinstance(payload, str):
            raise CaptureError("malformed_reply")
        self._count_bytes(len(payload.encode("utf-8")))
        return _document(payload)

    def _count_bytes(self, length):
        self._received_bytes += length
        if self._received_bytes > _ATTEMPT_BYTES:
            raise CaptureError("response_limit")

    def _send(self, data):
        self._remaining()
        self._socket.send(json.dumps(data, separators=(",", ":")))

    def read(self, command, **parameters):
        if command in _READ_WITHOUT_PARAMETERS:
            permitted = not parameters
        elif command == "manifest/list":
            permitted = not parameters or (
                parameters.keys() == {"integrations"}
                and _safe_batch(parameters["integrations"], valid_domain)
            )
        elif command == "config/entity_registry/get_entries":
            permitted = (
                parameters.keys() == {"entity_ids"}
                and _safe_batch(parameters["entity_ids"], valid_entity_id)
            )
        elif command == "extract_from_target":
            target = parameters.get("target")
            permitted = (
                parameters.keys() == {"target", "expand_group", "primary_entities_only"}
                and parameters["expand_group"] is True
                and parameters["primary_entities_only"] is False
                and isinstance(target, dict) and target.keys() == {"entity_id"}
                and valid_entity_id(target["entity_id"]) and target["entity_id"] in self._groups
            )
        else:
            permitted = False
        if not permitted:
            raise CaptureError("unsupported_read")
        request_id = self._consume_request()
        self._send({"type": command, "id": request_id, **parameters})
        reply = self._receive()
        if reply.get("type") != "result" or type(reply.get("id")) is not int or reply["id"] != request_id:
            raise CaptureError("malformed_reply")
        if reply.get("success") is not True:
            raise CaptureError("core_read_failed")
        if "result" not in reply:
            raise CaptureError("malformed_reply")
        return reply["result"]

    def begin_pass(self, native_sources):
        self._groups = frozenset(
            entity_id for entity_id, source in native_sources.items() if native_group(entity_id, source)
        )
        self._group_requests.clear()
        self._reported_groups.clear()

    def permit_reported_groups(self, candidates):
        self._reported_groups = dict(candidates)

    def group_members(self, entity_id, *, name_only=False):
        if (
            not valid_entity_id(entity_id)
            or entity_id not in self._groups and entity_id not in self._reported_groups
            or entity_id in self._group_requests
            or name_only and (not entity_id.startswith("lock.") or entity_id not in self._groups)
        ):
            raise CaptureError("unsupported_read")
        self._group_requests.add(entity_id)
        self._consume_request()
        try:
            with self._connect_socket(protect_request=True) as sock:
                connection = http.client.HTTPConnection(_CORE_HOST, _CORE_PORT, timeout=self._remaining())
                connection.sock = sock
                try:
                    connection.request(
                        "GET", f"/core/api/states/{entity_id}",
                        headers={"Authorization": f"Bearer {self._token}"},
                    )
                    with connection.getresponse() as response:
                        if response.status == 404:
                            return GroupEvidence(None, "state_not_found")
                        if response.status != 200:
                            raise CaptureError("group_read_failed")
                        expected_length = response.length
                        if expected_length is not None and expected_length > _GROUP_REPLY_BYTES:
                            raise CaptureError("response_limit")
                        payload = response.read(_GROUP_REPLY_BYTES + 1)
                        if len(payload) > _GROUP_REPLY_BYTES:
                            raise CaptureError("response_limit")
                        if expected_length is not None and len(payload) != expected_length:
                            raise CaptureError("malformed_reply")
                        self._count_bytes(len(payload))
                        state = _document(payload)
                        if entity_id in self._reported_groups:
                            return _reported_metadata(entity_id, state, self._reported_groups[entity_id])
                        return _group_metadata(entity_id, state, name_only=name_only)
                finally:
                    connection.close()
        except http.client.HTTPException:
            self._remaining()
            raise CaptureError("group_read_failed") from None


def _state_attributes(entity_id, state):
    attrs = state.get("attributes")
    if state.get("entity_id") != entity_id or not isinstance(attrs, dict):
        raise CaptureError("malformed_reply")
    return attrs


def _friendly_name(attrs):
    value = attrs.get("friendly_name")
    if (
        isinstance(value, str) and value.strip() and len(value) <= 8192
        and "\x00" not in value and not any(0xD800 <= ord(character) <= 0xDFFF for character in value)
    ):
        return value
    return None


def _group_metadata(entity_id, state, *, name_only=False):
    attrs = _state_attributes(entity_id, state)
    if attrs.get("restored") is True:
        return GroupEvidence(None, "restored")
    name = _friendly_name(attrs)
    if not name_only:
        if entity_id.startswith("lock.") and "group_entities" in attrs:
            return GroupEvidence(member_ids(attrs["group_entities"]), "state_group_entities", name)
        if "entity_id" in attrs:
            return GroupEvidence(member_ids(attrs["entity_id"]), "state_entity_id", name)
    return GroupEvidence(None, "state_members_unavailable", name)


def reported_member_ids(entity_id, value):
    domain = entity_id.partition(".")[0]
    if (
        not isinstance(value, list) or len(value) > 50_000
        or any(
            not valid_entity_id(member) or member.partition(".")[0] != domain or member == entity_id
            for member in value
        )
    ):
        return None
    return tuple(sorted(set(value)))


def _reported_metadata(entity_id, state, candidate):
    attrs = _state_attributes(entity_id, state)
    if attrs.get("restored") is True:
        return GroupEvidence(None, "restored")
    producer, device_type = candidate
    if producer == "hue" and (
        attrs.get("is_hue_group") is not True or attrs.get("hue_type") != device_type
    ):
        return GroupEvidence(None, "hue_markers_unavailable")
    member_field = "entity_id" if producer == "hue" else "group_entities"
    members = reported_member_ids(entity_id, attrs.get(member_field))
    source = f"state_{member_field}" if members is not None else "state_members_unavailable"
    return GroupEvidence(members, source, _friendly_name(attrs), member_field in attrs)

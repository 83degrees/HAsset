
"""Private, bounded Excel stage storage for HAsset's single App worker."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
import hmac
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock
from time import time
from uuid import uuid4

_MAX_STAGES = 4
_MAX_STAGE_BYTES = 64 * 1024**2
_STAGE_SECONDS = 15 * 60
_STAGE_NAME = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\.json\Z")
_TEMP_NAME = re.compile(r"\.stage-[a-z0-9_]+\.tmp\Z")


class StageUnavailable(RuntimeError):
    """An import stage is expired, unavailable, or belongs to another session."""


class StageCapacity(RuntimeError):
    """The import stage or parser has reached an App resource limit."""


def session_binding(secret, user, csrf):
    value = json.dumps([user, csrf], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hmac.new(secret, b"hasset-excel-stage-v1\0" + value, sha256).hexdigest()


@dataclass(frozen=True)
class Stage:
    identity: str
    binding: str
    issued: float
    expires: float
    data: dict
    receipt_id: str | None = None


class ExcelStageStore:
    def __init__(self, root: Path, *, clock: Callable = time):
        self.root = root
        self.clock = clock
        self._lock = RLock()
        self._parsing = None
        self._stages = {}
        if root.is_symlink() or root.resolve().is_relative_to(Path("/data").resolve()):
            raise StageUnavailable("Private Excel stage storage is unavailable.")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root.chmod(0o700)
        self.clear_at_startup()

    def clear_at_startup(self):
        with self._lock:
            self._stages.clear()
            for path in self.root.iterdir():
                if _STAGE_NAME.fullmatch(path.name) or _TEMP_NAME.fullmatch(path.name):
                    path.unlink(missing_ok=True)

    def _path(self, identity):
        name = identity + ".json"
        if not _STAGE_NAME.fullmatch(name):
            raise StageUnavailable("This Excel stage is unavailable. Upload the workbook again.")
        return self.root / name

    def _read(self, path):
        try:
            if path.is_symlink() or path.stat().st_size > _MAX_STAGE_BYTES:
                raise ValueError
            with path.open("rb") as stream:
                return Stage(**json.load(stream))
        except (OSError, TypeError, ValueError) as error:
            raise StageUnavailable("This Excel stage is unavailable. Upload the workbook again.") from None

    def _write(self, stage):
        document = {
            "identity": stage.identity, "binding": stage.binding, "issued": stage.issued,
            "expires": stage.expires, "data": stage.data, "receipt_id": stage.receipt_id,
        }
        encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="wb", prefix=".stage-", suffix=".tmp", dir=self.root, delete=False,
            ) as stream:
                temporary = Path(stream.name)
                written = 0
                for chunk in encoder.iterencode(document):
                    binary = chunk.encode("utf-8")
                    written += len(binary)
                    if written > _MAX_STAGE_BYTES:
                        raise StageCapacity("The prepared workbook exceeds the private stage limit.")
                    stream.write(binary)
            temporary.replace(self._path(stage.identity))
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _active(self):
        for identity, stage in list(self._stages.items()):
            if stage.expires <= self.clock():
                self._path(identity).unlink(missing_ok=True)
                del self._stages[identity]
        return self._stages.values()


    @contextmanager
    def reserve_parser(self, binding, session_expires):
        """Reserve App capacity before the caller reads or parses the upload."""
        with self._lock:
            if self._parsing:
                raise StageCapacity("Another Excel workbook is being parsed. Try again after it finishes.")
            active = self._active()
            if len(active) >= _MAX_STAGES or any(hmac.compare_digest(binding, stage.binding) for stage in active):
                raise StageCapacity("Cancel an existing Excel stage or wait for it to expire.")
            issued = self.clock()
            seed = Stage(str(uuid4()), binding, issued, min(issued + _STAGE_SECONDS, session_expires), {})
            self.require_current(seed)
            self._parsing = seed.identity
        try:
            yield seed
        finally:
            with self._lock:
                self._parsing = None

    def save(self, seed, stage_data):
        with self._lock:
            if self._parsing != seed.identity or seed.identity in self._stages:
                raise StageUnavailable("There is no matching Excel upload in progress.")
            self.require_current(seed)
            self._write(replace(seed, data=stage_data))
            self._stages[seed.identity] = seed

    def require_current(self, stage):
        if stage.expires <= self.clock():
            raise StageUnavailable("This Excel stage has expired. Upload the workbook again.")

    @contextmanager
    def bound(self, identity, binding):
        """Keep cancel from racing a validated stage read or database confirmation."""
        with self._lock:
            self._active()
            entry = self._stages.get(identity)
            if entry is None or not hmac.compare_digest(entry.binding, binding):
                raise StageUnavailable("This Excel stage is unavailable. Upload the workbook again.")
            stage = self._read(self._path(identity))
            if stage.identity != identity or not hmac.compare_digest(stage.binding, binding):
                raise StageUnavailable("This Excel stage is unavailable. Upload the workbook again.")
            self.require_current(stage)
            yield stage

    def retain_receipt(self, stage):
        with self._lock:
            if stage.expires <= self.clock():
                self._path(stage.identity).unlink(missing_ok=True)
                self._stages.pop(stage.identity, None)
            else:
                self._write(replace(stage, data={}, receipt_id=stage.identity))

    def cancel(self, identity, binding):
        with self.bound(identity, binding):
            self._path(identity).unlink()
            del self._stages[identity]

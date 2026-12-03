"""Prepare App-private file metadata before dropping launcher privileges."""

from contextlib import ExitStack
import errno
import os
import stat
import sys

APP_ID = 10001
DB_NAME = "hasset.sqlite3"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class StorageError(RuntimeError):
    """Safe startup error with no host paths or App data."""


def _owner_supported(info):
    return info.st_uid in (0, APP_ID) and info.st_gid in (0, APP_ID)


def _private_mode(fd, info, mode):
    if (info.st_uid, info.st_gid) != (APP_ID, APP_ID):
        os.fchown(fd, APP_ID, APP_ID)
    if stat.S_IMODE(info.st_mode) != mode:
        os.fchmod(fd, mode)


def _inspect_file(name, directory, parent, stack):
    try:
        observed = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(observed.st_mode)
        or observed.st_nlink != 1
        or observed.st_dev != parent.st_dev
        or not _owner_supported(observed)
    ):
        raise StorageError(
            "Unsafe database or journal entry; verify the App-only recovery set"
        )
    fd = os.open(name, FILE_FLAGS, dir_fd=directory)
    stack.callback(os.close, fd)
    opened = os.fstat(fd)
    if (
        (opened.st_dev, opened.st_ino) != (observed.st_dev, observed.st_ino)
        or not stat.S_ISREG(opened.st_mode)
        or opened.st_nlink != 1
        or not _owner_supported(opened)
    ):
        raise StorageError("Database or journal changed during storage preparation")
    return fd, opened


def prepare_storage():
    if os.geteuid() != 0:
        raise StorageError("Storage preparation must run in the privileged launcher")
    with ExitStack() as stack:
        mount = os.open("/data", DIR_FLAGS)
        stack.callback(os.close, mount)
        if os.fstatvfs(mount).f_flag & os.ST_RDONLY:
            raise StorageError("App-private data mount is read-only")
        try:
            os.mkdir("hasset", 0o700, dir_fd=mount)
        except FileExistsError:
            pass
        directory = os.open("hasset", DIR_FLAGS, dir_fd=mount)
        stack.callback(os.close, directory)
        parent = os.fstat(directory)
        if (
            parent.st_dev != os.fstat(mount).st_dev
            or not _owner_supported(parent)
            or parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            raise StorageError("Unsafe App-private database directory")
        for suffix in ("-wal", "-shm"):
            try:
                os.stat(DB_NAME + suffix, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise StorageError(
                "Unexpected SQLite WAL sidecar; preserve it and verify the App-only recovery set"
            )

        database = _inspect_file(DB_NAME, directory, parent, stack)
        journal = _inspect_file(DB_NAME + "-journal", directory, parent, stack)
        if database is None and journal is not None:
            raise StorageError(
                "SQLite journal has no database; preserve it and verify the App-only recovery set"
            )
        # Only exact, validated names are normalized. SQLite recovers a hot
        # rollback journal as the App user. The launcher never reads its content.
        _private_mode(directory, parent, 0o700)
        for entry in (database, journal):
            if entry is not None:
                fd, info = entry
                _private_mode(fd, info, 0o600)


def main():
    try:
        prepare_storage()
    except OSError as error:
        category = errno.errorcode.get(error.errno, "UNKNOWN")
        print(f"HAsset storage preparation failed ({category})", file=sys.stderr)
        return 1
    except StorageError as error:
        print(f"HAsset storage preparation stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

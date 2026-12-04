"""Exercise the running container using synthetic Ingress requests."""

from contextlib import closing
from datetime import datetime, timedelta
from http.client import HTTPConnection
import json
import sys
import time

PREFIX = "/api/hassio_ingress/smoke_test"
HEADERS = {"X-Ingress-Path": PREFIX, "X-Remote-User-Id": "synthetic-test-user"}


def request(path: str, headers: dict[str, str]) -> tuple[int, bytes]:
    with closing(HTTPConnection("172.30.32.3", 8099, timeout=2)) as connection:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()


def main() -> None:
    for _ in range(30):
        try:
            status, body = request("/diagnostics", HEADERS)
            break
        except OSError:
            time.sleep(1)
    else:
        raise SystemExit("App failed to start listening")

    if sys.argv[1] == "allowed":
        schema_version = int(sys.argv[2]) if len(sys.argv) > 2 else 2
        with open("/opt/hasset/build.json", encoding="utf-8") as identity:
            assert status == 200
            diagnostics = json.loads(body)
            initialized_at = diagnostics.pop("initialized_at")
            assert datetime.fromisoformat(initialized_at).utcoffset() == timedelta(0)
            assert diagnostics == {**json.load(identity), "schema_version": schema_version}
        assert request("/diagnostics", {"X-Ingress-Path": PREFIX})[0] == 403
        status, body = request("/reconciliation", HEADERS)
        assert status == 200 and b"<h1>Reconciliation</h1>" in body
        assert f'{PREFIX}/static/shell.css'.encode() in body
        assert request("/static/shell.css", HEADERS)[0] == 200
        print(initialized_at)
    else:
        assert status == 403
        forged = {**HEADERS, "X-Forwarded-For": "172.30.32.2"}
        assert request("/diagnostics", forged)[0] == 403


if __name__ == "__main__":
    main()

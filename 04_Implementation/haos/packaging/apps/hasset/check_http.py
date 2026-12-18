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
        schema_version = int(sys.argv[2]) if len(sys.argv) > 2 else 4
        with open("/opt/hasset/build.json", encoding="utf-8") as identity:
            assert status == 200
            diagnostics = json.loads(body)
            initialized_at = diagnostics.pop("initialized_at")
            assert datetime.fromisoformat(initialized_at).utcoffset() == timedelta(0)
            assert diagnostics == {**json.load(identity), "schema_version": schema_version}
        assert request("/diagnostics", {"X-Ingress-Path": PREFIX})[0] == 403
        mode = sys.argv[3] if len(sys.argv) > 3 else None
        if mode:
            base = "/settings/catalogue-migration"
            status, body = request(base, HEADERS)
            assert status == 200 and b"Prepared from schema" in body and b"Verified" in body
            assert request(base + "/intent", HEADERS)[0] == 303
            assert request(base + "/activation-inventory", HEADERS)[0] == 303
            assert request("/catalogue/assets", HEADERS)[0] == 200
            if mode == "active-before":
                assert b"Catalogue mode is staged" in body and b"Download staging Analysis v2" in body
            else:
                assert b"Catalogue mode is active." in body and b"View active catalogue Assets" in body
                assert b"Historical migration preparation." in body and b"Current database schema" in body
                assert b"Current database table inventory" in body and b"Current Expected Entity records" in body
                assert b"Download staging Analysis v2" not in body and b"Review catalogue intent" not in body
        status, body = request("/catalogue/reconciliation" if mode else "/reconciliation", HEADERS)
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

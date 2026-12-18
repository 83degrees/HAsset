"""Route test clients through the same external path the browser sees."""

from flask.testing import FlaskClient
from werkzeug.datastructures import Headers

from hasset.web import INGRESS_PREFIX, create_app as create_ingress_app


class IngressClient(FlaskClient):
    def open(self, *args, **kwargs):
        headers = Headers(kwargs.get("headers"))
        environ = kwargs.get("environ_overrides") or {}
        prefix = environ.get("HTTP_X_INGRESS_PATH", headers.get("X-Ingress-Path", ""))
        if INGRESS_PREFIX.fullmatch(prefix) and args and isinstance(args[0], str):
            path = args[0]
            if path.startswith("/") and not path.startswith(prefix + "/"):
                args = (prefix + path, *args[1:])
        return super().open(*args, **kwargs)


def create_app(*args, **kwargs):
    app = create_ingress_app(*args, **kwargs)
    original = app.wsgi_app

    def forward(environ, start_response):
        path = environ["PATH_INFO"]
        prefix = environ.get("HTTP_X_INGRESS_PATH", "")
        if INGRESS_PREFIX.fullmatch(prefix) and path.startswith(prefix + "/"):
            environ["PATH_INFO"] = path[len(prefix):]
        return original(environ, start_response)

    app.wsgi_app = forward
    app.test_client_class = IngressClient
    return app

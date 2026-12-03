FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS python-base

FROM python-base AS build
WORKDIR /build-input
COPY . .
RUN python -B build_identity.py /build-input /hasset-build.json \
    && python -m pip install --disable-pip-version-check --no-cache-dir \
        --only-binary=:all: --require-hashes --prefix=/runtime -r requirements.lock

FROM python-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/hasset
COPY --from=build /runtime/ /usr/local/
COPY --from=build /hasset-build.json build.json
COPY --from=build /build-input/hasset/ hasset/
COPY --from=build /build-input/run.sh run.sh
RUN command -v setpriv
ENTRYPOINT ["/bin/sh", "/opt/hasset/run.sh"]

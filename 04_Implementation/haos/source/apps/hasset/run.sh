#!/bin/sh
set -eu

if [ "$#" -eq 0 ]; then
    umask 077
    if [ -L /data/hasset ]; then
        echo 'HAsset data directory must not be a symbolic link' >&2
        exit 1
    fi
    install -d -m 0700 -o 10001 -g 10001 /data/hasset
    exec setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs \
        /bin/sh /opt/hasset/run.sh serve
fi

if [ "$#" -ne 1 ] || [ "$1" != serve ] || [ "$(id -u)" != 10001 ]; then
    echo 'HAsset must run as its unprivileged application user' >&2
    exit 1
fi

umask 077
python -m hasset.startup
exec gunicorn --bind 0.0.0.0:8099 --workers 1 --worker-class sync \
    --no-control-socket --graceful-timeout 30 --forwarded-allow-ips '' --forwarder-headers '' \
    'hasset.web:create_app()'

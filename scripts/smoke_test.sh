#!/usr/bin/env bash
# Container smoke test: run the image with an *arbitrary* UID and GID 0
# and confirm it can write objects and the SQLite database,
# and serve the S3 API in devAuth mode.
set -euo pipefail

IMAGE="${IMAGE:-ampari:local}"
RANDOM_UID="${RANDOM_UID:-4242526}"
PORT="${PORT:-9000}"
NAME="ampari-smoke-$$"
VOL="ampari-smoke-data-$$"

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker volume rm "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker volume create "$VOL" >/dev/null
# Make the named volume writable by GID 0 (as a bind mount would need too).
docker run --rm -v "$VOL":/data busybox sh -c 'chgrp -R 0 /data && chmod -R g+rwX /data'

echo "==> starting container as --user ${RANDOM_UID}:0"
docker run -d --name "$NAME" \
    --user "${RANDOM_UID}:0" \
    -e AMPARI_DEV_AUTH=true \
    -p "${PORT}:9000" \
    -v "$VOL":/data \
    "$IMAGE" >/dev/null

echo "==> waiting for /healthz"
for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
curl -fsS "http://127.0.0.1:${PORT}/healthz" >/dev/null || {
    echo "healthz never became ready"; docker logs "$NAME"; exit 1; }

echo "==> exercising the S3 API with boto3 (devAuth)"
python - "$PORT" <<'PY'
import sys
import boto3
from botocore.config import Config

port = sys.argv[1]
c = boto3.client(
    "s3",
    endpoint_url=f"http://127.0.0.1:{port}",
    aws_access_key_id="smoke",
    aws_secret_access_key="smoke",
    region_name="local",
    config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
)
c.put_object(Bucket="smoke", Key="hello.txt", Body=b"it works")
body = c.get_object(Bucket="smoke", Key="hello.txt")["Body"].read()
assert body == b"it works", body
print("smoke: put/get OK")
PY

echo "==> verifying the SQLite database was written to the volume"
docker run --rm -v "$VOL":/data busybox sh -c 'test -f /data/ampari.db && echo "smoke: sqlite db present"'

echo "SMOKE TEST PASSED"

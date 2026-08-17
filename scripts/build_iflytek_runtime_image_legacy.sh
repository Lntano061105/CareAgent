#!/usr/bin/env bash
set -euo pipefail

BASE_IMAGE="${SMARTCARE_VOICE_BASE_IMAGE:-dockerproxy.net/library/ubuntu:22.04}"
TARGET_IMAGE="${SMARTCARE_VOICE_IMAGE:-smartcare-iflytek-voice:ubuntu22.04}"
BUILDER_NAME="smartcare-iflytek-image-build"

cleanup() {
  docker rm -f "${BUILDER_NAME}" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

docker run -d \
  --name "${BUILDER_NAME}" \
  --security-opt seccomp=unconfined \
  "${BASE_IMAGE}" \
  sleep infinity >/dev/null

docker exec "${BUILDER_NAME}" sh -c \
  'apt-get update && apt-get install -y --no-install-recommends alsa-utils ca-certificates libstdc++6 python3 python3-pip && python3 -m pip install --no-cache-dir --only-binary=:all: webrtcvad-wheels==2.0.14 && rm -rf /var/lib/apt/lists/*'

docker commit \
  --change 'ENV PYTHONPATH=/workspace/src PYTHONUNBUFFERED=1' \
  --change 'WORKDIR /workspace' \
  "${BUILDER_NAME}" \
  "${TARGET_IMAGE}" >/dev/null

echo "讯飞语音隔离运行镜像已构建：${TARGET_IMAGE}"

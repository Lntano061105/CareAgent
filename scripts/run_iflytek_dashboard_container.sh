#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
IMAGE="${SMARTCARE_VOICE_IMAGE:-smartcare-iflytek-voice:ubuntu22.04}"
CONTAINER_NAME="${SMARTCARE_VOICE_CONTAINER:-smartcare-dashboard}"
DATABASE="${SMARTCARE_DASHBOARD_DB:-data/dashboard_live.db}"
HOST="${SMARTCARE_DASHBOARD_HOST:-127.0.0.1}"
PORT="${SMARTCARE_DASHBOARD_PORT:-8765}"
VOICE_USER="${SMARTCARE_VOICE_USER:-expert_demo}"
CLEAR_SKILLS_ON_START="${SMARTCARE_CLEAR_SKILLS_ON_START:-true}"

if [[ ! -c /dev/snd/controlC0 ]]; then
  echo "没有检测到/dev/snd板卡声卡设备。" >&2
  exit 1
fi

AUDIO_GID="$(stat -c '%g' /dev/snd/controlC0)"
RESET_ARGS=()
if [[ "${CLEAR_SKILLS_ON_START,,}" == "true" || "${CLEAR_SKILLS_ON_START}" == "1" ]]; then
  RESET_ARGS=(
    --clear-skills-on-start
    --confirm-clear-skills DELETE_ALL_SMARTCARE_SKILLS
  )
fi

exec docker run --rm \
  --name "${CONTAINER_NAME}" \
  --network host \
  --volume /dev/snd:/dev/snd \
  --device-cgroup-rule 'c 116:* rmw' \
  --group-add "${AUDIO_GID}" \
  --user "$(id -u):$(id -g)" \
  --env-file "${PROJECT_ROOT}/.env" \
  --env HOME=/tmp/smartcare-home \
  --volume /etc/localtime:/etc/localtime:ro \
  --volume "${PROJECT_ROOT}:/workspace" \
  --tmpfs /tmp:rw,nosuid,nodev,size=128m \
  --workdir /workspace \
  "${IMAGE}" \
  python3 -m smartcare_agent.dashboard \
  --db "${DATABASE}" \
  --host "${HOST}" \
  --port "${PORT}" \
  --board-voice \
  --voice-wake \
  --voice-user "${VOICE_USER}" \
  "${RESET_ARGS[@]}" \
  "$@"

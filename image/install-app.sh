#!/bin/bash
# First install of the application archive on a Raspberry Pi.
# Does not replace an existing /etc/ptz-controller/config.yaml.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
if [[ "${EUID}" -ne 0 ]]; then
  echo "install.sh must run as root (sudo)." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  python3 \
  python3-venv \
  python3-pip \
  python3-setuptools \
  python3-wheel \
  python3-evdev \
  python3-serial \
  python3-yaml \
  python3-systemd \
  ca-certificates

exec python3 "$ROOT/image/ptz-update" --from-dir "$ROOT" --install

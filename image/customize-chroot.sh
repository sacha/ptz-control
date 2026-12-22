#!/bin/bash
# Runs inside the Raspberry Pi OS rootfs (aarch64 via qemu-user-static).
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
export LANG=C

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

python3 -m venv --system-site-packages /opt/ptz-controller
/opt/ptz-controller/bin/python -m pip install --no-deps --no-build-isolation /tmp/ptz-src

if ! getent passwd ptz >/dev/null; then
  adduser --system --group --home /nonexistent --no-create-home \
    --shell /usr/sbin/nologin ptz
fi
adduser ptz dialout
adduser ptz input

install -d -o root -g ptz -m 0770 /etc/ptz-controller
install -o root -g ptz -m 0660 /tmp/ptz-src/config/config.example.yaml /etc/ptz-controller/config.yaml
install -m 0755 /tmp/ptz-src/image/ptz-install-boot-config /usr/local/sbin/ptz-install-boot-config
install -m 0755 /tmp/ptz-src/image/ptz-update /usr/local/sbin/ptz-update
install -d -m 0755 /usr/local/lib/ptz-controller
install -m 0755 /tmp/ptz-src/image/ptz-update /usr/local/lib/ptz-controller/ptz-update
install -m 0644 /tmp/ptz-src/image/ptz-controller.service /etc/systemd/system/ptz-controller.service
install -m 0644 /tmp/ptz-src/image/ptz-firstboot.service /etc/systemd/system/ptz-firstboot.service
mkdir -p /etc/systemd/system/multi-user.target.wants
ln -sfn /etc/systemd/system/ptz-controller.service \
  /etc/systemd/system/multi-user.target.wants/ptz-controller.service
ln -sfn /etc/systemd/system/ptz-firstboot.service \
  /etc/systemd/system/multi-user.target.wants/ptz-firstboot.service
ln -sfn /opt/ptz-controller/bin/ptz-controller /usr/local/bin/ptz-controller

/opt/ptz-controller/bin/ptz-controller --help >/dev/null
/opt/ptz-controller/bin/python -c "import evdev, serial, yaml, ptz_controller, systemd.journal"

apt-get clean
rm -rf /var/lib/apt/lists/*

#!/bin/bash
# Build a flashable Raspberry Pi OS Lite image with ptz-controller installed.
#
# This customizes the published Lite image under qemu-user-static. That is the
# path that runs on GitHub-hosted ubuntu-24.04 (x86_64). pi-gen also runs there
# but rebuilds the whole OS. rpi-image-gen's supported host is arm64 Debian,
# which the standard GitHub runner is not.
#
# The script was not executed in the environment that added it. The workflow
# is the thing that downloads the image, checks the published SHA256, and runs
# this file as root.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${WORK:-$ROOT/build/image}"
DIST="${DIST:-$ROOT/dist}"
RELEASE_TAG="${RELEASE_TAG:-}"
HELPER="$ROOT/image/package-version.py"
APP_SRC="$WORK/app-src"
BASE_URL="${BASE_URL:-https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-12-18}"
IMAGE_XZ="${IMAGE_XZ:-2026-12-18-raspios-trixie-arm64-lite.img.xz}"
# SHA256 published next to that image on 2026-12-18.
EXPECTED_SHA256="${EXPECTED_SHA256:-f825dceb1d0e3429b920a51cd21fb41a20d806e1f4c13290830c320729cc9ccf}"
OUTPUT_NAME="${OUTPUT_NAME:-ptz-controller-raspios-trixie-arm64-lite.img.xz}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "image/build-image.sh must run as root (sudo)." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  qemu-user-static \
  wget \
  xz-utils \
  e2fsprogs \
  dosfstools \
  parted \
  kpartx \
  ca-certificates

mkdir -p "$WORK" "$DIST"
cd "$WORK"

wget -c -O "$IMAGE_XZ" "$BASE_URL/$IMAGE_XZ"
wget -O "$IMAGE_XZ.sha256" "$BASE_URL/$IMAGE_XZ.sha256"
echo "${EXPECTED_SHA256}  ${IMAGE_XZ}" | sha256sum -c -
sha256sum -c "$IMAGE_XZ.sha256"

IMG="$WORK/ptz.img"
xz -dc "$IMAGE_XZ" > "$IMG"
truncate -s +512M "$IMG"

MNT="$WORK/mnt"
mkdir -p "$MNT"
LOOP=""
cleanup() {
  set +e
  if [[ -d "$MNT" ]]; then
    mountpoint -q "$MNT/dev/pts" && umount "$MNT/dev/pts"
    mountpoint -q "$MNT/dev" && umount "$MNT/dev"
    mountpoint -q "$MNT/sys" && umount "$MNT/sys"
    mountpoint -q "$MNT/proc" && umount "$MNT/proc"
    mountpoint -q "$MNT/boot/firmware" && umount "$MNT/boot/firmware"
    mountpoint -q "$MNT/boot" && umount "$MNT/boot"
    mountpoint -q "$MNT" && umount "$MNT"
  fi
  if [[ -n "$LOOP" ]]; then
    losetup -d "$LOOP" || true
  fi
  set -e
}
trap cleanup EXIT

LOOP="$(losetup --find --show --partscan "$IMG")"
echo ", +" | sfdisk --no-reread -N 2 "$LOOP"
losetup -d "$LOOP"
LOOP="$(losetup --find --show --partscan "$IMG")"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  [[ -b "${LOOP}p1" && -b "${LOOP}p2" ]] && break
  sleep 0.5
done
if [[ ! -b "${LOOP}p2" ]]; then
  echo "root partition ${LOOP}p2 did not appear" >&2
  exit 1
fi

e2fsck -f -y "${LOOP}p2"
resize2fs "${LOOP}p2"
mount "${LOOP}p2" "$MNT"

if [[ -d "$MNT/boot/firmware" ]]; then
  mount "${LOOP}p1" "$MNT/boot/firmware"
else
  mkdir -p "$MNT/boot"
  mount "${LOOP}p1" "$MNT/boot"
fi

mount -t proc proc "$MNT/proc"
mount -t sysfs sys "$MNT/sys"
mount --bind /dev "$MNT/dev"
mount --bind /dev/pts "$MNT/dev/pts"

cp /usr/bin/qemu-aarch64-static "$MNT/usr/bin/qemu-aarch64-static"
install -m 0755 "$ROOT/image/customize-chroot.sh" "$MNT/tmp/ptz-customize.sh"
rm -rf "$APP_SRC" "$MNT/tmp/ptz-src"
mkdir -p "$APP_SRC" "$MNT/tmp/ptz-src"
tar -C "$ROOT" \
  --exclude build --exclude dist --exclude .git --exclude .venv \
  -cf - . | tar -C "$APP_SRC" -xf -
if [[ "$RELEASE_TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  python3 "$HELPER" --root "$APP_SRC" check-release --tag "$RELEASE_TAG"
else
  python3 "$HELPER" --root "$APP_SRC" stamp-non-release --marker dev
fi
tar -C "$APP_SRC" -cf - . | tar -C "$MNT/tmp/ptz-src" -xf -

# The runner's resolv.conf is often 127.0.0.53, which the chroot cannot use.
# Restore whatever the image shipped so the Pi does not keep this resolver.
resolv_restore=""
if [[ -L "$MNT/etc/resolv.conf" ]]; then
  resolv_restore="$(readlink "$MNT/etc/resolv.conf")"
  rm -f "$MNT/etc/resolv.conf"
  printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > "$MNT/etc/resolv.conf"
elif [[ -e "$MNT/etc/resolv.conf" ]]; then
  cp -a "$MNT/etc/resolv.conf" "$WORK/resolv.conf.image"
  printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > "$MNT/etc/resolv.conf"
fi

printf '#!/bin/sh\nexit 101\n' > "$MNT/usr/sbin/policy-rc.d"
chmod 0755 "$MNT/usr/sbin/policy-rc.d"

chroot "$MNT" /usr/bin/qemu-aarch64-static /bin/bash /tmp/ptz-customize.sh

rm -f "$MNT/usr/sbin/policy-rc.d"
rm -f "$MNT/usr/bin/qemu-aarch64-static"
rm -f "$MNT/tmp/ptz-customize.sh"
rm -rf "$MNT/tmp/ptz-src"
if [[ -n "$resolv_restore" ]]; then
  rm -f "$MNT/etc/resolv.conf"
  ln -s "$resolv_restore" "$MNT/etc/resolv.conf"
elif [[ -f "$WORK/resolv.conf.image" ]]; then
  mv "$WORK/resolv.conf.image" "$MNT/etc/resolv.conf"
fi

# Leave the official first-boot resize in place so the card expands.
sync
cleanup
trap - EXIT
LOOP=""

xz -T0 -6 -c "$IMG" > "$DIST/$OUTPUT_NAME"
sha256sum "$DIST/$OUTPUT_NAME" | tee "$DIST/$OUTPUT_NAME.sha256"
echo "wrote $DIST/$OUTPUT_NAME"

#!/bin/bash
# Build the application archive a Pi can install or pass to ptz-update.
# This is the app, the service files, and the updater. It is not a disk image.
#
# A vX.Y.Z VERSION is a release archive. The package version must match that
# tag, or the build stops. Any other VERSION is a merge or development
# archive: the package version is stamped with a local marker so it does not
# report the same plain version as a published release.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="${DIST:-$ROOT/dist}"
VERSION="${VERSION:-}"
HELPER="$ROOT/image/package-version.py"

if [[ -z "$VERSION" && "${GITHUB_REF_TYPE:-}" == "tag" && -n "${GITHUB_REF_NAME:-}" ]]; then
  VERSION="$GITHUB_REF_NAME"
fi

STAGE="$(mktemp -d)"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

# Stage under a temporary directory name first. The archive directory name
# depends on VERSION, which a development build fills in after stamping.
TREE="$STAGE/tree"
mkdir -p "$TREE/src" "$TREE/config" "$TREE/image" "$TREE/docs" "$DIST"
cp -a "$ROOT/src/ptz_controller" "$TREE/src/"
cp "$ROOT/pyproject.toml" "$TREE/pyproject.toml"
cp "$ROOT/README.md" "$TREE/README.md"
cp "$ROOT/config/config.example.yaml" "$TREE/config/config.example.yaml"
cp "$ROOT/docs/Visca command list 0714.xlsx" "$TREE/docs/"
cp "$ROOT/image/ptz-controller.service" "$TREE/image/"
cp "$ROOT/image/ptz-firstboot.service" "$TREE/image/"
cp "$ROOT/image/ptz-install-boot-config" "$TREE/image/"
cp "$ROOT/image/ptz-update" "$TREE/image/"
install -m 0755 "$ROOT/image/install-app.sh" "$TREE/install.sh"

if [[ "$VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  python3 "$HELPER" --root "$TREE" check-release --tag "$VERSION"
elif [[ -z "$VERSION" ]]; then
  VERSION="$(python3 "$HELPER" --root "$TREE" stamp-non-release --marker dev)"
else
  marker="$(python3 "$HELPER" non-release-marker --label "$VERSION")"
  python3 "$HELPER" --root "$TREE" stamp-non-release --marker "$marker"
fi

NAME="ptz-controller-app-${VERSION}"
mv "$TREE" "$STAGE/$NAME"
printf '%s\n' "$VERSION" > "$STAGE/$NAME/VERSION"

# Pure-Python wheel so ptz-update can install without a setuptools rebuild.
# Isolated build: GitHub's setup-python and the archive jobs do not keep
# setuptools in the environment that runs this script.
# Build from the staged tree so a non-release stamp is what the wheel reports.
WHEEL_DIR="$(mktemp -d)"
python3 -m pip wheel --no-deps --disable-pip-version-check \
  -w "$WHEEL_DIR" "$STAGE/$NAME"
wheels=("$WHEEL_DIR"/ptz_controller-*.whl)
if [[ ${#wheels[@]} -ne 1 || ! -f "${wheels[0]}" ]]; then
  echo "expected one ptz_controller wheel" >&2
  rm -rf "$WHEEL_DIR"
  exit 1
fi
cp "${wheels[0]}" "$STAGE/$NAME/"
rm -rf "$WHEEL_DIR"

# Drop caches so the archive is only the application.
find "$STAGE/$NAME" -type d -name __pycache__ -prune -exec rm -rf {} +

tar -C "$STAGE" -czf "$DIST/$NAME.tar.gz" "$NAME"
(
  cd "$DIST"
  sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256"
)
echo "wrote $DIST/$NAME.tar.gz"

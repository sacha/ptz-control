#!/bin/bash
# Build the application archive a Pi can install or pass to ptz-update.
# This is the app, the service files, and the updater. It is not a disk image.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="${DIST:-$ROOT/dist}"
VERSION="${VERSION:-}"

if [[ -z "$VERSION" ]]; then
  if [[ "${GITHUB_REF_TYPE:-}" == "tag" && -n "${GITHUB_REF_NAME:-}" ]]; then
    VERSION="$GITHUB_REF_NAME"
  else
    VERSION="$(python3 -c 'import pathlib, tomllib; print(tomllib.loads(pathlib.Path("'"$ROOT"'/pyproject.toml").read_text())["project"]["version"])')"
  fi
fi

NAME="ptz-controller-app-${VERSION}"
STAGE="$(mktemp -d)"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

mkdir -p "$STAGE/$NAME/src" "$STAGE/$NAME/config" "$STAGE/$NAME/image" "$STAGE/$NAME/docs" "$DIST"
cp -a "$ROOT/src/ptz_controller" "$STAGE/$NAME/src/"
cp "$ROOT/pyproject.toml" "$STAGE/$NAME/pyproject.toml"
cp "$ROOT/README.md" "$STAGE/$NAME/README.md"
cp "$ROOT/config/config.example.yaml" "$STAGE/$NAME/config/config.example.yaml"
cp "$ROOT/docs/Visca command list 0714.xlsx" "$STAGE/$NAME/docs/"
cp "$ROOT/image/ptz-controller.service" "$STAGE/$NAME/image/"
cp "$ROOT/image/ptz-firstboot.service" "$STAGE/$NAME/image/"
cp "$ROOT/image/ptz-install-boot-config" "$STAGE/$NAME/image/"
cp "$ROOT/image/ptz-update" "$STAGE/$NAME/image/"
install -m 0755 "$ROOT/image/install-app.sh" "$STAGE/$NAME/install.sh"
printf '%s\n' "$VERSION" > "$STAGE/$NAME/VERSION"

# Drop caches so the archive is only the application.
find "$STAGE/$NAME" -type d -name __pycache__ -prune -exec rm -rf {} +

tar -C "$STAGE" -czf "$DIST/$NAME.tar.gz" "$NAME"
(
  cd "$DIST"
  sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256"
)
echo "wrote $DIST/$NAME.tar.gz"

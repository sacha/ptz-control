#!/usr/bin/env python3
"""Write a Raspberry Pi Imager 2 manifest for the PTZ controller image.

Imager 2 shows Customisation only when the selected OS declares init_format.
Official Raspberry Pi OS Lite (Trixie) uses cloudinit-rpi. Use custom does not
set that field, so this file is what makes Wi-Fi, SSH, username, and password
available for the PTZ image.

The image itself is not modified. Cloud-init boot files stay in place.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
from pathlib import Path

IMAGE_NAME = "ptz-controller-raspios-trixie-arm64-lite.img.xz"
MANIFEST_NAME = "ptz-controller.rpi-imager-manifest"
REPO = "sacha/ptz-control"
ICON = "https://downloads.raspberrypi.com/raspios_armhf/Raspberry_Pi_OS_(32-bit).png"
DEVICES = [
    {
        "name": "Raspberry Pi 5",
        "tags": ["pi5-64bit", "pi5-32bit"],
        "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_5.png",
        "description": "Raspberry Pi 5, 500 / 500+, and Compute Module 5",
        "matching_type": "exclusive",
        "capabilities": [],
    },
    {
        "name": "Raspberry Pi 4",
        "tags": ["pi4-64bit", "pi4-32bit"],
        "default": False,
        "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_4.png",
        "description": "Raspberry Pi 4 Model B, 400, and Compute Module 4 / 4S",
        "matching_type": "inclusive",
        "capabilities": [],
    },
    {
        "name": "Raspberry Pi 3",
        "tags": ["pi3-64bit", "pi3-32bit"],
        "default": False,
        "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_3.png",
        "description": "Raspberry Pi 3 Model A+ / B / B+ and Compute Module 3 / 3+",
        "matching_type": "inclusive",
        "capabilities": [],
    },
    {
        "name": "Raspberry Pi Zero 2 W",
        "tags": ["pi3-64bit", "pi3-32bit"],
        "default": False,
        "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_Zero_2_W.png",
        "description": "Raspberry Pi Zero 2 W",
        "matching_type": "inclusive",
        "capabilities": [],
    },
    {
        "name": "No filtering",
        "tags": [],
        "default": False,
        "description": "Show every possible image",
        "matching_type": "inclusive",
        "capabilities": [],
    },
]
OS_DEVICES = ["pi5-64bit", "pi4-64bit", "pi3-64bit"]


def latest_image_url() -> str:
    return f"https://github.com/{REPO}/releases/latest/download/{IMAGE_NAME}"


def release_image_url(tag: str) -> str:
    return f"https://github.com/{REPO}/releases/download/{tag}/{IMAGE_NAME}"


def file_url(path: Path) -> str:
    return path.resolve().as_uri()


def hash_image(path: Path) -> dict[str, int | str]:
    download = hashlib.sha256()
    extract = hashlib.sha256()
    download_size = 0
    extract_size = 0
    decompressor = lzma.LZMADecompressor()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            download.update(chunk)
            download_size += len(chunk)
            data = decompressor.decompress(chunk)
            extract.update(data)
            extract_size += len(data)
        rest = decompressor.flush() if hasattr(decompressor, "flush") else b""
        if rest:
            extract.update(rest)
            extract_size += len(rest)
    if not decompressor.eof:
        raise ValueError(f"{path} is not a complete xz stream")
    return {
        "extract_size": extract_size,
        "extract_sha256": extract.hexdigest(),
        "image_download_size": download_size,
        "image_download_sha256": download.hexdigest(),
    }


def build_manifest(
    *,
    url: str,
    release_date: str,
    hashes: dict[str, int | str] | None = None,
) -> dict:
    os_entry: dict = {
        "name": "PTZ Controller (Raspberry Pi OS Lite, 64-bit)",
        "description": (
            "Headless PTZ controller on Raspberry Pi OS Lite. "
            "Imager can set Wi-Fi, SSH, username, and password."
        ),
        "icon": ICON,
        "url": url,
        "website": f"https://github.com/{REPO}",
        "release_date": release_date,
        "init_format": "cloudinit-rpi",
        "architecture": "armv8",
        "devices": OS_DEVICES,
        "capabilities": ["user_required"],
    }
    if hashes:
        os_entry.update(hashes)
    return {
        "imager": {
            "latest_version": "2.0.12",
            "url": "https://www.raspberrypi.com/software/",
            "devices": DEVICES,
        },
        "os_list": [os_entry],
    }


def write_manifest(path: Path, manifest: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "image",
        nargs="?",
        type=Path,
        help="Built .img.xz. When given, sizes and SHA256 hashes are written.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path(MANIFEST_NAME),
        help=f"Manifest path (default {MANIFEST_NAME})",
    )
    parser.add_argument(
        "--url",
        help="Image URL written into the manifest. Defaults to the latest GitHub release asset.",
    )
    parser.add_argument(
        "--release-tag",
        help="GitHub release tag used to build the download URL, for example v0.1.0.",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Point the manifest at the local image file instead of a release URL.",
    )
    parser.add_argument(
        "--release-date",
        default="2026-12-22",
        help="Date shown in Imager (YYYY-MM-DD).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.local and args.image is None:
        raise SystemExit("--local needs the image path")
    if args.local:
        url = file_url(args.image)
    elif args.url:
        url = args.url
    elif args.release_tag:
        url = release_image_url(args.release_tag)
    else:
        url = latest_image_url()
    hashes = hash_image(args.image) if args.image is not None else None
    write_manifest(args.output, build_manifest(url=url, release_date=args.release_date, hashes=hashes))
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import importlib.machinery
import importlib.util
import json
import lzma
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRITER = ROOT / "image" / "write-imager-manifest.py"
CHECKED_IN = ROOT / "image" / "ptz-controller.rpi-imager-manifest"


def load_writer():
    loader = importlib.machinery.SourceFileLoader("write_imager_manifest", str(WRITER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_checked_in_manifest_declares_cloudinit_rpi():
    data = json.loads(CHECKED_IN.read_text(encoding="utf-8"))
    entry = data["os_list"][0]
    assert entry["init_format"] == "cloudinit-rpi"
    assert entry["url"].endswith(
        "/releases/latest/download/ptz-controller-raspios-trixie-arm64-lite.img.xz"
    )
    assert "user_required" in entry["capabilities"]
    assert data["imager"]["devices"]


def test_writer_hashes_xz_and_sets_cloudinit_rpi(tmp_path: Path):
    writer = load_writer()
    payload = b"ptz-controller-image" * 100
    image = tmp_path / writer.IMAGE_NAME
    image.write_bytes(lzma.compress(payload))
    output = tmp_path / writer.MANIFEST_NAME

    assert writer.main([str(image), "-o", str(output), "--release-tag", "v0.1.0"]) == 0

    data = json.loads(output.read_text(encoding="utf-8"))
    entry = data["os_list"][0]
    hashes = writer.hash_image(image)
    assert entry["init_format"] == "cloudinit-rpi"
    assert entry["url"] == writer.release_image_url("v0.1.0")
    assert entry["extract_size"] == len(payload)
    assert entry["extract_sha256"] == hashes["extract_sha256"]
    assert entry["image_download_size"] == image.stat().st_size
    assert entry["image_download_sha256"] == hashes["image_download_sha256"]


def test_writer_local_url_points_at_the_image(tmp_path: Path):
    writer = load_writer()
    image = tmp_path / writer.IMAGE_NAME
    image.write_bytes(lzma.compress(b"local-image"))
    output = tmp_path / writer.MANIFEST_NAME

    assert writer.main([str(image), "-o", str(output), "--local"]) == 0

    entry = json.loads(output.read_text(encoding="utf-8"))["os_list"][0]
    assert entry["url"] == image.resolve().as_uri()
    assert entry["init_format"] == "cloudinit-rpi"

"""Command line entry point."""

from __future__ import annotations

import argparse
import logging

from ptz_controller import __version__
from ptz_controller.config import ConfigError, load_config
from ptz_controller.joystick import dump_devices
from ptz_controller.logging_setup import setup_logging
from ptz_controller.service import run

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ptz-controller",
        description="Drive Pelco-D, Pelco-P, and VISCA cameras from a USB joystick.",
    )
    parser.add_argument("--version", action="version", version=f"ptz-controller {__version__}")
    parser.add_argument(
        "--config",
        default="/etc/ptz-controller/config.yaml",
        help="YAML config (default: /etc/ptz-controller/config.yaml)",
    )
    parser.add_argument(
        "--dump-devices",
        action="store_true",
        help="print evdev names, axes, buttons, and live values, then exit",
    )
    parser.add_argument(
        "--device",
        help="with --dump-devices, follow only this evdev path",
    )
    parser.add_argument("--verbose", action="store_true", help="log protocol frames")
    args = parser.parse_args(argv)
    setup_logging(verbose=args.verbose)

    if args.dump_devices:
        return dump_devices(args.device)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 78
    try:
        run(config, args.config)
    except KeyboardInterrupt:
        return 0
    return 0

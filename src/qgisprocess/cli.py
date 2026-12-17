"""Console interface for catalog discovery and execution."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from .client import QgisProcess
from .errors import QgisError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Discover and run QGIS Processing algorithms.")
    parser.add_argument("--executable", help="Path to the qgis_process executable or launcher.")
    parser.add_argument("--profile-dir", help="Separate QGIS configuration directory.")
    parser.add_argument("--timeout", type=float, default=120, help="Seconds allowed per QGIS command.")
    commands = parser.add_subparsers(dest="command", required=True)
    version = commands.add_parser("version", help="Show the installed QGIS version.")
    version.add_argument("--full", action="store_true")
    listing = commands.add_parser("list", help="List QGIS Processing algorithms.")
    listing.add_argument("pattern", nargs="?", help="Case-insensitive regular expression for ID or title.")
    listing.add_argument("--provider", help="Filter provider IDs and titles by regular expression.")
    listing.add_argument("--include-deprecated", action="store_true")
    listing.add_argument("--refresh", action="store_true")
    plugins = commands.add_parser("plugins", help="List QGIS Processing plugins.")
    plugins.add_argument("--state", choices=("all", "enabled", "disabled"), default="all")
    help_parser = commands.add_parser("help", help="Show help for an algorithm.")
    help_parser.add_argument("algorithm")
    help_parser.add_argument("--json", action="store_true")
    run = commands.add_parser("run", help="Execute an algorithm with a QGIS JSON document.")
    run.add_argument("algorithm")
    run.add_argument("input_json", nargs="?", default="-", help="Input JSON file, or '-' for stdin.")
    args = parser.parse_args(argv)

    try:
        with QgisProcess(args.executable, profile_dir=args.profile_dir, timeout=args.timeout) as qgis:
            if args.command == "version":
                print(qgis.version(full=args.full))
            elif args.command == "list":
                if args.refresh:
                    qgis.configure(refresh=True)
                for algorithm in qgis.search(
                    args.pattern, provider=args.provider, include_deprecated=args.include_deprecated,
                ):
                    print(algorithm.id, algorithm.title, sep="\t")
            elif args.command == "plugins":
                for plugin in qgis.plugins(state=args.state):
                    print(plugin.name, "enabled" if plugin.enabled else "disabled", sep="\t")
            elif args.command == "help":
                if args.json:
                    print(json.dumps(qgis.describe(args.algorithm).raw, indent=2))
                else:
                    print(qgis.help_text(args.algorithm), end="")
            else:
                payload = sys.stdin.buffer.read() if args.input_json == "-" else Path(args.input_json).read_bytes()
                result = qgis.run(args.algorithm, raw_json=payload)
                print(json.dumps(result.response, indent=2))
    except (QgisError, ValueError, OSError) as error:
        print(f"qgisprocess: {error}", file=sys.stderr)
        return 1
    return 0

"""Portable executable entry point. Choose the data home before importing the app."""
from __future__ import annotations

import argparse
import os
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--diagnostics", type=Path)
    args, remaining = parser.parse_known_args()
    if args.home:
        os.environ["NATURE_STUDIO_HOME"] = str(args.home.resolve())
    os.environ.setdefault("ALLOW_DRY_RUN_FIXTURES", "false")
    if args.diagnostics:
        if not args.home:
            parser.error("--diagnostics requires an isolated --home directory")
        # Diagnostics must never connect to a configured remote database.
        os.environ["DATABASE_URL"] = "sqlite:///" + (args.home.resolve() / "data" / "nature_studio.db").as_posix()
        os.environ["STORAGE_BACKEND"] = "local"
        from app.platform.diagnostics import run_diagnostics
        return run_diagnostics(args.diagnostics)
    from desktop_app import main as desktop_main
    return desktop_main(remaining)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Prepare Web assets for an explicit build candidate only, without dependencies, Node or models."""
from pathlib import Path
import argparse
import json
import sys

# Pin this script’s source tree; never load Python from input dist or caller working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from praxismesh.web_assets import prepare_web_bundle


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", required=True, type=Path, help="Independent prebuilt Web dist")
    parser.add_argument("--package-root", required=True, type=Path, help="Target candidate’s praxismesh directory")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(prepare_web_bundle(args.dist, args.package_root), ensure_ascii=False))
    except (ValueError, OSError, UnicodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

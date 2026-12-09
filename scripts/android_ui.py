#!/usr/bin/env python3
"""Validate the server picker exposed by Android's UI Automator hierarchy."""
import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def verify_picker(path):
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("UI hierarchy exceeds 2 MiB")
    root = ET.parse(path).getroot()
    nodes = [node for node in root.iter("node") if node.get("package") == "app.ymer.mobile"]
    if not nodes:
        raise ValueError("Ymer has no accessible UI")
    labels = [node.get(key, "").strip() for node in nodes for key in ("text", "content-desc")]
    for expected in ("Connect to Ymer", "Server address"):
        if expected not in labels:
            raise ValueError(f"Rendered server picker is missing {expected!r}")
    if not any(node.get("enabled") == "true" and node.get("clickable") == "true"
               and "Connect" in (node.get("text", "").strip(), node.get("content-desc", "").strip())
               for node in nodes):
        raise ValueError("Rendered server picker has no enabled Connect control")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hierarchy", type=Path)
    args = parser.parse_args()
    try:
        verify_picker(args.hierarchy)
    except (OSError, ValueError, ET.ParseError) as error:
        print(f"android-ui: {error}", file=sys.stderr)
        return 1
    print("android-ui: server picker rendered with an enabled Connect control")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Stage versioned Ymer documentation into an existing local GitHub Wiki checkout.

Does not clone, commit, push or remove unrelated files. Review git diff before publishing.
Use the merged source SHA or main; generated links point to that source revision.
"""

import argparse
import re
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("Home.md", "Workspace.md", "Local-AI.md", "Factory.md", "Living-Specs.md")
REPO = "MKlolbullen/Ymer"
START = "<!-- BEGIN YMER MANAGED DOCS -->"
END = "<!-- END YMER MANAGED DOCS -->"
LINK = re.compile(r"(!?\[[^\]\n]*\]\()([^()\s]+)(\))")


def rewrite(markdown: str, ref: str) -> str:
    def link(match: re.Match) -> str:
        prefix, dest, suffix = match.groups()
        if dest in PAGES:
            dest = dest.removesuffix(".md")
        elif dest.startswith("../"):
            path, separator, fragment = dest.partition("#")
            target = (ROOT / "docs" / "wiki" / path).resolve().relative_to(ROOT)
            if prefix.startswith("!"):
                url = f"https://raw.githubusercontent.com/{REPO}/{ref}/{quote(target.as_posix())}"
            else:
                url = f"https://github.com/{REPO}/blob/{ref}/{quote(target.as_posix())}"
            dest = url + (separator + fragment if separator else "")
        return prefix + dest + suffix

    return LINK.sub(link, markdown)


def merge(existing: str, generated: str) -> str:
    """Preserve existing wiki text/artwork outside the managed documentation section."""
    section = START + "\n" + generated.rstrip() + "\n" + END + "\n"
    if START not in existing and END not in existing:
        return existing + ("\n\n" if existing else "") + section
    if existing.count(START) != 1 or existing.count(END) != 1:
        raise ValueError("Invalid managed section markers")
    start = existing.index(START)
    end = existing.index(END)
    if start >= end:
        raise ValueError("Invalid managed section order")
    return existing[:start] + section.rstrip("\n") + existing[end + len(END):]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wiki_dir", type=Path, help="Existing local Ymer.wiki Git checkout")
    parser.add_argument("--ref", default="main", help="Merged source branch or commit SHA")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", args.ref) or args.ref in (".", ".."):
        parser.error("Use a simple branch name or commit SHA.")
    target = args.wiki_dir.resolve()
    if target == ROOT or target.is_relative_to(ROOT) or not (target / ".git").exists():
        parser.error("Select an existing, separate wiki Git checkout.")
    for name in PAGES:
        file = target / name
        if file.is_symlink():
            parser.error(f"Refusing to overwrite symlink: {name}")
    updates = {}
    for name in PAGES:
        markdown = (ROOT / "docs" / "wiki" / name).read_text(encoding="utf-8")
        file = target / name
        old = file.read_text(encoding="utf-8") if file.exists() else ""
        updates[file] = merge(old, rewrite(markdown, args.ref))
    for file, content in updates.items():
        file.write_text(content, encoding="utf-8")
    print("Wiki pages staged in working tree. Review git diff, commit and push separately.")


if __name__ == "__main__":
    main()

"""Export route-2 guideline text into its own knowledge-base directory.

Route 2 is isolated from route 1: separate source list, separate text
directory, separate export directory, separate manifest. It never writes
into `corpus/kb/` and route 1 never reads `corpus/kb-route2/`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from tools.fetch_route2 import page_url

CORPUS = Path(__file__).resolve().parent.parent / "corpus"
SOURCES = CORPUS / "route2_sources.json"
TEXT = CORPUS / "text-route2"
KB = CORPUS / "kb-route2"
MANIFEST = CORPUS / "manifest_route2.json"


def filename(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "-", title).strip()


def main() -> None:
    sources: list[dict[str, Any]] = json.loads(SOURCES.read_text(encoding="utf-8"))
    if KB.exists():
        shutil.rmtree(KB)
    KB.mkdir(parents=True)

    rows: list[dict[str, str]] = []
    manifest: list[dict[str, Any]] = []
    for source in sources:
        text_path = TEXT / f"{source['slug']}.txt"
        if not text_path.exists():
            raise FileNotFoundError(f"missing {text_path}; run fetch_route2.py first")
        body = text_path.read_text(encoding="utf-8")
        if not body.startswith("来源："):
            raise ValueError(f"{text_path} is missing the attribution header")

        name = filename(source["title"]) + ".txt"
        (KB / name).write_text(body, encoding="utf-8")
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        rows.append(
            {
                "文件名": name,
                "标题": source["title"],
                "域标签": "、".join(source["tags"]),
                "来源": source["origin"],
                "sha256前16位": digest,
                "字数": str(len(body)),
            }
        )
        manifest.append(
            {
                "file": name,
                "slug": source["slug"],
                "title": source["title"],
                "tags": source["tags"],
                "origin": source["origin"],
                "url": page_url(source),
                "sha256": digest,
                "chars": len(body),
            }
        )

    with (KB / "kb_route2_manifest.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["文件名", "标题", "域标签", "来源", "sha256前16位", "字数"],
        )
        writer.writeheader()
        writer.writerows(rows)
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    counts: dict[str, int] = {}
    for source in sources:
        for tag in source["tags"]:
            counts[tag] = counts.get(tag, 0) + 1
    print(f"[route2] {len(rows)} files, {sum(counts.values())} tag hits")
    for tag, count in sorted(counts.items(), key=lambda item: -item[1]):
        print(f"  {tag:<12} {count:>3}")


if __name__ == "__main__":
    main()

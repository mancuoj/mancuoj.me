#!/usr/bin/env python3
"""Fetch the author's GitHub avatar and derive the site's local sizes.

Commands:
    python3 scripts/avatar/avatar.py build   # download config.json's avatar URL, emit the header/OG/favicon sizes

Outputs (all derived from the one downloaded source image):
    src/assets/avatar-48.webp  48x48   inlined by Header.astro
    public/avatar.png          96x96   default OG image
    public/favicon-32.png      32x32   favicon
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import urllib.request
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

try:
    from PIL import Image, ImageOps
except ImportError:
    sys.exit("Pillow is required: pip install -r scripts/avatar/requirements.txt")

ROOT = Path(__file__).resolve().parents[2]
SOURCE_SIZE = 460  # largest size GitHub serves; downscaling beats a pre-shrunk 96px JPEG
OUTPUTS = (
    (ROOT / "src" / "assets" / "avatar-48.webp", 48, "WEBP"),
    (ROOT / "public" / "avatar.png", 96, "PNG"),
    (ROOT / "public" / "favicon-32.png", 32, "PNG"),
)


def sized_url(url: str, size: int) -> str:
    parsed = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parsed.query) if k != "size"]
    query.append(("size", str(size)))
    return urlunparse(parsed._replace(query=urlencode(query)))


def fetch(url: str) -> bytes:
    request = urllib.request.Request(
        sized_url(url, SOURCE_SIZE),
        headers={"User-Agent": "mancuoj-me-avatar"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def center_crop_square(image: Image.Image) -> Image.Image:
    width, height = image.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    return image.crop((left, top, left + side, top + side))


def cmd_build(_: argparse.Namespace) -> None:
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    avatar_url = config.get("avatar")
    if not isinstance(avatar_url, str) or not avatar_url:
        sys.exit("config.json is missing a string 'avatar' URL")

    data = fetch(avatar_url)
    with Image.open(io.BytesIO(data)) as opened:
        opened.load()
        source = center_crop_square(ImageOps.exif_transpose(opened).convert("RGBA"))
        print(f"source: {source.size[0]}x{source.size[1]} from {avatar_url}")
        for path, size, fmt in OUTPUTS:
            resized = source.resize((size, size), Image.Resampling.LANCZOS)
            path.parent.mkdir(parents=True, exist_ok=True)
            if fmt == "WEBP":
                resized.save(path, "WEBP", quality=90, method=6)
            else:
                resized.save(path, "PNG", optimize=True)
            print(f"{path.relative_to(ROOT)}: {size}x{size} {fmt}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build").set_defaults(func=cmd_build)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

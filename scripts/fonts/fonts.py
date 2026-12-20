#!/usr/bin/env python3
"""Unified font subsetting, per-page manifest generation, and coverage verification.

Fonts:
    - Departure Mono (v1.500): monospace pixel display, indices, dates, code
    - Fusion Pixel 12 (v2026.11.10, zh_hans proportional): crisp 12px pixel CJK & prose

Commands:
    python3 scripts/fonts/fonts.py build     # scan dist/, subset in parallel, emit public/fonts/*.woff2 + src/generated/fonts.json
    python3 scripts/fonts/fonts.py verify    # verify dist/ HTML preload, unicode-range, overlap, and per-page glyph coverage
    python3 scripts/fonts/fonts.py selftest  # zero-dependency classifier & parser sanity check
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import unicodedata
import urllib.request
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "fonts"

DEPARTURE_ZIP_URL = (
    "https://github.com/rektdeckard/departure-mono/releases/download/v1.500/DepartureMono-1.500.zip"
)
DEPARTURE_ZIP_SHA256 = "bf3e48059aeef4617ec585bdea81dcc3491c576b3e7a472f52faf40e09ee5c3a"
DEPARTURE_ZIP = CACHE / "DepartureMono-1.500.zip"
DEPARTURE_MEMBER = "DepartureMono-1.500/DepartureMono-Regular.otf"
DEPARTURE_OTF = CACHE / "DepartureMono-Regular.otf"

FUSION_ZIP_URL = (
    "https://github.com/TakWolf/fusion-pixel-font/releases/download/2026.11.10/"
    "fusion-pixel-font-12px-proportional-ttf-v2026.11.10.zip"
)
FUSION_ZIP_SHA256 = "aa6b4da3f80d95af45f41d74b37db0fa3a832d7f428adeb7234b4758d50bbae9"
FUSION_ZIP = CACHE / "fusion-pixel-12px.zip"
FUSION_MEMBER = "fusion-pixel-12px-proportional-zh_hans.ttf"
FUSION_TTF = CACHE / "fusion-pixel-12px-proportional-zh_hans.ttf"

DEPARTURE_FAMILY = "Departure Mono"
FUSION_FAMILY = "Fusion Pixel 12"
FAMILIES = (DEPARTURE_FAMILY, FUSION_FAMILY)

DEPARTURE_FEATURES = ["ccmp", "locl", "liga", "kern"]
FUSION_FEATURES = ["ccmp", "locl", "liga", "kern"]

CORE_SYMBOLS = "‘’“”–—…·©←→↗★"
CJK_COMMON_PUNCT = "、。，！？：；「」『』（）《》“”‘’—…·←→↗★"
FONT_GLOBS = (
    "departure-mono-*.woff2",
    "fusion-pixel-*.woff2",
    "newsreader-*.woff2",
    "noto-serif-sc-*.woff2",
)


def is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x3000 <= cp <= 0x303F
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xFF00 <= cp <= 0xFFEF
    )


def is_latin(ch: str) -> bool:
    cp = ord(ch)
    return 0x21 <= cp <= 0x7E or 0xA0 <= cp <= 0x17F


def canonical_route(dist: Path, page: Path) -> str:
    rel = "/" + page.relative_to(dist).as_posix()
    rel = re.sub(r"/index\.html$", "/", rel)
    rel = re.sub(r"\.html$", "", rel)
    if len(rel) > 1 and rel.endswith("/"):
        rel = rel[:-1]
    return rel or "/"


def extract_visible_chars(markup: str) -> set[str]:
    """Extract all non-whitespace text characters from HTML markup."""

    class P(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.chars: set[str] = set()

        def handle_data(self, data: str) -> None:
            for ch in data:
                if not ch.isspace():
                    self.chars.add(ch)

    parser = P()
    parser.feed(markup)
    return parser.chars


def extract_script_srcs(markup: str) -> set[str]:
    """Extract local script src paths (e.g. /_astro/*.js) referenced by an HTML page."""
    out: set[str] = set()
    for tag in re.findall(r"<script\b[^>]+>", markup):
        src = re.search(r'\bsrc=["\']?(/[^"\'\s>]+)', tag)
        if src:
            out.add(src.group(1))
    return out


def extract_body(markup: str, dist: Path | None = None) -> tuple[str, set[str]]:
    script_cjk = {
        ch
        for block in re.findall(r"<script\b(?![^>]*speculationrules).*?</script>", markup, re.S)
        for ch in block
        if is_cjk(ch)
    }
    if dist is not None:
        for src in extract_script_srcs(markup):
            clean_src = src.split("?")[0].split("#")[0]
            script_file = dist / clean_src.lstrip("/")
            if script_file.exists():
                for ch in script_file.read_text(encoding="utf-8", errors="ignore"):
                    if is_cjk(ch):
                        script_cjk.add(ch)
    body = re.search(r"<body.*?</body>", markup, re.S)
    body_markup = body.group(0) if body else markup
    body_markup = re.sub(r"<(script|style)\b.*?</\1>", "", body_markup, flags=re.S)
    return body_markup, script_cjk


def prose_text(markup: str) -> str:
    match = re.search(r'<div class="prose"[^>]*>', markup)
    if not match:
        return ""
    start = match.end()
    depth = 1
    index = start
    while depth and index < len(markup):
        opening = markup.find("<div", index)
        closing = markup.find("</div>", index)
        if closing == -1:
            break
        if opening != -1 and opening < closing:
            depth += 1
            index = opening + 4
        else:
            depth -= 1
            index = closing + 6
    return markup[start : index - 6]


def parse_ranges(spec: str) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part.startswith("U+"):
            continue
        if "-" in part:
            a, b = part[2:].split("-")
            out.update(range(int(a, 16), int(b, 16) + 1))
        else:
            out.add(int(part[2:], 16))
    return out


def unicode_range(codepoints: set[int]) -> str:
    cps = sorted(codepoints)
    parts: list[str] = []
    start = prev = cps[0]
    for cp in cps[1:]:
        if cp == prev + 1:
            prev = cp
            continue
        parts.append(f"U+{start:04X}" if start == prev else f"U+{start:04X}-{prev:04X}")
        start = prev = cp
    parts.append(f"U+{start:04X}" if start == prev else f"U+{start:04X}-{prev:04X}")
    return ",".join(parts)


def face_blocks(css_text: str) -> list[dict]:
    blocks = []
    for m in re.finditer(r"@font-face\s*\{(.*?)\}", css_text, re.S):
        body = m.group(1)
        fam = re.search(r'font-family:\s*"([^"]+)"', body) or re.search(
            r"font-family:\s*([^;}]+)", body
        )
        if not fam:
            continue
        family = fam.group(1).strip().strip("\"'")
        if family not in FAMILIES:
            continue
        style_m = re.search(r"font-style:\s*([^;}]+)", body)
        style = style_m.group(1).strip() if style_m else "normal"
        weight = re.search(r"font-weight:\s*(\d+)", body)
        src = re.search(r'url\(\s*["\']?([^"\')]+)["\']?\s*\)', body)
        rng = re.search(r"unicode-range:\s*([^;}]+)", body)
        if not (weight and src and rng):
            continue
        blocks.append(
            {
                "family": family,
                "style": style,
                "weight": int(weight.group(1)),
                "file": src.group(1),
                "range": parse_ranges(rng.group(1)),
            }
        )
    return blocks


def extract_link_hrefs(markup: str, rel_value: str) -> set[str]:
    """Extract hrefs from <link ...> font preload/prefetch tags regardless of attribute order."""
    out: set[str] = set()
    for tag in re.findall(r"<link\b[^>]+>", markup):
        rel = re.search(r'\brel=["\']?([^"\'\s>]+)', tag)
        as_attr = re.search(r'\bas=["\']?([^"\'\s>]+)', tag)
        href = re.search(r'\bhref=["\']?([^"\'\s>]+)', tag)
        if rel and rel.group(1) == rel_value and as_attr and as_attr.group(1) == "font" and href:
            out.add(href.group(1))
    return out


def fetch_from_zip(url: str, zip_path: Path, sha256: str, member: str, target_path: Path) -> Path:
    if not zip_path.exists():
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        urllib.request.urlretrieve(url, zip_path)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    if digest != sha256:
        raise SystemExit(
            f"error: {zip_path.name} sha256 {digest} != pinned {sha256}; "
            "delete the cached file if the upstream pin was bumped"
        )
    if not target_path.exists():
        with zipfile.ZipFile(zip_path) as zf:
            target_path.write_bytes(zf.read(member))
    return target_path


def _subset_job(job: tuple[str, str, str, int, str, list[int], list[str]]):
    from fontTools import subset
    from fontTools.ttLib import TTFont

    face_id, family, style, weight, source_str, cps_list, features = job
    font = TTFont(source_str, recalcTimestamp=False)
    options = subset.Options()
    options.layout_features = features
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    options.name_legacy = True
    options.notdef_outline = True
    options.recalc_timestamp = False
    options.canonical_order = True
    options.layout_closure = True

    subsetter = subset.Subsetter(options=options)
    subsetter.populate(unicodes=cps_list)
    subsetter.subset(font)

    font.flavor = "woff2"
    buf = io.BytesIO()
    font.save(buf)
    data = buf.getvalue()
    if data[:4] != b"wOF2":
        raise RuntimeError(f"subsetter did not produce WOFF2 for {face_id}")

    got = set(TTFont(io.BytesIO(data)).getBestCmap())
    wanted = set(cps_list)
    if got != wanted:
        raise RuntimeError(
            f"{face_id} cmap mismatch: missing {sorted(wanted - got)[:8]} extra {sorted(got - wanted)[:8]}"
        )
    return face_id, family, style, weight, cps_list, data


def rel_display(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def cmd_build(args: argparse.Namespace) -> None:
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        sys.exit("error: missing fonttools/brotli; run with uv or install scripts/fonts/requirements.txt")

    pages = sorted(args.dist.rglob("*.html"))
    if not pages:
        sys.exit(f"error: no HTML in {args.dist}; run `pnpm build` first")

    departure_src = fetch_from_zip(
        DEPARTURE_ZIP_URL, DEPARTURE_ZIP, DEPARTURE_ZIP_SHA256, DEPARTURE_MEMBER, DEPARTURE_OTF
    )
    fusion_src = fetch_from_zip(
        FUSION_ZIP_URL, FUSION_ZIP, FUSION_ZIP_SHA256, FUSION_MEMBER, FUSION_TTF
    )

    departure_cmap = set(TTFont(departure_src, recalcTimestamp=False).getBestCmap())
    fusion_cmap = set(TTFont(fusion_src, recalcTimestamp=False).getBestCmap())

    all_chars: set[str] = set()
    non_post_chars: set[str] = set()
    post_chrome_chars: set[str] = set()
    post_prose_chars: set[str] = set()

    for page in pages:
        route = canonical_route(args.dist, page)
        markup = page.read_text(encoding="utf-8")
        body_markup, script_cjk = extract_body(markup, args.dist)
        visible = extract_visible_chars(body_markup) | script_cjk
        all_chars |= visible

        if route.startswith("/post/"):
            p_chars = extract_visible_chars(prose_text(body_markup))
            post_prose_chars |= p_chars
            post_chrome_chars |= visible - p_chars
        else:
            non_post_chars |= visible

    ascii_base = set(range(0x20, 0x7F))
    departure_cps = (
        ascii_base
        | {ord(ch) for ch in CORE_SYMBOLS}
        | {ord(ch) for ch in all_chars if not is_cjk(ch)}
    ) & departure_cmap

    fusion_core_cps = (
        ascii_base
        | {ord(ch) for ch in CJK_COMMON_PUNCT}
        | {ord(ch) for ch in (non_post_chars | post_chrome_chars)}
    ) & fusion_cmap

    fusion_body_cps = ({ord(ch) for ch in post_prose_chars} & fusion_cmap) - fusion_core_cps

    jobs = [
        (
            "departure-mono-400",
            DEPARTURE_FAMILY,
            "normal",
            400,
            str(departure_src),
            sorted(departure_cps),
            DEPARTURE_FEATURES,
        ),
        (
            "fusion-pixel-core-400",
            FUSION_FAMILY,
            "normal",
            400,
            str(fusion_src),
            sorted(fusion_core_cps),
            FUSION_FEATURES,
        ),
        (
            "fusion-pixel-body-400",
            FUSION_FAMILY,
            "normal",
            400,
            str(fusion_src),
            sorted(fusion_body_cps),
            FUSION_FEATURES,
        ),
    ]
    jobs = [j for j in jobs if j[5]]

    args.out.mkdir(parents=True, exist_ok=True)
    workers = min(len(jobs), max(1, os.cpu_count() or 4))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_subset_job, jobs))

    faces_meta: dict[str, dict] = {}
    written_files: set[str] = set()
    face_cps: dict[str, set[int]] = {}
    for face_id, family, style, weight, cps_list, data in results:
        digest = hashlib.sha256(data).hexdigest()[:8]
        filename = f"{face_id}-{digest}.woff2"
        (args.out / filename).write_bytes(data)
        written_files.add(filename)
        cps_set = set(cps_list)
        face_cps[face_id] = cps_set
        faces_meta[face_id] = {
            "family": family,
            "style": style,
            "weight": weight,
            "file": f"/fonts/{filename}",
            "unicodeRange": unicode_range(cps_set),
        }

    for pattern in FONT_GLOBS:
        for old in args.out.glob(pattern):
            if old.name not in written_files:
                old.unlink()

    core_faces = [fid for fid in ("departure-mono-400", "fusion-pixel-core-400") if fid in faces_meta]
    post_faces = list(faces_meta.keys())
    prefetch_faces = [fid for fid in post_faces if fid not in core_faces]

    manifest = {
        "faces": faces_meta,
        "coreFaces": core_faces,
        "postFaces": post_faces,
        "prefetchFaces": prefetch_faces,
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    total_bytes = sum((args.out / f).stat().st_size for f in written_files)
    print(f"built {len(written_files)} font subsets ({total_bytes:,} B total) -> {rel_display(args.manifest)}")
    for face_id, meta in faces_meta.items():
        fname = meta["file"].split("/")[-1]
        sz = (args.out / fname).stat().st_size
        print(f"  {fname}: {sz:,} B, {len(face_cps[face_id])} cps")

    covered_all = departure_cps | fusion_cmap
    fallback = sorted({ord(ch) for ch in all_chars if ord(ch) > 0x7F} - covered_all)
    if fallback:
        blocks = Counter(unicodedata.name(chr(cp), f"U+{cp:04X}") for cp in fallback)
        print(f"system fallback (no glyph upstream): {dict(blocks)}")


def cmd_verify(args: argparse.Namespace) -> None:
    has_fonttools = True
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        has_fonttools = False
        if not args.allow_no_fonttools:
            sys.exit("error: missing fonttools; run with uv or pass --allow-no-fonttools")

    pages = sorted(args.dist.rglob("*.html"))
    if not pages:
        sys.exit(f"error: no HTML in {args.dist}; run `pnpm build` first")

    css_files = sorted((args.dist / "_astro").glob("*.css")) if (args.dist / "_astro").exists() else []
    external_blocks: list[dict] = []
    for css in css_files:
        external_blocks.extend(face_blocks(css.read_text(encoding="utf-8")))

    problems = 0
    cmap_cache: dict[str, set[int]] = {}
    checked_faces = 0

    for page in pages:
        markup = page.read_text(encoding="utf-8")
        inline_css = "\n".join(re.findall(r"<style\b[^>]*>(.*?)</style>", markup, re.S))
        page_blocks = face_blocks(inline_css) + external_blocks
        if not page_blocks:
            print(f"✗ {page.relative_to(args.dist)}: 找不到 @font-face 定义")
            problems += 1
            continue

        preloads = extract_link_hrefs(markup, "preload")
        prefetches = extract_link_hrefs(markup, "prefetch")
        face_files = {b["file"] for b in page_blocks}
        for pl in sorted(preloads):
            if not (args.dist / pl.lstrip("/")).exists():
                print(f"✗ {page.relative_to(args.dist)}: preload 指向不存在文件 {pl}")
                problems += 1
            elif pl not in face_files:
                print(f"✗ {page.relative_to(args.dist)}: preload 了未在页面使用的字体 {pl}")
                problems += 1
        for pf in sorted(prefetches):
            if not (args.dist / pf.lstrip("/")).exists():
                print(f"✗ {page.relative_to(args.dist)}: prefetch 指向不存在文件 {pf}")
                problems += 1

        by_key: dict[tuple[str, str, int], set[int]] = {}
        for i, b in enumerate(page_blocks):
            checked_faces += 1
            key = (b["family"], b["style"], b["weight"])
            by_key.setdefault(key, set()).update(b["range"])
            fpath = args.dist / b["file"].lstrip("/")
            if not fpath.exists():
                print(f"✗ {page.relative_to(args.dist)}: 字体文件缺失 {b['file']}")
                problems += 1
                continue
            if has_fonttools:
                if b["file"] not in cmap_cache:
                    cmap_cache[b["file"]] = set(TTFont(fpath).getBestCmap())
                cmap = cmap_cache[b["file"]]
                if cmap != b["range"]:
                    print(f"✗ {fpath.name}: unicode-range 与 cmap 不一致")
                    problems += 1
            for j in range(i + 1, len(page_blocks)):
                other = page_blocks[j]
                if (other["family"], other["style"], other["weight"]) != key:
                    continue
                common = b["range"] & other["range"]
                if common:
                    print(f"✗ {page.relative_to(args.dist)}: {key} unicode-range 重叠 ({len(common)} cps)")
                    problems += 1

        body_markup, script_cjk = extract_body(markup, args.dist)
        chars = extract_visible_chars(body_markup) | script_cjk
        cjk = {ord(ch) for ch in chars if is_cjk(ch)}
        latin = {ord(ch) for ch in chars if is_latin(ch)}
        summary = []
        if cjk:
            miss = sorted(cjk - by_key.get((FUSION_FAMILY, "normal", 400), set()))
            if miss:
                sample = "".join(chr(c) for c in miss[:12])
                print(f"✗ {page.relative_to(args.dist)} [Fusion Pixel CJK]: 缺 {len(miss)} 字（{sample}）")
                problems += 1
            else:
                summary.append(f"cjk:{len(cjk)}")
        if latin:
            miss_dm = sorted(latin - by_key.get((DEPARTURE_FAMILY, "normal", 400), set()))
            miss_fp = sorted(latin - by_key.get((FUSION_FAMILY, "normal", 400), set()))
            if miss_dm:
                sample = "".join(chr(c) for c in miss_dm[:12])
                print(f"✗ {page.relative_to(args.dist)} [Departure Mono]: 缺 {len(miss_dm)} 字符（{sample}）")
                problems += 1
            elif miss_fp:
                sample = "".join(chr(c) for c in miss_fp[:12])
                print(f"✗ {page.relative_to(args.dist)} [Fusion Pixel Latin]: 缺 {len(miss_fp)} 字符（{sample}）")
                problems += 1
            else:
                summary.append(f"lat:{len(latin)}")
        print(f"✓ {page.relative_to(args.dist)}: {' '.join(summary) or '0 chars'}")

    if problems:
        sys.exit(1)
    mode = "full cmap+range" if has_fonttools else "range-only"
    print(f"all {len(pages)} pages covered ({mode}, {checked_faces} face refs checked)")


def cmd_selftest(_: argparse.Namespace) -> None:
    assert parse_ranges("U+4E00-4E03,U+3000") == {0x4E00, 0x4E01, 0x4E02, 0x4E03, 0x3000}
    assert is_cjk("十") and is_cjk("，") and not is_cjk("A") and not is_cjk("1")
    assert is_latin("A") and is_latin("1") and is_latin("é") and not is_latin("十") and not is_latin(" ")

    sample = (
        '<body><article><h1>标题Title</h1><div class="prose"><p>正文Hello</p></div></article>'
        '<script>const s = "仍在造轮子"</script></body>'
    )
    body_markup, script_cjk = extract_body(sample)
    chars = extract_visible_chars(body_markup) | script_cjk
    assert {"标", "题", "正", "文", "仍", "在", "造", "轮", "子", "H", "e", "l", "o"} <= chars

    minified = (
        '@font-face{font-family:"Departure Mono";font-style:normal;font-display:swap;font-weight:400;'
        'src:url("/fonts/departure-mono-400-12345678.woff2") format("woff2");unicode-range:U+0020-007E;}'
        '@font-face{font-family:"Fusion Pixel 12";font-style:normal;font-display:swap;font-weight:400;'
        'src:url("/fonts/fusion-pixel-core-400-abcdef01.woff2") format("woff2");unicode-range:U+4E00-4E02;}'
    )
    parsed = face_blocks(minified)
    assert len(parsed) == 2
    assert parsed[0]["family"] == DEPARTURE_FAMILY and ord("A") in parsed[0]["range"]
    assert parsed[1]["family"] == FUSION_FAMILY and 0x4E01 in parsed[1]["range"]

    link_html = '<link href="/fonts/a.woff2" rel="preload" as="font"><link rel="prefetch" as="font" href="/fonts/b.woff2">'
    assert extract_link_hrefs(link_html, "preload") == {"/fonts/a.woff2"}
    assert extract_link_hrefs(link_html, "prefetch") == {"/fonts/b.woff2"}
    assert extract_script_srcs('<script type="module" src="/_astro/app.js"></script>') == {"/_astro/app.js"}
    print("✓ fonts selftest")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build")
    p_build.add_argument("--dist", type=Path, default=ROOT / "dist")
    p_build.add_argument("--out", type=Path, default=ROOT / "public" / "fonts")
    p_build.add_argument("--manifest", type=Path, default=ROOT / "src" / "generated" / "fonts.json")
    p_build.set_defaults(func=cmd_build)

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--dist", type=Path, default=ROOT / "dist")
    p_verify.add_argument("--allow-no-fonttools", action="store_true")
    p_verify.set_defaults(func=cmd_verify)

    p_self = sub.add_parser("selftest")
    p_self.set_defaults(func=cmd_selftest)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

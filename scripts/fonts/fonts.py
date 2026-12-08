#!/usr/bin/env python3
"""Unified font subsetting, per-page manifest generation, and coverage verification.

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
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "fonts"

NEWSREADER_ROMAN_URL = (
    "https://raw.githubusercontent.com/google/fonts/"
    "8b0a1d0f5983c89bc2b93f1b5fb55f9e252744b5/ofl/newsreader/Newsreader%5Bopsz%2Cwght%5D.ttf"
)
NEWSREADER_ROMAN_SHA256 = "8a08d13f8a6c0d51be379a60af84f945f65369a67e509ee3c3bdcc421254d7c1"
NEWSREADER_ROMAN_TTF = CACHE / "Newsreader[opsz,wght].ttf"

NEWSREADER_ITALIC_URL = (
    "https://raw.githubusercontent.com/google/fonts/"
    "8b0a1d0f5983c89bc2b93f1b5fb55f9e252744b5/ofl/newsreader/Newsreader-Italic%5Bopsz%2Cwght%5D.ttf"
)
NEWSREADER_ITALIC_SHA256 = "796668611f80b64d5adf182fde3b6f29ed83b4e7cbec7b96937e84ac01364792"
NEWSREADER_ITALIC_TTF = CACHE / "Newsreader-Italic[opsz,wght].ttf"

NOTO_URL = (
    "https://raw.githubusercontent.com/google/fonts/"
    "2e61f4355afd22b801791b0df176065082423b87/ofl/notoserifsc/NotoSerifSC%5Bwght%5D.ttf"
)
NOTO_SHA256 = "050080d9255a86808f2945bffac582b31ef32bc36411ce29563b4961670c66f9"
NOTO_TTF = CACHE / "NotoSerifSC[wght].ttf"

NEWSREADER_FAMILY = "Newsreader"
NOTO_FAMILY = "Noto Serif SC"
FAMILIES = (NEWSREADER_FAMILY, NOTO_FAMILY)
NEWSREADER_SIZE_ADJUST = "106%"
NEWSREADER_FEATURES = ["ccmp", "locl", "liga", "kern", "mark", "mkmk", "tnum", "rvrn"]
NOTO_FEATURES = ["ccmp", "locl", "liga", "kern", "mark", "mkmk", "chws", "halt", "tnum"]

CORE_PUNCTUATION = "‘’“”–—…·©✳"
CJK_COMMON_PUNCT = "、。，！？：；「」『』（）《》"
FONT_GLOBS = ("newsreader-*.woff2", "noto-serif-sc-*.woff2")


def is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return 0x3000 <= cp <= 0x303F or 0x4E00 <= cp <= 0x9FFF or 0xFF00 <= cp <= 0xFFEF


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


def classify_styles(markup: str) -> dict[tuple[str, int], set[str]]:
    """Classify non-mono body characters into (style, weight) buckets."""

    class P(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            # (tag, style, weight, in_prose, in_mono, in_article)
            self.stack: list[tuple[str, str, int, bool, bool, bool]] = []
            self.out: dict[tuple[str, int], set[str]] = {
                ("normal", 400): set(),
                ("italic", 400): set(),
                ("normal", 600): set(),
                ("normal", 700): set(),
            }

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            prev_s, prev_w, prev_prose, prev_mono, prev_article = (
                self.stack[-1][1:] if self.stack else ("normal", 400, False, False, False)
            )
            classes = set(((dict(attrs).get("class")) or "").split())
            in_prose = prev_prose or ("prose" in classes)
            in_article = prev_article or (tag == "article")
            in_mono = prev_mono or (tag in ("code", "pre", "kbd", "samp"))

            style = prev_s
            weight = prev_w
            if tag in ("em", "i") and in_prose:
                style = "italic"
            if "font-bold" in classes or "font-black" in classes:
                weight = 700
            elif "font-semibold" in classes:
                weight = 600
            elif "font-normal" in classes:
                weight = 400
            elif in_prose and tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                weight = 700
            elif in_article and tag == "h1":
                weight = 700
            elif in_prose and tag in ("strong", "b", "th") and prev_w != 700:
                weight = 600

            self.stack.append((tag, style, weight, in_prose, in_mono, in_article))

        def handle_endtag(self, tag: str) -> None:
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    del self.stack[i:]
                    break

        def handle_data(self, data: str) -> None:
            if not self.stack:
                style, weight, in_mono = "normal", 400, False
            else:
                _, style, weight, _, in_mono, _ = self.stack[-1]
            if in_mono:
                return
            key = (style if weight == 400 else "normal", weight)
            bucket = self.out[key]
            for ch in data:
                if not ch.isspace():
                    bucket.add(ch)

    parser = P()
    parser.feed(markup)
    return parser.out


def extract_body(markup: str) -> tuple[str, set[str]]:
    script_cjk = {
        ch
        for block in re.findall(r"<script\b(?![^>]*speculationrules).*?</script>", markup, re.S)
        for ch in block
        if is_cjk(ch)
    }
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


def fetch(url: str, path: Path, sha256: str) -> Path:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        urllib.request.urlretrieve(url, path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != sha256:
        raise SystemExit(
            f"error: {path.name} sha256 {digest} != pinned {sha256}; "
            "delete the cached file if the upstream pin was bumped"
        )
    return path


def _subset_job(job: tuple[str, str, str, int, str, list[int], dict[str, int | float], list[str], str | None]):
    from fontTools import subset
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer

    face_id, family, style, weight, source_str, cps_list, axes, features, size_adjust = job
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

    if "fvar" in font:
        font = instancer.instantiateVariableFont(font, axes, inplace=False)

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
    return face_id, family, style, weight, cps_list, size_adjust, data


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

    nr_roman_src = fetch(NEWSREADER_ROMAN_URL, NEWSREADER_ROMAN_TTF, NEWSREADER_ROMAN_SHA256)
    nr_italic_src = fetch(NEWSREADER_ITALIC_URL, NEWSREADER_ITALIC_TTF, NEWSREADER_ITALIC_SHA256)
    noto_src = fetch(NOTO_URL, NOTO_TTF, NOTO_SHA256)

    nr_roman_cmap = set(TTFont(nr_roman_src, recalcTimestamp=False).getBestCmap())
    nr_italic_cmap = set(TTFont(nr_italic_src, recalcTimestamp=False).getBestCmap())
    noto_cmap = set(TTFont(noto_src, recalcTimestamp=False).getBestCmap())

    page_buckets: dict[str, dict[tuple[str, int], set[str]]] = {}
    post_prose_chars: dict[str, set[str]] = {}
    non_post_400: set[str] = set()
    post_chrome_400: set[str] = set()
    all_400: set[str] = set()
    all_italic_400: set[str] = set()
    all_600: set[str] = set()
    all_700: set[str] = set()

    for page in pages:
        route = canonical_route(args.dist, page)
        markup = page.read_text(encoding="utf-8")
        body_markup, script_cjk = extract_body(markup)
        buckets = classify_styles(body_markup)
        buckets[("normal", 400)] |= script_cjk
        page_buckets[route] = buckets

        all_400 |= buckets[("normal", 400)]
        all_italic_400 |= buckets[("italic", 400)]
        all_600 |= buckets[("normal", 600)]
        all_700 |= buckets[("normal", 700)]

        if route.startswith("/post/"):
            p_markup = prose_text(body_markup)
            p_400 = classify_styles(f'<div class="prose">{p_markup}</div>')[("normal", 400)]
            post_prose_chars[route] = p_400
            post_chrome_400 |= buckets[("normal", 400)] - p_400
        else:
            non_post_400 |= buckets[("normal", 400)]

    latin_base = set(range(0x20, 0x7F)) | {ord(ch) for ch in CORE_PUNCTUATION}
    nr_roman_400 = (
        latin_base | {ord(ch) for ch in all_400 if not is_cjk(ch)}
    ) & nr_roman_cmap
    nr_italic_400 = {ord(ch) for ch in all_italic_400 if not is_cjk(ch)} & nr_italic_cmap
    nr_roman_600 = {ord(ch) for ch in all_600 if not is_cjk(ch)} & nr_roman_cmap
    nr_roman_700 = {ord(ch) for ch in all_700 if not is_cjk(ch)} & nr_roman_cmap

    def is_noto(cp: int) -> bool:
        return cp in noto_cmap and cp not in nr_roman_400

    noto_core_400 = (
        {ord(ch) for ch in (non_post_400 | post_chrome_400) if is_noto(ord(ch))}
        | {ord(ch) for ch in CJK_COMMON_PUNCT if is_noto(ord(ch))}
    )
    noto_600 = {ord(ch) for ch in all_600 if cp_in(ch, noto_cmap, nr_roman_600)}
    noto_700 = {ord(ch) for ch in all_700 if cp_in(ch, noto_cmap, nr_roman_700)}

    post_noto_400: dict[str, set[int]] = {}
    for route, chars in post_prose_chars.items():
        diff = {ord(ch) for ch in chars if is_noto(ord(ch))} - noto_core_400
        if diff:
            post_noto_400[route] = diff

    jobs = [
        ("newsreader-400", NEWSREADER_FAMILY, "normal", 400, str(nr_roman_src), sorted(nr_roman_400), {"wght": 400, "opsz": 18}, NEWSREADER_FEATURES, NEWSREADER_SIZE_ADJUST),
        ("newsreader-italic-400", NEWSREADER_FAMILY, "italic", 400, str(nr_italic_src), sorted(nr_italic_400), {"wght": 400, "opsz": 18}, NEWSREADER_FEATURES, NEWSREADER_SIZE_ADJUST),
        ("newsreader-600", NEWSREADER_FAMILY, "normal", 600, str(nr_roman_src), sorted(nr_roman_600), {"wght": 600, "opsz": 18}, NEWSREADER_FEATURES, NEWSREADER_SIZE_ADJUST),
        ("newsreader-700", NEWSREADER_FAMILY, "normal", 700, str(nr_roman_src), sorted(nr_roman_700), {"wght": 700, "opsz": 24}, NEWSREADER_FEATURES, NEWSREADER_SIZE_ADJUST),
        ("noto-core-400", NOTO_FAMILY, "normal", 400, str(noto_src), sorted(noto_core_400), {"wght": 400}, NOTO_FEATURES, None),
        ("noto-600", NOTO_FAMILY, "normal", 600, str(noto_src), sorted(noto_600), {"wght": 600}, NOTO_FEATURES, None),
        ("noto-700", NOTO_FAMILY, "normal", 700, str(noto_src), sorted(noto_700), {"wght": 700}, NOTO_FEATURES, None),
    ]
    for route, cps in sorted(post_noto_400.items()):
        num = route.rsplit("/", 1)[-1]
        jobs.append((
            f"noto-post-{num}-400",
            NOTO_FAMILY,
            "normal",
            400,
            str(noto_src),
            sorted(cps),
            {"wght": 400},
            NOTO_FEATURES,
            None,
        ))
    jobs = [j for j in jobs if j[5]]

    args.out.mkdir(parents=True, exist_ok=True)
    workers = min(len(jobs), max(1, os.cpu_count() or 4))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_subset_job, jobs))

    faces_meta: dict[str, dict] = {}
    written_files: set[str] = set()
    face_cps: dict[str, set[int]] = {}
    for face_id, family, style, weight, cps_list, size_adjust, data in results:
        digest = hashlib.sha256(data).hexdigest()[:8]
        stem = face_id.replace("noto-", "noto-serif-sc-") if face_id.startswith("noto-") else face_id
        filename = f"{stem}-{digest}.woff2"
        (args.out / filename).write_bytes(data)
        written_files.add(filename)
        cps_set = set(cps_list)
        face_cps[face_id] = cps_set
        meta: dict = {
            "family": family,
            "style": style,
            "weight": weight,
            "file": f"/fonts/{filename}",
            "unicodeRange": unicode_range(cps_set),
        }
        if size_adjust:
            meta["sizeAdjust"] = size_adjust
        faces_meta[face_id] = meta

    for pattern in FONT_GLOBS:
        for old in args.out.glob(pattern):
            if old.name not in written_files:
                old.unlink()

    page_manifest: dict[str, list[str]] = {}
    for route, buckets in sorted(page_buckets.items()):
        used_ids: list[str] = []
        cps_400 = {ord(c) for c in buckets[("normal", 400)]}
        cps_i400 = {ord(c) for c in buckets[("italic", 400)]}
        cps_600 = {ord(c) for c in buckets[("normal", 600)]}
        cps_700 = {ord(c) for c in buckets[("normal", 700)]}

        # Always include core faces on every page; add extra faces only if codepoints hit.
        for candidate, target_cps in [
            ("newsreader-400", cps_400),
            ("newsreader-italic-400", cps_i400),
            ("newsreader-600", cps_600),
            ("newsreader-700", cps_700),
            ("noto-core-400", cps_400),
            (f"noto-post-{route.rsplit('/', 1)[-1]}-400", cps_400),
            ("noto-600", cps_600),
            ("noto-700", cps_700),
        ]:
            if candidate not in faces_meta:
                continue
            if candidate in ("newsreader-400", "noto-core-400") or (face_cps[candidate] & target_cps):
                used_ids.append(candidate)
        page_manifest[route] = used_ids

    manifest = {
        "faces": faces_meta,
        "defaultFaces": [fid for fid in ("newsreader-400", "noto-core-400") if fid in faces_meta],
        "pages": page_manifest,
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    total_bytes = sum((args.out / f).stat().st_size for f in written_files)
    print(f"built {len(written_files)} font subsets ({total_bytes:,} B total) -> {rel_display(args.manifest)}")
    for face_id, meta in faces_meta.items():
        fname = meta["file"].split("/")[-1]
        sz = (args.out / fname).stat().st_size
        print(f"  {fname}: {sz:,} B, {len(face_cps[face_id])} cps")

    covered_all = nr_roman_400 | nr_italic_400 | nr_roman_600 | nr_roman_700 | noto_cmap
    fallback = sorted(
        {ord(ch) for ch in (all_400 | all_italic_400 | all_600 | all_700) if ord(ch) > 0x7F} - covered_all
    )
    if fallback:
        blocks = Counter(unicodedata.name(chr(cp), f"U+{cp:04X}") for cp in fallback)
        print(f"system fallback (no glyph upstream): {dict(blocks)}")


def cp_in(ch: str, noto_cmap: set[int], nr_set: set[int]) -> bool:
    cp = ord(ch)
    return cp in noto_cmap and cp not in nr_set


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

        preloads = set(
            re.findall(r'<link\b[^>]*rel=["\']?preload["\']?[^>]*as=["\']?font["\']?[^>]*href=["\']?([^"\'\s>]+)', markup)
        )
        face_files = {b["file"] for b in page_blocks}
        for pl in sorted(preloads):
            if not (args.dist / pl.lstrip("/")).exists():
                print(f"✗ {page.relative_to(args.dist)}: preload 指向不存在文件 {pl}")
                problems += 1
            elif pl not in face_files:
                print(f"✗ {page.relative_to(args.dist)}: preload 了未在页面使用的字体 {pl}")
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

        body_markup, _ = extract_body(markup)
        buckets = classify_styles(body_markup)
        summary = []
        for style, w in (("normal", 400), ("italic", 400), ("normal", 600), ("normal", 700)):
            chars = buckets[(style, w)]
            cjk = {ord(ch) for ch in chars if is_cjk(ch)}
            latin = {ord(ch) for ch in chars if is_latin(ch)}
            if cjk:
                miss = sorted(cjk - by_key.get((NOTO_FAMILY, "normal", w), set()))
                if miss:
                    sample = "".join(chr(c) for c in miss[:12])
                    print(f"✗ {page.relative_to(args.dist)} [w{w} CJK]: 缺 {len(miss)} 字（{sample}）")
                    problems += 1
                else:
                    summary.append(f"w{w}-cjk:{len(cjk)}")
            if latin:
                miss = sorted(latin - by_key.get((NEWSREADER_FAMILY, style, w), set()))
                if miss:
                    sample = "".join(chr(c) for c in miss[:12])
                    print(f"✗ {page.relative_to(args.dist)} [{style}-w{w} Latin]: 缺 {len(miss)} 字符（{sample}）")
                    problems += 1
                else:
                    summary.append(f"{style[0]}{w}-lat:{len(latin)}")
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
        '<article><h1 class="post-h1">标题Title</h1>'
        '<div class="prose"><p>正文Hello<em>斜体Em</em><strong>加粗Bold</strong><code>代码</code></p>'
        "<h2>小节<strong>粗</strong></h2></div></article>"
        '<section><h2>2026</h2></section>'
    )
    w = classify_styles(sample)
    assert {"标", "题", "小", "节", "粗", "T", "i", "t", "l", "e"} <= w[("normal", 700)]
    assert {"加", "粗", "B", "o", "l", "d"} == w[("normal", 600)]
    assert {"斜", "体", "E", "m"} == w[("italic", 400)]
    assert {"正", "文", "H", "e", "l", "o", "2", "0", "6"} <= w[("normal", 400)]
    assert "代" not in set().union(*w.values())

    minified = (
        '@font-face{font-family:"Newsreader";font-style:italic;font-display:swap;font-weight:400;'
        'src:url(/fonts/newsreader-italic-400-12345678.woff2) format("woff2");unicode-range:U+0020-007E;size-adjust:106%;}'
    )
    parsed = face_blocks(minified)
    assert len(parsed) == 1 and parsed[0]["style"] == "italic" and ord("A") in parsed[0]["range"]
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

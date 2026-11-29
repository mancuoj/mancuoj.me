#!/usr/bin/env python3
"""Rebuild the self-hosted Noto Serif SC (400 / 600 / 900) subsets.

Run by hand when a post introduces a character outside the committed subsets,
or when an upstream font version is bumped:

    pnpm build
    pnpm fonts          # same as: python3 scripts/fonts/subset-fonts.py

This is deliberately NOT part of `pnpm build`. The script rewrites
public/fonts/*.woff2, src/styles/fonts.css and src/lib/font-preload.ts, all of
which are committed. CI runs it after building and commits the result with
`[skip ci]` when the subsets change, so a new article cannot ship with missing
glyphs; running it locally is still supported. It scans the built HTML in dist/
for the characters the site actually renders at each weight:

  noto-serif-sc-latin-400-<hash>.woff2
      Latin text (ASCII, Latin-1, Latin Extended-A, typographic punctuation) at 400.
      Preloaded.
  noto-serif-sc-core-400-<hash>.woff2
      CJK shared by non-post pages (titles, tags, 404), post chrome, and all CJK
      punctuation at 400. Preloaded.
  noto-serif-sc-shared-400-<hash>.woff2
      CJK used at 400 by two or more article bodies.
  noto-serif-sc-post-<n>-400-<hash>.woff2
      CJK used at 400 by exactly one article body. Only that article requests it.
  noto-serif-sc-600-<hash>.woff2
      Latin + CJK used at 600 (strong / b / th in prose).
  noto-serif-sc-900-<hash>.woff2
      Latin + CJK used at 900 (article h1 and prose h2–h6).

Each subset is instantiated from the pinned NotoSerifSC[wght].ttf variable font
into a static weight WOFF2 and gated by an exact unicode-range. File names carry
a content hash and public/_headers marks /fonts/* immutable, so repeat visits
never revalidate a font.

Code keeps the system monospace stack. Run `pnpm build` before this script so
the scan sees the current content.

Requires fonttools + brotli: `pip install -r scripts/fonts/requirements.txt`.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import re
import sys
import unicodedata
import urllib.request
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

try:
    from fontTools import subset
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer
except ImportError:  # pragma: no cover
    sys.exit("error: missing fonttools/brotli; run: pip install fonttools brotli")

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "fonts"

# Upstream source, pinned so reruns are reproducible.
NOTO_URL = (
    "https://raw.githubusercontent.com/google/fonts/"
    "2e61f4355afd22b801791b0df176065082423b87/ofl/notoserifsc/NotoSerifSC%5Bwght%5D.ttf"
)
NOTO_SHA256 = "050080d9255a86808f2945bffac582b31ef32bc36411ce29563b4961670c66f9"
NOTO_TTF = CACHE / "NotoSerifSC[wght].ttf"

FAMILY = "Noto Serif SC"

# Latin: full ASCII + Latin-1 + Latin Extended-A, plus the typographic
# punctuation the site can render. Kept as a safety net for future copy.
LATIN_BLOCKS = [range(0x20, 0x7F), range(0xA0, 0x180)]
CORE_PUNCTUATION = "‘’“”–—…·©✳"

# CJK punctuation and fullwidth forms are needed by every Chinese page.
CJK_PUNCT = list(range(0x3000, 0x3040)) + list(range(0xFF01, 0xFF5F))

# Keep chws/halt so text-spacing-trim collapses CJK punctuation, plus tnum for dates.
FONT_FEATURES = ["ccmp", "locl", "liga", "kern", "mark", "mkmk", "chws", "halt", "tnum"]

FONT_GLOBS = (
    "noto-serif-sc-*.woff2",
    "clear-han-*.woff2",
    "libertinus-*.woff2",
)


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


def is_cjk_char(ch: str) -> bool:
    cp = ord(ch)
    return 0x3000 <= cp <= 0x303F or 0x4E00 <= cp <= 0x9FFF or 0xFF00 <= cp <= 0xFFEF


def strip_tags(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


def classify_weights(markup: str) -> dict[int, set[str]]:
    """按页面实际渲染字重给字符分类：正文/界面 400，strong/b/th 600，文章标题 900。

    `code`/`pre`/`kbd`/`samp` 走系统等宽字体，不计入 Noto Serif SC 的覆盖要求。
    """

    class P(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            # Each stack frame: (tag, weight, in_prose, in_mono, in_article)
            self.stack: list[tuple[str, int, bool, bool, bool]] = []
            self.out: dict[int, set[str]] = {400: set(), 600: set(), 900: set()}

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            prev_w, prev_prose, prev_mono, prev_article = (
                self.stack[-1][1:] if self.stack else (400, False, False, False)
            )
            attr_map = dict(attrs)
            classes = set((attr_map.get("class") or "").split())

            in_prose = prev_prose or ("prose" in classes)
            in_article = prev_article or (tag == "article")
            in_mono = prev_mono or (tag in ("code", "pre", "kbd", "samp"))

            weight = prev_w
            if "font-black" in classes:
                weight = 900
            elif "font-semibold" in classes:
                weight = 600
            elif "font-normal" in classes:
                weight = 400
            elif in_prose and tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                weight = 900
            elif in_article and tag == "h1":
                weight = 900
            elif in_prose and tag in ("strong", "b", "th"):
                if prev_w != 900:
                    weight = 600

            self.stack.append((tag, weight, in_prose, in_mono, in_article))

        def handle_endtag(self, tag: str) -> None:
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    del self.stack[i:]
                    break

        def handle_data(self, data: str) -> None:
            if not self.stack:
                weight, in_mono = 400, False
            else:
                _, weight, _, in_mono, _ = self.stack[-1]
            if in_mono:
                return
            bucket = self.out[weight]
            for ch in data:
                if not ch.isspace():
                    bucket.add(ch)

    parser = P()
    parser.feed(markup)
    return parser.out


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


def scan_content(dist: Path):
    pages = sorted(dist.rglob("*.html"))
    if not pages:
        raise SystemExit(f"error: no HTML in {dist}; run `pnpm build` first")
    counts: Counter[str] = Counter()
    pages_per_char_400: dict[str, int] = Counter()
    non_post_400: set[str] = set()
    post_pages_400: dict[str, dict[str, set[str]]] = {}
    chars_600: set[str] = set()
    chars_900: set[str] = set()

    for page in pages:
        markup = page.read_text(encoding="utf-8")
        # UI copy injected by inline scripts (theme toggle labels) still triggers
        # a font download although it is absent from the static markup.
        script_cjk = {
            ch
            for block in re.findall(r"<script\b.*?</script>", markup, re.S)
            for ch in block
            if is_cjk_char(ch)
        }
        body = re.search(r"<body.*?</body>", markup, re.S)
        body_markup = body.group(0) if body else markup
        body_markup = re.sub(r"<(script|style)\b.*?</\1>", "", body_markup, flags=re.S)

        weights = classify_weights(body_markup)
        page_400 = weights[400] | script_cjk
        chars_600 |= weights[600]
        chars_900 |= weights[900]

        text = strip_tags(body_markup)
        counts.update(text)
        counts.update(script_cjk)
        for ch in page_400:
            pages_per_char_400[ch] += 1

        if "/post/" in page.as_posix():
            prose_markup = prose_text(body_markup)
            prose_400 = classify_weights(f'<div class="prose">{prose_markup}</div>')[400]
            post_pages_400[page.as_posix()] = {
                "all": page_400,
                "prose": prose_400,
            }
        else:
            non_post_400 |= page_400

    return counts, pages_per_char_400, non_post_400, post_pages_400, chars_600, chars_900


def compute_charsets(
    counts: Counter,
    pages_per_char_400: dict[str, int],
    non_post_400: set[str],
    post_pages_400: dict[str, dict[str, set[str]]],
    chars_600: set[str],
    chars_900: set[str],
    cmap: set[int],
):
    used = {ord(ch) for ch in counts}
    latin_base = {cp for block in LATIN_BLOCKS for cp in block}
    latin_base |= {ord(ch) for ch in CORE_PUNCTUATION}
    latin_base &= cmap

    latin_400 = latin_base | {cp for cp in used if cp in cmap and not is_cjk_char(chr(cp))}

    is_cjk = lambda cp: cp in cmap and cp not in latin_400
    punct = {cp for cp in CJK_PUNCT if cp in cmap}

    core_400 = {ord(ch) for ch in non_post_400 if is_cjk(ord(ch))}
    for page in post_pages_400.values():
        core_400 |= {ord(ch) for ch in page["all"] - page["prose"] if is_cjk(ord(ch))}
    core_400 |= punct

    body_400 = {
        path: {ord(ch) for ch in data["prose"] if is_cjk(ord(ch))}
        for path, data in post_pages_400.items()
    }
    body_all = set().union(*body_400.values()) if body_400 else set()
    assignable = body_all - core_400
    shared_400 = {cp for cp in assignable if pages_per_char_400[chr(cp)] >= 2}
    per_post_400 = {
        path: {cp for cp in chars if cp in assignable and cp not in shared_400}
        for path, chars in body_400.items()
    }

    set_600 = latin_base | {ord(ch) for ch in chars_600 if ord(ch) in cmap}
    set_900 = latin_base | {ord(ch) for ch in chars_900 if ord(ch) in cmap}

    return latin_400, core_400, shared_400, per_post_400, set_600, set_900


def subset_static_woff2(source: Path, chars: set[int], wght: int) -> bytes:
    """Subset source font to `chars`, instantiate static `wght`, and encode as WOFF2."""
    font = TTFont(source, recalcTimestamp=False)
    options = subset.Options()
    options.layout_features = FONT_FEATURES
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    options.name_legacy = True
    options.notdef_outline = True
    options.recalc_timestamp = False
    options.canonical_order = True
    options.layout_closure = True

    subsetter = subset.Subsetter(options=options)
    subsetter.populate(unicodes=sorted(chars))
    subsetter.subset(font)

    if "fvar" in font:
        font = instancer.instantiateVariableFont(font, {"wght": wght}, inplace=False)

    font.flavor = "woff2"
    buffer = io.BytesIO()
    font.save(buffer)
    data = buffer.getvalue()
    if data[:4] != b"wOF2":
        raise SystemExit("error: subsetter did not produce WOFF2")
    return data


def write_font(out: Path, stem: str, data: bytes) -> Path:
    digest = hashlib.sha256(data).hexdigest()[:8]
    path = out / f"{stem}-{digest}.woff2"
    path.write_bytes(data)
    return path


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


def describe(path: Path) -> str:
    font = TTFont(path)
    return (
        f"{path.name}: {path.stat().st_size:,} B, cmap {len(font.getBestCmap())} cps, "
        f"glyphs {len(font.getGlyphOrder())}"
    )


def face_css(file: str, weight: int, chars: set[int]) -> str:
    return (
        "@font-face {\n"
        f'  font-family: "{FAMILY}";\n'
        "  font-style: normal;\n"
        "  font-display: swap;\n"
        f"  font-weight: {weight};\n"
        f'  src: url("/fonts/{file}") format("woff2");\n'
        f"  unicode-range: {unicode_range(chars)};\n"
        "}\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--out", type=Path, default=ROOT / "public" / "fonts")
    parser.add_argument("--css", type=Path, default=ROOT / "src" / "styles" / "fonts.css")
    parser.add_argument(
        "--preload-ts",
        type=Path,
        default=ROOT / "src" / "lib" / "font-preload.ts",
    )
    args = parser.parse_args()

    source = fetch(NOTO_URL, NOTO_TTF, NOTO_SHA256)
    cmap = set(TTFont(source, recalcTimestamp=False).getBestCmap())

    counts, pages_per_char_400, non_post_400, post_pages_400, chars_600, chars_900 = scan_content(
        args.dist
    )
    latin_400, core_400, shared_400, per_post_400, set_600, set_900 = compute_charsets(
        counts, pages_per_char_400, non_post_400, post_pages_400, chars_600, chars_900, cmap
    )

    args.out.mkdir(parents=True, exist_ok=True)
    written: list[tuple[Path, int, set[int]]] = []
    files: list[tuple[str, int, set[int]]] = []

    jobs: list[tuple[str, int, set[int]]] = [
        ("noto-serif-sc-latin-400", 400, latin_400),
        ("noto-serif-sc-core-400", 400, core_400),
        ("noto-serif-sc-shared-400", 400, shared_400),
    ]
    for page, chars in per_post_400.items():
        if chars:
            number = Path(page).stem
            jobs.append((f"noto-serif-sc-post-{number}-400", 400, chars))
    jobs.append(("noto-serif-sc-600", 600, set_600))
    jobs.append(("noto-serif-sc-900", 900, set_900))

    for stem, weight, chars in jobs:
        if not chars:
            continue
        data = subset_static_woff2(source, chars, weight)
        path = write_font(args.out, stem, data)
        files.append((path.name, weight, chars))
        written.append((path, weight, chars))

    # Verify cmaps and per-weight coverage before writing any CSS.
    for path, _, wanted in written:
        got = set(TTFont(path).getBestCmap())
        if got != wanted:
            raise SystemExit(
                f"error: {path.name} cmap mismatch: missing "
                f"{sorted(wanted - got)[:8]} extra {sorted(got - wanted)[:8]}"
            )

    non_post_cjk = {ord(ch) for ch in non_post_400 if is_cjk_char(ch) and ord(ch) in cmap}
    if non_post_cjk - core_400:
        raise SystemExit(
            f"error: non-post CJK missing from core: {sorted(non_post_cjk - core_400)[:8]}"
        )
    for page, data in post_pages_400.items():
        covered = core_400 | shared_400 | per_post_400.get(page, set())
        missing = {ord(ch) for ch in data["all"] if is_cjk_char(ch) and ord(ch) in cmap} - covered
        if missing:
            raise SystemExit(f"error: {page} missing 400 CJK: {sorted(missing)[:8]}")

    # Same family + weight faces must not overlap: the browser downloads every
    # face whose range hits, and overlap only adds requests.
    for i in range(len(files)):
        for j in range(i + 1, len(files)):
            if files[i][1] != files[j][1]:
                continue
            common = files[i][2] & files[j][2]
            if common:
                raise SystemExit(
                    f"error: {FAMILY} {files[i][1]} 的 unicode-range 重叠："
                    f"{files[i][0]} ∩ {files[j][0]} = {sorted(common)[:8]}"
                )

    # Drop fonts from previous runs, keeping only the files just written.
    expected = {path.name for path, _, _ in written}
    for pattern in FONT_GLOBS:
        for old in args.out.glob(pattern):
            if old.name not in expected:
                old.unlink()

    css = (
        "/* Generated by scripts/fonts/subset-fonts.py. Do not edit by hand.\n"
        "   Rerun `pnpm build && pnpm fonts` after a post introduces a character\n"
        "   outside the committed subsets. */\n\n"
        + "\n".join(face_css(name, weight, chars) for name, weight, chars in files)
    )
    args.css.write_text(css, encoding="utf-8")

    latin_file = next(name for name, w, chars in files if w == 400 and chars == latin_400)
    core_file = next(name for name, w, chars in files if w == 400 and chars == core_400)
    args.preload_ts.parent.mkdir(parents=True, exist_ok=True)
    args.preload_ts.write_text(
        "// Generated by scripts/fonts/subset-fonts.py. Do not edit by hand.\n"
        f'export const preloadFont = "/fonts/{latin_file}";\n'
        f'export const preloadCjkFont = "/fonts/{core_file}";\n',
        encoding="utf-8",
    )

    cjk_400_total = len(core_400) + len(shared_400) + sum(len(v) for v in per_post_400.values())
    print(
        f"content: {sum(counts.values()):,} chars, "
        f"400: {len(latin_400)} Latin + {cjk_400_total} CJK, "
        f"600: {len(set_600)} cps, 900: {len(set_900)} cps"
    )
    for path, _, _ in written:
        print(describe(path))
    print(f"css: {args.css.relative_to(ROOT)}")
    print(f"preload: {args.preload_ts.relative_to(ROOT)}")

    fallback = sorted(cp for cp in map(ord, counts) if cp > 0x7F and cp not in cmap)
    if fallback:
        blocks = Counter()
        for cp in fallback:
            if 0x4E00 <= cp <= 0x9FFF:
                blocks["CJK"] += 1
            elif 0x3000 <= cp <= 0x303F:
                blocks["CJK punctuation"] += 1
            elif 0xFF00 <= cp <= 0xFFEF:
                blocks["fullwidth forms"] += 1
            else:
                blocks[unicodedata.name(chr(cp), f"U+{cp:04X}")] += 1
        print(f"system fallback (no glyph upstream): {dict(blocks)}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""逐页按字重校验字体切片：每个非等宽字符（400 / 600 / 900）都必须落在对应字重的
@font-face unicode-range 里，且该 face 指向的 woff2 的 cmap 真的包含它。

    pnpm build
    pnpm verify:fonts

任何一项不满足都会以非零退出码结束，并列出页 / 字重 / 字 / 文件。

自检（改字体/切片的人请照做）：

    python3 scripts/fonts/verify-fonts.py --selftest

`--selftest` 只验纯逻辑（字符判定、range 解析、字重分类、face 解析），不需要 dist 和 fonttools。
切片管线本身要用一次真实构建来验：`pnpm build && pnpm fonts && pnpm build`。
"""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

NEWSREADER_FAMILY = "Newsreader"
NOTO_FAMILY = "Noto Serif SC"
FAMILIES = (NEWSREADER_FAMILY, NOTO_FAMILY)


def is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return 0x3000 <= cp <= 0x303F or 0x4E00 <= cp <= 0x9FFF or 0xFF00 <= cp <= 0xFFEF


def is_latin(ch: str) -> bool:
    cp = ord(ch)
    return 0x21 <= cp <= 0x7E or 0xA0 <= cp <= 0x17F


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


def classify_weights(markup: str) -> dict[int, set[str]]:
    """与 subset-fonts.py 保持一致的零依赖字重分类器。"""

    class P(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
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


def face_blocks(css_text: str) -> list[dict]:
    blocks = []
    for m in re.finditer(r"@font-face\s*\{(.*?)\}", css_text, re.S):
        body = m.group(1)
        fam = re.search(r'font-family:\s*"([^"]+)"', body) or re.search(
            r"font-family:\s*([^;}]+)", body
        )
        if not fam:
            continue
        family = fam.group(1).strip().strip('"')
        if family not in FAMILIES:
            continue
        style_m = re.search(r"font-style:\s*([^;}]+)", body)
        style = style_m.group(1).strip() if style_m else "normal"
        weight = re.search(r"font-weight:\s*(\d+)", body)
        src = re.search(r'url\(\s*"?([^")]+)"?\s*\)', body)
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


def selftest() -> None:
    assert parse_ranges("U+4E00-4E03,U+3000") == {0x4E00, 0x4E01, 0x4E02, 0x4E03, 0x3000}
    assert is_cjk("十") and is_cjk("，") and not is_cjk("A") and not is_cjk("1")
    assert is_latin("A") and is_latin("1") and is_latin("é") and not is_latin("十") and not is_latin(" ")
    sample = (
        '<article><h1 class="font-black">标题Title</h1>'
        '<div class="prose"><p>正文Hello<strong>加粗Bold</strong><code>代码</code></p>'
        "<h2>小节<strong>粗</strong></h2></div></article>"
        '<section><h2>2026</h2></section>'
    )
    w = classify_weights(sample)
    assert {"标", "题", "小", "节", "粗", "T", "i", "t", "l", "e"} <= w[900]
    assert {"加", "粗", "B", "o", "l", "d"} == w[600]
    assert {"正", "文", "H", "e", "l", "o", "2", "0", "6"} <= w[400]
    assert "代" not in (w[400] | w[600] | w[900])

    sample_css = """
    @font-face {
      font-family: "Newsreader";
      font-style: italic;
      font-display: swap;
      font-weight: 400;
      src: url("/fonts/newsreader-italic-400-12345678.woff2") format("woff2");
      unicode-range: U+0020-007E;
      size-adjust: 106%;
    }
    @font-face {
      font-family: "Noto Serif SC";
      font-style: normal;
      font-display: swap;
      font-weight: 400;
      src: url("/fonts/noto-serif-sc-core-400-abcdef01.woff2") format("woff2");
      unicode-range: U+4E00-4E01;
    }
    """
    parsed = face_blocks(sample_css)
    assert len(parsed) == 2
    assert parsed[0]["family"] == NEWSREADER_FAMILY and parsed[0]["style"] == "italic"
    assert parsed[0]["weight"] == 400 and ord("A") in parsed[0]["range"]
    assert parsed[1]["family"] == NOTO_FAMILY and parsed[1]["style"] == "normal"
    assert parsed[1]["range"] == {0x4E00, 0x4E01}
    print("✓ guard selftest")


if "--selftest" in sys.argv:
    selftest()
    sys.exit(0)

try:
    from fontTools.ttLib import TTFont
except ImportError:  # pragma: no cover
    sys.exit(
        "error: 缺少 fonttools。先装依赖再跑：\n"
        "  python3 -m venv .venv-fonts && .venv-fonts/bin/pip install -r scripts/fonts/requirements.txt\n"
        "  .venv-fonts/bin/python scripts/fonts/verify-fonts.py\n"
        "（CI 里由 workflow 的 `Install font tools` 自动装好，不需要手动处理。）"
    )

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "dist"


def main() -> None:
    pages = sorted(DIST.rglob("*.html"))
    if not pages:
        sys.exit("error: dist 里没有 HTML，先跑 pnpm build")

    css_files = sorted((DIST / "_astro").glob("*.css"))
    if not css_files:
        sys.exit("error: dist/_astro 里没有 CSS，先跑 pnpm build")

    blocks: list[dict] = []
    for css in css_files:
        blocks.extend(face_blocks(css.read_text(encoding="utf-8")))
    if not blocks:
        sys.exit("error: 构建产物里找不到 Newsreader / Noto Serif SC 的 @font-face")

    # 1) 每个 face 的 unicode-range 必须和它指向的 woff2 的 cmap 完全一致。
    problems = 0
    by_key: dict[tuple[str, str, int], set[int]] = {}
    for b in blocks:
        path = DIST / b["file"].lstrip("/")
        if not path.exists():
            print(f"✗ {b['file']} 不存在（CSS 引用了没写进 dist 的文件）")
            problems += 1
            continue
        cmap = set(TTFont(path).getBestCmap())
        key = (b["family"], b["style"], b["weight"])
        by_key.setdefault(key, set()).update(cmap)
        if cmap != b["range"]:
            miss = sorted(b["range"] - cmap)[:6]
            extra = sorted(cmap - b["range"])[:6]
            print(f"✗ {path.name}: unicode-range 与 cmap 不一致，缺 {miss} 多 {extra}")
            problems += 1
    print(f"faces: {len(blocks)} 个，range/cmap 一致 {len(blocks) - problems}/{len(blocks)}")

    # 1b) 必需字重/字形切片存在性校验。
    required = [
        (NEWSREADER_FAMILY, "normal", 400),
        (NEWSREADER_FAMILY, "italic", 400),
        (NEWSREADER_FAMILY, "normal", 600),
        (NEWSREADER_FAMILY, "normal", 900),
        (NOTO_FAMILY, "normal", 400),
    ]
    for req in required:
        if req not in by_key:
            print(f"✗ 缺少必需字体切片: {req[0]} {req[1]} {req[2]}")
            problems += 1

    # 2) 同族同字形同字重的切片之间不允许 unicode-range 重叠。
    for i in range(len(blocks)):
        for j in range(i + 1, len(blocks)):
            key_i = (blocks[i]["family"], blocks[i]["style"], blocks[i]["weight"])
            key_j = (blocks[j]["family"], blocks[j]["style"], blocks[j]["weight"])
            if key_i != key_j:
                continue
            common = blocks[i]["range"] & blocks[j]["range"]
            if common:
                print(
                    f"✗ {key_i[0]} {key_i[1]} {key_i[2]} 重叠："
                    f"{blocks[i]['file']} ∩ {blocks[j]['file']} ({len(common)} cps)"
                )
                problems += 1

    # 3) 逐页按字重校验：汉字由 Noto Serif SC 覆盖，西文由 Newsreader 覆盖。
    for page in pages:
        markup = page.read_text(encoding="utf-8")
        body = re.search(r"<body.*?</body>", markup, re.S)
        body_markup = body.group(0) if body else markup
        body_markup = re.sub(r"<(script|style)\b.*?</\1>", "", body_markup, flags=re.S)
        weights = classify_weights(body_markup)

        page_ok = True
        summary = []
        for w in (400, 600, 900):
            cjk = {ord(ch) for ch in weights[w] if is_cjk(ch)}
            latin = {ord(ch) for ch in weights[w] if is_latin(ch)}
            if cjk:
                missing_cjk = sorted(cjk - by_key.get((NOTO_FAMILY, "normal", w), set()))
                if missing_cjk:
                    sample = "".join(chr(c) for c in missing_cjk[:12])
                    print(
                        f"✗ {page.relative_to(DIST)} [w{w} CJK]: 有 {len(missing_cjk)} 个字不在切片里（如「{sample}」）"
                    )
                    problems += 1
                    page_ok = False
                else:
                    summary.append(f"w{w}-cjk:{len(cjk)}")
            if latin:
                missing_latin = sorted(latin - by_key.get((NEWSREADER_FAMILY, "normal", w), set()))
                if missing_latin:
                    sample = "".join(chr(c) for c in missing_latin[:12])
                    print(
                        f"✗ {page.relative_to(DIST)} [w{w} Latin]: 有 {len(missing_latin)} 个字符不在切片里（如「{sample}」）"
                    )
                    problems += 1
                    page_ok = False
                else:
                    summary.append(f"w{w}-latin:{len(latin)}")
        if page_ok:
            print(f"✓ {page.relative_to(DIST)}: {' '.join(summary) or '0 chars'}")

    if problems:
        sys.exit(1)
    print("all pages covered")


if __name__ == "__main__":
    main()

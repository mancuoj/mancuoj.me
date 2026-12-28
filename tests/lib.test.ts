import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fullDate, isoDate, listDate } from '../src/lib/dates'
import { fetchIssues, fetchPinned, isPublishableIssue } from '../src/lib/github'
import { renderMarkdown } from '../src/lib/markdown'
import {
  groupPostsByYear,
  issuesToPosts,
  loadBackupIssues,
  sortPinnedFirst,
} from '../src/lib/posts'
import { canonicalPath } from '../src/lib/site'
import { plainExcerpt } from '../src/lib/text'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('plainExcerpt', () => {
  it('drops markup and takes the first paragraph', () => {
    const md = '这是**第一**段，带[链接](https://a.example)。\n\n第二段'
    expect(plainExcerpt(md)).toBe('这是第一段，带链接。')
    expect(plainExcerpt('前 `code` 后')).not.toContain('code')
  })

  it('handles CRLF, space-only blank lines, and leading headings', () => {
    expect(plainExcerpt('第一段\r\n\r\n第二段')).toBe('第一段')
    expect(plainExcerpt('第一段\n \n第二段')).toBe('第一段')
    expect(plainExcerpt('## 学习\n\n- 依旧在简单课程上挣扎\n- 第二条')).toBe(
      '依旧在简单课程上挣扎 第二条',
    )
    expect(plainExcerpt('## 仅标题')).toBe('仅标题')
  })

  it('truncates with an ellipsis', () => {
    const out = plainExcerpt('字'.repeat(200))
    expect(out.endsWith('…')).toBe(true)
    expect(Array.from(out)).toHaveLength(161)
  })
})

describe('dates', () => {
  const date = new Date(Date.UTC(2026, 10, 1))
  it('formats list, full and iso dates', () => {
    expect(listDate(date)).toBe('11.01')
    expect(fullDate(date)).toBe('2026 年 11 月 1 日')
    expect(isoDate(date)).toBe('2026-11-01')
  })
})

describe('canonicalPath', () => {
  it('normalizes file-format Astro output paths', () => {
    expect(canonicalPath('/')).toBe('/')
    expect(canonicalPath('/index.html')).toBe('/')
    expect(canonicalPath('/post/10.html')).toBe('/post/10')
  })
})

describe('renderMarkdown links & security invariants', () => {
  it('autolinks URLs cleanly without eating CJK punctuation or filenames', async () => {
    const html = await renderMarkdown(
      [
        '- 书架：https://hackerbooks.org',
        '- 括号（https://a.example/path），逗号',
        '- 结尾句号 Visit www.example.com.',
        '- 文件名不链接：Node.js 和 config.json 和 global.css',
        '- 行内代码 `https://code.example` 不链接',
        '- 已有 [链接](https://exist.example) 不重复链接',
      ].join('\n'),
    )
    expect(html).toContain('<a href="https://hackerbooks.org">hackerbooks.org</a>')
    expect(html).toContain('（<a href="https://a.example/path">a.example/path</a>），逗号')
    expect(html).toContain('<a href="https://www.example.com">www.example.com</a>.')
    expect(html).not.toContain('href="https://Node.js"')
    expect(html).not.toContain('href="https://config.json"')
    expect(html).toContain('<code>https://code.example</code>')
    expect(html).toContain('<a href="https://exist.example">链接</a>')
  })

  it('preserves relative, query, tel, explicit URL, and percent-encoded CJK links', async () => {
    const html = await renderMarkdown(
      [
        '- [相对](./notes)',
        '- [上一篇](../10)',
        '- [本页](?a=1)',
        '- [电话](tel:123)',
        '- 裸中文路径：https://example.com/中文路径',
        '- [API中文](https://example.com/中文)',
        '- [https://example.com/《书》](https://example.com/《书》)',
        '- 编码加中文标点：https://example.com/foo%20bar，后文',
      ].join('\n'),
    )
    expect(html).toContain('<a href="./notes">相对</a>')
    expect(html).toContain('<a href="../10">上一篇</a>')
    expect(html).toContain('<a href="?a=1">本页</a>')
    expect(html).toContain('<a href="tel:123">电话</a>')
    expect(html).toContain('example.com/中文路径</a>')
    expect(html).toContain('>API中文</a>')
    expect(html).toContain('>https://example.com/《书》</a>')
    expect(html).toContain(
      '<a href="https://example.com/foo%20bar">example.com/foo%20bar</a>，后文',
    )
    expect(html).not.toContain('https://./notes')
    expect(html).not.toContain('https://../10')
    expect(html).not.toContain('https://?a=1')
    expect(html).not.toContain('https://tel:123')
  })

  it('strips raw HTML without swallowing adjacent text and neutralizes dangerous protocols', async () => {
    const htmlWithAdjacent = await renderMarkdown(
      [
        '<img src="a">',
        '请访问 <https://example.com> 继续',
        '正文 a<b 且 c>d',
        '',
        '<script>alert(1)</script>',
      ].join('\n'),
    )
    expect(htmlWithAdjacent).toContain('请访问')
    expect(htmlWithAdjacent).toContain('example.com')
    expect(htmlWithAdjacent).toMatch(/正文 a(?:&lt;|&#x3C;)b 且 c(?:&gt;|>)d/)
    expect(htmlWithAdjacent).not.toContain('<script')
    expect(htmlWithAdjacent).not.toContain('<img')

    const htmlWithBadLink = await renderMarkdown('点击 [bad](javascript:alert(3)) 测试')
    expect(htmlWithBadLink).toContain('<a>bad</a>')
    expect(htmlWithBadLink).not.toContain('javascript:')
  })
})

describe('github fetch & backup fallback', () => {
  it('filters PRs and non-owner issues, paginates, and retries transient 5xx errors', async () => {
    const page1 = Array.from({ length: 100 }, (_, i) => ({
      number: i + 1,
      title: `Issue ${i + 1}`,
      body: 'body',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      html_url: `https://github.com/u/r/issues/${i + 1}`,
      labels: [],
      user: { login: i === 1 ? 'stranger' : 'u' },
      ...(i === 0 ? { pull_request: {} } : {}),
    }))
    const mockFetch = vi
      .fn()
      .mockResolvedValueOnce(new Response('bad gateway', { status: 502 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(page1), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify([]), { status: 200 }))
    vi.stubGlobal('fetch', mockFetch)

    const issues = await fetchIssues('u/r', 'tok')
    expect(mockFetch).toHaveBeenCalledTimes(3)
    expect(String(mockFetch.mock.calls[0][0])).toContain('creator=u')
    expect(issues).toHaveLength(98)
    expect(
      isPublishableIssue(
        {
          number: 999,
          title: 'x',
          body: '',
          created_at: '',
          updated_at: '',
          html_url: '',
          labels: [],
          user: { login: 'other' },
        },
        'u',
      ),
    ).toBe(false)
  })

  it('does not retry 403 and handles fetchPinned gracefully', async () => {
    const mockFetch = vi.fn().mockResolvedValue(new Response('forbidden', { status: 403 }))
    vi.stubGlobal('fetch', mockFetch)

    await expect(fetchIssues('u/r')).rejects.toThrow('GitHub issues 403')
    expect(mockFetch).toHaveBeenCalledTimes(1)
    expect(await fetchPinned('u/r')).toEqual(new Set())
    expect(await fetchPinned('u/r', 'tok')).toEqual(new Set())
  })

  it('loads backup issues chronologically, hoists pinned only via sortPinnedFirst, and rejects missing files', async () => {
    const tmp = mkdtempSync(join(tmpdir(), 'mancuoj-backup-'))
    try {
      mkdirSync(join(tmp, 'posts'), { recursive: true })
      writeFileSync(
        join(tmp, 'index.json'),
        JSON.stringify([
          {
            number: 2,
            title: '第二篇',
            date: '2026-06-10',
            updated: '2026-06-11',
            created_at: '2026-06-10T03:32:40Z',
            updated_at: '2026-06-11T03:32:40Z',
            tags: ['学习'],
            labels: [{ name: '学习', color: '0e8a16' }],
            pinned: true,
            source: 'https://github.com/mancuoj/mancuoj.me/issues/2',
          },
          {
            number: 10,
            title: '第十篇',
            date: '2026-11-01',
            updated: '2026-11-01',
            tags: ['日志'],
            source: 'https://github.com/mancuoj/mancuoj.me/issues/10',
          },
          {
            number: 11,
            title: '纯代码标题兜底',
            date: '2026-12-01',
            updated: '2026-12-01',
            source: 'https://github.com/mancuoj/mancuoj.me/issues/11',
          },
        ]),
      )
      writeFileSync(join(tmp, 'posts', '0002-第二篇.md'), '---\nnumber: 2\n---\n\n正文内容\n')
      writeFileSync(
        join(tmp, 'posts', '0010-第十篇.md'),
        '---\nnumber: 10\n---\n\n## 小节\n\n- 实际首段\n',
      )
      writeFileSync(
        join(tmp, 'posts', '0011-纯代码标题兜底.md'),
        '---\nnumber: 11\n---\n\n```ts\nconst x = 1\n```\n',
      )

      const { issues, pinned } = loadBackupIssues(tmp)
      const posts = await issuesToPosts(issues, pinned)
      expect(posts.map((p) => p.number)).toEqual([11, 10, 2])
      expect(sortPinnedFirst(posts).map((p) => p.number)).toEqual([2, 11, 10])
      expect(groupPostsByYear(posts).map((g) => [g.year, g.posts.map((p) => p.number)])).toEqual([
        [2026, [2, 11, 10]],
      ])
      expect(posts[2].pinned).toBe(true)
      expect(posts[2].publishedAt.toISOString()).toBe('2026-06-10T03:32:40.000Z')
      expect(posts[1].excerpt).toBe('实际首段')
      expect(posts[0].excerpt).toBe('纯代码标题兜底')

      rmSync(join(tmp, 'posts', '0011-纯代码标题兜底.md'))
      expect(() => loadBackupIssues(tmp)).toThrow('Missing backup markdown file for issue #11')
    } finally {
      rmSync(tmp, { recursive: true, force: true })
    }
  })

  it('groups posts descending by local year and preserves pinned priority within each year', async () => {
    const posts = await issuesToPosts(
      [
        {
          number: 1,
          title: '2025 旧文',
          body: 'a',
          created_at: '2025-12-31T15:00:00Z',
          updated_at: '2025-12-31T15:00:00Z',
          html_url: 'https://github.com/u/r/issues/1',
          labels: [],
          user: { login: 'u' },
        },
        {
          number: 2,
          title: '2026 新年（UTC 跨年 +8 归 2026）',
          body: 'b',
          created_at: '2025-12-31T17:00:00Z',
          updated_at: '2025-12-31T17:00:00Z',
          html_url: 'https://github.com/u/r/issues/2',
          labels: [],
          user: { login: 'u' },
        },
        {
          number: 3,
          title: '2026 六月',
          body: 'c',
          created_at: '2026-06-10T03:00:00Z',
          updated_at: '2026-06-10T03:00:00Z',
          html_url: 'https://github.com/u/r/issues/3',
          labels: [],
          user: { login: 'u' },
        },
      ],
      new Set([2]),
    )
    const grouped = groupPostsByYear(posts)
    expect(grouped.map((g) => ({ year: g.year, nums: g.posts.map((p) => p.number) }))).toEqual([
      { year: 2026, nums: [2, 3] },
      { year: 2025, nums: [1] },
    ])
  })
})

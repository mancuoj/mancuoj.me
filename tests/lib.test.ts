import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fullDate, isoDate, listDate } from '../src/lib/dates'
import { fetchIssues, fetchPinned } from '../src/lib/github'
import { renderMarkdown } from '../src/lib/markdown'
import type { Post, Tag } from '../src/lib/posts'
import { groupByYear, issuesToPosts, loadBackupIssues, tagsIndex } from '../src/lib/posts'
import { canonicalPath } from '../src/lib/site'
import { plainExcerpt, slugify } from '../src/lib/text'

function post(number: number, year = '2026', tags: Tag[] = [], pinned = false): Post {
  const created = new Date(Date.UTC(Number(year), 0, number))
  return {
    number,
    title: `文章 ${number}`,
    raw: '',
    html: '',
    excerpt: '',
    publishedAt: created,
    created,
    updated: created,
    date: isoDate(created),
    year,
    url: `/post/${number}`,
    source: '',
    pinned,
    tags,
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('slugify', () => {
  it('keeps Chinese and lowercases Latin', () => {
    expect(slugify('Hello World')).toBe('hello-world')
    expect(slugify('随笔 Notes')).toBe('随笔-notes')
    expect(slugify('a/b\\c')).toBe('a-b-c')
    expect(slugify('  ')).toBe('tag')
  })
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

describe('groupByYear', () => {
  it('groups posts by year without duplicating year headings even when pinned', () => {
    const groups = groupByYear([
      post(1, '2025', [], true),
      post(2, '2026'),
      post(3, '2026'),
      post(4, '2025'),
    ])
    expect(groups.map((g) => g.year)).toEqual(['2025', '2026'])
    expect(groups.map((g) => g.posts.map((p) => p.number))).toEqual([
      [1, 4],
      [2, 3],
    ])
  })
})

describe('tagsIndex', () => {
  it('sorts by count then name', () => {
    const posts = [
      post(1, '2026', [
        { name: 'b', slug: 'b', color: '999999' },
        { name: 'a', slug: 'a', color: '999999' },
      ]),
      post(2, '2026', [{ name: 'a', slug: 'a', color: '999999' }]),
    ]
    expect(tagsIndex(posts).map((tag) => tag.slug)).toEqual(['a', 'b'])
  })
})

describe('canonicalPath', () => {
  it('normalizes file-format Astro output paths', () => {
    expect(canonicalPath('/')).toBe('/')
    expect(canonicalPath('/index.html')).toBe('/')
    expect(canonicalPath('/tags.html')).toBe('/tags')
    expect(canonicalPath('/tags/')).toBe('/tags')
    expect(canonicalPath('/post/10.html')).toBe('/post/10')
  })
})

describe('renderMarkdown autolink invariants', () => {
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
})

describe('github fetch & backup fallback', () => {
  it('paginates issues, filters PRs, and retries transient 5xx errors', async () => {
    const page1 = Array.from({ length: 100 }, (_, i) => ({
      number: i + 1,
      title: `Issue ${i + 1}`,
      body: 'body',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      html_url: `https://github.com/u/r/issues/${i + 1}`,
      labels: [],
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
    expect(issues).toHaveLength(99)
  })

  it('does not retry 403 and handles fetchPinned gracefully', async () => {
    const mockFetch = vi.fn().mockResolvedValue(new Response('forbidden', { status: 403 }))
    vi.stubGlobal('fetch', mockFetch)

    await expect(fetchIssues('u/r')).rejects.toThrow('GitHub issues 403')
    expect(mockFetch).toHaveBeenCalledTimes(1)
    expect(await fetchPinned('u/r')).toEqual(new Set())
    expect(await fetchPinned('u/r', 'tok')).toEqual(new Set())
  })

  it('loads backup issues and converts them cleanly into sorted posts', async () => {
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
        ]),
      )
      writeFileSync(join(tmp, 'posts', '0002-第二篇.md'), '---\nnumber: 2\n---\n\n正文内容\n')
      writeFileSync(
        join(tmp, 'posts', '0010-第十篇.md'),
        '---\nnumber: 10\n---\n\n## 小节\n\n- 实际首段\n',
      )

      const { issues, pinned } = loadBackupIssues(tmp)
      const posts = await issuesToPosts(issues, pinned)
      expect(posts.map((p) => p.number)).toEqual([2, 10])
      expect(posts[0].pinned).toBe(true)
      expect(posts[0].publishedAt.toISOString()).toBe('2026-06-10T03:32:40.000Z')
      expect(posts[1].excerpt).toBe('实际首段')
    } finally {
      rmSync(tmp, { recursive: true, force: true })
    }
  })
})

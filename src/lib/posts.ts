import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { site } from './site'
import { fetchIssues, fetchPinned } from './github'
import type { Issue } from './github'
import { renderMarkdown } from './markdown'
import { plainExcerpt } from './text'
import { isoDate, localDate } from './dates'

export interface Post {
  number: number
  title: string
  html: string
  excerpt: string
  publishedAt: Date
  created: Date
  updated: Date
  date: string
  url: string
  source: string
  pinned: boolean
}

interface BackupEntry {
  number: number
  title: string
  date: string
  updated: string
  created_at?: string
  updated_at?: string
  tags?: string[]
  labels?: Array<{ name: string; color: string }>
  pinned?: boolean
  source: string
}

function stripFrontmatter(md: string): string {
  const normalized = md.replace(/\r\n/g, '\n')
  const match = normalized.match(/^---\n[\s\S]*?\n---\n+/)
  return match ? normalized.slice(match[0].length) : normalized
}

function formatTimezoneOffset(hours: number): string {
  const totalMinutes = Math.round(hours * 60)
  const sign = totalMinutes >= 0 ? '+' : '-'
  const abs = Math.abs(totalMinutes)
  const hh = String(Math.floor(abs / 60)).padStart(2, '0')
  const mm = String(abs % 60).padStart(2, '0')
  return `${sign}${hh}:${mm}`
}

export function loadBackupIssues(backupDir = resolve('backup')): {
  issues: Issue[]
  pinned: Set<number>
} {
  const indexPath = join(backupDir, 'index.json')
  const postsDir = join(backupDir, 'posts')
  if (!existsSync(indexPath)) {
    throw new Error(`Missing backup index: ${indexPath}`)
  }
  const index = JSON.parse(readFileSync(indexPath, 'utf8')) as BackupEntry[]
  const mdFiles = existsSync(postsDir) ? readdirSync(postsDir) : []
  const byNumber = new Map<number, string>()
  for (const file of mdFiles) {
    const m = file.match(/^0*(\d+)-/)
    if (!m) continue
    const num = Number(m[1])
    if (byNumber.has(num)) {
      throw new Error(`Duplicate backup markdown file for issue #${num}: ${file}`)
    }
    byNumber.set(num, join(postsDir, file))
  }

  const offset = formatTimezoneOffset(site.timezone)
  const owner = site.repo.split('/')[0] ?? site.author
  const pinned = new Set<number>()
  const issues: Issue[] = index.map((entry) => {
    const mdPath = byNumber.get(entry.number)
    if (!mdPath) {
      throw new Error(`Missing backup markdown file for issue #${entry.number} in ${postsDir}`)
    }
    const body = stripFrontmatter(readFileSync(mdPath, 'utf8')).trimEnd()
    if (entry.pinned) pinned.add(entry.number)
    const labels =
      entry.labels ??
      (entry.tags ?? []).map((name) => ({
        name,
        color: '999999',
      }))
    return {
      number: entry.number,
      title: entry.title,
      body,
      created_at: entry.created_at ?? `${entry.date}T00:00:00${offset}`,
      updated_at: entry.updated_at ?? `${entry.updated}T00:00:00${offset}`,
      html_url: entry.source,
      labels,
      user: { login: owner },
    }
  })

  return { issues, pinned }
}

let postsPromise: Promise<Post[]> | undefined

/** Returns all posts strictly sorted newest-first by creation time (used for RSS, sitemap, and prev/next navigation). */
export function getPosts(): Promise<Post[]> {
  postsPromise ??= loadPosts().catch((err) => {
    postsPromise = undefined
    throw err
  })
  return postsPromise
}

export interface PostYearGroup {
  year: number
  posts: Post[]
}

/** Returns posts with pinned items hoisted first while preserving chronological order within each group. */
export function sortPinnedFirst(posts: readonly Post[]): Post[] {
  return [...posts].sort(
    (a, b) =>
      Number(b.pinned) - Number(a.pinned) || b.publishedAt.getTime() - a.publishedAt.getTime(),
  )
}

/** Groups posts by local publication year (newest year first), hoisting pinned posts within their year. */
export function groupPostsByYear(posts: readonly Post[]): PostYearGroup[] {
  const byYear = new Map<number, Post[]>()
  for (const post of posts) {
    const year = post.created.getUTCFullYear()
    const bucket = byYear.get(year)
    if (bucket) bucket.push(post)
    else byYear.set(year, [post])
  }
  return [...byYear.entries()]
    .sort((a, b) => b[0] - a[0])
    .map(([year, group]) => ({ year, posts: sortPinnedFirst(group) }))
}

export async function issuesToPosts(issues: Issue[], pinned: Set<number>): Promise<Post[]> {
  const posts = await Promise.all(
    issues.map(async (issue): Promise<Post> => {
      const raw = issue.body ?? ''
      const names = issue.labels.map((label) => label.name)
      const created = localDate(issue.created_at, site.timezone)
      return {
        number: issue.number,
        title: issue.title,
        html: await renderMarkdown(raw),
        excerpt: plainExcerpt(raw) || issue.title,
        publishedAt: new Date(issue.created_at),
        created,
        updated: localDate(issue.updated_at, site.timezone),
        date: isoDate(created),
        url: `/post/${issue.number}`,
        source: issue.html_url,
        pinned:
          pinned.has(issue.number) ||
          (Boolean(site.pinLabel) && names.includes(site.pinLabel as string)),
      }
    }),
  )

  posts.sort((a, b) => b.publishedAt.getTime() - a.publishedAt.getTime() || b.number - a.number)
  return posts
}

async function loadPosts(): Promise<Post[]> {
  const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN
  const owner = site.repo.split('/')[0] ?? site.author
  let issues: Issue[]
  let pinned: Set<number>

  if (process.env.OFFLINE === '1') {
    ;({ issues, pinned } = loadBackupIssues())
  } else {
    try {
      ;[issues, pinned] = await Promise.all([
        fetchIssues(site.repo, token, owner),
        fetchPinned(site.repo, token),
      ])
    } catch (err) {
      if (process.env.CI === 'true' || process.env.REQUIRE_GITHUB === '1') {
        throw err
      }
      const msg = err instanceof Error ? err.message : String(err)
      console.warn(`[posts] GitHub API failed (${msg}); falling back to local backup/`)
      ;({ issues, pinned } = loadBackupIssues())
    }
  }

  return issuesToPosts(issues, pinned)
}

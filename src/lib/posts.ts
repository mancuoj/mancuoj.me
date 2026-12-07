import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { site } from './site'
import { fetchIssues, fetchPinned } from './github'
import type { Issue } from './github'
import { renderMarkdown } from './markdown'
import { plainExcerpt, slugify } from './text'
import { isoDate, localDate, yearOf } from './dates'

export interface Tag {
  name: string
  slug: string
  color: string
}

export interface Post {
  number: number
  title: string
  raw: string
  html: string
  excerpt: string
  publishedAt: Date
  created: Date
  updated: Date
  date: string
  year: string
  url: string
  source: string
  pinned: boolean
  tags: Tag[]
}

export interface YearGroup {
  year: string
  posts: Post[]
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
    if (m) byNumber.set(Number(m[1]), join(postsDir, file))
  }

  const pinned = new Set<number>()
  const issues: Issue[] = index.map((entry) => {
    const mdPath = byNumber.get(entry.number)
    const body = mdPath ? stripFrontmatter(readFileSync(mdPath, 'utf8')).trimEnd() : ''
    if (entry.pinned) pinned.add(entry.number)
    const offset = `${site.timezone >= 0 ? '+' : '-'}${String(Math.abs(site.timezone)).padStart(2, '0')}:00`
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
    }
  })

  return { issues, pinned }
}

let postsPromise: Promise<Post[]> | undefined

export function getPosts(): Promise<Post[]> {
  postsPromise ??= loadPosts()
  return postsPromise
}

export async function issuesToPosts(issues: Issue[], pinned: Set<number>): Promise<Post[]> {
  const excluded = new Set(site.excludeLabels)

  const posts = await Promise.all(
    issues.map(async (issue): Promise<Post> => {
      const raw = issue.body ?? ''
      const names = issue.labels.map((label) => label.name)
      const created = localDate(issue.created_at, site.timezone)
      return {
        number: issue.number,
        title: issue.title,
        raw,
        html: await renderMarkdown(raw),
        excerpt: plainExcerpt(raw),
        publishedAt: new Date(issue.created_at),
        created,
        updated: localDate(issue.updated_at, site.timezone),
        date: isoDate(created),
        year: yearOf(created),
        url: `/post/${issue.number}`,
        source: issue.html_url,
        pinned:
          pinned.has(issue.number) ||
          (Boolean(site.pinLabel) && names.includes(site.pinLabel as string)),
        tags: issue.labels
          .filter((label) => !excluded.has(label.name))
          .map((label) => ({
            name: label.name,
            slug: slugify(label.name),
            color: label.color || '999999',
          })),
      }
    }),
  )

  posts.sort(
    (a, b) => Number(b.pinned) - Number(a.pinned) || b.created.getTime() - a.created.getTime(),
  )
  return posts
}

async function loadPosts(): Promise<Post[]> {
  const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN
  let issues: Issue[]
  let pinned: Set<number>

  if (process.env.OFFLINE === '1') {
    ;({ issues, pinned } = loadBackupIssues())
  } else {
    try {
      ;[issues, pinned] = await Promise.all([
        fetchIssues(site.repo, token),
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

export function groupByYear(posts: Post[]): YearGroup[] {
  const groups = new Map<string, Post[]>()
  for (const post of posts) {
    const list = groups.get(post.year)
    if (list) list.push(post)
    else groups.set(post.year, [post])
  }
  return [...groups.entries()].map(([year, groupPosts]) => ({ year, posts: groupPosts }))
}

export function tagsIndex(posts: Post[]): Tag[] {
  const counts = new Map<string, { tag: Tag; count: number }>()
  for (const post of posts) {
    for (const tag of post.tags) {
      const hit = counts.get(tag.slug)
      if (hit) hit.count += 1
      else counts.set(tag.slug, { tag, count: 1 })
    }
  }
  return [...counts.values()]
    .sort((a, b) => b.count - a.count || a.tag.name.localeCompare(b.tag.name))
    .map((entry) => entry.tag)
}

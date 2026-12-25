import { execSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { mkdir, readdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'

const root = resolve(import.meta.dirname, '..')
const config = JSON.parse(await readFile(join(root, 'config.json'), 'utf8'))
const [owner, repoName] = String(config.repo).split('/')
if (!owner || !repoName) {
  throw new Error(`Invalid config.repo: ${config.repo}`)
}

function ghToken() {
  try {
    return execSync('gh auth token', { stdio: ['ignore', 'pipe', 'ignore'] })
      .toString()
      .trim()
  } catch {
    return ''
  }
}

const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN || ghToken()
const out = join(root, 'backup')
const postsDir = join(out, 'posts')

const headers = {
  Accept: 'application/vnd.github+json',
  'X-GitHub-Api-Version': '2022-11-28',
  'User-Agent': 'mancuoj-me-backup',
}
if (token) headers.Authorization = `Bearer ${token}`

class NonRetryableHttpError extends Error {}

async function fetchJson(url, init = {}, retries = 2) {
  let err
  for (let i = 0; i <= retries; i += 1) {
    try {
      const res = await fetch(url, { ...init, signal: AbortSignal.timeout(10_000) })
      if (res.ok) return res.json()
      const text = await res.text()
      if (res.status < 500 && res.status !== 429) {
        throw new NonRetryableHttpError(`HTTP ${res.status}: ${text}`)
      }
      err = new Error(`HTTP ${res.status}: ${text}`)
    } catch (e) {
      if (e instanceof NonRetryableHttpError) throw e
      err = e
    }
    if (i < retries) await new Promise((r) => setTimeout(r, 300 * (i + 1)))
  }
  throw err
}

function isPublishableIssue(issue) {
  if (issue.pull_request) return false
  const login = issue.user?.login
  return typeof login === 'string' && login.toLowerCase() === owner.toLowerCase()
}

const issues = []
for (let page = 1; ; page += 1) {
  const batch = await fetchJson(
    `https://api.github.com/repos/${config.repo}/issues?state=open&creator=${encodeURIComponent(owner)}&sort=created&direction=desc&per_page=100&page=${page}`,
    { headers },
  )
  issues.push(...batch.filter(isPublishableIssue))
  if (batch.length < 100) break
}

const pinned = new Set()
if (token) {
  const query = `query($owner:String!,$name:String!){repository(owner:$owner,name:$name){pinnedIssues(first:100){nodes{issue{number}}}}}`
  try {
    const json = await fetchJson('https://api.github.com/graphql', {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, variables: { owner, name: repoName } }),
    })
    if (Array.isArray(json.errors) && json.errors.length > 0) {
      console.warn(
        `[backup] GraphQL pinnedIssues returned errors: ${json.errors.map((e) => e.message).join('; ')}`,
      )
    }
    for (const node of json.data?.repository?.pinnedIssues?.nodes ?? []) {
      pinned.add(node.issue.number)
    }
  } catch (e) {
    console.warn(`[backup] Failed to fetch pinned issues (${e instanceof Error ? e.message : e})`)
  }
}

function slugify(text, maxBytes = 120) {
  const value = text
    .normalize('NFKC')
    .trim()
    .toLowerCase()
    .replace(/[\s/\\]+/g, '-')
    .replace(/[^\p{L}\p{N}._-]+/gu, '')
  if (!value) return 'post'
  let outStr = ''
  let bytes = 0
  for (const ch of value) {
    const chBytes = Buffer.byteLength(ch, 'utf8')
    if (bytes + chBytes > maxBytes) break
    outStr += ch
    bytes += chBytes
  }
  return outStr.replace(/-+$/, '') || 'post'
}

function localDate(iso) {
  const date = new Date(Date.parse(iso) + config.timezone * 3600 * 1000)
  return [
    date.getUTCFullYear(),
    String(date.getUTCMonth() + 1).padStart(2, '0'),
    String(date.getUTCDate()).padStart(2, '0'),
  ].join('-')
}

await mkdir(out, { recursive: true })
const stageDir = join(out, `.stage-${process.pid}-${Date.now()}`)
const stagePostsDir = join(stageDir, 'posts')
const prevPostsDir = join(out, `.posts-prev-${process.pid}-${Date.now()}`)
await mkdir(stagePostsDir, { recursive: true })

try {
  const index = []
  for (const issue of issues) {
    const excluded = config.excludeLabels ?? []
    const labels = issue.labels
      .filter((label) => !excluded.includes(label.name))
      .map((label) => ({ name: label.name, color: label.color || '999999' }))
    const date = localDate(issue.created_at)
    const updated = localDate(issue.updated_at)
    const filename = `${String(issue.number).padStart(4, '0')}-${slugify(issue.title)}.md`
    const frontmatter = [
      '---',
      `number: ${issue.number}`,
      `title: ${JSON.stringify(issue.title)}`,
      `date: "${date}"`,
      `updated: "${updated}"`,
      `tags: ${JSON.stringify(labels.map((l) => l.name))}`,
      `source: ${JSON.stringify(issue.html_url)}`,
      '---',
      '',
      '',
    ].join('\n')
    await writeFile(
      join(stagePostsDir, filename),
      frontmatter + (issue.body ?? '').trimEnd() + '\n',
      'utf8',
    )
    index.push({
      number: issue.number,
      title: issue.title,
      date,
      updated,
      created_at: issue.created_at,
      updated_at: issue.updated_at,
      labels,
      pinned:
        pinned.has(issue.number) ||
        (Boolean(config.pinLabel) && issue.labels.some((l) => l.name === config.pinLabel)),
      source: issue.html_url,
    })
  }

  // Verify staged directory matches index before replacing live backup
  const stagedFiles = (await readdir(stagePostsDir)).filter((f) => f.endsWith('.md'))
  if (stagedFiles.length !== index.length) {
    throw new Error(`Staged file count (${stagedFiles.length}) != index length (${index.length})`)
  }
  const stageIndexPath = join(stageDir, 'index.json')
  await writeFile(stageIndexPath, JSON.stringify(index, null, 2) + '\n', 'utf8')

  const hadPrev = existsSync(postsDir)
  let swappedPosts = false
  if (hadPrev) await rename(postsDir, prevPostsDir)
  try {
    await rename(stagePostsDir, postsDir)
    swappedPosts = true
    await rename(stageIndexPath, join(out, 'index.json'))
  } catch (swapErr) {
    if (swappedPosts && existsSync(postsDir)) {
      await rename(postsDir, stagePostsDir).catch(() => {})
    }
    if (hadPrev && existsSync(prevPostsDir) && !existsSync(postsDir)) {
      await rename(prevPostsDir, postsDir).catch(() => {})
    }
    throw swapErr
  }
  await rm(prevPostsDir, { recursive: true, force: true })

  console.log(`backup: ${index.length} posts`)
} finally {
  await rm(stageDir, { recursive: true, force: true })
}

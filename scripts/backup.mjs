import { execSync } from 'node:child_process'
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'

const root = resolve(import.meta.dirname, '..')
const config = JSON.parse(await readFile(join(root, 'config.json'), 'utf8'))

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

async function fetchJson(url, init = {}, retries = 2) {
  let err
  for (let i = 0; i <= retries; i += 1) {
    try {
      const res = await fetch(url, { ...init, signal: AbortSignal.timeout(10_000) })
      if (res.ok) return res.json()
      if (res.status < 500 && res.status !== 429) {
        throw new Error(`HTTP ${res.status}: ${await res.text()}`)
      }
      err = new Error(`HTTP ${res.status}: ${await res.text()}`)
    } catch (e) {
      err = e
    }
    if (i < retries) await new Promise((r) => setTimeout(r, 300 * (i + 1)))
  }
  throw err
}

const issues = []
for (let page = 1; ; page += 1) {
  const batch = await fetchJson(
    `https://api.github.com/repos/${config.repo}/issues?state=open&sort=created&direction=desc&per_page=100&page=${page}`,
    { headers },
  )
  issues.push(...batch.filter((issue) => !issue.pull_request))
  if (batch.length < 100) break
}

const pinned = new Set()
if (token) {
  const [owner, name] = config.repo.split('/')
  const query = `query($owner:String!,$name:String!){repository(owner:$owner,name:$name){pinnedIssues(first:100){nodes{issue{number}}}}}`
  try {
    const json = await fetchJson('https://api.github.com/graphql', {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, variables: { owner, name } }),
    })
    for (const node of json.data?.repository?.pinnedIssues?.nodes ?? []) {
      pinned.add(node.issue.number)
    }
  } catch {
    // non-fatal
  }
}

function slugify(text) {
  const value = text
    .normalize('NFKC')
    .trim()
    .toLowerCase()
    .replace(/[\s/\\]+/g, '-')
    .replace(/[^\p{L}\p{N}._-]+/gu, '')
  return value || 'tag'
}

function localDate(iso) {
  const date = new Date(Date.parse(iso) + config.timezone * 3600 * 1000)
  return [
    date.getUTCFullYear(),
    String(date.getUTCMonth() + 1).padStart(2, '0'),
    String(date.getUTCDate()).padStart(2, '0'),
  ].join('-')
}

await rm(postsDir, { recursive: true, force: true })
await mkdir(postsDir, { recursive: true })

const index = []
for (const issue of issues) {
  const excluded = config.excludeLabels ?? []
  const labels = issue.labels
    .filter((label) => !excluded.includes(label.name))
    .map((label) => ({ name: label.name, color: label.color || '999999' }))
  const tags = labels.map((l) => l.name)
  const date = localDate(issue.created_at)
  const updated = localDate(issue.updated_at)
  const filename = `${String(issue.number).padStart(4, '0')}-${slugify(issue.title)}.md`
  const frontmatter = [
    '---',
    `number: ${issue.number}`,
    `title: ${JSON.stringify(issue.title)}`,
    `date: "${date}"`,
    `updated: "${updated}"`,
    `tags: ${JSON.stringify(tags)}`,
    `source: ${JSON.stringify(issue.html_url)}`,
    '---',
    '',
    '',
  ].join('\n')
  await writeFile(
    join(postsDir, filename),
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
    tags,
    labels,
    pinned:
      pinned.has(issue.number) ||
      (Boolean(config.pinLabel) && issue.labels.some((l) => l.name === config.pinLabel)),
    source: issue.html_url,
  })
}

await writeFile(join(out, 'index.json'), JSON.stringify(index, null, 2) + '\n', 'utf8')
console.log(`backup: ${index.length} posts`)

#!/usr/bin/env node
import { execSync, spawnSync } from 'node:child_process'
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

const root = resolve(import.meta.dirname, '..')
const dist = join(root, 'dist')
const config = JSON.parse(readFileSync(join(root, 'config.json'), 'utf8'))

function fail(msg) {
  console.error(`✗ verify-dist: ${msg}`)
  process.exit(1)
}

function walkHtml(dir) {
  const out = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walkHtml(full))
    else if (entry.name.endsWith('.html')) out.push(full)
  }
  return out.sort()
}

function sameSet(a, b) {
  if (a.size !== b.size) return false
  for (const item of a) {
    if (!b.has(item)) return false
  }
  return true
}

if (!existsSync(dist)) fail('dist/ missing')

const requiredOutputs = ['index.html', '404.html', 'robots.txt', 'rss.xml']
if (config.sitemap) requiredOutputs.push('sitemap.xml')
for (const req of requiredOutputs) {
  if (!existsSync(join(dist, req))) fail(`missing required output: ${req}`)
}

// 1. Check no dead SVG files in dist/_astro and no legacy per-post fonts in dist/fonts
const astroDir = join(dist, '_astro')
if (existsSync(astroDir)) {
  const svgs = readdirSync(astroDir).filter((f) => f.endsWith('.svg'))
  if (svgs.length > 0) fail(`unexpected dead SVG assets in dist/_astro: ${svgs.join(', ')}`)
}
const fontsDir = join(dist, 'fonts')
if (existsSync(fontsDir)) {
  const legacyFonts = readdirSync(fontsDir).filter((f) => /^(?:noto-serif-sc-|newsreader-)/.test(f))
  if (legacyFonts.length > 0) {
    fail(`unexpected legacy serif font subsets in dist/fonts: ${legacyFonts.join(', ')}`)
  }
}

const builtPostPaths = new Set(
  existsSync(join(dist, 'post'))
    ? readdirSync(join(dist, 'post'))
        .filter((f) => f.endsWith('.html'))
        .map((f) => `/post/${f.replace(/\.html$/, '')}`)
    : [],
)

// 2. Check HTML invariants on every built page
const htmlFiles = walkHtml(dist)
if (htmlFiles.length < 2) fail(`expected at least 2 HTML files, got ${htmlFiles.length}`)

const homePostPaths = new Set()

for (const file of htmlFiles) {
  const rel = file.slice(dist.length + 1)
  const html = readFileSync(file, 'utf8')

  if (/theme-switch|ThemeToggle/i.test(html)) {
    fail(`${rel}: theme toggle markup or script must not exist`)
  }
  if (/localStorage\.getItem\(['"]theme['"]\)/i.test(html)) {
    fail(`${rel}: inline localStorage theme script must not exist`)
  }
  if (/<[^>]+data-theme\b|\[data-theme\b/i.test(html)) {
    fail(`${rel}: data-theme attribute/selector must not exist`)
  }
  if (!/color-scheme:\s*light dark/i.test(html)) {
    fail(`${rel}: missing color-scheme: light dark`)
  }
  if (!html.includes('light-dark(')) {
    fail(`${rel}: missing light-dark() theme tokens`)
  }
  if (!/<meta\b[^>]*name=["']?theme-color["']?[^>]*prefers-color-scheme:\s*dark/i.test(html)) {
    fail(`${rel}: missing prefers-color-scheme: dark theme-color meta`)
  }
  if (/<link[^>]+rel=["']?stylesheet["']?/i.test(html)) {
    fail(`${rel}: external render-blocking stylesheet detected`)
  }

  if (rel === '404.html') {
    if (!/<meta\b[^>]*name=["']?robots["']?[^>]*content=["']?noindex["']?/i.test(html)) {
      fail('404.html: missing <meta name="robots" content="noindex">')
    }
    if (/<link\b[^>]*rel=["']?canonical["']?/i.test(html)) {
      fail('404.html: must not emit canonical link')
    }
  } else {
    const expectedPath =
      rel === 'index.html' ? '/' : `/${rel.replace(/\.html$/, '').replace(/\/index$/, '')}`
    const expectedCanonical = new URL(expectedPath, config.homeUrl).toString()
    const canonicalMatch = html.match(
      /<link\b[^>]*rel=["']?canonical["']?[^>]*href=["']?([^"'\s>]+)/i,
    )
    if (!canonicalMatch || canonicalMatch[1] !== expectedCanonical) {
      fail(`${rel}: canonical "${canonicalMatch?.[1] ?? 'missing'}" != "${expectedCanonical}"`)
    }
  }

  for (const m of html.matchAll(/<link[^>]+rel=["']?preload["']?[^>]+href=["']?([^"'\s>]+)/gi)) {
    const asset = m[1].split('#')[0].split('?')[0]
    if (
      asset.startsWith('/') &&
      !asset.startsWith('//') &&
      !existsSync(join(dist, asset.slice(1)))
    ) {
      fail(`${rel}: preload points to missing file ${asset}`)
    }
  }

  for (const m of html.matchAll(/(?:href|src)=["'](\/(?!\/)[^"'\s>]+)["']/gi)) {
    const ref = m[1].split('#')[0].split('?')[0]
    if (!ref || ref === '/') continue
    if (ref.startsWith('/post/')) {
      const normalized = ref.endsWith('/') ? ref.slice(0, -1) : ref
      if (!builtPostPaths.has(normalized)) {
        fail(`${rel}: post link target not found in dist/: ${ref}`)
      }
      if (rel === 'index.html') homePostPaths.add(normalized)
      continue
    }
    const target = join(dist, ref.slice(1))
    if (!existsSync(target) && !existsSync(`${target}.html`)) {
      fail(`${rel}: local asset reference not found in dist/: ${ref}`)
    }
  }
}

if (!sameSet(homePostPaths, builtPostPaths)) {
  fail(
    `index.html post links (${homePostPaths.size}) != built dist/post files (${builtPostPaths.size})`,
  )
}

// 3. Check sitemap.xml & robots.txt
let locs = []
const robots = readFileSync(join(dist, 'robots.txt'), 'utf8')
const expectedSitemap = `Sitemap: ${new URL('/sitemap.xml', config.homeUrl).toString()}`
if (config.sitemap) {
  const sitemap = readFileSync(join(dist, 'sitemap.xml'), 'utf8')
  locs = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1])
  if (!locs.includes(new URL('/', config.homeUrl).toString())) fail('sitemap.xml missing home URL')
  if (locs.some((u) => u.endsWith('/404'))) fail('sitemap.xml must not include /404')
  const sitemapPostPaths = new Set()
  for (const loc of locs) {
    const pathname = new URL(loc).pathname
    if (pathname === '/') continue
    const target = join(dist, `${pathname.slice(1)}.html`)
    if (!existsSync(target)) fail(`sitemap.xml URL missing in dist/: ${pathname}`)
    if (pathname.startsWith('/post/')) sitemapPostPaths.add(pathname)
  }
  if (!sameSet(sitemapPostPaths, builtPostPaths)) {
    fail(
      `sitemap.xml post URLs (${sitemapPostPaths.size}) != built dist/post files (${builtPostPaths.size})`,
    )
  }
  if (!robots.includes(expectedSitemap)) {
    fail(`robots.txt must contain "${expectedSitemap}"`)
  }
} else if (robots.includes('Sitemap:')) {
  fail('robots.txt must not advertise Sitemap when config.sitemap is false')
}

// 4. Check rss.xml
const rss = readFileSync(join(dist, 'rss.xml'), 'utf8')
const items = [...rss.matchAll(/<item>([\s\S]*?)<\/item>/g)].map((m) => m[1])
const rssPostPaths = new Set()
for (const item of items) {
  const link = item.match(/<link>([^<]+)<\/link>/)?.[1] ?? ''
  const desc = item.match(/<description>([\s\S]*?)<\/description>/)?.[1]?.trim() ?? ''
  const pubDate = item.match(/<pubDate>([^<]+)<\/pubDate>/)?.[1] ?? ''
  if (!link.startsWith(config.homeUrl)) fail(`rss.xml invalid link: ${link}`)
  if (!desc) fail(`rss.xml empty description for ${link}`)
  if (Number.isNaN(Date.parse(pubDate))) fail(`rss.xml invalid pubDate "${pubDate}" for ${link}`)
  const pathname = new URL(link).pathname
  if (rssPostPaths.has(pathname)) fail(`rss.xml duplicate link: ${link}`)
  rssPostPaths.add(pathname)
}
if (!sameSet(rssPostPaths, builtPostPaths)) {
  fail(`rss.xml post URLs (${rssPostPaths.size}) != built dist/post files (${builtPostPaths.size})`)
}

// 5. Run font selftest + verify
const run = (cmd, args) => {
  const r = spawnSync(cmd, args, { cwd: root, stdio: 'inherit' })
  if (r.status !== 0) process.exit(r.status ?? 1)
}
run('python3', ['scripts/fonts/fonts.py', 'selftest'])

function hasCmd(cmd) {
  try {
    execSync(`command -v ${cmd}`, { stdio: 'ignore' })
    return true
  } catch {
    return false
  }
}

let hasPyFontToolsAndBrotli = false
try {
  execSync('python3 -c "import fontTools, brotli"', { stdio: 'ignore' })
  hasPyFontToolsAndBrotli = true
} catch {}

if (hasPyFontToolsAndBrotli) {
  run('python3', ['scripts/fonts/fonts.py', 'verify'])
} else if (hasCmd('uv')) {
  run('uv', [
    'run',
    '--with',
    'fonttools==4.68.0',
    '--with',
    'brotli==1.2.1',
    'python',
    'scripts/fonts/fonts.py',
    'verify',
  ])
} else {
  run('python3', ['scripts/fonts/fonts.py', 'verify', '--allow-no-fonttools'])
}

console.log(
  `✓ verify-dist: ${htmlFiles.length} pages, ${items.length} RSS items, ${locs.length} sitemap URLs verified`,
)

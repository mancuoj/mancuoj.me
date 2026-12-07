import type { APIRoute } from 'astro'
import { isoDate } from '../lib/dates'
import { getPosts } from '../lib/posts'
import { site } from '../lib/site'

export const GET: APIRoute = async () => {
  if (!site.sitemap) {
    return new Response('', { status: 404 })
  }
  const posts = await getPosts()
  const latest = posts.reduce<string | undefined>((max, post) => {
    const d = isoDate(post.updated)
    return !max || d > max ? d : max
  }, undefined)

  const urls: Array<{ loc: string; lastmod?: string }> = [
    { loc: new URL('/', site.homeUrl).toString(), lastmod: latest },
    { loc: new URL('/tags', site.homeUrl).toString(), lastmod: latest },
    ...posts.map((post) => ({
      loc: new URL(post.url, site.homeUrl).toString(),
      lastmod: isoDate(post.updated),
    })),
  ]

  const body = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ...urls.map((u) =>
      u.lastmod
        ? `  <url><loc>${u.loc}</loc><lastmod>${u.lastmod}</lastmod></url>`
        : `  <url><loc>${u.loc}</loc></url>`,
    ),
    '</urlset>',
    '',
  ].join('\n')

  return new Response(body, { headers: { 'Content-Type': 'application/xml; charset=utf-8' } })
}

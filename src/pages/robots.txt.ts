import type { APIRoute } from 'astro'
import { site } from '../lib/site'

export const GET: APIRoute = () =>
  new Response(
    [
      'User-agent: *',
      'Content-Signal: ai-train=no, search=yes, ai-input=no',
      'Allow: /',
      '',
      `Sitemap: ${new URL('/sitemap.xml', site.homeUrl).toString()}`,
      '',
    ].join('\n'),
    { headers: { 'Content-Type': 'text/plain; charset=utf-8' } },
  )

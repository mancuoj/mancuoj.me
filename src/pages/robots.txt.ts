import type { APIRoute } from 'astro'
import { site } from '../lib/site'

export const GET: APIRoute = () => {
  const lines = [
    'User-agent: *',
    'Content-Signal: ai-train=no, search=yes, ai-input=no',
    'Allow: /',
  ]
  if (site.sitemap) {
    lines.push('', `Sitemap: ${new URL('/sitemap.xml', site.homeUrl).toString()}`)
  }
  lines.push('')
  return new Response(lines.join('\n'), {
    headers: { 'Content-Type': 'text/plain; charset=utf-8' },
  })
}

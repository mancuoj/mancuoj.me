import raw from '../../config.json'

export const ICON_NAMES = ['github', 'x', 'mail', 'bilibili'] as const
export type IconName = (typeof ICON_NAMES)[number]

export interface SocialLink {
  label: string
  url: string
  icon: IconName
}

export interface SiteConfig {
  title: string
  subtitle: string
  description: string
  author: string
  avatar: string
  repo: string
  homeUrl: string
  lang: string
  timezone: number
  showRss: boolean
  sitemap: boolean
  excludeLabels?: string[]
  pinLabel?: string | null
  social: SocialLink[]
}

function validateConfig(input: unknown): SiteConfig {
  const cfg = input as SiteConfig
  if (!cfg || typeof cfg !== 'object') throw new Error('Invalid config.json')
  for (const key of [
    'title',
    'subtitle',
    'description',
    'author',
    'avatar',
    'repo',
    'lang',
  ] as const) {
    if (typeof cfg[key] !== 'string') throw new Error(`config.${key} must be a string`)
  }
  if (typeof cfg.homeUrl !== 'string' || !/^https?:\/\/.+/.test(cfg.homeUrl)) {
    throw new Error('config.homeUrl must be an http(s) URL')
  }
  if (typeof cfg.timezone !== 'number' || !Number.isFinite(cfg.timezone)) {
    throw new Error('config.timezone must be a finite number')
  }
  if (
    (cfg.excludeLabels !== undefined && !Array.isArray(cfg.excludeLabels)) ||
    !Array.isArray(cfg.social)
  ) {
    throw new Error('config.excludeLabels (if set) and config.social must be arrays')
  }
  for (const item of cfg.social) {
    if (!ICON_NAMES.includes(item.icon)) {
      throw new Error(`Invalid social icon: ${String(item.icon)}`)
    }
  }
  return cfg
}

export const site = validateConfig(raw)

export function canonicalPath(pathname: string): string {
  const cleaned = pathname.replace(/\/index\.html$/, '/').replace(/\.html$/, '')
  if (cleaned.length > 1 && cleaned.endsWith('/')) return cleaned.slice(0, -1)
  return cleaned || '/'
}

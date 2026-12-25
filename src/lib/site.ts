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
  if (!input || typeof input !== 'object') throw new Error('Invalid config.json')
  const cfg = input as Record<string, unknown>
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
  if (
    typeof cfg.timezone !== 'number' ||
    !Number.isFinite(cfg.timezone) ||
    cfg.timezone < -12 ||
    cfg.timezone > 14
  ) {
    throw new Error('config.timezone must be a valid UTC offset (-12 to +14)')
  }
  if (typeof cfg.showRss !== 'boolean' || typeof cfg.sitemap !== 'boolean') {
    throw new Error('config.showRss and config.sitemap must be booleans')
  }
  if (
    cfg.excludeLabels !== undefined &&
    (!Array.isArray(cfg.excludeLabels) || cfg.excludeLabels.some((x) => typeof x !== 'string'))
  ) {
    throw new Error('config.excludeLabels must be an array of strings')
  }
  if (cfg.pinLabel !== undefined && cfg.pinLabel !== null && typeof cfg.pinLabel !== 'string') {
    throw new Error('config.pinLabel must be a string or null')
  }
  if (!Array.isArray(cfg.social)) {
    throw new Error('config.social must be an array')
  }
  for (const item of cfg.social) {
    if (!item || typeof item !== 'object') throw new Error('Invalid social entry')
    const link = item as Record<string, unknown>
    if (typeof link.label !== 'string' || typeof link.url !== 'string') {
      throw new Error('Social link label and url must be strings')
    }
    if (!ICON_NAMES.includes(link.icon as IconName)) {
      throw new Error(`Invalid social icon: ${String(link.icon)}`)
    }
  }
  return cfg as unknown as SiteConfig
}

export const site = validateConfig(raw)

export function canonicalPath(pathname: string): string {
  const cleaned = pathname.replace(/\/index\.html$/, '/').replace(/\.html$/, '')
  if (cleaned.length > 1 && cleaned.endsWith('/')) return cleaned.slice(0, -1)
  return cleaned || '/'
}

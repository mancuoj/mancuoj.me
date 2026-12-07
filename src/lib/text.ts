export function slugify(text: string): string {
  const value = text
    .normalize('NFKC')
    .trim()
    .toLowerCase()
    .replace(/[\s/\\]+/g, '-')
    .replace(/[^\p{L}\p{N}._-]+/gu, '')
  return value || 'tag'
}

export function plainExcerpt(markdown: string, limit = 160): string {
  if (!markdown) return ''
  const clean = markdown
    .replace(/\r\n/g, '\n')
    .replace(/```[\s\S]*?```/g, '')
    .replace(/`[^`]*`/g, '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[>*_~]/g, '')

  const blocks = clean
    .split(/\n[ \t]*\n+/)
    .map((part) => part.trim())
    .filter(Boolean)

  const nonHeading = blocks.find((part) => !/^\s{0,3}#{1,6}\s/.test(part))
  const chosen = (nonHeading ?? blocks[0] ?? '')
    .replace(/^\s{0,3}#{1,6}\s*/gm, '')
    .replace(/^\s*(?:[-*+]|\d+\.)\s+/gm, '')

  let text = chosen.replace(/\s+/g, ' ').trim()
  if (Array.from(text).length > limit) {
    text = Array.from(text).slice(0, limit).join('').trimEnd() + '…'
  }
  return text
}

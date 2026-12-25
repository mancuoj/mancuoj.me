import { createMarkdownProcessor } from '@astrojs/markdown-remark'
import { SKIP, visit } from 'unist-util-visit'

const URL_RE = /(?:https?:\/\/|www\.)[^\s<>()\u3000-\u303F\uFF00-\uFFEF]+/gi
const CJK_PUNCT_RE = /[\u3000-\u303F\uFF00-\uFFEF]/
const SAFE_PROTOCOL_RE = /^(?:https?:|mailto:|tel:)/i
const RELATIVE_HREF_RE = /^(?:#|\/|\.{1,2}\/|\?)/
const SKIP_TYPES = new Set(['link', 'linkReference', 'code', 'inlineCode', 'html'])

interface AstPosition {
  start?: { offset?: number }
  end?: { offset?: number }
}

interface AstNode {
  type: string
  value?: string
  url?: string
  tagName?: string
  properties?: Record<string, unknown>
  children?: AstNode[]
  position?: AstPosition
}

function trimTrailing(raw: string): { url: string; tail: string } {
  let url = raw
  let tail = ''
  while (url.length > 0) {
    const last = url[url.length - 1]
    if (/[.,;:!?'"\]]/.test(last)) {
      tail = last + tail
      url = url.slice(0, -1)
    } else if (last === ')' && (url.match(/\(/g)?.length ?? 0) < (url.match(/\)/g)?.length ?? 0)) {
      tail = last + tail
      url = url.slice(0, -1)
    } else {
      break
    }
  }
  return { url, tail }
}

const HTML_TAG_RE =
  /<\/[a-zA-Z][a-zA-Z0-9-]*\s*>|<[a-zA-Z][a-zA-Z0-9-]*(?:\s+[a-zA-Z_:][a-zA-Z0-9_.:-]*(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*\s*\/?>/g

/**
 * Strip raw HTML tags while preserving any plain text lines (including angle-bracket URLs or math comparisons)
 * merged into the same CommonMark HTML block.
 */
function stripHtmlTags(raw: string): string {
  return raw
    .replace(/<script\b[\s\S]*?(?:<\/script>|$)/gi, '')
    .replace(/<style\b[\s\S]*?(?:<\/style>|$)/gi, '')
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(HTML_TAG_RE, '')
    .trim()
}

function remarkStripRawHtml() {
  return (tree: AstNode) => {
    visit(tree as never, 'html', (node: AstNode, index?: number, parent?: AstNode) => {
      if (!parent?.children || index === undefined) return
      const plain = stripHtmlTags(String(node.value ?? ''))
      if (!plain) {
        parent.children.splice(index, 1)
        return index
      }
      const replacement: AstNode =
        parent.type === 'root'
          ? { type: 'paragraph', children: [{ type: 'text', value: plain }] }
          : { type: 'text', value: plain }
      parent.children.splice(index, 1, replacement)
      return index + 1
    })
  }
}

/**
 * Trim trailing CJK punctuation swallowed by GFM autolink literals without touching explicit `[text](url)` links
 * or altering existing percent-encoding in the URL.
 */
function remarkFixGfmAutolinks() {
  return (tree: AstNode, file: { value?: unknown }) => {
    const source = typeof file.value === 'string' ? file.value : ''
    visit(tree as never, 'link', (node: AstNode, index?: number, parent?: AstNode) => {
      if (!parent?.children || index === undefined || !node.url) return
      const start = node.position?.start?.offset
      const end = node.position?.end?.offset
      if (start === undefined || end === undefined || !source) return
      const rawSlice = source.slice(start, end)
      // Explicit Markdown links start with '[' and angle-bracket autolinks start with '<'.
      if (rawSlice.startsWith('[') || rawSlice.startsWith('<')) return

      const child = node.children?.length === 1 ? node.children[0] : null
      if (child?.type !== 'text' || typeof child.value !== 'string') return

      let label = child.value
      let href = node.url
      const punctIdx = label.search(CJK_PUNCT_RE)
      if (punctIdx > 0) {
        const tail = label.slice(punctIdx)
        const encodedTail = encodeURI(tail)
        if (href.endsWith(encodedTail)) {
          href = href.slice(0, href.length - encodedTail.length)
          label = label.slice(0, punctIdx)
          parent.children.splice(index + 1, 0, { type: 'text', value: tail })
        } else if (href.endsWith(tail)) {
          href = href.slice(0, href.length - tail.length)
          label = label.slice(0, punctIdx)
          parent.children.splice(index + 1, 0, { type: 'text', value: tail })
        }
      }

      if (/^http:\/\/www\./i.test(href) && /^www\./i.test(label)) {
        href = href.replace(/^http:\/\//i, 'https://')
      }
      if (/^https?:\/\//i.test(label)) {
        label = label.replace(/^https?:\/\//i, '')
      }
      node.url = href
      child.value = label
    })
  }
}

function remarkAutolink() {
  return (tree: AstNode) => {
    visit(tree as never, (node: AstNode, index?: number, parent?: AstNode) => {
      if (SKIP_TYPES.has(node.type)) return SKIP
      if (node.type !== 'text' || !parent?.children || index === undefined) return

      const value = String(node.value ?? '')
      URL_RE.lastIndex = 0
      if (!URL_RE.test(value)) return
      URL_RE.lastIndex = 0

      const out: AstNode[] = []
      let cursor = 0
      let match: RegExpExecArray | null
      while ((match = URL_RE.exec(value)) !== null) {
        if (match.index > cursor) {
          out.push({ type: 'text', value: value.slice(cursor, match.index) })
        }
        const { url, tail } = trimTrailing(match[0])
        if (url) {
          const href = /^https?:\/\//i.test(url) ? url : `https://${url}`
          out.push({
            type: 'link',
            url: href,
            children: [{ type: 'text', value: url.replace(/^https?:\/\//i, '') }],
          })
        } else {
          out.push({ type: 'text', value: match[0] })
        }
        if (tail) out.push({ type: 'text', value: tail })
        cursor = match.index + match[0].length
      }
      if (cursor < value.length) {
        out.push({ type: 'text', value: value.slice(cursor) })
      }
      parent.children.splice(index, 1, ...out)
      return index + out.length
    })
  }
}

function isSafeHref(href: string): boolean {
  const trimmed = href.trim()
  if (!trimmed) return false
  if (RELATIVE_HREF_RE.test(trimmed)) return true
  if (SAFE_PROTOCOL_RE.test(trimmed)) return true
  return !/^[a-z][a-z0-9+.-]*:/i.test(trimmed)
}

function rehypeSafeLinks() {
  return (tree: AstNode) => {
    visit(tree as never, 'element', (node: AstNode) => {
      if (node.tagName !== 'a' || !node.properties?.href) return
      let href = String(node.properties.href).trim()

      // Only normalize bare www. links; preserve relative paths and explicit schemes.
      if (/^www\./i.test(href)) {
        href = `https://${href}`
      }

      if (!isSafeHref(href)) {
        delete node.properties.href
        return
      }

      node.properties.href = href
    })
  }
}

let processorPromise: Promise<Awaited<ReturnType<typeof createMarkdownProcessor>>> | undefined

function getRenderer() {
  processorPromise ??= createMarkdownProcessor({
    remarkPlugins: [remarkStripRawHtml, remarkFixGfmAutolinks, remarkAutolink],
    rehypePlugins: [rehypeSafeLinks],
    shikiConfig: {
      themes: { light: 'github-light', dark: 'github-dark' },
      wrap: false,
    },
  }).catch((err) => {
    processorPromise = undefined
    throw err
  })
  return processorPromise
}

export async function renderMarkdown(markdown: string): Promise<string> {
  const renderer = await getRenderer()
  const { code } = await renderer.render(markdown)
  return code
}

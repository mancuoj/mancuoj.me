import { createMarkdownProcessor } from '@astrojs/markdown-remark'
import { SKIP, visit } from 'unist-util-visit'

const URL_RE = /(?:https?:\/\/|www\.)[^\s<>()\u3000-\u303F\u4E00-\u9FFF\uFF00-\uFFEF]+/gi
const CJK_RE = /[\u3000-\u303F\u4E00-\u9FFF\uFF00-\uFFEF]/
const SKIP_TYPES = new Set(['link', 'linkReference', 'code', 'inlineCode', 'html'])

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

function remarkAutolink() {
  return (tree: any) => {
    visit(tree, (node: any, index?: number, parent?: any) => {
      if (SKIP_TYPES.has(node.type)) return SKIP
      if (node.type !== 'text' || !parent || index === undefined) return

      const value = String(node.value)
      URL_RE.lastIndex = 0
      if (!URL_RE.test(value)) return
      URL_RE.lastIndex = 0

      const out: any[] = []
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

function rehypeAbsoluteLinks() {
  return (tree: any) => {
    visit(tree, 'element', (node: any, index?: number, parent?: any) => {
      if (node.tagName !== 'a' || !node.properties?.href) return
      let href = String(node.properties.href)
      if (!/^(https?:|mailto:|#|\/)/i.test(href)) {
        href = `https://${href}`
      }

      const child = node.children?.length === 1 ? node.children[0] : null
      if (child?.type === 'text') {
        let label = String(child.value)
        // GFM autolink literals swallow trailing CJK punctuation into both text and percent-encoded href.
        const cjkIdx = label.search(CJK_RE)
        if (cjkIdx > 0 && parent && index !== undefined) {
          let decodedHref = href
          try {
            decodedHref = decodeURI(href)
          } catch {}
          if (decodedHref.endsWith(label.slice(cjkIdx))) {
            const tail = label.slice(cjkIdx)
            label = label.slice(0, cjkIdx)
            href = decodedHref.slice(0, decodedHref.length - tail.length)
            parent.children.splice(index + 1, 0, { type: 'text', value: tail })
          }
        }
        if (/^http:\/\/www\./i.test(href) && /^www\./i.test(label)) {
          href = href.replace(/^http:\/\//i, 'https://')
        }
        if (/^https?:\/\//i.test(label)) {
          label = label.replace(/^https?:\/\//i, '')
        }
        child.value = label
      }
      node.properties.href = href
    })
  }
}

let renderer: Awaited<ReturnType<typeof createMarkdownProcessor>> | undefined
let pending: Promise<Awaited<ReturnType<typeof createMarkdownProcessor>>> | undefined

function getRenderer() {
  pending ??= createMarkdownProcessor({
    remarkPlugins: [remarkAutolink],
    rehypePlugins: [rehypeAbsoluteLinks],
    shikiConfig: {
      themes: { light: 'github-light', dark: 'github-dark' },
      wrap: true,
    },
  })
  return pending
}

export async function renderMarkdown(markdown: string): Promise<string> {
  renderer ??= await getRenderer()
  const { code } = await renderer.render(markdown)
  return code
}

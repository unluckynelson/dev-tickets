/**
 * Ticket descriptions and comments are markdown, so they are rendered rather than
 * printed -- and rendering means sanitising: a description is free text written by
 * whoever filed it, and markdown lets raw HTML through by design, so an unsanitised
 * `v-html` would be a stored-XSS hole. Every string goes marked -> DOMPurify.
 */
import DOMPurify from 'dompurify'
import { Marked } from 'marked'

/**
 * An @mention as stored: `@[Maya Okafor](mention:42)`, the person's id and their name
 * as it read when written (the server's `mentions.TOKEN`). Rendered as the span the
 * editor's mention node reads back, so an edited text keeps its mentions.
 */
export const MENTION = /^@\[([^[\]\n]{1,150})\]\(mention:(\d{1,18})\)/

const escapeHtml = (text: string) =>
  text.replace(/[<>&"]/g, c => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;' }[c]!))

/** `@[Name](mention:42)`, for a name that cannot break out of the brackets. */
export function mentionToken(id: string, name: string): string {
  const label = name.replace(/[[\]\n]+/g, ' ').trim().slice(0, 150) || id
  return `@[${label}](mention:${id})`
}

// An instance of our own, so the host's `marked` settings are never touched.
const marked = new Marked({
  gfm: true,
  // A single newline is a line break, as people type in a ticket.
  breaks: true,
})

// An inline extension rather than a find-and-replace, so a token inside code stays
// code, as the server treats it (it tells nobody there).
marked.use({
  extensions: [{
    name: 'mention',
    level: 'inline',
    start: (src: string) => {
      const at = src.indexOf('@[')
      return at < 0 ? undefined : at
    },
    tokenizer(src: string) {
      const match = MENTION.exec(src)
      if (match) return { type: 'mention', raw: match[0], label: match[1], id: match[2] }
      return undefined
    },
    renderer(token) {
      const label = escapeHtml(String(token.label))
      return `<span class="dt-mention" data-type="mention" data-id="${token.id}" data-label="${label}">@${label}</span>`
    },
  }],
})

let hooked = false

/** Links in a ticket point at PRs, logs, other pages: none of them belong in this tab. */
function addLinkHooks() {
  if (hooked) return
  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    if (node.tagName === 'A' && node.hasAttribute('href')) {
      node.setAttribute('target', '_blank')
      node.setAttribute('rel', 'noopener noreferrer')
    }
  })
  hooked = true
}

/**
 * Markdown to sanitised HTML, safe to hand to `v-html`.
 *
 * Where DOMPurify cannot run (no DOM, e.g. a server-rendered pass) the escaped
 * source comes back instead: a worse read, but it can never inject.
 */
export function renderMarkdown(source: string): string {
  if (!source) return ''
  if (!DOMPurify.isSupported) {
    return `<pre>${source.replace(/[<>&]/g, c => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;' }[c]!))}</pre>`
  }
  addLinkHooks()
  return DOMPurify.sanitize(marked.parse(source, { async: false }))
}

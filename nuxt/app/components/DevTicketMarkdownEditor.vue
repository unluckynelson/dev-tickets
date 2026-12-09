<script setup lang="ts">
// A small rich-text editor whose value is *markdown*, for a dev ticket's
// description or a comment on it.
//
// Markdown in and markdown out, deliberately: tickets store markdown, so the
// editor is a way of typing it, not a different format that has to be converted
// on the way to the API. What is typed here is what is stored and what
// `DevTicketMarkdownBody` renders back.
//
// Underline is switched off in StarterKit because markdown cannot express it --
// keeping it would offer a button whose formatting silently disappeared on
// send. There is no link button either: StarterKit autolinks a pasted or typed
// URL, which is what people actually do, and `[text](url)` still works.
//
// `@` opens a picker of the team (the same people a ticket can be assigned to).
// A chosen person is a mention node, stored as `@[Maya Okafor](mention:42)`; the
// server tells whoever a saved text newly mentions.
import Mention from '@tiptap/extension-mention'
import { Placeholder } from '@tiptap/extensions'
import StarterKit from '@tiptap/starter-kit'
import type { SuggestionKeyDownProps, SuggestionProps } from '@tiptap/suggestion'
import { EditorContent, useEditor } from '@tiptap/vue-3'
import TurndownService from 'turndown'
import { mentionToken, renderMarkdown } from '../lib/markdown'

const markdown = defineModel<string>({ required: true })
const props = withDefaults(
  defineProps<{ placeholder?: string, rows?: number, autofocus?: boolean }>(),
  { placeholder: '', rows: 3, autofocus: false },
)

const { config } = useDevTickets()

const turndown = new TurndownService({
  headingStyle: 'atx',
  bulletListMarker: '-',
  codeBlockStyle: 'fenced',
  hr: '---',
  emDelimiter: '*',
  strongDelimiter: '**',
})
// Turndown drops unknown inline tags to their text; strikethrough is GFM and
// round-trips, so it is worth teaching.
turndown.addRule('strikethrough', {
  filter: ['s', 'del'],
  replacement: content => `~~${content}~~`,
})
// A mention node back to its token. Turndown escapes brackets in ordinary text, so
// typing a token by hand stays text and cannot pose as a mention.
turndown.addRule('mention', {
  filter: node => node.nodeName === 'SPAN' && node.getAttribute('data-type') === 'mention',
  replacement: (_content, node) => {
    const el = node as HTMLElement
    return mentionToken(el.getAttribute('data-id') ?? '', el.getAttribute('data-label') ?? '')
  },
})

interface Candidate { id: string, label: string, email: string }

/** The open @ picker: who matches, which is highlighted, and where to draw it. */
const picker = ref<{
  items: Candidate[]
  index: number
  top: number
  left: number
  z: number
  command: (item: { id: string, label: string }) => void
} | null>(null)

/** Team members whose name (any word of it) or email starts with what follows the @. */
function candidates(query: string): Candidate[] {
  const q = query.trim().toLowerCase()
  return (config.value?.assignees ?? [])
    .filter(a => !q
      || a.name.toLowerCase().startsWith(q)
      || a.name.toLowerCase().split(/\s+/).some(word => word.startsWith(q))
      || (a.email ?? '').toLowerCase().startsWith(q))
    .slice(0, 8)
    .map(a => ({ id: a.id, label: a.name, email: a.email ?? '' }))
}

function openPicker(p: SuggestionProps<Candidate>, index = 0) {
  const rect = p.clientRect?.()
  picker.value = {
    items: p.items,
    index: Math.min(index, Math.max(p.items.length - 1, 0)),
    top: rect ? rect.bottom + 4 : 0,
    left: rect ? rect.left : 0,
    z: layerAbove(p.editor.view.dom),
    command: p.command,
  }
}

/**
 * A z-index above whatever layer holds the editor. PrimeVue stacks each overlay on
 * the last one it knows of, so a dialog that opens while another overlay is still
 * closing (the bell's panel, when a ticket is opened from it) sits far above its
 * usual 1100, and a fixed z-index left the picker hidden behind it.
 */
function layerAbove(el: HTMLElement): number {
  let top = 1300 // Above PrimeVue's dialogs (1100 and up) and the report button (1190).
  for (let node: HTMLElement | null = el; node; node = node.parentElement) {
    const z = Number.parseInt(getComputedStyle(node).zIndex, 10)
    if (z >= top) top = z + 1
  }
  return top
}

function choose(index: number) {
  const item = picker.value?.items[index]
  if (item) picker.value!.command({ id: item.id, label: item.label })
}

function pickerKey({ event }: SuggestionKeyDownProps): boolean {
  const open = picker.value
  if (!open) return false
  if (event.key === 'Escape') {
    // Closing the picker, not the dialog the editor sits in.
    event.stopPropagation()
    picker.value = null
    return true
  }
  if (!open.items.length) return false
  const n = open.items.length
  if (event.key === 'ArrowDown') open.index = (open.index + 1) % n
  else if (event.key === 'ArrowUp') open.index = (open.index - 1 + n) % n
  else if (event.key === 'Enter' || event.key === 'Tab') choose(open.index)
  else return false
  return true
}

const editor = useEditor({
  content: markdown.value ? renderMarkdown(markdown.value) : '',
  autofocus: props.autofocus ? 'end' : false,
  extensions: [
    StarterKit.configure({ underline: false, link: { openOnClick: false } }),
    Mention.configure({
      HTMLAttributes: { class: 'dt-mention' },
      suggestion: {
        char: '@',
        items: ({ query }) => candidates(query),
        render: () => ({
          onStart: p => openPicker(p),
          onUpdate: p => openPicker(p, picker.value?.index ?? 0),
          onKeyDown: pickerKey,
          onExit: () => { picker.value = null },
        }),
      },
    }),
    // Tiptap's own placeholder rather than an absolutely-positioned overlay:
    // it sits on the first line wherever the toolbar happens to leave it.
    Placeholder.configure({ placeholder: () => props.placeholder }),
  ],
  editorProps: { attributes: { class: 'editor-surface' } },
  onUpdate: ({ editor }) => {
    markdown.value = editor.isEmpty ? '' : turndown.turndown(editor.getHTML()).trim()
  },
})

// The parent clears the box after a successful send, so an external change has
// to reach the editor -- but only a genuine one: writing the value back on
// every keystroke would reset the cursor to the start of the document.
watch(markdown, (value) => {
  if (!editor.value) return
  const current = editor.value.isEmpty ? '' : turndown.turndown(editor.value.getHTML()).trim()
  // `emitUpdate: false`, or writing the value in would immediately echo a
  // re-serialised copy of it back out.
  if (value !== current) {
    editor.value.commands.setContent(value ? renderMarkdown(value) : '', { emitUpdate: false })
  }
})

interface Tool {
  key: string
  label: string
  title: string
  icon?: string
  run: () => void
  active: () => boolean
}

const tools = computed<Tool[]>(() => {
  const e = editor.value
  if (!e) return []
  return [
    { key: 'bold', label: 'B', title: 'Bold', run: () => e.chain().focus().toggleBold().run(), active: () => e.isActive('bold') },
    { key: 'italic', label: 'I', title: 'Italic', run: () => e.chain().focus().toggleItalic().run(), active: () => e.isActive('italic') },
    { key: 'strike', label: 'S', title: 'Strikethrough', run: () => e.chain().focus().toggleStrike().run(), active: () => e.isActive('strike') },
    { key: 'code', label: '', icon: 'pi pi-code', title: 'Inline code', run: () => e.chain().focus().toggleCode().run(), active: () => e.isActive('code') },
    { key: 'heading', label: 'H', title: 'Heading', run: () => e.chain().focus().toggleHeading({ level: 3 }).run(), active: () => e.isActive('heading', { level: 3 }) },
    { key: 'bullet', label: '', icon: 'pi pi-list', title: 'Bullet list', run: () => e.chain().focus().toggleBulletList().run(), active: () => e.isActive('bulletList') },
    { key: 'ordered', label: '1.', title: 'Numbered list', run: () => e.chain().focus().toggleOrderedList().run(), active: () => e.isActive('orderedList') },
    { key: 'quote', label: '"', title: 'Quote', run: () => e.chain().focus().toggleBlockquote().run(), active: () => e.isActive('blockquote') },
    { key: 'codeblock', label: '', icon: 'pi pi-server', title: 'Code block', run: () => e.chain().focus().toggleCodeBlock().run(), active: () => e.isActive('codeBlock') },
  ]
})

/** Put text at the cursor. */
function insertText(text: string) {
  editor.value?.chain().focus().insertContent(text).run()
}
defineExpose({ insertText })

onBeforeUnmount(() => editor.value?.destroy())
</script>

<template>
  <div class="editor" :class="{ focused: editor?.isFocused }">
    <div class="toolbar">
      <button
        v-for="tool in tools"
        :key="tool.key"
        type="button"
        class="tool"
        :class="{ on: tool.active(), [tool.key]: true }"
        :title="tool.title"
        :aria-label="tool.title"
        :aria-pressed="tool.active()"
        @click="tool.run()"
      >
        <i v-if="tool.icon" :class="tool.icon" />
        <template v-else>{{ tool.label }}</template>
      </button>
    </div>

    <EditorContent
      :editor="editor"
      class="content"
      :style="{ minHeight: `${props.rows * 1.5}rem` }"
    />

    <!-- On <body>, so no dialog's overflow clips it; fixed, at the caret. -->
    <Teleport to="body">
      <ul
        v-if="picker && picker.items.length"
        class="mention-picker"
        role="listbox"
        aria-label="Mention someone"
        :style="{ top: `${picker.top}px`, left: `${picker.left}px`, zIndex: picker.z }"
      >
        <li
          v-for="(item, i) in picker.items"
          :key="item.id"
          role="option"
          :aria-selected="i === picker.index"
          :class="{ on: i === picker.index }"
          @mousedown.prevent="choose(i)"
          @mouseenter="picker.index = i"
        >
          <span class="name">{{ item.label }}</span>
          <span v-if="item.email" class="email">{{ item.email }}</span>
        </li>
      </ul>
    </Teleport>
  </div>
</template>

<style scoped>
/* The frame is the editor's, not the ProseMirror node's, so the toolbar sits
   inside the same box a PrimeVue input would draw. */
.editor {
  background: var(--p-content-background);
  border: 1px solid var(--p-content-border-color);
  border-radius: 6px;
  position: relative;
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}
.editor.focused {
  border-color: var(--p-primary-color);
  box-shadow: 0 0 0 1px var(--p-primary-color);
}
.toolbar {
  border-bottom: 1px solid var(--p-content-border-color);
  display: flex;
  flex-wrap: wrap;
  gap: 0.15rem;
  padding: 0.3rem;
}
.tool {
  align-items: center;
  background: none;
  border: none;
  border-radius: 4px;
  color: var(--p-text-muted-color);
  cursor: pointer;
  display: flex;
  font-size: 0.8rem;
  height: 1.75rem;
  justify-content: center;
  line-height: 1;
  min-width: 1.75rem;
  padding: 0 0.35rem;
}
.tool:hover {
  background: var(--p-content-hover-background);
  color: var(--p-text-color);
}
.tool.on {
  background: var(--p-highlight-background);
  color: var(--p-highlight-color);
}
.tool.bold {
  font-weight: 800;
}
.tool.italic {
  font-family: serif;
  font-style: italic;
}
.tool.strike {
  text-decoration: line-through;
}
.tool.quote {
  font-family: serif;
  font-size: 1.1rem;
}
.content :deep(p.is-editor-empty:first-child::before) {
  color: var(--p-text-muted-color);
  content: attr(data-placeholder);
  float: left;
  height: 0;
  pointer-events: none;
}
.content {
  font-size: 0.86rem;
  line-height: 1.55;
}
.content :deep(.editor-surface) {
  min-height: inherit;
  outline: none;
  padding: 0.55rem 0.75rem;
}
.content :deep(p),
.content :deep(ul),
.content :deep(ol),
.content :deep(blockquote),
.content :deep(pre) {
  margin: 0 0 0.5rem;
}
.content :deep(> * > *:last-child) {
  margin-bottom: 0;
}
.content :deep(h3) {
  font-size: 0.95rem;
  font-weight: 700;
  margin: 0.5rem 0 0.35rem;
}
.content :deep(ul),
.content :deep(ol) {
  padding-left: 1.25rem;
}
.content :deep(a) {
  color: var(--p-primary-color);
}
.content :deep(code) {
  background: var(--p-content-hover-background);
  border-radius: 4px;
  font-size: 0.82em;
  padding: 0.1em 0.35em;
}
.content :deep(pre) {
  background: var(--p-content-hover-background);
  border-radius: 6px;
  overflow-x: auto;
  padding: 0.5rem 0.65rem;
}
.content :deep(pre code) {
  background: none;
  padding: 0;
}
.content :deep(blockquote) {
  border-left: 3px solid var(--p-content-border-color);
  color: var(--p-text-muted-color);
  padding-left: 0.75rem;
}
.content :deep(.dt-mention) {
  background: var(--p-highlight-background);
  border-radius: 4px;
  color: var(--p-highlight-color);
  font-weight: 600;
  padding: 0 0.2em;
}
/* Its z-index is set when it opens: above the layer the editor sits in. */
.mention-picker {
  background: var(--p-content-background);
  border: 1px solid var(--p-content-border-color);
  border-radius: 6px;
  box-shadow: 0 6px 20px rgb(0 0 0 / 0.15);
  font-size: 0.85rem;
  list-style: none;
  margin: 0;
  max-width: 20rem;
  min-width: 12rem;
  padding: 0.25rem;
  position: fixed;
}
.mention-picker li {
  border-radius: 4px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  padding: 0.35rem 0.55rem;
}
.mention-picker li.on {
  background: var(--p-highlight-background);
  color: var(--p-highlight-color);
}
.mention-picker .email {
  color: var(--p-text-muted-color);
  font-size: 0.75rem;
}
</style>

/**
 * Run `refresh` when the person comes back to the page: the window regains focus, or
 * the tab becomes visible again. Otherwise a board left open in a background tab
 * shows tickets where they were, not where teammates have since moved them.
 *
 * Coming back fires both events at once (and alt-tabbing fires focus repeatedly),
 * so it runs at most once per `minGapMs`. Imported by relative path, never
 * auto-imported, so the name does not reach the host app. Call from `setup`.
 */
import { onBeforeUnmount, onMounted } from 'vue'

export function onReturn(refresh: () => void, minGapMs = 5000) {
  let last = 0

  function returned() {
    if (document.visibilityState !== 'visible') return
    const now = Date.now()
    if (now - last < minGapMs) return
    last = now
    refresh()
  }

  onMounted(() => {
    // Counted from mounting, so the first load is not repeated straight away.
    last = Date.now()
    window.addEventListener('focus', returned)
    document.addEventListener('visibilitychange', returned)
  })
  onBeforeUnmount(() => {
    window.removeEventListener('focus', returned)
    document.removeEventListener('visibilitychange', returned)
  })
}

/**
 * Small presentation helpers shared by the components. Imported by relative path,
 * never auto-imported, so none of these names reach the host app.
 */

/** State type onto a PrimeVue Tag severity. */
export function stateSeverity(stateType: string) {
  if (stateType === 'completed') return 'success'
  if (stateType === 'canceled' || stateType === 'duplicate') return 'secondary'
  if (stateType === 'started') return 'info'
  if (stateType === 'triage') return 'warn'
  return 'contrast'
}

/** 1 is Urgent, 4 is Low, 0 is unset. */
export function prioritySeverity(priority: number) {
  if (priority === 1) return 'danger'
  if (priority === 2) return 'warn'
  if (priority === 3) return 'info'
  return 'secondary'
}

export const PRIORITY_LABELS: Record<number, string> = {
  0: 'No priority',
  1: 'Urgent',
  2: 'High',
  3: 'Medium',
  4: 'Low',
}

export function initials(name: string): string {
  const parts = name.split(/[\s@.]+/).filter(Boolean)
  if (parts.length >= 2) return (parts[0]![0]! + parts[1]![0]!).toUpperCase()
  return name.slice(0, 2).toUpperCase()
}

/** "3m ago", "2d ago". */
export function timeAgo(iso: string, now = Date.now()): string {
  const mins = Math.round((now - new Date(iso).getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  if (mins < 60 * 24) return `${Math.round(mins / 60)}h ago`
  const days = Math.round(mins / (60 * 24))
  if (days < 30) return `${days}d ago`
  if (days < 365) return `${Math.round(days / 30.44)}mo ago`
  return `${Math.round(days / 365.25)}y ago`
}

/** "5 minutes ago", "2 days ago": timeAgo spelled out, where there is room. */
export function timeAgoLong(iso: string, now = Date.now()): string {
  const mins = Math.round((now - new Date(iso).getTime()) / 60000)
  if (mins < 1) return 'just now'
  const days = Math.round(mins / (60 * 24))
  const [n, unit]: [number, string] = mins < 60
    ? [mins, 'minute']
    : mins < 60 * 24
      ? [Math.round(mins / 60), 'hour']
      : days < 30
        ? [days, 'day']
        : days < 365
          ? [Math.round(days / 30.44), 'month']
          : [Math.round(days / 365.25), 'year']
  return `${n} ${unit}${n === 1 ? '' : 's'} ago`
}

/** A date and time in the reader's own locale. */
export function dateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

export function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

/** What a lane can mean (the server's `states.TYPES`). The board colours a lane by it,
 *  and a lane of a closed type closes the tickets in it. */
// The hint says what choosing the type does, and only that: a closing type stamps
// the ticket closed (`closed_at`, and the assistant tools' list leaves it out); an
// open type only sets the lane's colour. Where new tickets land is the first lane on
// the board, whatever its type.
export const LANE_TYPES = [
  { value: 'triage', label: 'Triage', hint: 'Do nothing' },
  { value: 'backlog', label: 'Backlog', hint: 'Do nothing' },
  { value: 'unstarted', label: 'To do', hint: 'Do nothing' },
  { value: 'started', label: 'In progress', hint: 'Do nothing' },
  { value: 'completed', label: 'Done', hint: 'Closes the ticket' },
  { value: 'canceled', label: 'Canceled', hint: 'Closes the ticket' },
  { value: 'duplicate', label: 'Duplicate', hint: 'Closes the ticket; tickets marked duplicate land here' },
] as const

/** A lane's colour, from its type. */
export function laneAccent(type: string): string {
  if (type === 'completed') return 'var(--p-green-500)'
  if (type === 'started') return 'var(--p-blue-500)'
  if (type === 'triage') return 'var(--p-orange-500)'
  if (type === 'unstarted') return 'var(--p-primary-color)'
  return 'var(--p-surface-400)'
}

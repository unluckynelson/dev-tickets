<script setup lang="ts">
// One Slack channel or Discord webhook in Settings → Integrations: what it posts,
// whether ticket text goes with it, a test post, and its last error.
import type { ChatDestination } from '../lib/types'

type Changes = Partial<Pick<ChatDestination, 'events' | 'lanes' | 'includeText' | 'enabled'>>

const props = defineProps<{
  destination: ChatDestination
  topics: { key: string, label: string }[]
  lanes: { id: string, name: string }[]
  busy: boolean
  tested?: { ok: boolean, message: string }
}>()
const emit = defineEmits<{ change: [Changes], remove: [], test: [] }>()

const d = computed(() => props.destination)
const uid = computed(() => `dt-chat-${props.destination.id}`)
</script>

<template>
  <div class="row" :class="{ off: !d.enabled }">
    <div class="head">
      <ToggleSwitch
        :model-value="d.enabled" :input-id="`${uid}-on`" :disabled="busy"
        @update:model-value="emit('change', { enabled: $event })"
      />
      <label :for="`${uid}-on`" class="name">{{ d.name }}</label>
      <small v-if="d.urlHint" class="hint">{{ d.urlHint }}</small>
      <span class="spacer" />
      <Button label="Send test" icon="pi pi-bolt" size="small" severity="secondary" text :disabled="busy" @click="emit('test')" />
      <Button
        icon="pi pi-trash" size="small" severity="danger" text :disabled="busy"
        :aria-label="`Remove ${d.name}`" @click="emit('remove')"
      />
    </div>
    <div class="fields">
      <MultiSelect
        :model-value="d.events" :options="topics" option-label="label" option-value="key"
        placeholder="Post nothing" display="chip" :disabled="busy" fluid
        @update:model-value="emit('change', { events: $event })"
      />
      <MultiSelect
        v-if="d.events.includes('moved')" :model-value="d.lanes" :options="lanes" option-label="name"
        option-value="id" placeholder="Moves into any lane" display="chip" :disabled="busy" fluid
        @update:model-value="emit('change', { lanes: $event })"
      />
      <div class="check">
        <ToggleSwitch
          :model-value="d.includeText" :input-id="`${uid}-text`" :disabled="busy"
          @update:model-value="emit('change', { includeText: $event })"
        />
        <label :for="`${uid}-text`">Include ticket text (description, comments, where it was filed from)</label>
      </div>
    </div>
    <Message v-if="tested" :severity="tested.ok ? 'success' : 'error'" :closable="false" size="small">
      {{ tested.message }}
    </Message>
    <Message v-if="d.lastError" severity="warn" :closable="false" size="small">
      Last failure{{ d.lastErrorAt ? ` (${new Date(d.lastErrorAt).toLocaleString()})` : '' }}: {{ d.lastError }}
    </Message>
  </div>
</template>

<style scoped>
.row {
  border: 1px solid var(--p-content-border-color);
  border-radius: 0.5rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.6rem 0.75rem;
}
.row.off .fields {
  opacity: 0.6;
}
.head,
.check {
  align-items: center;
  display: flex;
  gap: 0.5rem;
}
.name {
  font-weight: 600;
}
.hint,
.check label {
  color: var(--p-text-muted-color);
  font-size: 0.85rem;
}
.spacer {
  flex: 1;
}
.fields {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
</style>

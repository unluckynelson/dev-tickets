<script setup lang="ts">
// Settings → AI: the model that writes a ticket's title from its description, when
// the report widget leaves the title out. Any provider with an OpenAI-compatible
// chat-completions API: its address, a key and the model's name. A setup is tried
// on a sample report before it is saved, and the key is never shown again. What the
// host app fixes in its settings shows here as locked.
import { errorText } from '../lib/helpers'
import type { AiState, AiTest } from '../lib/types'

const api = useDevTicketSettings()

const EXAMPLES = [
  { name: 'OpenAI', endpoint: 'https://api.openai.com/v1', model: 'gpt-4o-mini' },
  { name: 'Google Gemini', endpoint: 'https://generativelanguage.googleapis.com/v1beta/openai', model: 'gemini-2.5-flash' },
  { name: 'Anthropic', endpoint: 'https://api.anthropic.com/v1', model: 'claude-haiku-5-5' },
  { name: 'OpenRouter', endpoint: 'https://openrouter.ai/api/v1', model: 'openai/gpt-4o-mini' },
  { name: 'Ollama (local, no key)', endpoint: 'http://localhost:11434/v1', model: 'llama3.2' },
]

const state = ref<AiState | null>(null)
const refused = ref('')
const error = ref('')
const busy = ref(false)
const form = reactive({ endpoint: '', apiKey: '', model: '' })
const tested = ref<AiTest | null>(null)

function take(next: AiState) {
  state.value = next
  form.endpoint = next.endpoint
  form.model = next.model
  form.apiKey = ''
  tested.value = null
}

onMounted(async () => {
  try {
    take(await api.loadAi())
  }
  catch (e) {
    refused.value = errorText(e)
  }
})

async function run(work: () => Promise<void>) {
  error.value = ''
  busy.value = true
  try {
    await work()
  }
  catch (e) {
    error.value = errorText(e)
  }
  finally {
    busy.value = false
  }
}

const input = () => ({ endpoint: form.endpoint.trim(), apiKey: form.apiKey.trim(), model: form.model.trim() })

const changed = computed(() => !!state.value && (
  form.endpoint.trim() !== state.value.endpoint || form.model.trim() !== state.value.model || !!form.apiKey.trim()
))
const ready = computed(() => !!form.endpoint.trim() && !!form.model.trim())
const allLocked = computed(() => !!state.value && Object.values(state.value.locked).every(Boolean))

function useExample(example: typeof EXAMPLES[number]) {
  if (!state.value?.locked.endpoint) form.endpoint = example.endpoint
  if (!state.value?.locked.model) form.model = example.model
  tested.value = null
}

const test = () => run(async () => {
  tested.value = await api.testAi(input())
})
const save = () => run(async () => take(await api.saveAi(input())))
const turnOff = () => run(async () => take(await api.turnAiOff()))
</script>

<template>
  <div class="ai">
    <Message v-if="refused" severity="info" :closable="false">{{ refused }}</Message>
    <template v-else-if="state">
      <p class="help">
        When someone reports a problem from the widget, a model can write the ticket's title
        from the description. Without one, the description's first line is the title.
      </p>
      <Message v-if="state.client" severity="info" :closable="false">
        This app is a client: its tickets are filed on the hub, so the hub's AI settings write
        their titles. What is set here applies only if this app stops being a client.
      </Message>
      <Message v-if="state.hostGenerator" severity="info" :closable="false">
        This app writes titles in its own code (TITLE_GENERATOR in DEV_TICKETS), which comes
        first. What is set here is used only once that is removed.
      </Message>
      <Message v-if="error" severity="error" closable @close="error = ''">{{ error }}</Message>

      <p class="status">
        <i :class="state.enabled ? 'pi pi-check-circle on' : 'pi pi-circle off'" />
        <template v-if="state.enabled">Titles are written by <strong>{{ state.model }}</strong>.</template>
        <template v-else>Not set up: titles are the description's first line.</template>
      </p>

      <div class="fields">
        <label for="dt-ai-endpoint">API address</label>
        <InputText
          id="dt-ai-endpoint" v-model="form.endpoint" placeholder="https://api.openai.com/v1"
          :disabled="state?.locked.endpoint || busy" fluid
        />
        <small class="help">
          Any OpenAI-compatible chat-completions API; <code>/chat/completions</code> is added if
          it is not there.
        </small>
        <label for="dt-ai-key">API key</label>
        <Password
          v-model="form.apiKey" input-id="dt-ai-key" :feedback="false" toggle-mask fluid
          :placeholder="state?.hasKey ? `Saved${state?.keyHint ? ` (${state?.keyHint}…)` : ''}; leave blank to keep it` : 'The provider\'s key (none for a local model)'"
          :disabled="state?.locked.apiKey || busy"
        />
        <label for="dt-ai-model">Model</label>
        <InputText
          id="dt-ai-model" v-model="form.model" placeholder="gpt-4o-mini"
          :disabled="state?.locked.model || busy" fluid
        />
        <small class="help">A small, fast model is plenty: it writes a few words while the reporter waits.</small>
      </div>

      <div v-if="!allLocked" class="examples">
        <span class="help">Fill in for:</span>
        <Button
          v-for="example in EXAMPLES" :key="example.name" :label="example.name"
          size="small" text :disabled="busy" @click="useExample(example)"
        />
      </div>

      <p v-if="Object.values(state?.locked ?? {}).some(Boolean)" class="locked">
        <i class="pi pi-lock" /> Locked fields are set in this app's settings (DEV_TICKETS).
      </p>

      <Message v-if="tested" :severity="tested.ok ? 'success' : 'error'" :closable="false">
        <template v-if="tested.ok">Works. For a sample report it wrote: <strong>{{ tested.title }}</strong></template>
        <template v-else>{{ tested.message }}</template>
      </Message>

      <div class="actions">
        <Button
          v-if="state?.enabled && !allLocked" label="Turn off" icon="pi pi-power-off" severity="secondary" text
          :disabled="busy" @click="turnOff"
        />
        <Button label="Test" icon="pi pi-bolt" severity="secondary" outlined :disabled="!ready" :loading="busy" @click="test" />
        <Button label="Save" icon="pi pi-check" :disabled="!changed || !ready || busy" @click="save" />
      </div>
      <small class="help">Save tries the setup first, and does not save one that fails.</small>
    </template>
    <ProgressSpinner v-else style="width: 2rem; height: 2rem" />
  </div>
</template>

<style scoped>
.ai {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}
.help,
.locked {
  color: var(--p-text-muted-color);
  font-size: 0.85rem;
  margin: 0;
}
.status {
  align-items: center;
  display: flex;
  gap: 0.5rem;
  margin: 0;
}
.status .on {
  color: var(--p-primary-color);
}
.status .off {
  color: var(--p-text-muted-color);
}
.fields {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}
.fields label {
  font-size: 0.85rem;
  font-weight: 600;
  margin-top: 0.4rem;
}
.examples {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 0.15rem;
}
.actions {
  display: flex;
  gap: 0.5rem;
  justify-content: flex-end;
}
</style>

<script setup lang="ts">
// Settings → Integrations: Slack channels and Discord webhooks that ticket changes
// are posted to. Slack takes one bot token for the install (tried before it is
// saved), then channels picked from the ones it can see; Discord takes a channel's
// webhook URL. Each destination chooses what it posts and saves as you change it.
// Neither the token nor a webhook URL is ever shown again.
import { errorText } from '../lib/helpers'
import type { ChatDestination, ChatState, SlackChannel } from '../lib/types'

const api = useDevTicketSettings()

const state = ref<ChatState | null>(null)
const refused = ref('')
const error = ref('')
const busy = ref(false)
const token = ref('')
const channel = ref<SlackChannel | string | null>(null)
const channels = ref<SlackChannel[]>([])
const webhook = ref('')
const tests = reactive<Record<string, { ok: boolean, message: string }>>({})

onMounted(async () => {
  try {
    state.value = await api.loadChat()
  }
  catch (e) {
    refused.value = errorText(e)
  }
})

async function run(work: () => Promise<ChatState | undefined>) {
  error.value = ''
  busy.value = true
  try {
    const next = await work()
    if (next) state.value = next
  }
  catch (e) {
    error.value = errorText(e)
  }
  finally {
    busy.value = false
  }
}

const connectSlack = () => run(async () => {
  const next = await api.saveSlackToken(token.value.trim())
  token.value = ''
  return next
})
const saveSecret = (secret: string) => run(() => api.saveSigningSecret(secret))
const turnShortcutOff = () => run(() => api.turnShortcutOff())
const disconnectSlack = () => run(() => api.disconnectSlack())

async function searchChannels(event: { query: string }) {
  try {
    channels.value = await api.slackChannels(event.query)
  }
  catch (e) {
    error.value = errorText(e)
  }
}
const pickedChannel = computed(() => (typeof channel.value === 'object' ? channel.value : null))
const addChannel = () => run(async () => {
  const picked = pickedChannel.value
  if (!picked) return undefined
  const next = await api.addSlackChannel(picked.id)
  channel.value = null
  return next
})
const addWebhook = () => run(async () => {
  const next = await api.addDiscordWebhook(webhook.value.trim())
  webhook.value = ''
  return next
})

const change = (d: ChatDestination, changes: Parameters<typeof api.updateDestination>[1]) =>
  run(() => api.updateDestination(d.id, changes))
const remove = (d: ChatDestination) => run(() => api.removeDestination(d.id))
const test = (d: ChatDestination) => run(async () => {
  tests[d.id] = await api.testDestination(d.id)
  return undefined
})

const slackOnes = computed(() => state.value?.destinations.filter(d => d.kind === 'slack') ?? [])
const discordOnes = computed(() => state.value?.destinations.filter(d => d.kind === 'discord') ?? [])

function when(iso: string | null) {
  return iso ? new Date(iso).toLocaleString() : ''
}
</script>

<template>
  <div class="integrations">
    <Message v-if="refused" severity="info" :closable="false">{{ refused }}</Message>
    <template v-else-if="state">
      <p class="help">
        Post ticket changes to a Slack channel or a Discord channel. A post says what changed
        and links to the ticket; the ticket's own text goes out only where you turn on
        <em>Include ticket text</em>, and attachments never do.
      </p>
      <Message v-if="state.client" severity="info" :closable="false">
        This app is a client: changes are recorded on the hub, so set up Slack and Discord there.
      </Message>
      <Message v-if="error" severity="error" closable @close="error = ''">{{ error }}</Message>

      <template v-if="!state.client">
        <section>
          <h3><i class="pi pi-slack" /> Slack</h3>
          <template v-if="state.slack.hasToken">
            <p class="status">
              <i class="pi pi-check-circle on" />
              Connected to <strong>{{ state.slack.workspace || 'Slack' }}</strong>
              <span v-if="state.slack.tokenHint" class="help">({{ state.slack.tokenHint }}…)</span>
              <Button
                v-if="!state.slack.locked" label="Disconnect" size="small" severity="secondary" text
                :disabled="busy" @click="disconnectSlack"
              />
              <span v-else class="help"><i class="pi pi-lock" /> Set in this app's settings</span>
            </p>
            <div class="add">
              <AutoComplete
                v-model="channel" :suggestions="channels" option-label="name" dropdown
                placeholder="Find a channel" :disabled="busy" fluid @complete="searchChannels"
              >
                <template #option="{ option }">
                  <span :class="{ muted: option.private && !option.member }">
                    <i :class="option.private ? 'pi pi-lock' : 'pi pi-hashtag'" /> {{ option.name }}
                    <small v-if="option.private && !option.member"> (/invite the bot first)</small>
                  </span>
                </template>
              </AutoComplete>
              <Button label="Add channel" icon="pi pi-plus" :disabled="!pickedChannel || busy" @click="addChannel" />
            </div>
          </template>
          <template v-else-if="!state.slack.locked">
            <p class="help">
              Create a Slack app with the scopes <code>chat:write</code>, <code>chat:write.public</code>,
              <code>channels:read</code> and <code>groups:read</code>, install it, and paste its
              Bot User OAuth Token. To file tickets from Slack as well, use the manifest below,
              which sets all of it up at once.
            </p>
            <div class="add">
              <Password
                v-model="token" :feedback="false" toggle-mask fluid placeholder="xoxb-…"
                :disabled="busy" @keyup.enter="token.trim() && connectSlack()"
              />
              <Button label="Connect" icon="pi pi-link" :disabled="!token.trim() || busy" @click="connectSlack" />
            </div>
          </template>
          <DevTicketIntegrationRow
            v-for="d in slackOnes" :key="d.id" :destination="d" :topics="state.topics"
            :lanes="state.lanes" :busy="busy" :tested="tests[d.id]"
            @change="change(d, $event)" @remove="remove(d)" @test="test(d)"
          />
          <DevTicketSlackShortcut
            :connected="state.slack.hasToken" :shortcut="state.slack.shortcut" :busy="busy"
            @save="saveSecret" @off="turnShortcutOff"
          />
        </section>

        <section>
          <h3><i class="pi pi-discord" /> Discord</h3>
          <p class="help">
            In Discord, open the channel's settings → Integrations → Webhooks, make one and copy
            its URL.
          </p>
          <div class="add">
            <InputText
              v-model="webhook" placeholder="https://discord.com/api/webhooks/…" :disabled="busy" fluid
              @keyup.enter="webhook.trim() && addWebhook()"
            />
            <Button label="Add webhook" icon="pi pi-plus" :disabled="!webhook.trim() || busy" @click="addWebhook" />
          </div>
          <DevTicketIntegrationRow
            v-for="d in discordOnes" :key="d.id" :destination="d" :topics="state.topics"
            :lanes="state.lanes" :busy="busy" :tested="tests[d.id]"
            @change="change(d, $event)" @remove="remove(d)" @test="test(d)"
          />
        </section>
        <p v-if="state.destinations.some(d => d.lastOkAt)" class="help">
          Last posted: {{ when(state.destinations.map(d => d.lastOkAt ?? '').sort().at(-1) ?? null) }}
        </p>
      </template>
    </template>
    <ProgressSpinner v-else style="width: 2rem; height: 2rem" />
  </div>
</template>

<style scoped>
.integrations {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}
section {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
}
h3 {
  font-size: 1rem;
  margin: 0.5rem 0 0;
}
.help {
  color: var(--p-text-muted-color);
  font-size: 0.85rem;
  margin: 0;
}
.status {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin: 0;
}
.status .on {
  color: var(--p-primary-color);
}
.add {
  display: flex;
  gap: 0.5rem;
}
.add > :deep(.p-button) {
  flex-shrink: 0;
  white-space: nowrap;
}
.muted {
  color: var(--p-text-muted-color);
}
</style>

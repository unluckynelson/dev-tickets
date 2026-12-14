<script setup lang="ts">
// Settings → Integrations → Slack: the "Create ticket" shortcut in a message's ⋯ menu.
// Says how to set the Slack app up, with a manifest that already has this install's
// address in it, and takes the app's signing secret, which turns the shortcut on. The
// secret is never shown again.
import { slackManifest } from '../lib/slackManifest'

const props = defineProps<{
  /** A bot token is saved; the shortcut answers through it. */
  connected: boolean
  shortcut: { hasSecret: boolean, locked: boolean }
  busy: boolean
}>()
const emit = defineEmits<{ save: [secret: string], off: [] }>()

const { backendOrigin } = useDevTicketsApi()

const secret = ref('')
const copied = ref('')
const on = computed(() => props.connected && props.shortcut.hasSecret)
const showSteps = ref(!on.value)

const requestUrl = computed(() => `${backendOrigin()}/devtickets/slack/interactions/`)
const manifest = computed(() => slackManifest(requestUrl.value))
/** Slack calls this address from the internet, over https only. */
const unreachable = computed(() =>
  !requestUrl.value.startsWith('https://') || /\/\/(localhost|127\.|\[::1\])/.test(requestUrl.value))

// Saved: the field empties and the steps fold away.
watch(() => props.shortcut.hasSecret, (has) => {
  secret.value = ''
  showSteps.value = !has
})

async function copy(what: string, text: string) {
  try {
    await navigator.clipboard.writeText(text)
    copied.value = what
  }
  catch {
    copied.value = '' // no clipboard without https; the text is there to select
  }
}
</script>

<template>
  <div class="shortcut">
    <h4>Create tickets from Slack messages</h4>
    <p class="help">
      Adds <em>Create ticket</em> to the ⋯ menu of every Slack message. It opens a form filled
      in from the message. People are matched on their Slack email, and only those who can use
      this board may file.
    </p>
    <p v-if="shortcut.hasSecret" class="status">
      <template v-if="connected"><i class="pi pi-check-circle on" /> On</template>
      <template v-else><i class="pi pi-exclamation-circle" /> Connect Slack above to turn it on</template>
      <Button
        :label="showSteps ? 'Hide setup' : 'Show setup'" size="small" severity="secondary" text
        @click="showSteps = !showSteps"
      />
      <Button
        v-if="!shortcut.locked" label="Turn off" size="small" severity="secondary" text
        :disabled="busy" @click="emit('off')"
      />
      <span v-else class="help"><i class="pi pi-lock" /> Set in this app's settings</span>
    </p>

    <template v-if="showSteps">
      <Message v-if="unreachable" severity="warn" :closable="false">
        Slack must be able to reach this app over https, and <code>{{ requestUrl }}</code> looks
        like it can't. Set this up on the deployed app, or use a tunnel and put its address in
        the manifest.
      </Message>
      <ol class="steps">
        <li>
          Open <a href="https://api.slack.com/apps" target="_blank" rel="noopener">api.slack.com/apps</a>.
          <ul>
            <li><strong>New app:</strong> <em>Create New App</em> → <em>From a manifest</em>, and pick your workspace.</li>
            <li><strong>Already connected above:</strong> open that app → <em>App Manifest</em>.</li>
          </ul>
        </li>
        <li>
          Choose <em>JSON</em>, replace what is there with this manifest, and save:
          <div class="manifest">
            <Button
              :label="copied === 'manifest' ? 'Copied' : 'Copy'" size="small" severity="secondary"
              :icon="copied === 'manifest' ? 'pi pi-check' : 'pi pi-copy'" class="copy"
              @click="copy('manifest', manifest)"
            />
            <pre tabindex="0" aria-label="Slack app manifest">{{ manifest }}</pre>
          </div>
          <span class="help">
            It points Slack's <em>Interactivity Request URL</em> at <code>{{ requestUrl }}</code>
          </span>
        </li>
        <li>
          Under <em>OAuth &amp; Permissions</em>, install the app to the workspace. An app that
          was already installed needs <strong>reinstalling</strong> for the new permissions.
        </li>
        <li>
          <template v-if="connected">If the <em>Bot User OAuth Token</em> changed, disconnect above and connect with the new one.</template>
          <template v-else>Copy the <em>Bot User OAuth Token</em> and connect with it above.</template>
        </li>
        <li>
          Under <em>Basic Information</em> → <em>App Credentials</em>, copy the
          <em>Signing Secret</em>{{ shortcut.locked ? '. This app sets it in its own settings.' : ' and paste it here:' }}
          <div v-if="!shortcut.locked" class="add">
            <Password
              v-model="secret" :feedback="false" toggle-mask fluid :disabled="!connected || busy"
              :placeholder="connected ? 'Signing secret' : 'Connect Slack first'"
              :input-props="{ 'aria-label': 'Signing secret', 'autocomplete': 'off' }"
              @keyup.enter="secret.trim() && emit('save', secret.trim())"
            />
            <Button
              :label="shortcut.hasSecret ? 'Replace' : 'Turn on'" icon="pi pi-check"
              :disabled="!connected || !secret.trim() || busy" @click="emit('save', secret.trim())"
            />
          </div>
        </li>
        <li>
          Try it: hover a message in Slack → ⋯ → <em>Create ticket</em> (under <em>More message
          shortcuts</em> the first time). If Slack says it didn't work, check the signing secret.
          For a reply in a private channel, <code>/invite</code> the bot there.
        </li>
      </ol>
    </template>
  </div>
</template>

<style scoped>
.shortcut {
  border-top: 1px solid var(--p-content-border-color);
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  margin-top: 0.4rem;
  padding-top: 0.8rem;
}
h4 {
  font-size: 0.95rem;
  margin: 0;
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
.steps {
  display: flex;
  flex-direction: column;
  font-size: 0.9rem;
  gap: 0.6rem;
  line-height: 1.5;
  list-style: decimal;
  margin: 0;
  padding-left: 1.3rem;
}
.steps ul {
  list-style: disc;
  margin: 0;
  padding-left: 1.2rem;
}
.steps a {
  color: var(--p-primary-color);
}
code {
  overflow-wrap: anywhere;
}
.manifest {
  margin: 0.4rem 0;
  position: relative;
}
.manifest pre {
  background: var(--p-content-hover-background);
  border-radius: var(--p-content-border-radius);
  font-size: 0.75rem;
  margin: 0;
  max-height: 12rem;
  overflow: auto;
  padding: 0.75rem;
}
.manifest .copy {
  position: absolute;
  right: 0.9rem;
  top: 0.5rem;
}
.add {
  display: flex;
  gap: 0.5rem;
  margin-top: 0.4rem;
}
.add > :deep(.p-button) {
  flex-shrink: 0;
  white-space: nowrap;
}
</style>

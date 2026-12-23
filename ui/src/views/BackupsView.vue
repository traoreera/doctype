<script setup lang="ts">
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Password from 'primevue/password'
import Select from 'primevue/select'
import { computed, onMounted, ref } from 'vue'
import { jobOver } from '@/composables/useJob'
import { describeError, UserMessage, useNotify } from '@/composables/useNotify'
import { t } from '@/i18n'
import { ApiError, type InstanceBackup } from '@/lib/api'
import { formatBytes, formatTimestamp } from '@/lib/format'
import { useHost } from '@/lib/host'
import { useServices } from '@/lib/services'
import type { DocRecord, DocTypeMeta, Job } from '@/lib/types'
import { useMeta } from '@/stores/meta'
import { useSession } from '@/stores/session'

/**
 * L'écran « Sauvegardes » (process/sauvegarde.md, P4) : les points de sauvegarde de l'organisation, leur téléchargement, une
 * sauvegarde ponctuelle ou par politique, la purge et la restauration d'une archive. Le serveur juge TOUT (droits, archive
 * lisible, organisation vierge pour restaurer) : l'écran ne fait que demander, et affiche sa raison quand il refuse.
 */
const { api } = useServices()
const host = useHost()
const notify = useNotify()
const meta = useMeta()
const session = useSession()

const items = ref<DocRecord[] | null>(null)
const policies = ref<DocRecord[]>([])
const rights = ref<DocTypeMeta['rights'] | null>(null)
const failure = ref<string | null>(null)
const busy = ref(false)

const canRun = computed(() => rights.value?.create !== undefined && rights.value.create !== 'none')
const canPurge = computed(() => rights.value?.delete !== undefined && rights.value.delete !== 'none')
const canRestore = computed(() => rights.value?.write !== undefined && rights.value.write !== 'none')

const text = (doc: DocRecord, field: string): string => {
  const value = doc.data[field]
  return value === null || value === undefined ? '' : String(value)
}

const succeeded = (doc: DocRecord): boolean => text(doc, 'status') === 'Succès'

async function load(): Promise<void> {
  busy.value = true
  try {
    const [list, definition, policyList] = await Promise.all([
      api.list('Backup', { order_by: 'created_at', order: 'desc', limit: 50 }),
      meta.get('Backup'),
      api.list('Backup Policy', { order_by: 'name', limit: 100 }),
    ])
    items.value = list.items
    rights.value = definition.rights
    policies.value = policyList.items
    failure.value = null
  } catch (e) {
    failure.value = describeError(e)
  } finally {
    busy.value = false
  }
}

// ── Sauvegarder maintenant ──────────────────────────────────
const runOpen = ref(false)
const policy = ref<string>('')
const passphrase = ref('')
const running = ref(false)
const runFailure = ref<string | null>(null)
// Ce que la TÂCHE dit d'elle-même pendant qu'elle travaille (`job.message`), jamais un avancement inventé par l'écran.
const runProgress = ref<string>('')
const policyOptions = computed(() => [
  { label: t.backups.noPolicy, value: '' },
  ...policies.value.map((p) => ({ label: text(p, 'policy_name') || p.name, value: p.name })),
])

function openRun(): void {
  policy.value = ''
  passphrase.value = ''
  runFailure.value = null
  runOpen.value = true
}

async function startRun(): Promise<void> {
  if (!policy.value && passphrase.value.length < 8) {
    runFailure.value = t.backups.passphraseRequired
    return
  }
  running.value = true
  runFailure.value = null
  try {
    // Une archive dure des secondes : le serveur DÉPOSE une tâche et rend son état. On la suit jusqu'au bout.
    const started = await api.runBackup({ policy: policy.value || null, passphrase: passphrase.value || null })
    if (started.created === false) notify.info(t.backups.alreadyRunning)
    runOpen.value = false
    const finished = await follow(started.id)
    if (finished?.status === 'failed') notify.error(new UserMessage(finished.message || t.backups.failed))
    else notify.success(t.backups.doneJob)
    await load()
  } catch (e) {
    runFailure.value = describeError(e)
  } finally {
    running.value = false
  }
}

/** Suit une tâche jusqu'à `done` ou `failed`. On interroge le serveur : rien n'est deviné de l'avancement. */
async function follow(id: string): Promise<Job | null> {
  for (;;) {
    const job = await api.job(id)
    if (jobOver(job)) return job
    runProgress.value = job.message || t.backups.running
    await new Promise((done) => setTimeout(done, 2000))
  }
}

async function download(doc: DocRecord): Promise<void> {
  if (!succeeded(doc)) {
    notify.warn(t.backups.emptyArchive)
    return
  }
  try {
    const archive = await api.backupArchive(doc.name)
    const outcome = await host.saveBytes(archive.filename, archive.bytes, 'application/octet-stream')
    if (outcome === 'saved') notify.success(t.backups.downloaded)
  } catch (e) {
    notify.error(e)
  }
}

// ── Supprimer ───────────────────────────────────────────────
const purgeOpen = ref(false)
const purging = ref<DocRecord | null>(null)

function askPurge(doc: DocRecord): void {
  purging.value = doc
  purgeOpen.value = true
}

async function confirmPurge(): Promise<void> {
  if (!purging.value) return
  try {
    await api.purgeBackup(purging.value.name)
    notify.success(t.backups.purged)
    purgeOpen.value = false
    await load()
  } catch (e) {
    notify.error(e)
  }
}

// ── Restaurer ──────────────────────────────────────────────
const restoreOpen = ref(false)
const archiveName = ref<string | null>(null)
const restorePassphrase = ref('')
const restoreFile = ref<File | null>(null)
const restoreConfirmed = ref(false)
const restoring = ref(false)
const restoreFailure = ref<string | null>(null)
// L'archive d'une AUTRE organisation : refusée par le serveur, puis reprise seulement si on confirme. La raison vient de LUI.
const foreignRefusal = ref<string | null>(null)
const allowForeign = ref(false)

function openRestore(): void {
  restoreFile.value = null
  archiveName.value = null
  restorePassphrase.value = ''
  restoreConfirmed.value = false
  restoreFailure.value = null
  foreignRefusal.value = null
  allowForeign.value = false
  restoreOpen.value = true
}

function pickArchive(e: Event): void {
  restoreFile.value = (e.target as HTMLInputElement).files?.[0] ?? null
  archiveName.value = restoreFile.value?.name ?? null
  restoreFailure.value = null
  // Un autre fichier : la confirmation précédente ne le concerne pas.
  foreignRefusal.value = null
  allowForeign.value = false
}

/** Le contenu part en base64 (l'IPC et l'API portent du JSON) ; découpé pour ne pas étaler un fichier de 100 Mo d'un coup. */
function toBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  return btoa(binary)
}

async function restore(): Promise<void> {
  if (!restoreFile.value) {
    restoreFailure.value = t.backups.chooseFile
    return
  }
  if (restorePassphrase.value.length < 8) {
    restoreFailure.value = t.backups.passphraseRequired
    return
  }
  restoring.value = true
  restoreFailure.value = null
  try {
    const content = toBase64(await restoreFile.value.arrayBuffer())
    // `allowForeign` n'est envoyé qu'APRÈS un refus explicite du serveur : on ne propose jamais de reprendre l'archive d'une
    // autre organisation par défaut, et le message du serveur nomme laquelle.
    const report = await api.restoreBackup({ content, passphrase: restorePassphrase.value, allow_foreign: allowForeign.value })
    restoreOpen.value = false
    notify.success([t.backups.restored(report.documents, report.files), t.backups.leftOut(report.left_out?.api_keys ?? 0, report.left_out?.jobs ?? 0)].filter(Boolean).join(' '))
    await meta.loadSummaries(true)
    await load()
  } catch (e) {
    // L'archive vient d'une autre organisation : le serveur l'a refusée. On montre SA raison et on offre de confirmer.
    if (e instanceof ApiError && e.code === 'backup_foreign_tenant') foreignRefusal.value = e.message
    restoreFailure.value = describeError(e)
  } finally {
    restoring.value = false
  }
}

// ── L'instance entière, chaque nuit (administrateur de la plateforme) ──
const instance = ref<InstanceBackup | null>(null)
const instanceKnown = ref(false)

async function loadInstance(): Promise<void> {
  await session.loadPermissions()
  if (!session.platformAdmin) return
  try {
    instance.value = await api.instanceBackup()
    instanceKnown.value = true
  } catch {
    // Un moteur sans cette route, ou un droit retiré : rien à montrer.
  }
}

onMounted(() => {
  void load()
  void loadInstance()
})
</script>

<template>
  <div class="desk-page">
    <div class="desk-page-head">
      <h1>{{ t.backups.title }}</h1>
      <div class="backups-actions">
        <Button :label="t.backups.refresh" icon="pi pi-refresh" size="small" severity="secondary" :loading="busy" data-testid="backups-refresh" @click="load" />
        <Button v-if="canRestore" :label="t.backups.restore" icon="pi pi-upload" size="small" severity="secondary" data-testid="backups-restore" @click="openRestore" />
        <Button v-if="canRun" :label="t.backups.run" icon="pi pi-cloud-upload" size="small" data-testid="backups-run" @click="openRun" />
      </div>
    </div>
    <section v-if="instanceKnown" class="desk-card backups-instance" data-testid="instance-backup">
      <h2>{{ t.backups.instance.title }}</h2>
      <Message v-if="!instance" severity="warn" size="small" data-testid="instance-backup-off">{{ t.backups.instance.off }}</Message>
      <template v-else>
        <Message v-if="instance.failure" severity="error" size="small" data-testid="instance-backup-failure">{{ t.backups.instance.failed(formatTimestamp(instance.failure.date), instance.failure.error) }}</Message>
        <p data-testid="instance-backup-last">
          {{ instance.last ? t.backups.instance.last(formatTimestamp(instance.last.date), formatBytes(instance.last.size)) : t.backups.instance.none }}
          {{ t.backups.instance.next(formatTimestamp(instance.next), instance.keep) }}
        </p>
        <Message v-if="instance.copy && !instance.copy.ok" severity="error" size="small" data-testid="instance-backup-copy-failure">{{ t.backups.instance.copyFailed(instance.copy.error ?? '') }}</Message>
        <p v-else-if="instance.copy" class="desk-muted">{{ t.backups.instance.copied(instance.copy.to) }}</p>
        <Message v-else severity="warn" size="small" data-testid="instance-backup-same-disk">{{ t.backups.instance.sameDisk }}</Message>
        <Message v-if="instance.alert?.unavailable" severity="warn" size="small" data-testid="instance-backup-alert-unavailable">{{ t.backups.instance.alertUnavailable(instance.alert.to.join(', '), instance.alert.unavailable) }}</Message>
        <p v-else-if="instance.alert" class="desk-muted" data-testid="instance-backup-alert">{{ t.backups.instance.alertTo(instance.alert.to.join(', ')) }}</p>
        <p v-else class="desk-muted" data-testid="instance-backup-no-alert">{{ t.backups.instance.noAlert }}</p>
        <p class="desk-muted">{{ t.backups.instance.folder(instance.folder) }}</p>
      </template>
    </section>
    <p class="desk-muted">{{ t.backups.intro }}</p>
    <p v-if="failure" class="desk-muted" data-testid="backups-failed">{{ failure }}</p>
    <p v-else-if="items && !items.length" class="desk-muted" data-testid="backups-empty">{{ t.backups.empty }}</p>
    <ul v-else-if="items" class="desk-card backups-list" data-testid="backups-list">
      <li v-for="doc in items" :key="doc.name" :data-testid="`backup-${doc.name}`">
        <span class="backups-name">{{ text(doc, 'created_at') ? formatTimestamp(text(doc, 'created_at')) : doc.name }}</span>
        <span class="status-pill" :class="succeeded(doc) ? 'ok' : 'cancelled'" :data-testid="`backup-status-${doc.name}`">
          {{ succeeded(doc) ? t.backups.status.success : t.backups.status.failure }}
        </span>
        <span v-if="text(doc, 'policy')" class="desk-muted">{{ text(doc, 'policy') }}</span>
        <span v-if="succeeded(doc)" class="desk-muted">{{ formatBytes(Number(doc.data.size_bytes ?? 0)) }}</span>
        <span v-if="text(doc, 'error')" class="backups-error" :data-testid="`backup-error-${doc.name}`">{{ text(doc, 'error') }}</span>
        <span class="backups-spacer" />
        <Button v-if="succeeded(doc)" :label="t.backups.download" icon="pi pi-download" size="small" text :data-testid="`backup-download-${doc.name}`" @click="download(doc)" />
        <Button v-if="canPurge" :label="t.backups.purge" icon="pi pi-trash" size="small" text severity="danger" :data-testid="`backup-purge-${doc.name}`" @click="askPurge(doc)" />
      </li>
    </ul>

    <Dialog v-model:visible="runOpen" modal :header="t.backups.runTitle" :style="{ width: '32rem', maxWidth: '95vw' }" data-testid="backup-run-dialog">
      <div class="backups-form">
        <p class="desk-muted">{{ t.backups.runIntro }}</p>
        <label for="backup-policy">{{ t.backups.policy }}</label>
        <Select id="backup-policy" v-model="policy" :options="policyOptions" option-label="label" option-value="value" :aria-label="t.backups.policy" data-testid="backup-policy" />
        <label for="backup-passphrase">{{ t.backups.passphrase }}</label>
        <Password v-model="passphrase" input-id="backup-passphrase" :feedback="false" toggle-mask :placeholder="policy ? t.backups.policyUsesSecret : ''" data-testid="backup-passphrase" />
        <small class="desk-muted">{{ t.backups.passphraseHint }}</small>
        <Message v-if="runFailure" severity="error" size="small" data-testid="backup-run-failure">{{ runFailure }}</Message>
        <p v-if="running && runProgress" class="desk-muted" data-testid="backup-run-progress">{{ runProgress }}</p>
      </div>
      <template #footer>
        <Button :label="t.backups.cancel" severity="secondary" text @click="runOpen = false" />
        <Button :label="running ? t.backups.running : t.backups.start" :loading="running" data-testid="backup-start" @click="startRun" />
      </template>
    </Dialog>

    <Dialog v-model:visible="purgeOpen" modal :header="t.backups.purgeTitle" :style="{ width: '30rem', maxWidth: '95vw' }" data-testid="backup-purge-dialog">
      <p>{{ t.backups.purgeIntro }}</p>
      <template #footer>
        <Button :label="t.backups.cancel" severity="secondary" text @click="purgeOpen = false" />
        <Button :label="t.backups.purgeConfirm" severity="danger" data-testid="backup-purge-confirm" @click="confirmPurge" />
      </template>
    </Dialog>

    <Dialog v-model:visible="restoreOpen" modal :header="t.backups.restoreTitle" :style="{ width: '34rem', maxWidth: '95vw' }" data-testid="backup-restore-dialog">
      <div class="backups-form">
        <Message severity="warn" size="small">{{ t.backups.restoreIntro }}</Message>
        <label class="backups-file">
          <span>{{ t.backups.chooseFile }}</span>
          <input type="file" accept=".xdtbk,application/octet-stream" data-testid="backup-file" @change="pickArchive" />
        </label>
        <p v-if="archiveName" class="desk-muted" data-testid="backup-file-name">{{ archiveName }}</p>
        <label for="backup-restore-passphrase">{{ t.backups.restorePassphrase }}</label>
        <Password v-model="restorePassphrase" input-id="backup-restore-passphrase" :feedback="false" toggle-mask data-testid="backup-restore-passphrase" />
        <div class="backups-confirm">
          <Checkbox v-model="restoreConfirmed" input-id="backup-restore-confirm" binary data-testid="backup-restore-confirm" />
          <label for="backup-restore-confirm">{{ t.backups.restoreConfirm }}</label>
        </div>
        <Message v-if="restoreFailure" severity="error" size="small" data-testid="backup-restore-failure">{{ restoreFailure }}</Message>
        <!-- Le serveur a refusé une archive d'une AUTRE organisation : sa raison la nomme, et la reprise se confirme à part. -->
        <div v-if="foreignRefusal" class="backups-confirm" data-testid="backup-foreign">
          <Checkbox v-model="allowForeign" input-id="backup-allow-foreign" binary data-testid="backup-allow-foreign" />
          <label for="backup-allow-foreign">{{ t.backups.allowForeign }}</label>
        </div>
      </div>
      <template #footer>
        <Button :label="t.backups.cancel" severity="secondary" text @click="restoreOpen = false" />
        <Button :label="restoring ? t.backups.restoring : t.backups.restoreRun" severity="danger" :disabled="!restoreConfirmed || !restoreFile" :loading="restoring" data-testid="backup-restore-start" @click="restore" />
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.backups-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

/* Un chemin du serveur est long et sans espace : il se coupe au lieu d'élargir la page. */
.backups-instance {
  display: grid;
  gap: 0.6rem;
  margin-bottom: 1rem;
  padding: 1rem;
  overflow-wrap: anywhere;
}

.backups-instance h2,
.backups-instance p {
  margin: 0;
}

.backups-list {
  list-style: none;
  margin: 0;
  padding: 0.5rem 1rem;
  display: grid;
}

.backups-list li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
  padding: 0.6rem 0;
  border-bottom: 1px solid var(--p-content-border-color);
}

.backups-list li:last-child {
  border-bottom: none;
}

.backups-name {
  font-weight: 500;
}

.backups-error {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--p-red-600);
}

.backups-spacer {
  margin-left: auto;
}

.backups-form {
  display: grid;
  gap: 0.5rem;
}

.backups-form label {
  font-size: 0.9rem;
}

.backups-file {
  display: grid;
  gap: 0.35rem;
}

.backups-confirm {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.backups-confirm label {
  font-size: 0.9rem;
}
</style>

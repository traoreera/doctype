<script setup lang="ts">
import { t } from '@/i18n'
import { statusLabel, statusTone } from '@/lib/docstatus'
import { stateLabel } from '@/lib/format'
import type { DocRecord, DocTypeMeta } from '@/lib/types'

/** La pastille d'état de l'en-tête : UNE seule, la plus utile à l'utilisateur à cet instant. */
defineProps<{
  meta: DocTypeMeta
  record: DocRecord | null
  /** Rien n'est encore enregistré, ou la saisie diffère de ce qui l'est. */
  unsaved: boolean
  flowState: string | null
  submittable: boolean
  writable: boolean
}>()
</script>

<template>
  <span v-if="unsaved" class="status-pill warn" data-testid="status">{{ t.form.notSaved }}</span>
  <!-- Avec un workflow, l'état métier dit plus que « Brouillon / Soumis » : c'est lui qu'on montre, avec la teinte de
       l'état de document qu'il porte (gris en cours, vert soumis, rouge annulé). -->
  <span v-else-if="flowState && record" :class="['status-pill', statusTone(record.docstatus)]" data-testid="status" :data-docstatus="record.docstatus" :data-state="flowState">
    {{ stateLabel(meta, flowState) }}
  </span>
  <span v-else-if="submittable && record" :class="['status-pill', statusTone(record.docstatus)]" data-testid="status" :data-docstatus="record.docstatus">
    {{ statusLabel(record.docstatus) }}
  </span>
  <span v-else-if="!writable" class="status-pill" data-testid="status">{{ t.rights.readOnlyBadge }}</span>
  <span v-else class="status-pill ok" data-testid="status">{{ t.form.saved }}</span>
</template>

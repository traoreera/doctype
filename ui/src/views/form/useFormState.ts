import { computed, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { provideUnfinishedInputs } from '@/composables/useUnfinishedInput'
import { useVisit } from '@/composables/useVisit'
import { isDirty, recordValues, startValues, type Values } from '@/lib/form'
import type { DocRecord, DocTypeMeta } from '@/lib/types'
import { useRecents } from '@/stores/recents'
import { useFetchPreview } from './useFetchPreview'

/** Ce que la fiche reçoit de sa route (ou de la page Paramètres, `embedded`). */
export interface FormProps {
  readonly doctype: string
  readonly name: string | null
  readonly embedded?: boolean
}

/**
 * L'état d'UNE fiche : le document, la saisie, ce qui s'affiche autour. Les autres composables de ce dossier le reçoivent en entier et
 * n'en gardent aucune copie ; `init` est la seule porte par laquelle un document (lu, enregistré, soumis, copié) arrive à l'écran.
 */
export function useFormState(props: FormProps) {
  const router = useRouter()
  const route = useRoute()
  const recents = useRecents()
  const previewFetch = useFetchPreview()

  const meta = shallowRef<DocTypeMeta | null>(null)
  const record = shallowRef<DocRecord | null>(null)
  const values = ref<Values>({})
  /** Valeurs de la dernière version enregistrée : c'est sur elles que le serveur évalue `read_only_depends_on`. */
  const saved = ref<Values | null>(null)
  const loading = ref(true)
  const saving = ref(false)
  /** L'utilisateur part pendant un envoi, et sa navigation en attend la réponse (`useLeaveGuard`). */
  const departing = ref(false)
  const loadError = ref<{ title: string; detail: string } | null>(null)
  const banner = ref<string | null>(null)
  /** Quelqu'un d'autre a enregistré ce document pendant que j'y tapais (temps réel) : je garde ma saisie et je choisis de relire. */
  const changedElsewhere = ref(false)
  const errors = ref<Record<string, string>>({})
  /** Par champ, une saisie commencée que `values` ne dit pas encore : on n'enregistre pas tant qu'il en reste. */
  const { messages: unfinished, loads } = provideUnfinishedInputs()
  // Finie ou abandonnée sans que la valeur du champ ait bougé : son erreur n'a plus lieu d'être.
  watch(unfinished, (now, before) => {
    const done = Object.keys(before).filter((k) => !now[k] && errors.value[k] === before[k])
    if (done.length) errors.value = Object.fromEntries(Object.entries(errors.value).filter(([k]) => !done.includes(k)))
  })
  const collapsed = ref<Record<number, boolean>>({})
  /** L'onglet choisi par l'utilisateur (`null` : le premier). */
  const pickedTab = ref<string | null>(null)
  /** `naming: prompt` : le nom que l'utilisateur donne au document qu'il crée. */
  const newName = ref('')
  /** « Dupliquer » : le document dont ce brouillon est la copie (affiché en tête, le temps de la vérification). */
  const copiedFrom = ref<string | null>(null)
  /** « Créer depuis » : le document source dont le serveur a tiré ce brouillon. */
  const mappedFrom = ref<{ doctype: string; name: string } | null>(null)

  const isNew = computed(() => props.name === null)
  const original = computed<Values>(() => saved.value ?? (meta.value ? startValues(meta.value, route.query) : {}))
  /** Un nouveau document n'est « modifié » qu'une fois qu'on a touché à quelque chose. */
  const touched = computed(() => !!meta.value && (isDirty(meta.value, values.value, original.value) || Object.keys(unfinished.value).length > 0))

  /**
   * `keepTab` : le document affiché revient du serveur (enregistrement, soumission, relecture) ; l'onglet ouvert reste celui de l'utilisateur.
   * Sans lui (un autre document, un formulaire neuf, une copie), la fiche s'ouvre sur son premier onglet. Dit par l'appelant, jamais deviné :
   * quitter un formulaire neuf pour un document existant ressemble trait pour trait à l'enregistrement de ce formulaire.
   */
  function init(m: DocTypeMeta, rec: DocRecord | null, copy?: Values, keepTab = false): void {
    if (!keepTab) pickedTab.value = null
    if (m.single && !props.embedded) {
      // Un réglage vit dans la page Paramètres, avec tous les autres : on n'a pas deux endroits où le trouver.
      void router.replace(m.settings_group ? { name: 'settings' } : { name: 'settings', params: { doctype: m.name } })
    }
    meta.value = m
    record.value = rec
    const base = rec ? recordValues(m, rec) : startValues(m, route.query)
    values.value = { ...base, ...(copy ?? {}) }
    saved.value = rec ? { ...base } : null
    newName.value = ''
    // D'où vient le brouillon : seul le chargement le sait, et il le dit après `init`. Un document enregistré, ou le suivant, n'en vient plus.
    copiedFrom.value = null
    mappedFrom.value = null
    // Une copie : les champs lus d'un lien ne sont pas recopiés (le serveur les relira), mais on les MONTRE tout de suite, comme quand on choisit le lien.
    if (copy) {
      for (const f of m.fields) {
        const v = copy[f.fieldname]
        if (f.fieldtype === 'Link' && typeof v === 'string' && v) void previewFetch(m.fields, f.fieldname, v, (fn, x) => (values.value = { ...values.value, [fn]: x }), () => values.value[f.fieldname] === v)
      }
    }
    if (rec) {
      // L'accueil se souvient de ce qu'on a ouvert (le titre que l'utilisateur reconnaît, pas l'identifiant).
      const tf = m.title_field
      const title = tf && typeof rec.data[tf] === 'string' ? (rec.data[tf] as string) : ''
      if (!props.embedded) recents.touch(m.name, rec.name, title)
    }
    unfinished.value = {}
    loads.value++
    errors.value = {}
    banner.value = null
    changedElsewhere.value = false
    collapsed.value = Object.fromEntries(m.layout.map((s, i) => [i, s.collapsible && s.collapsed]))
  }

  const visit = useVisit()
  /**
   * La page d'où part un envoi, figée AVANT d'attendre : si l'utilisateur change de page pendant ce temps (même pour revenir ensuite au même
   * document), `here()` devient faux et la réponse n'a plus rien à faire ici.
   */
  function anchor() {
    return { target: { doctype: props.doctype, name: props.name }, here: visit.anchor() }
  }

  /** Le nom que la route va prendre pour le document qu'on vient de créer (`follow`). */
  let following: string | null = null
  /** Le document créé a reçu son nom : l'adresse le suit, et c'est la MÊME visite (on n'a pas changé de document, il est déjà à l'écran). */
  async function follow(name: string): Promise<void> {
    following = name
    await router.replace({ name: 'form', params: { doctype: props.doctype, name } })
  }
  /** La route a changé : une nouvelle visite commence, sauf si elle ne fait que suivre le document créé (rend alors faux : rien à relire). */
  function arrive(): boolean {
    const same = following !== null && props.name === following && record.value?.name === following && meta.value?.name === props.doctype
    following = null
    if (same) return false
    visit.restart()
    saving.value = false // un envoi encore en vol appartient à la visite qu'on quitte, pas à celle-ci
    return true
  }

  return {
    props, meta, record, values, saved, loading, saving, loadError, banner, changedElsewhere, errors, unfinished, collapsed, pickedTab, newName, copiedFrom, mappedFrom,
    isNew, original, touched, departing, init, anchor, follow, arrive,
  }
}

export type FormState = ReturnType<typeof useFormState>
/** D'où part un envoi (`anchor`). */
export type Anchor = ReturnType<FormState['anchor']>

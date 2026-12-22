import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'

/** Une liste qui se lit sur un téléphone : sous 700 px, des cartes au lieu d'un tableau. Suit la fenêtre quand elle change. */
export function useCompact(): Ref<boolean> {
  const compact = ref(typeof matchMedia === 'function' && matchMedia('(max-width: 700px)').matches)
  let query: MediaQueryList | null = null
  const onChange = (e: MediaQueryListEvent) => (compact.value = e.matches)
  onMounted(() => {
    if (typeof matchMedia === 'function') {
      query = matchMedia('(max-width: 700px)')
      compact.value = query.matches
      query.addEventListener('change', onChange)
    }
  })
  onBeforeUnmount(() => query?.removeEventListener('change', onChange))
  return compact
}

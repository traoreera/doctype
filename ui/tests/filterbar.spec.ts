import { mount } from '@vue/test-utils'
import PrimeVue from 'primevue/config'
import InputNumber from 'primevue/inputnumber'
import Select from 'primevue/select'
import { afterEach, describe, expect, it } from 'vitest'
import FilterBar from '@/components/FilterBar.vue'
import { rowsFromFilters, type FilterRow } from '@/lib/filters'
import { CUSTOMER } from './fixtures'

let w: ReturnType<typeof mount> | undefined
afterEach(() => w?.unmount())

function open(rows: FilterRow[]) {
  w = mount(FilterBar, { props: { fields: CUSTOMER.fields, rows }, global: { plugins: [PrimeVue] }, attachTo: document.body })
  return w
}
const last = () => (w!.emitted('update:rows')!.at(-1) as [FilterRow[]])[0][0]!

describe('barre de filtres : « compris entre »', () => {
  it('passer à « compris entre » garde la valeur saisie comme première borne', () => {
    open([{ id: 1, field: 'credit_limit', op: '>=', value: 5 }]).findAllComponents(Select)[1]!.vm.$emit('update:modelValue', 'between')
    expect(last()).toMatchObject({ op: 'between', value: [5, null] })
  })

  it('en sortir efface les bornes', () => {
    open([{ id: 1, field: 'credit_limit', op: 'between', value: [5, 9] }]).findAllComponents(Select)[1]!.vm.$emit('update:modelValue', '=')
    expect(last()).toMatchObject({ op: '=', value: null })
  })

  it('deux saisies nommées, chacune ne change que sa borne', () => {
    const { rows } = rowsFromFilters({ credit_limit: ['between', [5, 9]] }, CUSTOMER.fields, () => 1) // telle que l'URL ou une vue la rend
    const inputs = open(rows).findAllComponents(InputNumber)
    expect(inputs.map((i) => i.props('modelValue'))).toEqual([5, 9])
    expect(w!.findAll('input[aria-label]').map((i) => i.attributes('aria-label'))).toEqual(expect.arrayContaining(['De', 'À']))
    inputs[1]!.vm.$emit('update:modelValue', 12)
    expect(last().value).toEqual([5, 12])
  })
})

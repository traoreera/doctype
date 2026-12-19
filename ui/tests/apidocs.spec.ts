import { describe, expect, it } from 'vitest'
import { endpoints } from '@/lib/apidocs'
import type { DocTypeMeta } from '@/lib/types'
import { CUSTOMER } from './fixtures'

describe('documentation REST générée', () => {
  it('associe import et impression à leurs grants dédiés', () => {
    const meta: DocTypeMeta = {
      ...CUSTOMER,
      rights: { ...CUSTOMER.rights, import: 'all', print: 'all' },
    }
    const docs = endpoints(meta, '/app/xcore-doctype')
    expect(docs.find((entry) => entry.id === 'import')).toMatchObject({ method: 'POST', needs: 'import', right: 'all', path: '/import/Customer' })
    expect(docs.find((entry) => entry.id === 'print')).toMatchObject({ method: 'GET', needs: 'print', right: 'all', path: '/print/Customer/{name}' })
  })

  it('retire les opérations fermées du compte courant', () => {
    const meta: DocTypeMeta = {
      ...CUSTOMER,
      rights: { ...CUSTOMER.rights, import: 'none', print: 'none' },
    }
    expect(endpoints(meta, '/api').map((entry) => entry.id)).not.toContain('import')
    expect(endpoints(meta, '/api').map((entry) => entry.id)).not.toContain('print')
  })
})
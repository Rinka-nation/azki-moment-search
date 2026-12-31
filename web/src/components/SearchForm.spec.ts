import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import { emptyParams } from '@/composables/useSearchState'

import SearchForm from './SearchForm.vue'

describe('SearchForm', () => {
  it('closes the options panel on submit and constrains date inputs', async () => {
    const params = emptyParams()
    params.q = '開拓者'
    params.from = '2026-01-01'
    params.to = '2026-12-01'
    const w = mount(SearchForm, {
      props: { modelValue: params, counts: null, capped: [] },
    })
    const optBtn = w.findAll('button.tool').find((b) => b.text().includes('条件'))!
    await optBtn.trigger('click')
    expect(w.find('.options').exists()).toBe(true)
    const dates = w.findAll('input[type="date"]')
    expect(dates[0]!.attributes('max')).toBe('2026-12-01')
    expect(dates[1]!.attributes('min')).toBe('2026-01-01')

    await w.get('form.search').trigger('submit')
    expect(w.find('.options').exists()).toBe(false)
    expect(w.emitted('search')).toHaveLength(1)
    w.unmount()
  })

  it('clears the query and resets options', async () => {
    const params = emptyParams()
    params.q = '開拓者'
    params.title = 'GeoGuessr'
    const w = mount(SearchForm, {
      props: { modelValue: params, counts: null, capped: [] },
      attachTo: document.body,
    })
    await w.get('button.clear').trigger('click')
    expect(params.q).toBe('')
    expect(document.activeElement).toBe(w.get('#q').element)

    const optBtn = w.findAll('button.tool').find((b) => b.text().includes('条件'))!
    await optBtn.trigger('click')
    await w.findAll('button.link').find((b) => b.text() === '条件をリセット')!.trigger('click')
    expect(params.title).toBe('')
    expect(w.emitted('search')).toHaveLength(1)
    w.unmount()
  })

  it('auto-aligns dates when from becomes later than to', async () => {
    const params = emptyParams()
    params.from = '2026-05-01'
    params.to = '2026-06-01'
    const w = mount(SearchForm, {
      props: { modelValue: params, counts: null, capped: [] },
    })
    const optBtn = w.findAll('button.tool').find((b) => b.text().includes('条件'))!
    await optBtn.trigger('click')
    const dates = w.findAll('input[type="date"]')
    await dates[0]!.setValue('2026-07-01')
    await dates[0]!.trigger('change')
    expect(params.to).toBe('2026-07-01')
    await dates[1]!.setValue('2026-04-01')
    await dates[1]!.trigger('change')
    expect(params.from).toBe('2026-04-01')
    w.unmount()
  })
})

import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'

import WordChips from './WordChips.vue'

const makeWords = (n: number) => Array.from({ length: n }, (_, i) => ({ word: `語${i + 1}`, count: 100 - i }))

describe('WordChips', () => {
  it('shows all chips without a toggle button when few words exist', async () => {
    const w = mount(WordChips, { props: { words: makeWords(5), active: '' } })
    await nextTick()
    expect(w.findAll('button[data-chip]')).toHaveLength(5)
    expect(w.find('button.toggle').exists()).toBe(false)
  })

  it('collapses long lists and expands/collapses on toggle click', async () => {
    const w = mount(WordChips, { props: { words: makeWords(25), active: '' } })
    await nextTick()
    await nextTick()
    const toggle = w.find('button.toggle')
    expect(toggle.exists()).toBe(true)
    expect(toggle.text()).toContain('さらに表示')
    expect(w.findAll('button[data-chip]').length).toBeLessThan(25)

    await toggle.trigger('click')
    expect(w.findAll('button[data-chip]')).toHaveLength(25)
    expect(w.find('button.toggle').text()).toBe('折りたたむ')

    await w.find('button.toggle').trigger('click')
    expect(w.findAll('button[data-chip]').length).toBeLessThan(25)
  })

  it('auto-expands when the active word is past the collapsed cutoff', async () => {
    const w = mount(WordChips, { props: { words: makeWords(25), active: '語22' } })
    await nextTick()
    await nextTick()
    expect(w.findAll('button[data-chip]')).toHaveLength(25)
    expect(w.find('button.active').text()).toContain('語22')
  })
})

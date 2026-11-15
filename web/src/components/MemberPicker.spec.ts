import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Member, MemberGroup } from '@/api'
import { emojiCount, nickParts } from '@/memberCell'

// 「ホロメンから探す」は期生ごとに 1 行ずつ並べ、スマホでも 1 行に収める（2026-11-15 霧島リンカさん）
let data: { members: Member[]; groups: MemberGroup[] }
vi.mock('@/api', async (orig) => ({
  ...(await orig<typeof import('@/api')>()),
  membersApi: vi.fn(async () => data),
}))

const m = (name: string, nickname: string, mark = ''): Member => ({ name, mark, nickname, count: 0 })

async function picker() {
  const { default: MemberPicker } = await import('./MemberPicker.vue')
  const w = mount(MemberPicker)
  await flushPromises()
  return w
}

afterEach(() => vi.resetModules())

describe('member picker', () => {
  it('lays out one row per generation in the given order', async () => {
    data = {
      members: [
        m('白上フブキ', 'フブさん', '🌽'),
        m('夏色まつり', 'まつりちゃん', '🏮'),
        m('大神ミオ', 'ミオちゃん', '🌲'),
        m('ときのそら', 'そらちゃん', '🐻💿'),
      ],
      groups: [
        { name: '0期生', members: ['ときのそら'] },
        { name: '1期生', members: ['白上フブキ', '夏色まつり'] },
        { name: 'ゲーマーズ', members: ['白上フブキ', '大神ミオ'] },
      ],
    }
    const w = await picker()
    const groups = w.findAll('.group')
    expect(groups.map((g) => g.get('.label').text())).toEqual(['0期生', '1期生', 'ゲーマーズ'])
    // 白上フブキは 1期生とゲーマーズの両方に出る
    expect(groups[2].findAll('.cell').map((b) => b.get('.nick').text())).toEqual(['フブさん', 'ミオちゃん'])
    // 列の数はいちばん人数の多い期生に揃える
    expect(w.get('.groups').attributes('style')).toContain('--cols: 2')
    // 呼び名は語尾の前でだけ改行できる。推しマークの絵文字の数と、語幹・語尾の長い方の文字数で大きさを決める
    const sora = groups[0].get('.cell')
    const parts = [...sora.get('.nick').element.childNodes].map((n) => (n.nodeName === 'WBR' ? '|' : n.textContent))
    expect(parts.join('')).toBe('そら|ちゃん')
    expect(sora.attributes('style')).toContain('--n: 2')
    expect(sora.attributes('style')).toContain('--len: 3')
    w.unmount()
  })

  it('searches with the pressed member', async () => {
    data = { members: [m('Gigi Murin', 'ジジちゃん', '👧')], groups: [{ name: 'Justice', members: ['Gigi Murin'] }] }
    const w = await picker()
    await w.get('.cell').trigger('click')
    expect(w.emitted('pick')).toEqual([[data.members[0]]])
    w.unmount()
  })

  it('puts everyone in one block of six columns for an older build', async () => {
    // 2026-11-15 より前の build は期生の並びを返さない
    data = { members: Array.from({ length: 8 }, (_, i) => m(`m${i}`, `n${i}`)), groups: [] }
    const w = await picker()
    expect(w.findAll('.group')).toHaveLength(1)
    expect(w.find('.label').exists()).toBe(false)
    expect(w.findAll('.cell')).toHaveLength(8)
    expect(w.get('.groups').attributes('style')).toContain('--cols: 6')
    w.unmount()
  })
})

describe('member cell', () => {
  it('counts emoji as people see them', () => {
    expect(emojiCount('🐻💿')).toBe(2)
    expect(emojiCount('💬🔁🩵')).toBe(3)
    expect(emojiCount('🏴‍☠')).toBe(1) // ゼロ幅接合子でつながった 1 つの絵文字
    expect(emojiCount('⚔️')).toBe(1) // 異体字セレクタ付き
    expect(emojiCount('')).toBe(1)
  })

  it('splits a nickname before its suffix', () => {
    expect(nickParts('まつりちゃん')).toEqual(['まつり', 'ちゃん'])
    expect(nickParts('ちょこ先生')).toEqual(['ちょこ', '先生'])
    expect(nickParts('はあちゃま')).toEqual(['はあ', 'ちゃま'])
    expect(nickParts('ラオーラ')).toEqual(['ラオーラ', ''])
    expect(nickParts('さん')).toEqual(['さん', ''])
    // 語尾の無い 5 文字以上は真ん中で（1 行では小さくなりすぎる）
    expect(nickParts('エリザベス')).toEqual(['エリザ', 'ベス'])
  })
})

import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Hit, SearchResponse, Tab } from './api'

// 検索の結果で自動でタブを変えたとき、履歴を積まない（NT-007、NT-008。ISS-03）
function response(counts: Partial<Record<Tab, number>>, related = false, capped: Tab[] = []): SearchResponse {
  return {
    terms: [],
    related: related ? { tag: 'x', words: [] } : null,
    counts: { match: 0, related: 0, ts: 0, maybe: 0, readout: 0, ...counts },
    capped,
    tiers: {},
    tab: 'match',
    limit: 20,
    cursor: null,
    has_more: false,
    hits: [],
  }
}

let next: SearchResponse
vi.mock('./api', async (orig) => ({
  ...(await orig<typeof import('./api')>()),
  searchApi: vi.fn(async () => next),
  statsApi: vi.fn(async () => ({
    streams: 1,
    utterances: 1,
    timestamp_entries: 1,
    date_from: null,
    date_to: null,
    built_at: null,
  })),
  membersApi: vi.fn(async () => ({ members: [], groups: [] })),
}))

async function open(search: string) {
  history.replaceState(null, '', '/')
  history.pushState(null, '', search)
  const before = history.length
  const { default: App } = await import('./App.vue')
  const w = mount(App)
  await flushPromises()
  return { w, before }
}

afterEach(() => vi.resetModules())

describe('automatic tab switch', () => {
  it('replaces the entry when only related words match', async () => {
    next = response({ related: 133 }, true)
    const { w, before } = await open('/?q=x')
    expect(location.search).toBe('?q=x&tab=related')
    expect(history.length).toBe(before)
    w.unmount()
  })

  it('replaces the entry when only readout names match', async () => {
    next = response({ readout: 3 })
    const { w, before } = await open('/?q=y')
    expect(location.search).toBe('?q=y&tab=readout')
    expect(history.length).toBe(before)
    w.unmount()
  })
})

// 0 件のとき、お気に入りの見出しを出さず、次に試せることを出す（2026-11-11）
describe('empty result', () => {
  it('shows hints instead of the favorites heading', async () => {
    next = response({})
    const { w } = await open('/?q=xyz123&exact=1&from=2024-01-01')
    expect(w.text()).not.toContain('★ お気に入り')
    expect(w.text()).toContain('見つかりませんでした。')
    expect(w.text()).toContain('完全一致を外すと')
    expect(w.text()).toContain('絞り込みを外して')
    w.unmount()
  })
})

// 戻る・進むでは、覚えている結果を API を呼ばずにすぐ出す。覚えていない検索は前の結果を消してから取り直す（2026-11-11。案 A）
describe('back and forward', () => {
  const hit = (text: string): Hit => ({
    kind: 'caption',
    id: text,
    video_id: 'v',
    title: 't',
    upload_date: null,
    sec: 0,
    ms: 0,
    timestamp: '0:00',
    url: '',
    text,
    text_raw: text,
    label: '一致',
    tier: 0,
    candidates: [],
    related_words: [],
    quotes: [],
    segments: [{ text }],
  })
  const withHit = (text: string) => ({ ...response({ match: 1 }), hits: [hit(text)] })

  it('restores a remembered search without calling the API', async () => {
    next = withHit('最初の発言')
    const { w } = await open('/?q=a')
    const { searchApi } = await import('./api')
    expect(w.text()).toContain('最初の発言')

    next = withHit('次の発言')
    history.pushState(null, '', '/?q=b')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await w.vm.$nextTick()
    expect(w.text()).not.toContain('最初の発言') // 取り直す間、前の結果を残さない
    await flushPromises()
    expect(w.text()).toContain('次の発言')

    const calls = vi.mocked(searchApi).mock.calls.length
    history.replaceState(null, '', '/?q=a')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await w.vm.$nextTick()
    expect(w.text()).toContain('最初の発言')
    expect(w.text()).not.toContain('次の発言')
    expect(vi.mocked(searchApi).mock.calls.length).toBe(calls)
    w.unmount()
  })
})

// 検索を押さずに書き換えた語のままタブを切り替えたら、件数を数え直す。さらに読み込むは表示中の条件で取る（2026-11-14）
describe('unsubmitted edits', () => {
  it('recounts when the query was edited before switching tabs', async () => {
    next = response({ match: 5, ts: 3 })
    const { w } = await open('/?q=a')
    const { searchApi } = await import('./api')
    await w.find('#q').setValue('b')
    next = response({ match: 7, ts: 9 })
    await w.find('.others button').trigger('click') // ほかの結果: タイムスタンプ 3
    await flushPromises()
    const [asked, opts] = vi.mocked(searchApi).mock.calls.at(-1)!
    expect(asked.q).toBe('b')
    expect(opts?.counts).toBe(true)
    expect(w.find('.tabs').text()).toContain('タイムスタンプ 9')
    w.unmount()
  })

  it('loads more with the shown query, not the edited one', async () => {
    next = { ...response({ match: 40 }), cursor: '20', has_more: true }
    const { w } = await open('/?q=a')
    const { searchApi } = await import('./api')
    await w.find('#q').setValue('c')
    next = response({ match: 40 })
    await w.find('.more button').trigger('click')
    await flushPromises()
    const [asked, opts] = vi.mocked(searchApi).mock.calls.at(-1)!
    expect(asked.q).toBe('a')
    expect(opts).toMatchObject({ cursor: '20', counts: false })
    w.unmount()
  })
})

// 件数は新しい 1 万件まで数える。上限で止めた件数には + を付け、一言添える。一致 の 0 でほかのタブへ移らない（ISS-23）
describe('capped counts', () => {
  const capped: Tab[] = ['match', 'maybe', 'readout']

  it('marks the counts that stopped at the limit', async () => {
    next = response({ match: 9412, maybe: 588, ts: 224 }, false, capped)
    const { w } = await open('/?q=a')
    expect(w.find('.tabs').text()).toContain('一致 9,412+')
    expect(w.find('.others').text()).toContain('タイムスタンプ 224')
    expect(w.find('.others').text()).not.toContain('224+')
    expect(w.find('.others').text()).toContain('もしかして 588+')
    expect(w.find('.capped-note').text()).toContain('新しい方から 1 万件までの集計')
    w.unmount()
  })

  it('shows no note when every count is exact', async () => {
    next = response({ match: 5 })
    const { w } = await open('/?q=a')
    expect(w.find('.tabs').text()).toContain('一致 5')
    expect(w.find('.capped-note').exists()).toBe(false)
    w.unmount()
  })

  it('stays on the match tab when the counts stopped at the limit', async () => {
    next = response({ match: 0, related: 5, maybe: 10000 }, true, capped)
    const { w } = await open('/?q=z')
    expect(location.search).toBe('?q=z')
    // 止めた件数の 0 は数字を出さない（「0+」と出さない）
    expect(w.find('.tabs').text()).not.toContain('0+')
    expect(w.find('.tabs').text()).toContain('関連語 5')
    w.unmount()
  })
})

// 最初の画面: 見出しと収録データの数字を出し、タブは出さない。PC 用の使い方は常に DOM にある（表示は CSS で PC だけ）（2026-11-12）
describe('first screen', () => {
  it('shows the hero with the scale and no tabs before searching', async () => {
    const { w } = await open('/')
    expect(w.find('.lead').text()).toContain('非公式ファンツール')
    expect(w.find('.scale').text()).toContain('本の配信')
    expect(w.find('.tabs').exists()).toBe(false)
    expect(w.find('aside.side').text()).toContain('このサイトでの探し方')
    w.unmount()
  })
})

// ホロメンの一覧は、サイトを開いた時点で 1 回だけ読む。最初の画面に関連語の多い順で並べる（2026-11-12）
describe('members', () => {
  it('loads members when the page opens and shows 8 of them at random', async () => {
    const api = await import('./api')
    const m = (nickname: string, count: number) => ({ name: nickname, mark: '', nickname, count })
    const all = Array.from({ length: 12 }, (_, i) => m(`m${i}`, i))
    vi.mocked(api.membersApi).mockResolvedValueOnce({ members: all, groups: [] })
    const before = vi.mocked(api.membersApi).mock.calls.length
    const { w } = await open('/')
    expect(vi.mocked(api.membersApi).mock.calls.length).toBe(before + 1)
    const chips = w.findAll('.chips li button').map((b) => b.text())
    const shown = chips.slice(0, -1)
    expect(shown).toHaveLength(8)
    expect(new Set(shown).size).toBe(8)
    expect(shown.every((s) => all.some((x) => x.nickname === s))).toBe(true)
    expect(chips.at(-1)).toContain('すべてのホロメン（12 人）')
    w.unmount()
  })
})

describe('loadMore and empty-query race safety', () => {
  it('keeps existing results visible when loadMore fails', async () => {
    const api = await import('./api')
    const item = {
      kind: 'caption' as const,
      id: 'u1',
      video_id: 'v1',
      title: '配信',
      upload_date: '2026-10-01',
      sec: 10,
      ms: 10000,
      timestamp: '0:10',
      url: 'https://youtu.be/v1',
      text: '開拓者ありがとう',
      text_raw: '開拓者ありがとう',
      label: '原文',
      tier: 0,
      candidates: [],
      related_words: [],
      quotes: [],
      segments: [{ text: '開拓者ありがとう' }],
    }
    vi.mocked(api.searchApi)
      .mockResolvedValueOnce({
        ...response({ match: 30 }),
        cursor: '20',
        has_more: true,
        hits: [item],
      })
      .mockRejectedValueOnce(new Error('追加読み込み失敗'))
    const { w } = await open('/?q=開拓者')
    expect(w.findAll('ol.list li')).toHaveLength(1)
    await w.get('.more button').trigger('click')
    await flushPromises()
    // 既存の一覧は消えず、追加読み込みエラーが下に表示される
    expect(w.findAll('ol.list li')).toHaveLength(1)
    expect(w.text()).toContain('追加読み込み失敗')
    w.unmount()
  })

  it('cancels in-flight loading state when returning to empty query', async () => {
    const api = await import('./api')
    const { default: App } = await import('./App.vue')
    let resolveSearch!: (v: SearchResponse) => void
    vi.mocked(api.searchApi).mockImplementationOnce(
      () => new Promise<SearchResponse>((r) => { resolveSearch = r }),
    )
    history.replaceState(null, '', '/?q=開拓者')
    const w = mount(App)
    await flushPromises()
    expect(w.text()).toContain('検索中…')
    // 応答が返る前にトップ（空クエリ）へ戻る
    history.replaceState(null, '', '/')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()
    expect(w.text()).not.toContain('検索中…')
    // 遅れて前の応答が返ってもトップ画面に割り込まない
    resolveSearch(response({ match: 5 }))
    await flushPromises()
    expect(w.find('.tabs').exists()).toBe(false)
    w.unmount()
  })

  it('reuses cached tab results when switching tabs back and forth', async () => {
    const api = await import('./api')
    vi.mocked(api.searchApi)
      .mockResolvedValueOnce(response({ match: 2, related: 3 }, true))
      .mockResolvedValueOnce({ ...response({ match: 2, related: 3 }, true), tab: 'related' })
    const { w } = await open('/?q=開拓者')
    const afterFirst = vi.mocked(api.searchApi).mock.calls.length
    const relTab = w.findAll('.tabs button').find((b) => b.text().includes('関連語'))!
    await relTab.trigger('click')
    await flushPromises()
    expect(vi.mocked(api.searchApi).mock.calls.length).toBe(afterFirst + 1)
    // 一致タブへ戻すときはキャッシュから即時復元し API を呼ばない
    const matchTab = w.findAll('.tabs button').find((b) => b.text().includes('一致'))!
    await matchTab.trigger('click')
    await flushPromises()
    expect(vi.mocked(api.searchApi).mock.calls.length).toBe(afterFirst + 1)
    w.unmount()
  })

  it('defers statsApi when opened directly on a search URL until returning to top', async () => {
    const api = await import('./api')
    vi.mocked(api.statsApi).mockClear()
    next = response({ match: 1 })
    const { w } = await open('/?q=開拓者')
    expect(vi.mocked(api.statsApi)).not.toHaveBeenCalled()
    history.replaceState(null, '', '/')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await flushPromises()
    expect(vi.mocked(api.statsApi)).toHaveBeenCalledTimes(1)
    w.unmount()
  })
})

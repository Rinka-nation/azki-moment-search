import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, countText, statsApi } from './api'

afterEach(() => {
  vi.restoreAllMocks()
})

describe('api', () => {
  it('omits trailing question mark when params are empty', async () => {
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ streams: 1, utterances: 2, timestamp_entries: 0, date_from: null, date_to: null, built_at: null }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    const s = await statsApi()
    expect(s.streams).toBe(1)
    expect(spy).toHaveBeenCalledWith('/api/stats', undefined)
  })

  it('returns friendly Japanese error message for non-JSON 429 and 503 responses', async () => {
    vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response('Too Many Requests', { status: 429 }))
      .mockResolvedValueOnce(new Response('Service Unavailable', { status: 503 }))
    await expect(statsApi()).rejects.toThrow(new ApiError('アクセスが集中しています。少し時間をおいて試してください'))
    await expect(statsApi()).rejects.toThrow(new ApiError('サーバーが混雑しています。時間をおいて試してください'))
  })

  it('formats capped and uncapped counts with countText', () => {
    const res = { counts: { match: 1200, related: 5, ts: 0, maybe: 10000, readout: 0 }, capped: ['match', 'ts'] as ('match' | 'ts')[] }
    expect(countText(res, 'match')).toBe('1,200+')
    expect(countText(res, 'ts')).toBe('')
    expect(countText(res, 'related')).toBe('5')
  })
})

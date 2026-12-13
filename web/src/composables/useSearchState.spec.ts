import { describe, expect, it, vi } from 'vitest'

import { useSearchState } from './useSearchState'

describe('useSearchState.pushUrl', () => {
  it('does not push duplicate history entries on the empty top page', () => {
    history.replaceState(null, '', '/')
    const pushSpy = vi.spyOn(history, 'pushState')
    const { params, pushUrl } = useSearchState()
    params.q = ''
    pushUrl()
    expect(pushSpy).not.toHaveBeenCalled()
    params.q = '開拓者'
    pushUrl()
    expect(pushSpy).toHaveBeenCalledTimes(1)
    pushUrl()
    expect(pushSpy).toHaveBeenCalledTimes(1)
    pushSpy.mockRestore()
  })
})

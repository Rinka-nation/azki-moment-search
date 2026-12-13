import { afterEach, describe, expect, it, vi } from 'vitest'

const membersApi = vi.fn()
vi.mock('@/api', async (orig) => ({
  ...(await orig<typeof import('@/api')>()),
  membersApi: () => membersApi(),
}))

afterEach(() => {
  vi.resetModules()
  membersApi.mockReset()
})

describe('useMembers', () => {
  it('clears previous error when a retry succeeds', async () => {
    membersApi
      .mockRejectedValueOnce(new Error('network down'))
      .mockResolvedValueOnce({
        members: [{ name: 'AZKi', mark: '⚒', nickname: 'あずきち', count: 10 }],
        groups: [],
      })
    const { loadMembers, useMembers } = await import('./useMembers')
    await loadMembers()
    const { members, error } = useMembers()
    expect(error.value).toBe('')
    await loadMembers()
    expect(error.value).toBe('')
    expect(members.value).toHaveLength(1)
  })
})

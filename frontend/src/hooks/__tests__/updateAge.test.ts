/** The browser logs how long tag values took to arrive, to trace a slow screen. */
import { describe, it, expect, vi } from 'vitest'
import { noteUpdateAge } from '../useWebSocket'
import type { TagValue } from '../../types'

function value(timestamp: string): TagValue {
  return { tag_id: 1, name: 'Speed', value: 1, quality: 'good', timestamp } as TagValue
}

describe('noteUpdateAge', () => {
  it('logs the average and longest age once 30 s have passed', () => {
    const info = vi.spyOn(console, 'info').mockImplementation(() => {})
    const start = Date.parse('2026-12-21T12:00:00.000Z')
    noteUpdateAge({ Speed: value('2026-12-21T12:00:00.000Z') }, start + 100)
    expect(info).not.toHaveBeenCalled()
    noteUpdateAge({ Speed: value('2026-12-21T12:00:30.000Z') }, start + 31_000 + 300)
    expect(info).toHaveBeenCalledTimes(1)
    const line = info.mock.calls[0][0] as string
    expect(line).toContain('longest 1300 ms')
    info.mockRestore()
  })
})

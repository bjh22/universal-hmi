/**
 * Failed writes from screen widgets and scripts must reach the operator.
 * The API layer reports them; WriteErrorNotice shows them.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { WriteErrorNotice, NOTICE_MS } from '../WriteErrorNotice'
import { api, reportWriteFailure } from '../../lib/api'

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

describe('WriteErrorNotice', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.restoreAllMocks()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('shows a failed tag write with the reason from the server', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      jsonResponse({ detail: "Write to 'Oven.SP' failed: data source is disconnected" }, 502),
    )
    render(<WriteErrorNotice />)
    await act(async () => {
      await api.writeTag('Oven.SP', 150).catch(() => {})
    })
    expect(screen.getByRole('alert').textContent).toContain(
      "Write to 'Oven.SP' failed: data source is disconnected",
    )
  })

  it('names the tag when the server message does not', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse({ detail: 'Tag not found' }, 404))
    render(<WriteErrorNotice />)
    await act(async () => {
      await api.writeTag('Nope', 1).catch(() => {})
    })
    expect(screen.getByRole('alert').textContent).toContain("Couldn't write Nope: Tag not found")
  })

  it('leaves a 401 to the login dialog', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse({ detail: 'Not authenticated' }, 401))
    render(<WriteErrorNotice />)
    await act(async () => {
      await api.writeTag('Oven.SP', 1).catch(() => {})
    })
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows writes a script could not make', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      jsonResponse({ success: true, audit_entries: [], write_errors: ['Oven.SP: the device rejected the write'] }),
    )
    render(<WriteErrorNotice />)
    await act(async () => {
      await api.executeScript("write_tag('Oven.SP', 1)")
    })
    expect(screen.getByRole('alert').textContent).toContain(
      "Script couldn't write Oven.SP: the device rejected the write",
    )
  })

  it('says nothing when a script wrote everything', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      jsonResponse({ success: true, audit_entries: [], write_errors: [] }),
    )
    render(<WriteErrorNotice />)
    await act(async () => {
      await api.executeScript("write_tag('Oven.SP', 1)")
    })
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows a script error', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      jsonResponse({ success: false, error: 'Script execution timed out', write_errors: [] }),
    )
    render(<WriteErrorNotice />)
    await act(async () => {
      await api.executeScript('while True: pass')
    })
    expect(screen.getByRole('alert').textContent).toContain('Script failed: Script execution timed out')
  })

  it('collapses repeats, can be dismissed, and clears itself', () => {
    vi.useFakeTimers()
    render(<WriteErrorNotice />)
    act(() => {
      reportWriteFailure('A failed')
      reportWriteFailure('A failed')
    })
    expect(screen.getAllByRole('alert')).toHaveLength(1)

    fireEvent.click(screen.getByLabelText('Dismiss'))
    expect(screen.queryByRole('alert')).toBeNull()

    act(() => reportWriteFailure('B failed'))
    expect(screen.getByRole('alert')).toBeTruthy()
    act(() => { vi.advanceTimersByTime(NOTICE_MS + 10) })
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

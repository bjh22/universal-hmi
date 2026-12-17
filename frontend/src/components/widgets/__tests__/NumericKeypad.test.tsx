/**
 * Tests for NumericKeypad limits: the Enter key must obey min/max the same way
 * the on-screen Enter button does (job setpoints rely on this, issue #201).
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { NumericKeypad } from '../TouchInput'

function setup(props: { min?: number; max?: number }) {
  const onSubmit = vi.fn()
  render(<NumericKeypad value="" title="Oven Temp" onSubmit={onSubmit} onClose={() => {}} {...props} />)
  const pad = screen.getByText('7').closest('[tabindex="-1"]') as HTMLElement
  const type = (keys: string) => { for (const k of keys) fireEvent.keyDown(pad, { key: k }) }
  return { onSubmit, pad, type }
}

describe('NumericKeypad limits', () => {
  it('ignores the Enter key when the value is above max', () => {
    const { onSubmit, pad, type } = setup({ min: 0, max: 10 })
    type('42')
    fireEvent.keyDown(pad, { key: 'Enter' })
    expect(onSubmit).not.toHaveBeenCalled()
    expect(screen.getByText('Out of range')).toBeInTheDocument()
  })

  it('accepts the Enter key when the value is inside the limits', () => {
    const { onSubmit, pad, type } = setup({ min: 0, max: 10 })
    type('7')
    fireEvent.keyDown(pad, { key: 'Enter' })
    expect(onSubmit).toHaveBeenCalledWith('7')
  })

  it('shows and enforces a one-sided limit', () => {
    const { onSubmit, pad, type } = setup({ min: 5 })
    expect(screen.getByText(/Min: 5/)).toBeInTheDocument()
    type('3')
    fireEvent.keyDown(pad, { key: 'Enter' })
    expect(onSubmit).not.toHaveBeenCalled()
  })
})

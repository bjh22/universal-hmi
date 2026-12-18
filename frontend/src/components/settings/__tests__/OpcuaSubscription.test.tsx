/**
 * OPC UA subscription settings: the Advanced section shows the PLC-to-screen time
 * for the chosen intervals, and the status line says what was subscribed, what was
 * refused and why, the intervals the PLC allowed and its limits.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { SubscriptionStatus } from '../../../types'
import { OpcuaAdvancedFields, SubscriptionStatusLine } from '../OpcuaSubscription'
import { latencyFor, describeSubscription } from '../../../lib/opcuaSubscription'

function status(overrides: Partial<SubscriptionStatus> = {}): SubscriptionStatus {
  return {
    subscribed: 1180, refused: 0, refused_reasons: {}, refused_addresses: [], subscriptions: 1,
    error: null, publishing_interval_ms: 100, sampling_interval_ms: 100,
    revised_publishing_interval_ms: 100,
    server_limits: { MaxMonitoredItemsPerCall: 1000, MaxNodesPerRead: 1000, MaxMonitoredItems: null },
    ...overrides,
  }
}

describe('latencyFor', () => {
  it('gives about 150 ms typical and 300 ms worst at the defaults', () => {
    expect(latencyFor(100, 100)).toEqual({ typical: 150, worst: 300 })
  })

  it('grows with slower intervals', () => {
    expect(latencyFor(100, 500)).toEqual({ typical: 350, worst: 700 })
  })
})

describe('describeSubscription', () => {
  it('shows counts, intervals and the limits the PLC reported', () => {
    const lines = describeSubscription(status()).map(l => l.text)
    expect(lines).toEqual([
      'Subscribed to 1,180 tags',
      'Updates every 100 ms, sampling 100 ms',
      'PLC limits: 1,000 items per call, 1,000 nodes per read',
    ])
  })

  it('names refused tags and why, as problems', () => {
    const lines = describeSubscription(status({
      subscribed: 5, refused: 3,
      refused_reasons: { 'server monitored-item limit (BadTooManyMonitoredItems)': 3 },
      refused_addresses: ['ns=4;s=A', 'ns=4;s=B'],
    }))
    expect(lines[0]).toEqual({ text: 'Subscribed to 5 tags, 3 refused', problem: true })
    expect(lines[1]).toEqual({ text: '3 refused: server monitored-item limit (BadTooManyMonitoredItems)', problem: true })
    expect(lines[2]).toEqual({ text: 'Refused: ns=4;s=A, ns=4;s=B and 1 more', problem: true })
  })

  it('says when the PLC changed the publishing interval', () => {
    const lines = describeSubscription(status({ revised_publishing_interval_ms: 250 })).map(l => l.text)
    expect(lines).toContain('Updates every 250 ms (asked for 100 ms; the PLC set 250 ms), sampling 100 ms')
  })

  it('shows only the error when subscriptions were refused', () => {
    const lines = describeSubscription(status({ error: 'Server refused subscriptions: BadTooManySubscriptions' }))
    expect(lines).toEqual([{ text: 'Server refused subscriptions: BadTooManySubscriptions', problem: true }])
  })

  it('says so when the PLC reports no limits', () => {
    const lines = describeSubscription(status({ server_limits: { MaxMonitoredItems: null } })).map(l => l.text)
    expect(lines.at(-1)).toBe('PLC reports no limits')
  })
})

describe('OpcuaAdvancedFields', () => {
  it('is closed until opened, then shows the latency for the saved intervals', () => {
    render(<OpcuaAdvancedFields config={{ publishing_interval_ms: 500 }} onChange={() => {}} />)
    expect(screen.queryByTestId('opcua-latency')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /advanced/i }))
    expect(screen.getByTestId('opcua-latency').textContent).toContain('about 350 ms')
    expect(screen.getByTestId('opcua-latency').textContent).toContain('at most about 700 ms')
  })

  it('uses the defaults when the intervals are blank', () => {
    render(<OpcuaAdvancedFields config={{}} onChange={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: /advanced/i }))
    expect(screen.getByTestId('opcua-latency').textContent).toContain('about 150 ms')
  })
})

describe('SubscriptionStatusLine', () => {
  it('renders one line per fact', () => {
    render(<SubscriptionStatusLine status={status({ refused: 1, refused_reasons: { 'no such node on the server (BadNodeIdUnknown)': 1 } })} />)
    expect(screen.getByText('1 refused: no such node on the server (BadNodeIdUnknown)')).toBeTruthy()
    expect(screen.getByText('Updates every 100 ms, sampling 100 ms')).toBeTruthy()
  })
})

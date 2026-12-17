/**
 * Reporting settings tag pickers: search by display name and type a tag name (#204),
 * and show display names in the reject/downtime exception lists (#205).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import type { Tag } from '../../types'

const mocks = vi.hoisted(() => ({
  getProductionSettings: vi.fn(),
  getTags: vi.fn(),
  updateProductionSettings: vi.fn(),
}))
vi.mock('../../lib/api', () => ({ api: mocks }))

import { ProductionSettingsTab } from '../settings/ProductionSettings'
import { TagSelect } from '../settings/TagSelect'

function makeTag(overrides: Partial<Tag>): Tag {
  return {
    id: 1, name: 'T', display_name: null, description: null, data_source_id: null, address: null,
    data_type: 'bool', access_mode: 'read_write', engineering_units: null, display_format: null,
    min_value: null, max_value: null, deadband: null, trending_enabled: false, trending_sample_rate_ms: null,
    alarm_enabled: false, alarm_config: null, simulation_enabled: false, simulation_behavior: null,
    simulation_config: null, enum_mapping: null, visibility_enabled: false, visibility_conditions: null,
    labels: [], ...overrides,
  }
}

const tags = [
  makeTag({ id: 1, name: 'GVL.bCycling', display_name: 'Machine Cycling' }),
  makeTag({ id: 2, name: 'GVL.bRunning', display_name: 'Machine Running' }),
  makeTag({ id: 3, name: 'GVL.iGood', display_name: 'Good Bags', data_type: 'int' }),
  makeTag({ id: 4, name: 'Faults.bJam', display_name: 'Bag Jam', alarm_enabled: true }),
  makeTag({ id: 5, name: 'Faults.bAir', display_name: 'Low Air', alarm_enabled: true }),
  makeTag({ id: 6, name: 'Faults.bNoName', alarm_enabled: true }),
]

beforeEach(() => {
  for (const m of Object.values(mocks)) m.mockReset()
  mocks.getProductionSettings.mockResolvedValue({
    good_count_tag: null, reject_fault_tags: [], cycling_tag: null, downtime_exception_tags: [],
    target_rate: null, machine_status_tag: null, cycle_start_tag: null, reset_tag: null, alarm_marquee_speed: null,
  })
  mocks.getTags.mockResolvedValue(tags)
  mocks.updateProductionSettings.mockImplementation(async (s: unknown) => s)
})

describe('TagSelect (#204)', () => {
  it('filters by display name', () => {
    render(<TagSelect value={null} onChange={vi.fn()} tags={tags} label="Cycling Tag" />)
    const input = screen.getByRole('combobox', { name: 'Cycling Tag' })
    fireEvent.focus(input)
    fireEvent.change(input, { target: { value: 'running' } })
    const options = within(screen.getByRole('listbox')).getAllByRole('option').map(o => o.textContent)
    expect(options).toEqual(['None', 'Machine RunningGVL.bRunning'])
  })

  it('takes a typed tag name on Enter', () => {
    const onChange = vi.fn()
    render(<TagSelect value={null} onChange={onChange} tags={tags} label="Cycling Tag" />)
    const input = screen.getByRole('combobox', { name: 'Cycling Tag' })
    fireEvent.focus(input)
    fireEvent.change(input, { target: { value: 'GVL.bCycling' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onChange).toHaveBeenCalledWith('GVL.bCycling')
  })

  it('shows the display name of the chosen tag and can be cleared', () => {
    const onChange = vi.fn()
    render(<TagSelect value="GVL.bCycling" onChange={onChange} tags={tags} label="Cycling Tag" />)
    const input = screen.getByRole('combobox', { name: 'Cycling Tag' }) as HTMLInputElement
    expect(input.value).toBe('Machine Cycling')
    fireEvent.focus(input)
    fireEvent.mouseDown(screen.getByRole('option', { name: 'None' }))
    expect(onChange).toHaveBeenCalledWith(null)
  })})

describe('TagSelect on-screen keyboard (#204)', () => {
  function typeOnKeyboard(text: string) {
    const kb = document.activeElement as HTMLElement
    for (const ch of text) fireEvent.keyDown(kb, { key: ch })
    fireEvent.keyDown(kb, { key: 'Enter' })
  }

  it('opens the app keyboard and picks an exact tag name', () => {
    const onChange = vi.fn()
    render(<TagSelect value={null} onChange={onChange} tags={tags} label="Cycling Tag" />)
    fireEvent.click(screen.getByRole('button', { name: 'On-screen keyboard for Cycling Tag' }))
    expect(screen.getByText('Type here...')).toBeTruthy()
    typeOnKeyboard('GVL.bCycling')
    expect(onChange).toHaveBeenCalledWith('GVL.bCycling')
    expect(screen.queryByText('Type here...')).toBeNull()
  })

  it('picks an exact display name, ignoring case', () => {
    const onChange = vi.fn()
    render(<TagSelect value={null} onChange={onChange} tags={tags} label="Cycling Tag" />)
    fireEvent.click(screen.getByRole('button', { name: 'On-screen keyboard for Cycling Tag' }))
    typeOnKeyboard('machine running')
    expect(onChange).toHaveBeenCalledWith('GVL.bRunning')
  })

  it('shows the filtered list for partial text, and closes it on a tap outside', () => {
    const onChange = vi.fn()
    render(<div><TagSelect value={null} onChange={onChange} tags={tags} label="Cycling Tag" /><p>outside</p></div>)
    fireEvent.click(screen.getByRole('button', { name: 'On-screen keyboard for Cycling Tag' }))
    typeOnKeyboard('machine')
    expect(onChange).not.toHaveBeenCalled()
    const options = within(screen.getByRole('listbox')).getAllByRole('option').map(o => o.textContent)
    expect(options).toEqual(['None', 'Machine CyclingGVL.bCycling', 'Machine RunningGVL.bRunning'])
    fireEvent.mouseDown(screen.getByRole('option', { name: /Machine Running/ }))
    expect(onChange).toHaveBeenCalledWith('GVL.bRunning')

    fireEvent.click(screen.getByRole('button', { name: 'On-screen keyboard for Cycling Tag' }))
    typeOnKeyboard('bag')
    expect(screen.getByRole('listbox')).toBeTruthy()
    fireEvent.mouseDown(screen.getByText('outside'))
    expect(screen.queryByRole('listbox')).toBeNull()
  })
})

describe('Reporting settings', () => {
  it('saves a tracking tag found by display name (#204)', async () => {
    render(<ProductionSettingsTab />)
    const input = await screen.findByRole('combobox', { name: 'Good Count Tag' })
    await waitFor(() => expect(mocks.getTags).toHaveBeenCalled())
    fireEvent.focus(input)
    fireEvent.change(input, { target: { value: 'good bags' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /Save Settings/ }))
    await waitFor(() => expect(mocks.updateProductionSettings).toHaveBeenCalled())
    expect(mocks.updateProductionSettings.mock.calls[0][0].good_count_tag).toBe('GVL.iGood')
  })

  it('lists reject and downtime exception tags by display name (#205)', async () => {
    render(<ProductionSettingsTab />)
    await screen.findAllByText('Bag Jam')
    // Both lists, in display-name order, falling back to the tag name when there is none
    const checkboxes = screen.getAllByRole('checkbox')
    const labels = checkboxes.map(c => c.closest('label')!.querySelector('span')!.textContent)
    expect(labels).toEqual(['Bag Jam', 'Faults.bNoName', 'Low Air', 'Bag Jam', 'Faults.bNoName', 'Low Air'])
  })
})

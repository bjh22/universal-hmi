/**
 * Job settings and tag visibility rules on the Jobs page.
 *
 * #196: a setting is looked up in the full tag list, so it never falls into
 * "Other" just because the live-filtered tag list left its tag out.
 * #203: visibility rules hide job settings, checked against the job's own
 * values first, so "Zone 2 Temp visible when Zone 2 Enabled" follows the job.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within, waitFor } from '@testing-library/react'
import type { JobData, Tag, TagValue, UserData } from '../../types'
import { buildTagVisibilityMap, withJobValues } from '../../lib/tagVisibility'

const mocks = vi.hoisted(() => ({
  getJobs: vi.fn(),
  getTags: vi.fn(),
  getJob: vi.fn(),
  getJobHistory: vi.fn(),
  updateJob: vi.fn(),
}))
vi.mock('../../lib/api', () => ({ api: mocks }))

import { JobsPage } from '../JobsPage'

const jobLabel = { id: 1, name: 'Job Setpoint', color: null, description: null }
const ovenLabel = { id: 2, name: 'Oven', color: null, description: null }

function makeTag(overrides: Partial<Tag>): Tag {
  return {
    id: 1, name: 'x', display_name: null, description: null, data_source_id: null,
    address: null, data_type: 'float', access_mode: 'read_write', engineering_units: null,
    display_format: null, min_value: null, max_value: null, deadband: null,
    trending_enabled: false, trending_sample_rate_ms: null, alarm_enabled: false,
    alarm_config: null, simulation_enabled: false, simulation_behavior: null,
    simulation_config: null, enum_mapping: null, visibility_enabled: false,
    visibility_conditions: null, labels: [jobLabel, ovenLabel],
    ...overrides,
  }
}

function rule(tag: string, value: unknown) {
  return { visibility_enabled: true, visibility_conditions: JSON.stringify([{ tag, operator: '==', value }]) }
}

// All labeled "Oven". Zone 2 Temp shows only when the job's Zone 2 Enabled is on.
// Zone 3 Temp depends on a machine setting that is not part of the job.
const zone1 = makeTag({ id: 1, name: 'Oven.Zone1', display_name: 'Zone 1 Temp' })
const zone2Enabled = makeTag({ id: 2, name: 'Oven.Zone2Enabled', display_name: 'Zone 2 Enabled', data_type: 'bool' })
const zone2 = makeTag({ id: 3, name: 'Oven.Zone2', display_name: 'Zone 2 Temp', ...rule('Oven.Zone2Enabled', true) })
const zone3 = makeTag({ id: 4, name: 'Oven.Zone3', display_name: 'Zone 3 Temp', ...rule('Machine.Zone3Installed', true) })
const tags = [zone1, zone2Enabled, zone2, zone3]

function live(name: string, value: unknown): TagValue {
  return { tag_id: 0, name, value, quality: 'good', timestamp: '' }
}

function makeJob(setpoints: Record<string, unknown>): JobData {
  return {
    id: 7, name: 'Recipe A', description: null, version: 1,
    setpoints: JSON.stringify(setpoints),
    download_conditions: null, created_by: 'ben', created_at: '2026-12-17T12:00:00Z',
  }
}
const user: UserData = { id: 1, username: 'ben', display_name: 'Ben', role: 'engineer' }

beforeEach(() => {
  vi.clearAllMocks()
  mocks.getTags.mockResolvedValue(tags)
  mocks.getJobHistory.mockResolvedValue([])
  mocks.updateJob.mockResolvedValue({})
})

// The machine is running a job with Zone 2 off, and has no Zone 3.
async function openJob(setpoints: Record<string, unknown>, liveValues: Record<string, TagValue> = {}) {
  mocks.getJobs.mockResolvedValue([makeJob(setpoints)])
  render(
    <JobsPage
      user={user}
      tagVisibilityMap={buildTagVisibilityMap(tags)}
      tagValues={{
        'Oven.Zone2Enabled': live('Oven.Zone2Enabled', false),
        'Machine.Zone3Installed': live('Machine.Zone3Installed', false),
        ...liveValues,
      }}
    />,
  )
  fireEvent.click(await screen.findByText('Recipe A'))
  await screen.findByText('Zone 1 Temp')
}

describe('withJobValues', () => {
  it('lays job values over live values and skips blank ones', () => {
    const merged = withJobValues(
      { a: live('a', 1), b: live('b', 2) },
      { a: 10, b: '', c: true },
    )
    expect(merged.a.value).toBe(10)
    expect(merged.b.value).toBe(2)
    expect(merged.c.value).toBe(true)
  })
})

describe('job view', () => {
  it("follows the job's own value, not the live one, and keeps the setting in its group (#196, #203)", async () => {
    await openJob({ 'Oven.Zone1': 350, 'Oven.Zone2Enabled': true, 'Oven.Zone2': 360 })
    expect(screen.getByText('Zone 2 Temp')).toBeInTheDocument()
    expect(screen.queryByText('Other')).toBeNull()
    expect(screen.queryByText(/hidden by tag visibility rules/)).toBeNull()
  })

  it('hides a setting whose rule the job does not meet, and says so', async () => {
    await openJob({ 'Oven.Zone1': 350, 'Oven.Zone2Enabled': false, 'Oven.Zone2': 360 })
    expect(screen.queryByText('Zone 2 Temp')).toBeNull()
    expect(screen.getByText('1 setting is hidden by tag visibility rules.')).toBeInTheDocument()
  })

  it('uses the live value when the rule depends on a tag outside the job', async () => {
    await openJob({ 'Oven.Zone1': 350, 'Oven.Zone3': 300 })
    expect(screen.queryByText('Zone 3 Temp')).toBeNull()
  })

  it('shows that setting once the machine has it', async () => {
    await openJob({ 'Oven.Zone1': 350, 'Oven.Zone3': 300 }, { 'Machine.Zone3Installed': live('Machine.Zone3Installed', true) })
    expect(screen.getByText('Zone 3 Temp')).toBeInTheDocument()
  })
})

describe('job editor', () => {
  function zone2EnabledToggle() {
    const select = screen.getAllByRole('combobox').find(s => (s as HTMLSelectElement).value === 'Oven.Zone2Enabled')!
    return within(select.parentElement!.parentElement!).getByRole('button', { name: /ON|OFF/ })
  }

  it('shows and hides a setting as its controlling setting is switched, and keeps the hidden value on save', async () => {
    await openJob({ 'Oven.Zone1': 350, 'Oven.Zone2Enabled': false, 'Oven.Zone2': 360 })
    fireEvent.click(screen.getByRole('button', { name: /Edit/ }))

    const values = () => screen.getAllByRole('combobox').map(s => (s as HTMLSelectElement).value)
    expect(values()).not.toContain('Oven.Zone2')
    expect(screen.getByText('1 setting is hidden by tag visibility rules.')).toBeInTheDocument()

    fireEvent.click(zone2EnabledToggle())
    expect(values()).toContain('Oven.Zone2')

    fireEvent.click(zone2EnabledToggle())
    expect(values()).not.toContain('Oven.Zone2')

    fireEvent.click(screen.getByRole('button', { name: /Save/ }))
    await waitFor(() => expect(mocks.updateJob).toHaveBeenCalled())
    expect(mocks.updateJob.mock.calls[0][1].setpoints).toEqual({ 'Oven.Zone1': 350, 'Oven.Zone2Enabled': false, 'Oven.Zone2': 360 })
  })

  it('does not offer hidden tags when adding a setting', async () => {
    await openJob({ 'Oven.Zone1': 350, 'Oven.Zone2Enabled': false })
    fireEvent.click(screen.getByRole('button', { name: /Edit/ }))
    const zone1Row = screen.getAllByRole('combobox').find(s => (s as HTMLSelectElement).value === 'Oven.Zone1')!
    const offered = within(zone1Row).getAllByRole('option').map(o => (o as HTMLOptionElement).value)
    expect(offered).toContain('Oven.Zone1')
    expect(offered).not.toContain('Oven.Zone2')
    expect(offered).not.toContain('Oven.Zone3')
  })
})

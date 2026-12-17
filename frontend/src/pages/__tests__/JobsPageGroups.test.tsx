/**
 * Job settings keep their label group even when the tag is hidden by a
 * visibility rule (issue #196). Visibility only limits which tags can be
 * picked; it must not move existing settings into "Other".
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import type { JobData, Tag, UserData } from '../../types'
import { buildTagVisibilityMap } from '../../lib/tagVisibility'

const mocks = vi.hoisted(() => ({
  getJobs: vi.fn(),
  getTags: vi.fn(),
  getJob: vi.fn(),
  getJobHistory: vi.fn(),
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

// Both settings are labeled "Oven". Zone 2 is only visible when Zone2.Enabled is true.
const zone1 = makeTag({ id: 1, name: 'Oven.Zone1', display_name: 'Zone 1 Temp' })
const zone2 = makeTag({
  id: 2, name: 'Oven.Zone2', display_name: 'Zone 2 Temp', visibility_enabled: true,
  visibility_conditions: JSON.stringify([{ tag: 'Zone2.Enabled', operator: '==', value: true }]),
})
const tags = [zone1, zone2]

const job: JobData = {
  id: 7, name: 'Recipe A', description: null, version: 1,
  setpoints: JSON.stringify({ 'Oven.Zone1': 350, 'Oven.Zone2': 360 }),
  download_conditions: null, created_by: 'ben', created_at: '2026-12-17T12:00:00Z',
}
const user: UserData = { id: 1, username: 'ben', display_name: 'Ben', role: 'engineer' }

beforeEach(() => {
  vi.clearAllMocks()
  mocks.getJobs.mockResolvedValue([job])
  mocks.getTags.mockResolvedValue(tags)
  mocks.getJobHistory.mockResolvedValue([])
})

async function openJob() {
  // Zone2.Enabled is false, so Oven.Zone2 is hidden by its visibility rule.
  render(
    <JobsPage
      user={user}
      tagVisibilityMap={buildTagVisibilityMap(tags)}
      tagValues={{ 'Zone2.Enabled': { value: false, quality: 'good', timestamp: '' } as never }}
    />,
  )
  fireEvent.click(await screen.findByText('Recipe A'))
}

describe('job setting groups (#196)', () => {
  it('keeps a hidden tag in its label group on the job view', async () => {
    await openJob()
    await screen.findByText('Zone 2 Temp')
    expect(screen.queryByText('Other')).toBeNull()
    expect(screen.getByText('Zone 1 Temp')).toBeInTheDocument()
  })

  it('keeps a hidden tag in its group in the editor, but does not offer it for new settings', async () => {
    await openJob()
    fireEvent.click(await screen.findByRole('button', { name: /Edit/ }))
    expect(screen.queryByText('Other')).toBeNull()

    const selects = screen.getAllByRole('combobox').filter(s => within(s).queryByText('Select tag…'))
    // The Zone 2 row still shows its tag.
    const zone2Row = selects.find(s => (s as HTMLSelectElement).value === 'Oven.Zone2')
    expect(zone2Row).toBeDefined()
    // The Zone 1 row's picker offers Zone 1 but not the hidden Zone 2.
    const zone1Row = selects.find(s => (s as HTMLSelectElement).value === 'Oven.Zone1')!
    const offered = within(zone1Row).getAllByRole('option').map(o => (o as HTMLOptionElement).value)
    expect(offered).toContain('Oven.Zone1')
    expect(offered).not.toContain('Oven.Zone2')
  })
})

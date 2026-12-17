/**
 * Job settings show a help button with the tag's description, the same text the
 * dashboard's help icons use (issue #202).
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { JobSetpointDisplay, SetpointEditor } from '../JobsPage'
import { tagHelpText } from '../../lib/tagHelp'
import type { Tag } from '../../types'

function makeTag(overrides: Partial<Tag> = {}): Tag {
  return {
    id: 1,
    name: 'Line.Speed',
    display_name: 'Line Speed',
    description: null,
    data_source_id: null,
    address: null,
    data_type: 'float',
    access_mode: 'read_write',
    engineering_units: null,
    display_format: null,
    min_value: null,
    max_value: null,
    deadband: null,
    trending_enabled: false,
    trending_sample_rate_ms: null,
    alarm_enabled: false,
    alarm_config: null,
    simulation_enabled: false,
    simulation_behavior: null,
    simulation_config: null,
    enum_mapping: null,
    visibility_enabled: false,
    visibility_conditions: null,
    labels: [{ id: 1, name: 'Job Setpoint', color: null, description: null }],
    ...overrides,
  }
}

const speed = makeTag({ description: 'Conveyor speed in feet per minute.' })
const temp = makeTag({ id: 2, name: 'Oven.Temp', display_name: 'Oven Temp' })

describe('tagHelpText', () => {
  it('uses the tag description and ignores blank ones', () => {
    expect(tagHelpText(speed)).toBe('Conveyor speed in feet per minute.')
    expect(tagHelpText(makeTag({ description: '   ' }))).toBeNull()
    expect(tagHelpText(temp)).toBeNull()
    expect(tagHelpText(undefined)).toBeNull()
  })
})

describe('job setting help button', () => {
  it('shows help only for settings whose tag has a description', () => {
    render(<JobSetpointDisplay setpoints={JSON.stringify({ 'Line.Speed': 10, 'Oven.Temp': 200 })} tags={[speed, temp]} />)
    expect(screen.getByRole('button', { name: 'Help for Line Speed' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Help for Oven Temp' })).toBeNull()
  })

  it('opens the description when tapped on the job view', () => {
    render(<JobSetpointDisplay setpoints={JSON.stringify({ 'Line.Speed': 10 })} tags={[speed]} />)
    fireEvent.click(screen.getByRole('button', { name: 'Help for Line Speed' }))
    expect(screen.getByText('Conveyor speed in feet per minute.')).toBeInTheDocument()
  })

  it('shows help in the job editor too', () => {
    render(<SetpointEditor value={{ 'Line.Speed': 10, 'Oven.Temp': 200 }} onChange={vi.fn()} tags={[speed, temp]} />)
    fireEvent.click(screen.getByRole('button', { name: 'Help for Line Speed' }))
    expect(screen.getByText('Conveyor speed in feet per minute.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Help for Oven Temp' })).toBeNull()
  })
})

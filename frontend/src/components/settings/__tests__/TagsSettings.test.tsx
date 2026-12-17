/**
 * Tag configuration screen: row click opens the editor (#197), the toolbar stays
 * at the top while the list scrolls (#198), and new labels get the least used
 * color (#200).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import type { Tag, TagLabel } from '../../../types'

const mocks = vi.hoisted(() => ({
  writeTag: vi.fn(),
  exportTagsCsv: vi.fn(),
}))
vi.mock('../../../lib/api', () => ({ api: mocks }))

import { TagsSettings } from '../TagsSettings'
import { LABEL_COLORS } from '../shared'

function makeTag(overrides: Partial<Tag>): Tag {
  return {
    id: 1, name: 'T', display_name: null, description: null, data_source_id: null, address: null,
    data_type: 'int', access_mode: 'read_write', engineering_units: null, display_format: null,
    min_value: null, max_value: null, deadband: null, trending_enabled: false, trending_sample_rate_ms: null,
    alarm_enabled: false, alarm_config: null, simulation_enabled: false, simulation_behavior: null,
    simulation_config: null, enum_mapping: null, visibility_enabled: false, visibility_conditions: null,
    labels: [], ...overrides,
  }
}

const tags: Tag[] = [
  makeTag({ id: 1, name: 'Speed', display_name: 'Line Speed' }),
  makeTag({ id: 2, name: 'Count' }),
  { ...makeTag({ id: 3, name: 'SysHeartbeat' }), is_system: true } as Tag,
]

function renderTags(opts: { canManage?: boolean; labels?: TagLabel[] } = {}) {
  return render(
    <TagsSettings
      tags={tags}
      dataSources={[]}
      allLabels={opts.labels ?? []}
      tagValues={{ Speed: { value: 12 } as never, Count: { value: 3 } as never }}
      canManage={opts.canManage ?? true}
      loadTags={vi.fn()}
      loadLabels={vi.fn()}
    />,
  )
}

const editHeading = () => screen.queryByRole('heading', { name: 'Edit Tag' })

beforeEach(() => {
  for (const m of Object.values(mocks)) m.mockReset()
})

describe('Tag row click (#197)', () => {
  it('opens the edit dialog when a row is clicked', () => {
    renderTags()
    fireEvent.click(screen.getByText('Line Speed'))
    expect(editHeading()).toBeTruthy()
    expect((screen.getByDisplayValue('Speed') as HTMLInputElement).value).toBe('Speed')
  })

  it('does not open the dialog from the row checkbox', () => {
    renderTags()
    const row = screen.getByTestId('tag-row-1')
    fireEvent.click(within(row).getAllByRole('button')[0])
    expect(editHeading()).toBeNull()
    expect(screen.getByText('1 selected')).toBeTruthy()
  })

  it('does not open the dialog when editing the live value in place', () => {
    renderTags()
    fireEvent.click(within(screen.getByTestId('tag-row-1')).getByTitle('Click to edit'))
    expect(editHeading()).toBeNull()
    expect(screen.getByDisplayValue('12')).toBeTruthy()
  })

  it('leaves system tags and read-only users alone', () => {
    const { unmount } = renderTags()
    fireEvent.click(screen.getByText('SysHeartbeat'))
    expect(editHeading()).toBeNull()
    unmount()
    renderTags({ canManage: false })
    fireEvent.click(screen.getByText('Line Speed'))
    expect(editHeading()).toBeNull()
  })
})

describe('Tag toolbar (#198)', () => {
  it('keeps the search bar and the bulk action bar in a sticky toolbar', () => {
    renderTags()
    const toolbar = screen.getByTestId('tags-toolbar')
    expect(toolbar.className).toContain('sticky')
    expect(toolbar.className).toContain('top-0')
    expect(within(toolbar).getByPlaceholderText(/Search name/)).toBeTruthy()
    fireEvent.click(within(screen.getByTestId('tag-row-2')).getAllByRole('button')[0])
    expect(within(toolbar).getByText('1 selected')).toBeTruthy()
    expect(within(toolbar).getByRole('button', { name: 'Edit Fields' })).toBeTruthy()
  })
})

describe('New label color (#200)', () => {
  it('defaults to a color no label uses yet', () => {
    const labels: TagLabel[] = LABEL_COLORS.slice(0, 3).map((c, i) => ({ id: i + 1, name: `L${i}`, color: c, description: null }))
    renderTags({ labels })
    fireEvent.click(screen.getByRole('button', { name: /New Label/ }))
    const picker = document.querySelector('input[type="color"]') as HTMLInputElement
    expect(LABEL_COLORS.slice(0, 3)).not.toContain(picker.value)
    expect(LABEL_COLORS).toContain(picker.value)
  })
})

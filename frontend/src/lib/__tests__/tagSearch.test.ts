import { describe, it, expect } from 'vitest'
import { findTypedTag, searchTags, tagLabel } from '../tagSearch'

const tags = [
  { name: 'GVL.bCycling', display_name: 'Machine Cycling' },
  { name: 'GVL.iGoodCount', display_name: 'Good Bags' },
  { name: 'GVL.iRejects', display_name: null },
  { name: 'Count', display_name: 'Total Count' },
]

describe('tagLabel', () => {
  it('prefers the display name', () => {
    expect(tagLabel(tags[0])).toBe('Machine Cycling')
    expect(tagLabel(tags[2])).toBe('GVL.iRejects')
  })
})

describe('searchTags', () => {
  it('matches on display name, not only tag name (#204)', () => {
    expect(searchTags(tags, 'good bags').map(t => t.name)).toEqual(['GVL.iGoodCount'])
    expect(searchTags(tags, 'cycling').map(t => t.name)).toEqual(['GVL.bCycling'])
  })

  it('matches on tag name and ignores case', () => {
    expect(searchTags(tags, 'girej').map(t => t.name)).toEqual([])
    expect(searchTags(tags, 'IREJ').map(t => t.name)).toEqual(['GVL.iRejects'])
  })

  it('puts exact and leading matches first', () => {
    expect(searchTags(tags, 'count').map(t => t.name)).toEqual(['Count', 'GVL.iGoodCount'])
  })

  it('returns everything, sorted by the name people see, for an empty query', () => {
    expect(searchTags(tags, '  ').map(tagLabel)).toEqual(['Good Bags', 'GVL.iRejects', 'Machine Cycling', 'Total Count'])
  })
})

describe('findTypedTag', () => {
  it('finds a tag by its exact tag name or display name', () => {
    expect(findTypedTag(tags, 'gvl.icycling')).toBeUndefined()
    expect(findTypedTag(tags, 'gvl.bcycling')?.name).toBe('GVL.bCycling')
    expect(findTypedTag(tags, 'Good Bags ')?.name).toBe('GVL.iGoodCount')
    expect(findTypedTag(tags, '')).toBeUndefined()
  })
})

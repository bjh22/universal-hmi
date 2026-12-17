import { describe, it, expect } from 'vitest'
import { findOutOfRangeSetpoints, isOutOfRange, numericSetpoint, tagRangeText } from '../setpointRange'

const oven = { name: 'Oven.Temp', display_name: 'Oven Temp', min_value: 50, max_value: 250, engineering_units: '°C' }
const belt = { name: 'Belt.Speed', display_name: null, min_value: 0, max_value: null, engineering_units: null }
const count = { name: 'Batch.Count', display_name: null, min_value: null, max_value: 10, engineering_units: null }
const free = { name: 'Tank.Level', display_name: null, min_value: null, max_value: null, engineering_units: null }

describe('setpointRange', () => {
  it('describes the range, including one-sided and zero limits', () => {
    expect(tagRangeText(oven)).toBe('50 to 250 °C')
    expect(tagRangeText(belt)).toBe('at least 0')
    expect(tagRangeText(count)).toBe('at most 10')
    expect(tagRangeText(free)).toBeNull()
    expect(tagRangeText(undefined)).toBeNull()
  })

  it('only treats real numbers as numeric', () => {
    expect(numericSetpoint(5)).toBe(5)
    expect(numericSetpoint('7.5')).toBe(7.5)
    expect(numericSetpoint('')).toBeNull()
    expect(numericSetpoint(true)).toBeNull()
    expect(numericSetpoint('abc')).toBeNull()
  })

  it('flags values outside the limits, inclusive at the edges', () => {
    expect(isOutOfRange(oven, 50)).toBe(false)
    expect(isOutOfRange(oven, 250)).toBe(false)
    expect(isOutOfRange(oven, 251)).toBe(true)
    expect(isOutOfRange(oven, '49')).toBe(true)
    expect(isOutOfRange(belt, -1)).toBe(true)
    expect(isOutOfRange(count, 11)).toBe(true)
    expect(isOutOfRange(free, 1e9)).toBe(false)
    expect(isOutOfRange(oven, '')).toBe(false)
    expect(isOutOfRange(undefined, 1e9)).toBe(false)
  })

  it('lists each out-of-range setpoint by display name', () => {
    const errors = findOutOfRangeSetpoints(
      { 'Oven.Temp': 300, 'Belt.Speed': 3, 'Batch.Count': 12, 'Tank.Level': 99, 'Unknown': 1 },
      [oven, belt, count, free],
    )
    expect(errors).toEqual([
      'Oven Temp = 300 is outside its range (50 to 250 °C)',
      'Batch.Count = 12 is outside its range (at most 10)',
    ])
  })
})

/** Default color for a new tag label (#200). */
import { describe, it, expect } from 'vitest'
import { pickLabelColor, colorDistance } from '../labelColor'
import { LABEL_COLORS } from '../../components/settings/shared'

const BLUE = '#3b82f6'
const RED = '#ef4444'
const GREEN = '#10b981'
const INDIGO = '#6366f1'

describe('pickLabelColor', () => {
  it('starts with the first palette color when there are no labels', () => {
    expect(pickLabelColor(LABEL_COLORS, [])).toBe(LABEL_COLORS[0])
  })

  it('never repeats a color while an unused one is left', () => {
    const used: string[] = []
    for (let i = 0; i < LABEL_COLORS.length; i++) used.push(pickLabelColor(LABEL_COLORS, used))
    expect(new Set(used).size).toBe(LABEL_COLORS.length)
  })

  it('takes the least used color, not the next one in order', () => {
    // Every color used twice except green, which is used once
    const used = LABEL_COLORS.flatMap(c => (c === GREEN ? [c] : [c, c]))
    expect(pickLabelColor(LABEL_COLORS, used)).toBe(GREEN)
  })

  it('counts colors case-insensitively and ignores empty or custom non-hex values', () => {
    const used = [BLUE.toUpperCase(), null, undefined, 'not-a-color']
    expect(pickLabelColor(LABEL_COLORS, used)).not.toBe(BLUE)
  })

  it('among unused colors, picks the one most different from those in use', () => {
    // With only blue in use, indigo (close to blue) should not be next
    const next = pickLabelColor(LABEL_COLORS, [BLUE])
    expect(next).not.toBe(INDIGO)
    expect(colorDistance(next, BLUE)).toBeGreaterThan(colorDistance(INDIGO, BLUE))
  })

  it('treats a custom color as in use when judging distance', () => {
    // A custom red close to the palette red pushes the pick away from red
    const next = pickLabelColor(LABEL_COLORS, ['#e53935'])
    expect(next).not.toBe(RED)
  })
})

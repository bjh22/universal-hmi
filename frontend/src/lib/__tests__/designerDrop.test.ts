import { describe, it, expect } from 'vitest'
import { findDropContainer, placeInContainer, placeInGrid, pxToSpan, snapTo } from '../designerDrop'

describe('designerDrop', () => {
  it('finds the container under the pointer, preferring the one drawn last', () => {
    const containers = [
      { id: 'back', rect: { left: 0, top: 0, width: 300, height: 300 } },
      { id: 'front', rect: { left: 100, top: 100, width: 100, height: 100 } },
    ]
    expect(findDropContainer(150, 150, containers)).toBe('front')
    expect(findDropContainer(50, 50, containers)).toBe('back')
    expect(findDropContainer(400, 50, containers)).toBeNull()
  })

  it('snaps to a step', () => {
    expect(snapTo(13, 8)).toBe(16)
    expect(snapTo(11, 8)).toBe(8)
    expect(snapTo(11.4, 0)).toBe(11)
  })

  it('places a widget where it was dropped inside a container, at the grab point', () => {
    const place = placeInContainer({
      clientX: 160, clientY: 150, grabX: 10, grabY: 10,
      containerRect: { left: 100, top: 100, width: 400, height: 300 }, zoom: 1, w: 100, h: 60, snap: 8,
    })
    expect(place).toEqual({ x: 48, y: 40, w: 100, h: 60 })
  })

  it('keeps a dropped widget inside the container and no bigger than it', () => {
    const place = placeInContainer({
      clientX: 490, clientY: 390, grabX: 0, grabY: 0,
      containerRect: { left: 100, top: 100, width: 200, height: 100 }, zoom: 1, w: 500, h: 60, snap: 8,
    })
    expect(place.w).toBeLessThanOrEqual(200)
    expect(place.x + place.w).toBeLessThanOrEqual(200)
    expect(place.y + place.h).toBeLessThanOrEqual(100)
  })

  it('accounts for the designer zoom inside a container', () => {
    const place = placeInContainer({
      clientX: 100 + 80, clientY: 100 + 40, grabX: 0, grabY: 0,
      containerRect: { left: 100, top: 100, width: 400, height: 300 }, zoom: 0.5, w: 100, h: 60, snap: 8,
    })
    expect(place).toMatchObject({ x: 160, y: 80 })
  })

  it('turns pixel sizes into grid spans', () => {
    expect(pxToSpan(64, 64, 16)).toBe(1)
    expect(pxToSpan(144, 64, 16)).toBe(2)
    expect(pxToSpan(10, 64, 16)).toBe(1)
  })

  it('places a widget on the grid cell under the grab point', () => {
    const grid = {
      gridRect: { left: 0, top: 0, width: 1000, height: 800 }, zoom: 1, padding: 16,
      colWidth: 64, rowHeight: 80, gap: 16, cols: 12,
    }
    // Column pitch 80, row pitch 96, after the 16px padding
    const place = placeInGrid({ clientX: 16 + 3 * 80 + 5, clientY: 16 + 2 * 96 + 5, grabX: 0, grabY: 0, wCols: 2, hRows: 1, grid })
    expect(place).toEqual({ x: 3, y: 2, w: 2, h: 1 })
    // Never past the last column
    const edge = placeInGrid({ clientX: 990, clientY: 20, grabX: 0, grabY: 0, wCols: 4, hRows: 1, grid })
    expect(edge.x + edge.w).toBeLessThanOrEqual(12)
  })
})

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { Widget } from '../../../types';

vi.mock('../../../lib/api', () => ({
  api: new Proxy({}, { get: () => () => Promise.resolve([]) }),
}));

import { PropertyPanel } from '../PropertyPanel';

const button = (patch: Partial<Widget> = {}): Widget => ({
  id: 'btn1', type: 'command_button', x: 0, y: 0, w: 3, h: 1, props: { label: 'Go' }, ...patch,
});
const container: Widget = { id: 'box1', type: 'container', x: 0, y: 0, w: 6, h: 4, props: { title: 'Box' } };

function renderPanel(widget: Widget, layoutMode: 'grid' | 'absolute') {
  render(
    <PropertyPanel
      widget={widget}
      widgets={[container, widget]}
      layoutMode={layoutMode}
      onUpdateProps={() => {}}
      onUpdateWidget={() => {}}
      onDelete={() => {}}
      locked={false}
      onToggleLock={() => {}}
    />,
  );
}

function sizeInput(label: string): HTMLInputElement {
  const lbl = screen.getByText(label, { selector: 'label' });
  return lbl.parentElement!.querySelector('input') as HTMLInputElement;
}

describe('PropertyPanel width limit (#206)', () => {
  it('limits a top-level widget on a grid screen to 12 columns', () => {
    renderPanel(button(), 'grid');
    const w = sizeInput('Width');
    expect(w.max).toBe('12');
    expect(w.min).toBe('1');
  });

  it('sizes a widget inside a container on a grid screen in pixels with no 12 limit', () => {
    renderPanel(button({ parentId: 'box1', x: 8, y: 32, w: 160, h: 80 }), 'grid');
    const w = sizeInput('Width (px)');
    expect(w.max).toBe('');
    expect(w.min).toBe('40');
    expect(sizeInput('Height (px)').min).toBe('40');
    expect(screen.getByText('X (px)', { selector: 'label' })).toBeTruthy();
    expect(screen.queryByText('Width', { selector: 'label' })).toBeNull();
  });

  it('sizes widgets on a fixed resolution screen in pixels with no limit', () => {
    renderPanel(button({ w: 200, h: 60 }), 'absolute');
    expect(sizeInput('Width (px)').max).toBe('');
  });
});

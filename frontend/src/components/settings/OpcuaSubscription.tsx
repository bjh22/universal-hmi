/**
 * OPC UA live-value subscription: the Advanced settings on the data source form
 * and the status line under an OPC UA data source in the list.
 */
import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { Field, inputCls } from './shared';
import { TouchTextInput } from '../widgets/TouchTextInput';
import type { SubscriptionStatus } from '../../types';
import {
  DEFAULT_PUBLISHING_MS, DEFAULT_SAMPLING_MS, describeSubscription, intervalFrom, latencyFor,
} from '../../lib/opcuaSubscription';

/** Advanced section of the OPC UA data source form. */
export function OpcuaAdvancedFields({ config, onChange }: {
  config: Record<string, unknown>;
  onChange: (config: Record<string, unknown>) => void;
}) {
  const [open, setOpen] = useState(false);
  const publishing = intervalFrom(config, 'publishing_interval_ms', DEFAULT_PUBLISHING_MS);
  const sampling = intervalFrom(config, 'sampling_interval_ms', DEFAULT_SAMPLING_MS);
  const { typical, worst } = latencyFor(sampling, publishing);

  const setIntervalSetting = (key: string, v: string) => {
    const next = { ...config };
    if (v === '' || !(Number(v) > 0)) delete next[key];
    else next[key] = Number(v);
    onChange(next);
  };

  return (
    <fieldset className="border border-[var(--hmi-border)] rounded-lg p-3">
      <legend className="px-2">
        <button
          type="button"
          onClick={() => setOpen(o => !o)}
          className="flex items-center gap-1 text-xs text-[var(--hmi-text-secondary)] hover:text-[var(--hmi-text-primary)]"
          aria-expanded={open}
        >
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />} Advanced
        </button>
      </legend>
      {open && (
        <div className="space-y-3">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <Field label="Publishing interval (ms)">
              <TouchTextInput
                type="number"
                min={1}
                value={config.publishing_interval_ms != null ? String(config.publishing_interval_ms) : ''}
                onChange={v => setIntervalSetting('publishing_interval_ms', v)}
                className={inputCls}
                placeholder={String(DEFAULT_PUBLISHING_MS)}
                title="Publishing interval (ms)"
              />
            </Field>
            <Field label="Sampling interval (ms)">
              <TouchTextInput
                type="number"
                min={1}
                value={config.sampling_interval_ms != null ? String(config.sampling_interval_ms) : ''}
                onChange={v => setIntervalSetting('sampling_interval_ms', v)}
                className={inputCls}
                placeholder={String(DEFAULT_SAMPLING_MS)}
                title="Sampling interval (ms)"
              />
            </Field>
          </div>
          <p className="text-xs text-[var(--hmi-text-secondary)]" data-testid="opcua-latency">
            A change in the PLC reaches the screen in about {typical} ms, and at most about {worst} ms.
          </p>
          <p className="text-xs text-[var(--hmi-text-muted)]">
            Sampling is how often the PLC checks each value. Publishing is how often it sends the changes.
            The PLC may raise either one to its own minimum; the status line in the list shows what it allowed.
            After saving, press Reconnect on the data source for new values to take effect.
          </p>
        </div>
      )}
    </fieldset>
  );
}

/** Status line under an OPC UA data source in the list. */
export function SubscriptionStatusLine({ status }: { status: SubscriptionStatus }) {
  return (
    <div className="mt-1 space-y-0.5" data-testid="subscription-status">
      {describeSubscription(status).map((line, i) => (
        <div
          key={i}
          className={`text-xs break-words ${line.problem ? 'text-amber-400' : 'text-[var(--hmi-text-muted)]'}`}
        >
          {line.text}
        </div>
      ))}
    </div>
  );
}

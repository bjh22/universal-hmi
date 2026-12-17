import { useEffect, useState, useCallback } from 'react';
import { Save } from 'lucide-react';
import { api } from '../../lib/api';
import { TouchTextInput } from '../widgets/TouchTextInput';
import { TagSelect } from './TagSelect';
import { tagLabel } from '../../lib/tagSearch';
import type { Tag, ProductionSettings as ProductionSettingsType } from '../../types';

const inputCls = 'w-full bg-slate-700 border border-slate-600 rounded-md px-3 py-2 text-sm text-slate-200 outline-none focus:border-blue-500';

export function ProductionSettingsTab() {
  const [settings, setSettings] = useState<ProductionSettingsType>({
    good_count_tag: null,
    reject_fault_tags: [],

    cycling_tag: null,
    downtime_exception_tags: [],
    target_rate: null,
    machine_status_tag: null,
    cycle_start_tag: null,
    reset_tag: null,
    alarm_marquee_speed: null,
  });
  const [tags, setTags] = useState<Tag[]>([]);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState('');

  useEffect(() => {
    api.getProductionSettings().then(setSettings).catch(() => {});
    api.getTags().then(setTags).catch(() => {});
  }, []);

  const intTags = tags.filter(t => t.data_type === 'int' || t.data_type === 'float');
  const boolTags = tags.filter(t => t.data_type === 'bool');
  // Sorted by the name people see, so the checkbox lists read in display-name order (#205)
  const alarmTags = tags.filter(t => t.alarm_enabled).sort((a, b) => tagLabel(a).localeCompare(tagLabel(b)));

  const handleSave = useCallback(async () => {
    setSaving(true);
    setMsg('');
    try {
      const result = await api.updateProductionSettings(settings);
      setSettings(result);
      setMsg('Settings saved');
    } catch {
      setMsg('Failed to save');
    }
    setSaving(false);
  }, [settings]);

  const toggleTag = useCallback((list: string[], tag: string): string[] => {
    return list.includes(tag) ? list.filter(t => t !== tag) : [...list, tag];
  }, []);

  return (
    <div className="max-w-2xl">
      <div className="mb-6">
        <h2 className="text-base font-semibold text-slate-100">Production Tracking</h2>
        <p className="text-xs text-slate-400 mt-0.5">
          Configure machine state detection, count tracking, reject detection, and downtime monitoring.
        </p>
      </div>

      {/* Cycling Tag */}
      <div className="mb-6">
        <label className="block text-sm font-medium text-slate-200 mb-1">Cycling Tag</label>
        <p className="text-xs text-slate-400 mb-2">
          A boolean tag that indicates the machine is actively cycling. When true, the machine is counted as running (uptime).
        </p>
        <TagSelect
          value={settings.cycling_tag}
          onChange={v => setSettings({ ...settings, cycling_tag: v })}
          tags={boolTags}
          noneLabel="None (uptime = total - downtime)"
          label="Cycling Tag"
          className={inputCls}
        />
      </div>

      {/* Good Count Tag */}
      <div className="mb-6">
        <label className="block text-sm font-medium text-slate-200 mb-1">Good Count Tag</label>
        <p className="text-xs text-slate-400 mb-2">
          A counter tag from the PLC. The system computes the delta over the reporting timeframe to determine production count.
        </p>
        <TagSelect
          value={settings.good_count_tag}
          onChange={v => setSettings({ ...settings, good_count_tag: v })}
          tags={intTags}
          noneLabel="None"
          label="Good Count Tag"
          className={inputCls}
        />
      </div>

      {/* Target Rate */}
      <div className="mb-6">
        <label className="block text-sm font-medium text-slate-200 mb-1">Target Rate (bags/hr)</label>
        <p className="text-xs text-slate-400 mb-2">
          Target production rate used for OEE performance calculation. Performance = actual rate / target rate.
        </p>
        <TouchTextInput
          type="number"
          value={settings.target_rate != null ? String(settings.target_rate) : ''}
          onChange={v => setSettings({ ...settings, target_rate: v ? parseFloat(v) : null })}
          placeholder="e.g. 100"
          title="Target Rate"
          units="bags/hr"
          min={0}
          className={inputCls + ' max-w-xs'}
        />
      </div>

      {/* Reject Fault Tags */}
      <div className="mb-6">
        <label className="block text-sm font-medium text-slate-200 mb-1">Reject Fault Tags</label>
        <p className="text-xs text-slate-400 mb-2">
          Alarm-enabled tags that indicate a rejected product. Each alarm activation within the reporting timeframe increments the reject count.
        </p>
        {alarmTags.length === 0 ? (
          <div className="text-xs text-slate-500 py-3 bg-slate-800 rounded-lg px-3 border border-slate-700">
            No alarm-enabled tags found. Configure tags with alarms in the Tags settings first.
          </div>
        ) : (
          <>
            <div className="flex items-center justify-end gap-2 mb-1">
              <button type="button" onClick={() => setSettings({ ...settings, reject_fault_tags: alarmTags.map(t => t.name) })} className="text-xs text-blue-400 hover:text-blue-300">Select All</button>
              <span className="text-slate-600">|</span>
              <button type="button" onClick={() => setSettings({ ...settings, reject_fault_tags: [] })} className="text-xs text-blue-400 hover:text-blue-300">Select None</button>
            </div>
            <div className="bg-slate-800 rounded-lg border border-slate-700 max-h-48 overflow-y-auto">
              {alarmTags.map(t => (
                <label key={t.id} className="flex items-center gap-2 px-3 py-2 hover:bg-slate-700/50 cursor-pointer text-sm">
                  <input
                    type="checkbox"
                    checked={settings.reject_fault_tags.includes(t.name)}
                    onChange={() => setSettings({
                      ...settings,
                      reject_fault_tags: toggleTag(settings.reject_fault_tags, t.name),
                    })}
                    className="rounded border-slate-600"
                  />
                  <span className="text-slate-200">{tagLabel(t)}</span>
                  {t.display_name && <span className="text-slate-500 font-mono text-xs">{t.name}</span>}
                </label>
              ))}
            </div>
          </>
        )}
      </div>

      {/* Downtime Exception Tags */}
      <div className="mb-6">
        <label className="block text-sm font-medium text-slate-200 mb-1">Downtime Exception Tags</label>
        <p className="text-xs text-slate-400 mb-2">
          Fault tags in this list cap their downtime contribution at 5 minutes per occurrence. Time beyond 5 minutes counts as idle instead of downtime.
        </p>
        {alarmTags.length === 0 ? (
          <div className="text-xs text-slate-500 py-3 bg-slate-800 rounded-lg px-3 border border-slate-700">
            No alarm-enabled tags found.
          </div>
        ) : (
          <>
            <div className="flex items-center justify-end gap-2 mb-1">
              <button type="button" onClick={() => setSettings({ ...settings, downtime_exception_tags: alarmTags.map(t => t.name) })} className="text-xs text-blue-400 hover:text-blue-300">Select All</button>
              <span className="text-slate-600">|</span>
              <button type="button" onClick={() => setSettings({ ...settings, downtime_exception_tags: [] })} className="text-xs text-blue-400 hover:text-blue-300">Select None</button>
            </div>
            <div className="bg-slate-800 rounded-lg border border-slate-700 max-h-48 overflow-y-auto">
              {alarmTags.map(t => (
                <label key={t.id} className="flex items-center gap-2 px-3 py-2 hover:bg-slate-700/50 cursor-pointer text-sm">
                  <input
                    type="checkbox"
                    checked={settings.downtime_exception_tags.includes(t.name)}
                    onChange={() => setSettings({
                      ...settings,
                      downtime_exception_tags: toggleTag(settings.downtime_exception_tags, t.name),
                    })}
                    className="rounded border-slate-600"
                  />
                  <span className="text-slate-200">{tagLabel(t)}</span>
                  {t.display_name && <span className="text-slate-500 font-mono text-xs">{t.name}</span>}
                </label>
              ))}
            </div>
          </>
        )}
      </div>

      {/* Top Bar Controls */}
      <div className="mb-6 pt-6 border-t border-slate-700">
        <h2 className="text-base font-semibold text-slate-100">Top Bar Controls</h2>
        <p className="text-xs text-slate-400 mt-0.5 mb-4">
          Machine status indicator and control buttons displayed in the top bar when no alarms are active.
        </p>

        {/* Machine Status Tag */}
        <div className="mb-4">
          <label className="block text-sm font-medium text-slate-200 mb-1">Machine Status Tag</label>
          <p className="text-xs text-slate-400 mb-2">
            Tag whose value is displayed as a status indicator in the top bar (e.g. Running, Stopped, Faulted, Idle).
          </p>
          <TagSelect
            value={settings.machine_status_tag}
            onChange={v => setSettings({ ...settings, machine_status_tag: v })}
            tags={tags}
            noneLabel="None"
            label="Machine Status Tag"
            className={inputCls}
          />
        </div>

        {/* Cycle Start Tag */}
        <div className="mb-4">
          <label className="block text-sm font-medium text-slate-200 mb-1">Cycle Start Tag</label>
          <p className="text-xs text-slate-400 mb-2">
            Boolean tag written to true when the Cycle Start button is pressed.
          </p>
          <TagSelect
            value={settings.cycle_start_tag}
            onChange={v => setSettings({ ...settings, cycle_start_tag: v })}
            tags={boolTags}
            noneLabel="None"
            label="Cycle Start Tag"
            className={inputCls}
          />
        </div>

        {/* Reset Tag */}
        <div className="mb-4">
          <label className="block text-sm font-medium text-slate-200 mb-1">Reset Tag</label>
          <p className="text-xs text-slate-400 mb-2">
            Boolean tag written to true when the Reset button is pressed.
          </p>
          <TagSelect
            value={settings.reset_tag}
            onChange={v => setSettings({ ...settings, reset_tag: v })}
            tags={boolTags}
            noneLabel="None"
            label="Reset Tag"
            className={inputCls}
          />
        </div>
      </div>

      {/* Alarm Marquee Speed */}
      <div className="mb-4">
        <label className="block text-sm font-medium text-slate-200 mb-1">Alarm Scroll Speed</label>
        <p className="text-xs text-slate-400 mb-2">
          Controls how fast the alarm marquee scrolls. Lower = faster. Default is 8. Scroll speed is consistent regardless of how many alarms are active.
        </p>
        <TouchTextInput
          type="number"
          value={settings.alarm_marquee_speed != null ? String(settings.alarm_marquee_speed) : ''}
          onChange={v => setSettings({ ...settings, alarm_marquee_speed: v ? parseInt(v, 10) : null })}
          placeholder="8"
          title="Alarm Scroll Speed"
          units="seconds"
          min={1}
          max={60}
          className={inputCls + ' max-w-xs'}
        />
      </div>

      {/* Save */}
      <div className="flex items-center gap-3">
        <button
          onClick={handleSave}
          disabled={saving}
          className="flex items-center gap-1.5 px-4 py-2 bg-[var(--hmi-accent)] hover:opacity-90 text-white rounded-lg text-sm font-medium disabled:opacity-50"
        >
          <Save size={16} /> {saving ? 'Saving...' : 'Save Settings'}
        </button>
        {msg && <span className={`text-sm ${msg.includes('Failed') ? 'text-red-400' : 'text-green-400'}`}>{msg}</span>}
      </div>
    </div>
  );
}

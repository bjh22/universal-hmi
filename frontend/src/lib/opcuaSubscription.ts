/**
 * OPC UA live-value subscription helpers: PLC-to-screen time for the chosen
 * intervals, and the wording of the status line under an OPC UA data source.
 */
import type { SubscriptionStatus } from '../types';

/** Defaults the backend uses when a setting is blank. */
export const DEFAULT_PUBLISHING_MS = 100;
export const DEFAULT_SAMPLING_MS = 100;

/**
 * PLC-to-screen time for the given intervals, in ms.
 * Typical: half of each interval plus about 50 ms for the network, the 50 ms
 * send window and the browser. Worst: both intervals in full plus about 90 ms.
 */
export function latencyFor(samplingMs: number, publishingMs: number): { typical: number; worst: number } {
  const typical = Math.round((samplingMs / 2 + publishingMs / 2 + 50) / 10) * 10;
  const worst = Math.ceil((samplingMs + publishingMs + 90) / 50) * 50;
  return { typical, worst };
}

export function intervalFrom(config: Record<string, unknown>, key: string, fallback: number): number {
  const n = Number(config[key]);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

const LIMIT_NAMES: Record<string, string> = {
  MaxMonitoredItemsPerCall: 'items per call',
  MaxMonitoredItemsPerSubscription: 'items per subscription',
  MaxMonitoredItems: 'items in total',
  MaxSubscriptions: 'subscriptions',
  MaxSubscriptionsPerSession: 'subscriptions per session',
  MaxNodesPerRead: 'nodes per read',
  MaxSessions: 'sessions',
};

/** Lines for the status under an OPC UA data source. The first flag marks a problem. */
export function describeSubscription(s: SubscriptionStatus): { text: string; problem: boolean }[] {
  if (s.error) return [{ text: s.error, problem: true }];
  const lines: { text: string; problem: boolean }[] = [];
  const n = (v: number) => v.toLocaleString('en-US');

  lines.push({
    text: s.refused > 0
      ? `Subscribed to ${n(s.subscribed)} tags, ${n(s.refused)} refused`
      : `Subscribed to ${n(s.subscribed)} tags`,
    problem: s.refused > 0,
  });
  for (const [reason, count] of Object.entries(s.refused_reasons)) {
    lines.push({ text: `${n(count)} refused: ${reason}`, problem: true });
  }
  const addresses = s.refused_addresses ?? [];
  if (addresses.length > 0) {
    const more = s.refused - addresses.length;
    lines.push({
      text: `Refused: ${addresses.join(', ')}${more > 0 ? ` and ${n(more)} more` : ''}`,
      problem: true,
    });
  }

  const revised = s.revised_publishing_interval_ms;
  if (revised != null && Math.round(revised) !== Math.round(s.publishing_interval_ms)) {
    lines.push({
      text: `Updates every ${Math.round(revised)} ms (asked for ${Math.round(s.publishing_interval_ms)} ms; the PLC set ${Math.round(revised)} ms), sampling ${Math.round(s.sampling_interval_ms)} ms`,
      problem: false,
    });
  } else {
    lines.push({
      text: `Updates every ${Math.round(s.publishing_interval_ms)} ms, sampling ${Math.round(s.sampling_interval_ms)} ms`,
      problem: false,
    });
  }

  const limits = Object.entries(s.server_limits)
    .filter(([, v]) => v != null && v > 0)
    .map(([k, v]) => `${n(v as number)} ${LIMIT_NAMES[k] ?? k}`);
  lines.push({ text: limits.length ? `PLC limits: ${limits.join(', ')}` : 'PLC reports no limits', problem: false });
  return lines;
}

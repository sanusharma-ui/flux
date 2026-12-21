import type { TraceEvent } from "../src/shared/types";
export const HISTORY_LIMIT: number;
export function isError(event: TraceEvent): boolean;
export function summarize(events: TraceEvent[]): {
  delivered?: number; verified?: number;
  issues: number; errors: number; warnings: number; clicks: number; failed: number;
  retries: number; recovered: number; blocked: number; dropped: number;
};
export function summaryText(stats: ReturnType<typeof summarize>): string;

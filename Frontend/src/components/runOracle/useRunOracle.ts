import { useCallback, useEffect, useState } from 'react';
import { runOracleApi } from './api';
import type { RunCtx, RunOracleState, WriteResult } from './types';

export interface RunOracleHook {
  state: RunOracleState | null;
  loading: boolean;
  error: string | null;
  /** bumps after every write so the results table reloads */
  revision: number;
  reload: () => Promise<void>;
  /** Run a write; reloads state afterwards and tells the caller (Stage 5 / 6) that results changed. */
  write: <T extends WriteResult>(fn: () => Promise<T>) => Promise<T | null>;
  busy: boolean;
  lastWrite: WriteResult | null;
  /** results changed outside a write (e.g. Power BI Desktop uploaded them): reload the table */
  bump: () => void;
}

export function useRunOracle(ctx: RunCtx, onChanged?: () => void): RunOracleHook {
  const [state, setState] = useState<RunOracleState | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [lastWrite, setLastWrite] = useState<WriteResult | null>(null);

  const reload = useCallback(async () => {
    try {
      setState(await runOracleApi.state(ctx));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [ctx.projectId, ctx.applicationId, ctx.runId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { setLoading(true); void reload(); }, [reload]);

  const write = useCallback(async <T extends WriteResult>(fn: () => Promise<T>): Promise<T | null> => {
    setBusy(true);
    setError(null);
    try {
      const out = await fn();
      setLastWrite(out);
      await reload();
      setRevision((r) => r + 1);
      onChanged?.();
      return out;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    } finally {
      setBusy(false);
    }
  }, [reload, onChanged]);

  const bump = useCallback(() => { setRevision((r) => r + 1); onChanged?.(); }, [onChanged]);

  return { state, loading, error, revision, reload, write, busy, lastWrite, bump };
}
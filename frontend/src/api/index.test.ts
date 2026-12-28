import { test, expect, mock } from "bun:test";
import { api } from "./client";
import { bankSyncApi, forecastApi } from "./index";

test("syncNow posts with a 300000 ms timeout instead of the 12s client default", async () => {
  const post = mock(() => Promise.resolve({ data: { imported: 0, skipped_duplicates: 0 } }));
  const original = api.post;
  (api as any).post = post;
  try {
    await bankSyncApi.syncNow();
  } finally {
    (api as any).post = original;
  }
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith("/bank-sync/sync-now", undefined, { timeout: 300_000 });
});

test("forecast range, quarters and multiYear send include_auto_transfers only when true", async () => {
  const get = mock(() => Promise.resolve({ data: [] }));
  const original = api.get;
  (api as any).get = get;
  try {
    await forecastApi.range(1, "2026-01-01", "2026-01-31");
    await forecastApi.quarters(1, 2026);
    await forecastApi.multiYear(1, 2026, 2);
    await forecastApi.range(1, "2026-01-01", "2026-01-31", true);
    await forecastApi.quarters(1, 2026, true);
    await forecastApi.multiYear(1, 2026, 2, true);
  } finally {
    (api as any).get = original;
  }
  const params = (get.mock.calls as any[]).map((c) => c[1].params);
  for (const p of params.slice(0, 3)) expect("include_auto_transfers" in p).toBe(false);
  for (const p of params.slice(3)) expect(p.include_auto_transfers).toBe(true);
});

test("scenario quarters and combined savings send include_auto_transfers only when true", async () => {
  const get = mock(() => Promise.resolve({ data: [] }));
  const post = mock(() => Promise.resolve({ data: [] }));
  const [origGet, origPost] = [api.get, api.post];
  (api as any).get = get;
  (api as any).post = post;
  try {
    await forecastApi.quartersWithScenarioId(1, 2026, 5);
    await forecastApi.quartersWithScenarioId(1, 2026, 5, true);
    await forecastApi.combinedSavings(2026, 1);
    await forecastApi.combinedSavings(2026, 1, true);
  } finally {
    (api as any).get = origGet;
    (api as any).post = origPost;
  }
  const bodies = (post.mock.calls as any[]).map((c) => c[1]);
  expect("include_auto_transfers" in bodies[0]).toBe(false);
  expect(bodies[1].include_auto_transfers).toBe(true);
  const params = (get.mock.calls as any[]).map((c) => c[1].params);
  expect("include_auto_transfers" in params[0]).toBe(false);
  expect(params[1].include_auto_transfers).toBe(true);
});

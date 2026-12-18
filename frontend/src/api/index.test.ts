import { test, expect, mock } from "bun:test";
import { api } from "./client";
import { bankSyncApi } from "./index";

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

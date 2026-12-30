export { api } from "./client";

import { api } from "./client";

// ── Auth ─────────────────────────────────────────────────────────────────────
export const authApi = {
  login: (username: string, password: string) =>
    api.post("/auth/login", { username, password }).then((r) => r.data),
  register: (username: string, password: string, display_name: string) =>
    api.post("/auth/register", { username, password, display_name }).then((r) => r.data),
  me: () => api.get("/auth/me").then((r) => r.data),
  updateMe: (data: object) => api.patch("/auth/me", data).then((r) => r.data),
  changePassword: (data: { current_password: string; new_password: string }) =>
    api.patch("/auth/me/password", data),
  deleteAccount: (data: { password: string }) => api.delete("/auth/me", { data }),
  sendTestEmail: () => api.post("/auth/me/send-test-email"),
  forgotPassword: (username: string) =>
    api.post("/auth/forgot-password", { username }),
  resetPassword: (token: string, new_password: string) =>
    api.post("/auth/reset-password", { token, new_password }),
  resetPasswordWithCode: (username: string, code: string, new_password: string) =>
    api.post("/auth/reset-password-with-code", { username, code, new_password }),
  generateRecoveryCode: (): Promise<{ code: string; created_at: string }> =>
    api.post("/auth/me/recovery-code").then((r) => r.data),
};

// ── Accounts ──────────────────────────────────────────────────────────────────
export const accountsApi = {
  list: () => api.get("/accounts").then((r) => r.data),
  // Every active account's balance with pending, the sidebar total and the
  // month's change, all figured by the backend.
  balances: () => api.get("/accounts/balances").then((r) => r.data),
  // Checking minus card statements due, with its receipt.
  netPosition: () => api.get("/accounts/net-position").then((r) => r.data),
  get: (id: number) => api.get(`/accounts/${id}`).then((r) => r.data),
  create: (data: object) => api.post("/accounts", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/accounts/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/accounts/${id}`),
  // The bank's own pending (not yet posted) list for a Plaid-fed checking
  // account; empty for any other account.
  // The Transactions page's Balance column: balance_after for each pending and
  // posted row of one account, figured by the backend.
  runningBalance: (id: number, start: string) =>
    api.get(`/accounts/${id}/running-balance`, { params: { start } }).then((r) => r.data),
  pendingTransactions: (id: number) => api.get(`/accounts/${id}/pending-transactions`).then((r) => r.data),
};

// ── Bank Sync (SimpleFIN + Plaid) ────────────────────────────────────────────
// A SimpleFIN sync takes 25s to several minutes, well past the shared client's 12s timeout.
const SYNC_NOW_TIMEOUT_MS = 300_000;

export const bankSyncApi = {
  connect: (setup_token: string) => api.post("/bank-sync/connect", { setup_token }).then((r) => r.data),
  // `data` carries switch_existing: true when the caller is re-submitting
  // after a 409 told them another connection already owns this target.
  link: (connectionId: number, data: object) => api.post(`/bank-sync/${connectionId}/link`, data).then((r) => r.data),
  // Re-fetch the accounts discovered on an existing connection. `connect`
  // returns them exactly once and the setup token is spent by then, so this is
  // the only way back to the mapping UI without buying a new token.
  accounts: (connectionId: number) => api.get(`/bank-sync/${connectionId}/accounts`).then((r) => r.data),
  status: () => api.get("/bank-sync/status").then((r) => r.data),
  syncNow: () => api.post("/bank-sync/sync-now", undefined, { timeout: SYNC_NOW_TIMEOUT_MS }).then((r) => r.data),
  schedulerStatus: () => api.get("/bank-sync/scheduler-status").then((r) => r.data),
  // connection_id present (and owned, provider="plaid") requests an
  // update-mode token for reconnecting; omitted requests a token for a
  // brand-new Plaid connection.
  plaidLinkToken: (connectionId?: number) =>
    api.post("/bank-sync/plaid/link-token", { connection_id: connectionId }).then((r) => r.data),
  plaidExchange: (publicToken: string) =>
    api.post("/bank-sync/plaid/exchange", { public_token: publicToken }).then((r) => r.data),
  plaidFirstImport: (connectionId: number, confirm: boolean) =>
    api.post(`/bank-sync/${connectionId}/plaid/first-import`, null, { params: { confirm } }).then((r) => r.data),
  disconnect: (connectionId: number) => api.delete(`/bank-sync/${connectionId}`),
};

// ── Server settings (admin only) ──────────────────────────────────────────────
export const merchantsApi = {
  listAliases: () => api.get("/merchants/aliases").then((r) => r.data),
  createAlias: (data: object) => api.post("/merchants/aliases", data).then((r) => r.data),
  removeAlias: (id: number) => api.delete(`/merchants/aliases/${id}`),
};

export const appSettingsApi = {
  get: () => api.get("/settings").then((r) => r.data),
  update: (data: object) => api.patch("/settings", data).then((r) => r.data),
  testEmail: () => api.post("/settings/test-email").then((r) => r.data),
  runDailySummary: (toSelfOnly: boolean, includeDigest: boolean) =>
    api.post("/settings/run-daily-summary", null,
      { params: { to_self_only: toSelfOnly, include_digest: includeDigest } }).then((r) => r.data),
};

// ── Bill amount overrides ────────────────────────────────────────────────────
export const billOverridesApi = {
  list: (upcomingOnly = true) =>
    api.get("/bill-overrides", { params: { upcoming_only: upcomingOnly } }).then((r) => r.data),
  upsert: (data: object) => api.post("/bill-overrides", data).then((r) => r.data),
  remove: (id: number) => api.delete(`/bill-overrides/${id}`),
};

// ── Categories ────────────────────────────────────────────────────────────────
export const categoriesApi = {
  list: () => api.get("/categories").then((r) => r.data),
  create: (data: object) => api.post("/categories", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/categories/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/categories/${id}`),
};

// ── Household Members ────────────────────────────────────────────────────────
export const householdMembersApi = {
  list: () => api.get("/household-members").then((r) => r.data),
  create: (data: { name: string }) => api.post("/household-members", data).then((r) => r.data),
  update: (id: number, data: { name: string }) => api.patch(`/household-members/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/household-members/${id}`),
};

// ── Recurring ─────────────────────────────────────────────────────────────────
export const recurringApi = {
  list: (activeOnly = true) => api.get("/recurring", { params: { active_only: activeOnly } }).then((r) => r.data),
  create: (data: object) => api.post("/recurring", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/recurring/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/recurring/${id}`),
  linkPattern: (itemId: number, data: object) =>
    api.post(`/recurring/${itemId}/link-pattern`, data).then((r) => r.data),
  suggestions: (minOccurrences = 2) =>
    api.get("/recurring/suggestions", { params: { min_occurrences: minOccurrences } }).then((r) => r.data),
  breakdown: () => api.get("/recurring/breakdown").then((r) => r.data),
  triage: () => api.get("/recurring/triage").then((r) => r.data),
  triageClassify: (data: { category_id: number; recurring_item_id?: number; pattern_key?: string }) =>
    api.post("/recurring/triage/classify", data).then((r) => r.data),
  triageDismiss: (patternKey: string) =>
    api.post("/recurring/triage/dismiss", { pattern_key: patternKey }).then((r) => r.data),
  triageDuplicate: (keepId: number, deactivateId: number) =>
    api.post("/recurring/triage/duplicate", { keep_id: keepId, deactivate_id: deactivateId }).then((r) => r.data),
  billsToConfirm: () => api.get("/recurring/bills-to-confirm").then((r) => r.data),
  amountDrift: () => api.get("/recurring/amount-drift").then((r) => r.data),
  answerAmountDrift: (id: number, action: "update" | "keep" | "varies") =>
    api.post(`/recurring/${id}/amount-drift`, { action }).then((r) => r.data),
  monthSummary: (year: number, month: number) =>
    api.get("/recurring/month-summary", { params: { year, month } }).then((r) => r.data),
  upcoming: (days = 30) => api.get("/recurring/upcoming", { params: { days } }).then((r) => r.data),
  // Per-item, per-month Matched/Pending/Skipped read for floating items
  // (Task 5). matched_amount/variance come straight from the response --
  // never computed client-side.
  floatingStatus: (year: number, month: number) =>
    api.get("/recurring/floating-status", { params: { year, month } }).then((r) => r.data),
  skipMonth: (itemId: number, year: number, month: number) =>
    api.post(`/recurring/${itemId}/skip`, { year, month }).then((r) => r.data),
  unskipMonth: (itemId: number, year: number, month: number) =>
    api.delete(`/recurring/${itemId}/skip`, { params: { year, month } }).then((r) => r.data),
  // Floor/emergency-fund/surplus + cut-list for "what if income stopped"
  // scenarios (Task 2's /recurring/contingency).
  contingency: () => api.get("/recurring/contingency").then((r) => r.data),
  contingencyPause: (itemId: number) => api.post(`/recurring/${itemId}/contingency-pause`).then((r) => r.data),
  contingencyUnpause: (itemId: number) => api.delete(`/recurring/${itemId}/contingency-pause`),
};

// ── Forecast ──────────────────────────────────────────────────────────────────
export const forecastApi = {
  // includeAutoTransfers previews the Checking level rule's top-ups. Sent only
  // when true: the server leaves the rule out of every number until accepted.
  range: (accountId: number, start: string, end: string, includeAutoTransfers = false) =>
    api.get("/forecast", {
      params: { account_id: accountId, start, end, ...(includeAutoTransfers ? { include_auto_transfers: true } : {}) },
    }).then((r) => r.data),
  quarters: (accountId: number, year: number, includeAutoTransfers = false) =>
    api.get("/forecast/quarters", {
      params: { account_id: accountId, year, ...(includeAutoTransfers ? { include_auto_transfers: true } : {}) },
    }).then((r) => r.data),
  // No client-side override-list variant on purpose. Sending raw deltas skips
  // the server's resolver, which is the only place that knows a committed
  // scenario resolves to nothing -- and it cannot express proposed items at
  // all. Always identify the scenario by id.
  quartersWithScenarioId: (accountId: number, year: number, scenarioId: number, includeAutoTransfers = false) =>
    api.post("/forecast/quarters-scenario", {
      account_id: accountId, year, scenario_id: scenarioId,
      ...(includeAutoTransfers ? { include_auto_transfers: true } : {}),
    }).then((r) => r.data),
  combinedSavings: (year: number, years: number, includeAutoTransfers = false) =>
    api.get("/forecast/combined-savings", { params: { year, years, ...(includeAutoTransfers ? { include_auto_transfers: true } : {}) } }).then((r) => r.data),
  multiYear: (accountId: number, startYear: number, years: number, includeAutoTransfers = false) =>
    api.get("/forecast/multi-year", {
      params: { account_id: accountId, start_year: startYear, years, ...(includeAutoTransfers ? { include_auto_transfers: true } : {}) },
    }).then((r) => r.data),
  monthlySummary: (accountId: number, year: number, month: number) =>
    api.get("/forecast/monthly-summary", { params: { account_id: accountId, year, month } }).then((r) => r.data),
  risk: (accountId: number, days?: number) =>
    api.get("/forecast/risk", { params: { account_id: accountId, days } }).then((r) => r.data),
  balanceFlow: (accountId: number) =>
    api.get("/forecast/balance-flow", { params: { account_id: accountId } }).then((r) => r.data),
  // null when the month has no saved start-of-month forecast (404).
  baseline: (accountId: number, year: number, month: number) =>
    api.get("/forecast/baseline", { params: { account_id: accountId, year, month } })
      .then((r) => r.data)
      .catch((e) => (e?.response?.status === 404 ? null : Promise.reject(e))),
};

// ── Transactions ──────────────────────────────────────────────────────────────
export const transactionsApi = {
  list: (params?: object) => api.get("/transactions", { params }).then((r) => r.data),
  create: (data: object) => api.post("/transactions", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/transactions/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/transactions/${id}`),
  // Debug-only -- 404s whenever debug_capture_raw_bank_data was off at sync
  // time, which is the normal case. Callers treat a 404 as "no raw data",
  // not an error.
  raw: (externalId: string) => api.get(`/transactions/raw/${encodeURIComponent(externalId)}`).then((r) => r.data),
};

// ── Budget ────────────────────────────────────────────────────────────────────
export const budgetApi = {
  list: (year: number) => api.get("/budget", { params: { year } }).then((r) => r.data),
  upsert: (data: object) => api.post("/budget", data).then((r) => r.data),
  overview: (year: number, month: number) =>
    api.get("/budget/overview", { params: { year, month } }).then((r) => r.data),
  applyRollover: (year: number, month: number) =>
    api.post(`/budget/rollover/${year}/${month}`).then((r) => r.data),
  setCategoryRollover: (categoryId: number, enabled: boolean) =>
    api.patch(`/budget/categories/${categoryId}/rollover`, { rollover_enabled: enabled }).then((r) => r.data),
  categoryBreakdown: (categoryId: number, year: number, month: number) =>
    api.get("/budget/category-breakdown", { params: { category_id: categoryId, year, month } }).then((r) => r.data),
  // The chart's collapsed "Everything else" band: several exact categories.
  categoryBreakdownByIds: (categoryIds: number[], year: number, month: number) =>
    api.get("/budget/category-breakdown", {
      params: { year, month },
      paramsSerializer: () => {
        const q = new URLSearchParams({ year: String(year), month: String(month) });
        categoryIds.forEach((id) => q.append("category_ids", String(id)));
        return q.toString();
      },
    }).then((r) => r.data),
  remove: (allocationId: number) => api.delete(`/budget/${allocationId}`),
  plan: (year: number, month: number) =>
    api.get("/budget/plan", { params: { year, month } }).then((r) => r.data),
};

// ── Credit Cards ──────────────────────────────────────────────────────────────
export const cardsApi = {
  list: () => api.get("/credit-cards").then((r) => r.data),
  create: (data: object) => api.post("/credit-cards", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/credit-cards/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/credit-cards/${id}`),
  pay: (id: number, data: object) => api.post(`/credit-cards/${id}/payment`, data).then((r) => r.data),
  markPaymentSent: (id: number) => api.post(`/credit-cards/${id}/mark-payment-sent`).then((r) => r.data),
  clearPaymentSent: (id: number) => api.post(`/credit-cards/${id}/clear-payment-sent`).then((r) => r.data),
  transactions: (id: number, params?: object) =>
    api.get(`/credit-cards/${id}/transactions`, { params }).then((r) => r.data),
  pendingTransactions: () => api.get("/credit-cards/pending-transactions").then((r) => r.data),
  addTransaction: (id: number, data: object) =>
    api.post(`/credit-cards/${id}/transactions`, data).then((r) => r.data),
  updateTransaction: (cardId: number, txnId: number, data: object) =>
    api.patch(`/credit-cards/${cardId}/transactions/${txnId}`, data).then((r) => r.data),
  upcomingDue: () => api.get("/credit-cards/upcoming-due").then((r) => r.data),
};

// ── Spending ──────────────────────────────────────────────────────────────────
export const spendingApi = {
  byCategory: (start: string, end: string, accountId?: number, cardId?: number, variableOnly?: boolean) =>
    api.get("/spending/by-category", { params: { start, end, account_id: accountId, card_id: cardId, variable_only: variableOnly } }).then((r) => r.data),
  byCard: (cardId: number, start: string, end: string) =>
    api.get("/spending/by-card", { params: { card_id: cardId, start, end } }).then((r) => r.data),
  monthly: (start: string, end: string, accountId?: number, cardId?: number, variableOnly?: boolean) =>
    api.get("/spending/monthly", { params: { start, end, account_id: accountId, card_id: cardId, variable_only: variableOnly } }).then((r) => r.data),
  monthlyByCategory: (start: string, end: string, accountId?: number, cardId?: number, variableOnly?: boolean) =>
    api.get("/spending/monthly-by-category", { params: { start, end, account_id: accountId, card_id: cardId, variable_only: variableOnly } }).then((r) => r.data),
  sankey: (year: number, month: number) =>
    api.get(`/spending/sankey/${year}/${month}`).then((r) => r.data),
  byMerchant: (start: string, end: string, accountId?: number, cardId?: number, limit = 50, variableOnly?: boolean) =>
    api.get("/spending/by-merchant", { params: { start, end, account_id: accountId, card_id: cardId, limit, variable_only: variableOnly } }).then((r) => r.data),
  lineItems: (start: string, end: string, accountId?: number, cardId?: number, limit = 25, variableOnly?: boolean, byPurchaseDate?: boolean) =>
    api.get("/spending/transactions", { params: { start, end, account_id: accountId, card_id: cardId, limit, variable_only: variableOnly, by_purchase_date: byPurchaseDate } }).then((r) => r.data),
  daily: (start: string, end: string, accountId?: number, cardId?: number, variableOnly?: boolean, byPurchaseDate?: boolean) =>
    api.get("/spending/daily", { params: { start, end, account_id: accountId, card_id: cardId, variable_only: variableOnly, by_purchase_date: byPurchaseDate } }).then((r) => r.data),
  dailyPatterns: (accountId?: number, cardId?: number, variableOnly?: boolean) =>
    api.get("/spending/daily-patterns", { params: { account_id: accountId, card_id: cardId, variable_only: variableOnly } }).then((r) => r.data),
  insights: (year: number, month: number, accountId?: number, cardId?: number, variableOnly?: boolean) =>
    api.get("/spending/insights", { params: { year, month, account_id: accountId, card_id: cardId, variable_only: variableOnly } }).then((r) => r.data),
  categoryHistory: (categoryId: number, accountId?: number, cardId?: number, variableOnly?: boolean, months = 12) =>
    api.get("/spending/category-history", { params: { category_id: categoryId, account_id: accountId, card_id: cardId, variable_only: variableOnly, months } }).then((r) => r.data),
  merchantHistory: (name: string, accountId?: number, cardId?: number, variableOnly?: boolean, months = 12) =>
    api.get("/spending/merchant-history", { params: { name, account_id: accountId, card_id: cardId, variable_only: variableOnly, months } }).then((r) => r.data),
  recent: (limit = 10) =>
    api.get("/spending/recent", { params: { limit } }).then((r) => r.data),
  taxEstimate: (year: number) => api.get("/spending/tax-estimate", { params: { year } }).then((r) => r.data),
  taxSummaryUrl: (year: number) => `/spending/tax-summary?year=${year}&format=csv`,
};

// ── Reconciliation ────────────────────────────────────────────────────────────
export const reconciliationApi = {
  get: (accountId: number, year: number, month: number) =>
    api.get("/reconciliation", { params: { account_id: accountId, year, month } }).then((r) => r.data),
};

// ── Import ────────────────────────────────────────────────────────────────────
export const importApi = {
  preview: (formData: FormData) =>
    api.post("/import/preview", formData, { headers: { "Content-Type": "multipart/form-data" } }).then((r) => r.data),
  confirm: (data: object) => api.post("/import/confirm", data).then((r) => r.data),
};

// ── Amazon order history ─────────────────────────────────────────────────────
// A real export is a multi-MB ZIP, so upload/parse gets a longer timeout than the shared client's.
const AMAZON_UPLOAD_TIMEOUT_MS = 120_000;
export const amazonApi = {
  preview: (file: File, memberId: number) => {
    const form = new FormData();
    form.append("file", file);
    form.append("member_id", String(memberId));
    return api
      .post("/amazon/preview", form, { headers: { "Content-Type": "multipart/form-data" }, timeout: AMAZON_UPLOAD_TIMEOUT_MS })
      .then((r) => r.data);
  },
  confirm: (body: object) => api.post("/amazon/confirm", body, { timeout: AMAZON_UPLOAD_TIMEOUT_MS }).then((r) => r.data),
  imports: () => api.get("/amazon/imports").then((r) => r.data),
  reassign: (id: number, memberId: number) => api.patch(`/amazon/imports/${id}`, { member_id: memberId }).then((r) => r.data),
  remove: (id: number) => api.delete(`/amazon/imports/${id}`),
  rematch: () => api.post("/amazon/rematch").then((r) => r.data),
  lastImport: (memberId: number) => api.get("/amazon/last-import", { params: { member_id: memberId } }).then((r) => r.data),
  setItemType: (id: number, categoryId: number | null, remember: boolean) =>
    api.patch(`/amazon/items/${id}`, { category_id: categoryId, remember }).then((r) => r.data),
  rules: () => api.get("/amazon/rules").then((r) => r.data),
  addRule: (r: { keyword: string; category_id: number }) => api.post("/amazon/rules", r).then((x) => x.data),
  removeRule: (id: number) => api.delete(`/amazon/rules/${id}`),
  previewRule: (id: number) => api.get(`/amazon/rules/${id}/preview`).then((r) => r.data),
  applyRule: (id: number, includeTyped: boolean) =>
    api.post(`/amazon/rules/${id}/apply`, null, { params: { include_typed: includeTyped } }).then((r) => r.data),
  summary: (start: string, end: string) => api.get("/amazon/summary", { params: { start, end } }).then((r) => r.data),
  items: (params: { month: string; member_id?: number; category_id?: number }) =>
    api.get("/amazon/items", { params }).then((r) => r.data),
  untypedCount: () => api.get("/amazon/items/untyped/count").then((r) => r.data as { count: number }),
  untyped: (params: { sort?: "amount" | "date" | "name"; member_id?: number }) =>
    api.get("/amazon/items/untyped", { params }).then((r) => r.data),
};

// ── Admin ─────────────────────────────────────────────────────────────────────
export const adminApi = {
  listUsers: () => api.get("/admin/users").then((r) => r.data),
  createUser: (data: object) => api.post("/admin/users", data).then((r) => r.data),
  updateUser: (id: number, data: object) => api.patch(`/admin/users/${id}`, data).then((r) => r.data),
  removeUser: (id: number) => api.delete(`/admin/users/${id}`),
  resetPassword: (id: number, new_password: string) =>
    api.post(`/admin/users/${id}/reset-password`, { new_password }),
  logs: (params?: object) => api.get("/admin/logs", { params }).then((r) => r.data),
};

// ── Analytics ─────────────────────────────────────────────────────────────────
export const analyticsApi = {
  availableToSpend: () => api.get("/spending/available-to-spend").then((r) => r.data),
  yearlyTrends: (years?: number) => api.get("/spending/yearly-trends", { params: { years } }).then((r) => r.data),
  rollingMonthly: (months?: number) => api.get("/spending/rolling-monthly", { params: { months } }).then((r) => r.data),
  monthlySummary: (year: number, month: number) =>
    api.get(`/spending/summary/${year}/${month}`).then((r) => r.data),
  weeklyDigest: (accountId: number) =>
    api.get("/spending/weekly-digest", { params: { account_id: accountId } }).then((r) => r.data),
  monthlyDigest: (accountId: number) =>
    api.get("/spending/monthly-digest", { params: { account_id: accountId } }).then((r) => r.data),
  budgetSnapshot: (accountId: number) =>
    api.get("/spending/budget-snapshot", { params: { account_id: accountId } }).then((r) => r.data),
};

// ── Savings Goals ─────────────────────────────────────────────────────────────
export const goalsApi = {
  list: () => api.get("/goals").then((r) => r.data),
  create: (data: object) => api.post("/goals", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/goals/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/goals/${id}`),
};

// ── Net Worth ─────────────────────────────────────────────────────────────────
export const netWorthApi = {
  totals: () => api.get("/net-worth").then((r) => r.data),
  history: () => api.get("/net-worth/history").then((r) => r.data),
  snapshot: () => api.post("/net-worth/snapshot").then((r) => r.data),
  removeSnapshot: (id: number) => api.delete(`/net-worth/snapshot/${id}`),
  listAssets: () => api.get("/net-worth/assets").then((r) => r.data),
  listLiabilities: () => api.get("/net-worth/liabilities").then((r) => r.data),
  createAsset: (data: object) => api.post("/net-worth/assets", data).then((r) => r.data),
  updateAsset: (id: number, data: object) => api.patch(`/net-worth/assets/${id}`, data).then((r) => r.data),
  removeAsset: (id: number) => api.delete(`/net-worth/assets/${id}`),
  createLiability: (data: object) => api.post("/net-worth/liabilities", data).then((r) => r.data),
  updateLiability: (id: number, data: object) => api.patch(`/net-worth/liabilities/${id}`, data).then((r) => r.data),
  removeLiability: (id: number) => api.delete(`/net-worth/liabilities/${id}`),
};

// ── Planned Expenses ─────────────────────────────────────────────────────────
export const plannedExpensesApi = {
  list: (includeSettled = false) =>
    api.get("/planned-expenses", { params: { include_settled: includeSettled } }).then((r) => r.data),
  create: (data: object) => api.post("/planned-expenses", data).then((r) => r.data),
  preview: (accountId: number, data: object) =>
    api.post("/planned-expenses/preview", data, { params: { account_id: accountId } }).then((r) => r.data),
  settle: (id: number, actual_amount: number | null) =>
    api.post(`/planned-expenses/${id}/settle`, { actual_amount }).then((r) => r.data),
  unsettle: (id: number) => api.post(`/planned-expenses/${id}/unsettle`).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/planned-expenses/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/planned-expenses/${id}`),
  previewInstallments: (accountId: number, data: object) =>
    api.post("/planned-expenses/installments/preview", data, { params: { account_id: accountId } }).then((r) => r.data),
  createInstallments: (data: object) => api.post("/planned-expenses/installments", data).then((r) => r.data),
  alreadyPaid: (id: number, data: object) =>
    api.post(`/planned-expenses/${id}/already-paid`, data).then((r) => r.data),
};

// ── Planned Transfers ────────────────────────────────────────────────────────
export const plannedTransfersApi = {
  list: () => api.get("/planned-transfers").then((r) => r.data),
  create: (data: object) => api.post("/planned-transfers", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/planned-transfers/${id}`, data).then((r) => r.data),
  markScheduled: (id: number) => api.post(`/planned-transfers/${id}/mark-scheduled`).then((r) => r.data),
  remove: (id: number) => api.delete(`/planned-transfers/${id}`),
};

// ── Scenarios ─────────────────────────────────────────────────────────────────
export const scenariosApi = {
  list: () => api.get("/scenarios").then((r) => r.data),
  create: (data: object) => api.post("/scenarios", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/scenarios/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/scenarios/${id}`),
  createOverride: (scenarioId: number, data: object) =>
    api.post(`/scenarios/${scenarioId}/overrides`, data).then((r) => r.data),
  removeOverride: (scenarioId: number, overrideId: number) =>
    api.delete(`/scenarios/${scenarioId}/overrides/${overrideId}`),
  createItem: (scenarioId: number, data: object) =>
    api.post(`/scenarios/${scenarioId}/items`, data).then((r) => r.data),
  removeItem: (scenarioId: number, itemId: number) =>
    api.delete(`/scenarios/${scenarioId}/items/${itemId}`),
  createExpense: (scenarioId: number, data: object) =>
    api.post(`/scenarios/${scenarioId}/expenses`, data).then((r) => r.data),
  removeExpense: (scenarioId: number, expenseId: number) =>
    api.delete(`/scenarios/${scenarioId}/expenses/${expenseId}`),
  commit: (scenarioId: number) =>
    api.post(`/scenarios/${scenarioId}/commit`).then((r) => r.data),
  uncommit: (scenarioId: number) =>
    api.post(`/scenarios/${scenarioId}/uncommit`).then((r) => r.data),
  impact: (scenarioId: number, accountId: number) =>
    api.get(`/scenarios/${scenarioId}/impact`, { params: { account_id: accountId } })
      .then((r) => r.data),
};

// ── Wish List ─────────────────────────────────────────────────────────────────
export const wishApi = {
  plan: (accountId?: number) => api.get("/wish-list/plan", { params: { account_id: accountId } }).then((r) => r.data),
  cushion: (accountId?: number) => api.get("/wish-list/cushion", { params: { account_id: accountId } }).then((r) => r.data),
  setCushion: (cushion: string | null) => api.put("/wish-list/cushion", { cushion }).then((r) => r.data),
  createItem: (data: object) => api.post("/wish-list/items", data).then((r) => r.data),
  updateItem: (id: number, data: object) => api.patch(`/wish-list/items/${id}`, data).then((r) => r.data),
  removeItem: (id: number) => api.delete(`/wish-list/items/${id}`),
  reorder: (ids: number[]) => api.post("/wish-list/items/reorder", { ids }),
  createOption: (id: number, data: object) => api.post(`/wish-list/items/${id}/options`, data).then((r) => r.data),
  updateOption: (id: number, oid: number, data: object) => api.patch(`/wish-list/items/${id}/options/${oid}`, data).then((r) => r.data),
  removeOption: (id: number, oid: number) => api.delete(`/wish-list/items/${id}/options/${oid}`),
  commit: (id: number, accountId?: number) => api.post(`/wish-list/items/${id}/commit`, null, { params: { account_id: accountId } }).then((r) => r.data),
  uncommit: (id: number) => api.post(`/wish-list/items/${id}/uncommit`).then((r) => r.data),
};

// ── Day Checkpoints ───────────────────────────────────────────────────────────
export const dayCheckpointsApi = {
  list: (accountId: number) =>
    api.get("/forecast/day-checkpoints", { params: { account_id: accountId } }).then((r) => r.data),
  upsert: (date: string, accountId: number, actualBalance: number, note?: string) =>
    api.put(`/forecast/day-checkpoints/${date}`, { account_id: accountId, actual_balance: actualBalance, note: note ?? null }).then((r) => r.data),
  remove: (date: string, accountId: number) =>
    api.delete(`/forecast/day-checkpoints/${date}`, { params: { account_id: accountId } }),
};

// ── Transaction Rules ─────────────────────────────────────────────────────────
export const rulesApi = {
  list: () => api.get("/rules").then((r) => r.data),
  create: (data: object) => api.post("/rules", data).then((r) => r.data),
  update: (id: number, data: object) => api.patch(`/rules/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/rules/${id}`),
  test: (data: { pattern: string; pattern_type: string; description: string }) =>
    api.post("/rules/test", data).then((r) => r.data),
};

// ── Data Management ───────────────────────────────────────────────────────────
export const dataApi = {
  clearTransactions: () => api.delete("/data/transactions"),
  clearCCTransactions: () => api.delete("/data/cc-transactions"),
};

// ── Export ────────────────────────────────────────────────────────────────────
export const exportsApi = {
  downloadTransactions: (params: object) =>
    api.get("/export/transactions", { params, responseType: "blob" }).then((r) => r.data),
  downloadBudgetReport: (year: number, month: number, format = "csv") =>
    api.get("/export/budget-report", { params: { year, month, format }, responseType: "blob" }).then((r) => r.data),
};

// ── Adventures ───────────────────────────────────────────────────────────────
export const adventuresApi = {
  wallet: () => api.get("/adventures/wallet").then((r) => r.data),
  createProgram: (data: object) => api.post("/adventures/programs", data).then((r) => r.data),
  updateProgram: (id: number, data: object) => api.patch(`/adventures/programs/${id}`, data).then((r) => r.data),
  removeProgram: (id: number) => api.delete(`/adventures/programs/${id}`),
  partners: () => api.get("/adventures/partners").then((r) => r.data),
  createPartner: (data: object) => api.post("/adventures/partners", data).then((r) => r.data),
  updatePartner: (id: number, data: object) => api.patch(`/adventures/partners/${id}`, data).then((r) => r.data),
  removePartner: (id: number) => api.delete(`/adventures/partners/${id}`),
  template: () => api.get("/adventures/template").then((r) => r.data),
  resetTemplate: () => api.post("/adventures/template/reset").then((r) => r.data),
  trips: () => api.get("/adventures/trips").then((r) => r.data),
  trip: (id: number) => api.get(`/adventures/trips/${id}`).then((r) => r.data),
  createTrip: (data: object) => api.post("/adventures/trips", data).then((r) => r.data),
  updateTrip: (id: number, data: object) => api.patch(`/adventures/trips/${id}`, data).then((r) => r.data),
  removeTrip: (id: number) => api.delete(`/adventures/trips/${id}`),
  addItem: (id: number, data: object) => api.post(`/adventures/trips/${id}/items`, data).then((r) => r.data),
  updateItem: (id: number, itemId: number, data: object) =>
    api.patch(`/adventures/trips/${id}/items/${itemId}`, data).then((r) => r.data),
  removeItem: (id: number, itemId: number, fromTemplate = false) =>
    api.delete(`/adventures/trips/${id}/items/${itemId}`, { params: { remove_from_template: fromTemplate } }).then((r) => r.data),
  commit: (id: number) => api.post(`/adventures/trips/${id}/commit`).then((r) => r.data),
  uncommit: (id: number) => api.post(`/adventures/trips/${id}/uncommit`).then((r) => r.data),
  finishPlan: (id: number) => api.get(`/adventures/trips/${id}/finish-plan`).then((r) => r.data),
  finish: (id: number, data: object) => api.post(`/adventures/trips/${id}/finish`, data).then((r) => r.data),
  createFund: (id: number) => api.post(`/adventures/trips/${id}/fund`).then((r) => r.data),
  updateFund: (id: number) => api.post(`/adventures/trips/${id}/fund/update`).then((r) => r.data),
  removeFund: (id: number, deleteGoal: boolean) =>
    api.delete(`/adventures/trips/${id}/fund`, { params: { delete_goal: deleteGoal } }).then((r) => r.data),
};

// ── Bonus Plans ───────────────────────────────────────────────────────────────
export const bonusPlansApi = {
  list: () => api.get("/bonus-plans").then((r) => r.data),
  create: (data: object) => api.post("/bonus-plans", data).then((r) => r.data),
  update: (id: number, data: object) => api.put(`/bonus-plans/${id}`, data).then((r) => r.data),
  remove: (id: number) => api.delete(`/bonus-plans/${id}`),
  getAllocation: () => api.get("/bonus-plans/allocation").then((r) => r.data),
  putAllocation: (data: object) => api.put("/bonus-plans/allocation", data).then((r) => r.data),
  previewAllocation: (data: object) => api.post("/bonus-plans/allocation/preview", data).then((r) => r.data),
};

// ── Verification Flags ──────────────────────────────────────────────────────
export const verificationFlagsApi = {
  list: (params?: { feature?: string; status?: string }) =>
    api.get("/verification-flags", { params }).then((r) => r.data),
  create: (data: {
    feature: string;
    reference_type?: string;
    reference_id?: number;
    observed: object;
    expected_value?: number;
    note?: string;
  }) => api.post("/verification-flags", data).then((r) => r.data),
  resolve: (id: number, newStatus: "open" | "resolved") =>
    api.patch(`/verification-flags/${id}`, { status: newStatus }).then((r) => r.data),
};

// ── Checking level (top-up + optional sweep rule) ───────────────────────────
// One rule per checking account. GET resolves to null when none is set.
export const checkingLevelApi = {
  get: (accountId: number) =>
    api.get("/forecast/checking-level", { params: { account_id: accountId } }).then((r) => r.data),
  put: (data: object) => api.put("/forecast/checking-level", data).then((r) => r.data),
};

// ── Change history (what moved each headline figure) ────────────────────────
export interface HistoryCauseItem { name: string; amount: string | null }
export interface HistoryCause { text: string; amount: string | null; head: string | null; items: HistoryCauseItem[] }
export interface HistoryMathPart { label: string; delta: string }
export interface HistoryMathLine { label: string; old: string | null; new: string | null; parts: HistoryMathPart[] }
export interface HistoryStatementRow {
  taken_at: string; delta: string; old_value: string; new_value: string;
  headline: string; events: HistoryCause[]; math: HistoryMathLine[];
}
export interface HistoryStatementDay { day: string; delta: string; rows: HistoryStatementRow[] }
export interface HistoryStatement {
  metric_key: string; label: string; current_value: string; current_taken_at: string;
  period_delta: string | null; period_from: string | null; period_since: string | null;
  days: HistoryStatementDay[]; has_more: boolean;
}

export const historyApi = {
  statement: (key: string, days: number): Promise<HistoryStatement> =>
    api.get(`/history/${encodeURIComponent(key)}/statement`, { params: { days } }).then((r) => r.data),
  snapshot: (): Promise<{ recorded: boolean }> => api.post("/history/snapshot").then((r) => r.data),
  clear: (): Promise<{ deleted: number }> => api.delete("/history").then((r) => r.data),
};

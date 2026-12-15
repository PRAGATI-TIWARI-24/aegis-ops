const API_BASE = import.meta.env.VITE_API_BASE || "http://localhost:8000";

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, options);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`HTTP ${res.status}: ${text}`);
  }
  return res.json();
}

export const api = {
  getHealth: () => request("/health"),
  evaluateLive: (autoHeal) => request(`/api/live/evaluate?auto_heal=${autoHeal}`),
  getRecentDecisions: (limit = 15) => request(`/api/decisions/recent?limit=${limit}`),
  runCsvSimulation: () => request("/api/simulate/csv", { method: "POST" }),
  triggerFault: (faultType) =>
    request(`/api/sandbox/fault/${faultType}`, { method: "POST" }),
};
import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Cpu,
  Database,
  Flame,
  Gauge,
  HardDrive,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Zap,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "./api";

const formatINR = (val) =>
  new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(val || 0);

const actionTagClass = (action) => {
  if (action === "BLOCK_SCALE_AND_HEAL") return "tag block";
  if (action?.startsWith("SCALE_OUT")) return "tag scale";
  return "tag hold";
};

export default function App() {
  const [activeTab, setActiveTab] = useState("live");
  const [health, setHealth] = useState(null);
  const [errorMsg, setErrorMsg] = useState("");
  const [toastMsg, setToastMsg] = useState("");

  // Live tab state
  const [polling, setPolling] = useState(true);
  const [autoHeal, setAutoHeal] = useState(false);
  const [latestTick, setLatestTick] = useState(null);
  const [liveSeries, setLiveSeries] = useState([]);
  const [recentDecisions, setRecentDecisions] = useState([]);
  const [faultBusy, setFaultBusy] = useState(false);

  // CSV Benchmark tab state
  const [simReport, setSimReport] = useState(null);
  const [simLoading, setSimLoading] = useState(false);

  const loadHealth = useCallback(async () => {
    try {
      const h = await api.getHealth();
      setHealth(h);
      setErrorMsg("");
    } catch (err) {
      setErrorMsg(`FastAPI backend (localhost:8000) unreachable: ${err.message}`);
    }
  }, []);

  const pollLiveTick = useCallback(async () => {
    try {
      const [tick, recent] = await Promise.all([
        api.evaluateLive(autoHeal),
        api.getRecentDecisions(12),
      ]);
      setLatestTick(tick);
      setRecentDecisions(recent);
      setErrorMsg("");

      const label = new Date(tick.timestamp_utc).toLocaleTimeString("en-IN", {
        hour12: false,
      });

      setLiveSeries((prev) => [
        ...prev.slice(-29),
        {
          time: label,
          cpu: tick.metrics.cpu_util_pct,
          predCpu: tick.metrics.pred_cpu_pct,
          mem: tick.metrics.mem_percent,
          predMem: tick.metrics.pred_mem_pct,
          rps: tick.metrics.rps_pay,
          hpa: tick.policies.reactive_hpa.replicas,
          naiveMl: tick.policies.naive_ml.replicas,
          aegis: tick.policies.aegisops_guard.replicas,
          anomaly: tick.guard.is_anomaly ? 1 : 0,
        },
      ]);
    } catch (err) {
      setErrorMsg(`Live polling error: ${err.message}`);
    }
  }, [autoHeal]);

  useEffect(() => {
    loadHealth();
  }, [loadHealth]);

  useEffect(() => {
    if (!polling || activeTab !== "live") return;
    pollLiveTick();
    const id = setInterval(pollLiveTick, 5000);
    return () => clearInterval(id);
  }, [polling, activeTab, pollLiveTick]);

  const handleFault = async (faultType, label) => {
    setFaultBusy(true);
    try {
      const res = await api.triggerFault(faultType);
      setToastMsg(`${label}: ${res.status || "triggered"}`);
      setTimeout(() => setToastMsg(""), 4000);
      await pollLiveTick();
    } catch (err) {
      setErrorMsg(`Fault action failed: ${err.message}`);
    } finally {
      setFaultBusy(false);
    }
  };

  const handleRunSimulation = async () => {
    setSimLoading(true);
    setErrorMsg("");
    try {
      const data = await api.runCsvSimulation();
      setSimReport(data);
    } catch (err) {
      setErrorMsg(`CSV simulation error: ${err.message}`);
    } finally {
      setSimLoading(false);
    }
  };

  const m = latestTick?.metrics;
  const g = latestTick?.guard;
  const p = latestTick?.policies;

  const simCostData = simReport
    ? [
        {
          policy: "Reactive HPA",
          monthlyInr: simReport.summary.reactive_hpa.finops.projected_monthly_inr,
          wasteInr: simReport.summary.reactive_hpa.finops.projected_monthly_waste_inr,
        },
        {
          policy: "Naive ML (Bi-LSTM)",
          monthlyInr: simReport.summary.naive_ml.finops.projected_monthly_inr,
          wasteInr: simReport.summary.naive_ml.finops.projected_monthly_waste_inr,
        },
        {
          policy: "AegisOps Guard",
          monthlyInr: simReport.summary.aegisops_guard.finops.projected_monthly_inr,
          wasteInr: simReport.summary.aegisops_guard.finops.projected_monthly_waste_inr,
        },
      ]
    : [];

  const simTimelineData = simReport
    ? simReport.timeline.map((row, idx) => ({
        step: idx * 5,
        hpa: row.policies.reactive_hpa.replicas,
        naiveMl: row.policies.naive_ml.replicas,
        aegis: row.policies.aegisops_guard.replicas,
        mem: row.metrics.mem_percent,
        cpu: row.metrics.cpu_util_pct,
      }))
    : [];

  return (
    <div className="app-shell">
      {/* Header */}
      <header className="topbar">
        <div className="brand">
          <div className="brand-icon">
            <ShieldCheck size={24} />
          </div>
          <div>
            <h1>AegisOps Control Plane</h1>
            <p>Anomaly-Guarded Proactive Autoscaling &amp; FinOps Bill-Shock Prevention</p>
          </div>
        </div>

        <div className="badges">
          <span className={`pill ${health?.forecaster_ready ? "ok" : "warn"}`}>
            <Cpu size={14} />
            {health?.forecaster_backend || "connecting..."}
          </span>
          <span className={`pill ${health?.db_backend === "postgresql" ? "ok" : "warn"}`}>
            <Database size={14} />
            DB: {health?.db_backend || "..."}
          </span>
          <span className={`pill ${polling ? "ok" : "warn"}`}>
            <Activity size={14} />
            {polling ? "Live 5s Poll" : "Paused"}
          </span>
        </div>
      </header>

      {/* Navigation Tabs */}
      <div className="tabs">
        <button
          className={`tab-btn ${activeTab === "live" ? "active" : ""}`}
          onClick={() => setActiveTab("live")}
        >
          <Activity size={16} /> Live Control Plane
        </button>
        <button
          className={`tab-btn ${activeTab === "benchmark" ? "active" : ""}`}
          onClick={() => {
            setActiveTab("benchmark");
            if (!simReport) handleRunSimulation();
          }}
        >
          <BarChart3 size={16} /> 3-Way FinOps Benchmark (CSV)
        </button>
      </div>

      {errorMsg && (
        <div className="alert-banner error">
          <span>
            <AlertTriangle size={16} style={{ verticalAlign: "middle", marginRight: 8 }} />
            {errorMsg}
          </span>
        </div>
      )}

      {toastMsg && (
        <div className="alert-banner savings">
          <span>{toastMsg}</span>
        </div>
      )}

      {/* ==================== TAB 1: LIVE CONTROL PLANE ==================== */}
      {activeTab === "live" && (
        <>
          <div className="control-bar">
            <div className="control-group">
              <button
                className="btn btn-danger"
                disabled={faultBusy}
                onClick={() => handleFault("memory-leak", "Memory Leak")}
              >
                <HardDrive size={15} /> Inject Memory Leak
              </button>
              <button
                className="btn btn-amber"
                disabled={faultBusy}
                onClick={() => handleFault("cpu-spike", "CPU Spike")}
              >
                <Flame size={15} /> Inject CPU Spike
              </button>
              <button
                className="btn btn-emerald"
                disabled={faultBusy}
                onClick={() => handleFault("reset", "Reset Faults")}
              >
                <RotateCcw size={15} /> Reset / Heal Sandbox
              </button>
            </div>

            <div className="control-group">
              <label className="toggle-label">
                <input
                  type="checkbox"
                  checked={autoHeal}
                  onChange={(e) => setAutoHeal(e.target.checked)}
                />
                Auto-Heal on Anomaly
              </label>
              <button className="btn" onClick={() => setPolling((v) => !v)}>
                {polling ? "Pause Poll" : "Resume Poll"}
              </button>
              <button className="btn btn-primary" onClick={pollLiveTick}>
                <RefreshCw size={14} /> Tick Now
              </button>
            </div>
          </div>

          {g?.is_anomaly && (
            <div className="alert-banner anomaly">
              <span>
                <ShieldAlert size={18} style={{ verticalAlign: "middle", marginRight: 8 }} />
                <strong>BILL-SHOCK GUARD TRIGGERED:</strong> Root Cause ={" "}
                <code>{g.root_cause}</code> (Score: {g.anomaly_score}) — Scale-Out Blocked at{" "}
                <strong>{p?.aegisops_guard.replicas} replica(s)</strong>
                {latestTick?.auto_healed ? " • Auto-Heal Executed!" : ""}
              </span>
              <span className="pill danger">BLOCK_SCALE_AND_HEAL</span>
            </div>
          )}

          {/* Live KPI Cards */}
          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-title">
                <span>CPU Utilization</span>
                <Cpu size={16} color="#3b82f6" />
              </div>
              <p className="kpi-value">{m ? `${m.cpu_util_pct}%` : "--"}</p>
              <div className="kpi-sub">
                Bi-LSTM Forecast: <strong>{m ? `${m.pred_cpu_pct}%` : "--"}</strong>
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-title">
                <span>Memory Usage</span>
                <HardDrive size={16} color="#a855f7" />
              </div>
              <p className="kpi-value">{m ? `${m.mem_percent}%` : "--"}</p>
              <div className="kpi-sub">
                RSS: {m ? `${m.mem_mb} MB` : "--"} • Forecast:{" "}
                <strong>{m ? `${m.pred_mem_pct}%` : "--"}</strong>
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-title">
                <span>Traffic &amp; P95 Latency</span>
                <Gauge size={16} color="#f59e0b" />
              </div>
              <p className="kpi-value">{m ? `${m.rps_pay} RPS` : "--"}</p>
              <div className="kpi-sub">
                P95 Latency: <strong>{m ? `${m.p95_latency_ms} ms` : "--"}</strong> (SLA: 200 ms)
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-title">
                <span>AegisOps Guard Decision</span>
                <Zap size={16} color={g?.is_anomaly ? "#ef4444" : "#10b981"} />
              </div>
              <p className="kpi-value" style={{ fontSize: "1.15rem", marginTop: 4 }}>
                {p?.aegisops_guard.action || "--"}
              </p>
              <div className="kpi-sub">
                Replicas — HPA: <strong>{p?.reactive_hpa.replicas ?? "-"}</strong> | Naive ML:{" "}
                <strong>{p?.naive_ml.replicas ?? "-"}</strong> | AegisOps:{" "}
                <strong>{p?.aegisops_guard.replicas ?? "-"}</strong>
              </div>
            </div>
          </div>

          {/* Live Charts */}
          <div className="chart-grid">
            <div className="card">
              <h3>
                <Activity size={16} color="#3b82f6" /> Live Telemetry vs. PyTorch Bi-LSTM Forecast (%)
              </h3>
              <ResponsiveContainer width="100%" height={270}>
                <LineChart data={liveSeries}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#263248" />
                  <XAxis dataKey="time" stroke="#94a3b8" fontSize={11} />
                  <YAxis domain={[0, 100]} stroke="#94a3b8" fontSize={11} />
                  <Tooltip
                    contentStyle={{ background: "#0f172a", border: "1px solid #334155" }}
                  />
                  <Legend />
                  <Line type="monotone" dataKey="cpu" name="Actual CPU %" stroke="#3b82f6" strokeWidth={2} dot={false} />
                  <Line type="monotone" dataKey="predCpu" name="Pred CPU % (Bi-LSTM)" stroke="#38bdf8" strokeDasharray="5 5" strokeWidth={2} dot={false} />
                  <Line type="monotone" dataKey="mem" name="Actual Mem %" stroke="#a855f7" strokeWidth={2} dot={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>

            <div className="card">
              <h3>
                <ShieldCheck size={16} color="#10b981" /> Real-Time 3-Way Replica Policy Comparison
              </h3>
              <ResponsiveContainer width="100%" height={270}>
                <LineChart data={liveSeries}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#263248" />
                  <XAxis dataKey="time" stroke="#94a3b8" fontSize={11} />
                  <YAxis allowDecimals={false} domain={[0, 8]} stroke="#94a3b8" fontSize={11} />
                  <Tooltip
                    contentStyle={{ background: "#0f172a", border: "1px solid #334155" }}
                  />
                  <Legend />
                  <Line type="stepAfter" dataKey="hpa" name="Reactive HPA" stroke="#f59e0b" strokeWidth={2} dot={false} />
                  <Line type="stepAfter" dataKey="naiveMl" name="Naive ML" stroke="#ef4444" strokeDasharray="4 4" strokeWidth={2} dot={false} />
                  <Line type="stepAfter" dataKey="aegis" name="AegisOps Guard" stroke="#10b981" strokeWidth={2.5} dot={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* Recent Decisions Table */}
          <div className="card">
            <h3>
              <Database size={16} color="#94a3b8" /> Recent Control Plane Decisions (Audit Log)
            </h3>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>CPU %</th>
                    <th>Mem %</th>
                    <th>RPS</th>
                    <th>Anomaly</th>
                    <th>Root Cause</th>
                    <th>HPA / Naive / Aegis</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {recentDecisions.map((r) => (
                    <tr key={r.id}>
                      <td>{new Date(r.created_at).toLocaleTimeString("en-IN", { hour12: false })}</td>
                      <td>{r.cpu_util_pct}%</td>
                      <td>{r.mem_percent}%</td>
                      <td>{r.rps_pay}</td>
                      <td>
                        <span className={`tag ${r.is_anomaly ? "block" : "ok"}`}>
                          {r.is_anomaly ? `YES (${r.anomaly_score})` : "CLEAN"}
                        </span>
                      </td>
                      <td>{r.root_cause}</td>
                      <td>
                        {r.hpa_replicas} / {r.naive_ml_replicas} / <strong>{r.aegisops_replicas}</strong>
                      </td>
                      <td>
                        <span className={actionTagClass(r.aegisops_action)}>
                          {r.aegisops_action}
                        </span>
                      </td>
                    </tr>
                  ))}
                  {recentDecisions.length === 0 && (
                    <tr>
                      <td colSpan={8} style={{ color: "#94a3b8", textAlign: "center" }}>
                        No decisions logged yet — click &ldquo;Tick Now&rdquo; to evaluate live Prometheus telemetry.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {/* ==================== TAB 2: 3-WAY FINOPS BENCHMARK ==================== */}
      {activeTab === "benchmark" && (
        <>
          <div className="control-bar">
            <div className="control-group">
              <button
                className="btn btn-primary"
                disabled={simLoading}
                onClick={handleRunSimulation}
              >
                <Play size={15} /> {simLoading ? "Running PyTorch Replay..." : "Re-Run 3-Way CSV Simulation"}
              </button>
              {simReport && (
                <span className="pill ok">
                  {simReport.total_steps} steps ({simReport.duration_sec}s) • {simReport.forecast_backend}
                </span>
              )}
            </div>
          </div>

          {simReport && (
            <>
              <div
                className={`alert-banner ${
                  simReport.aegisops_savings.vs_naive_ml_pct >= 0 ? "savings" : "error"
                }`}
              >
                <span>
                  <strong>AegisOps Net Monthly Impact vs. Naive ML:</strong>{" "}
                  {simReport.aegisops_savings.vs_naive_ml_pct >= 0 ? "+" : ""}
                  {simReport.aegisops_savings.vs_naive_ml_pct}% (
                  {formatINR(simReport.aegisops_savings.vs_naive_ml_monthly_inr)} / month)
                </span>
                <span>
                  {simReport.summary.aegisops_guard.bill_shock_blocks} Bill-Shock Blocks •{" "}
                  {simReport.summary.aegisops_guard.sla_breach_steps} SLA Breaches
                </span>
              </div>

              <div className="chart-grid">
                <div className="card">
                  <h3>Projected Monthly Cloud Cost &amp; Waste (INR, 10x Prod Tier)</h3>
                  <ResponsiveContainer width="100%" height={280}>
                    <BarChart data={simCostData}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#263248" />
                      <XAxis dataKey="policy" stroke="#94a3b8" fontSize={12} />
                      <YAxis stroke="#94a3b8" fontSize={11} />
                      <Tooltip
                        formatter={(value) => formatINR(value)}
                        contentStyle={{ background: "#0f172a", border: "1px solid #334155" }}
                      />
                      <Legend />
                      <Bar dataKey="monthlyInr" name="Total Monthly Cost (INR)" fill="#3b82f6" radius={[6, 6, 0, 0]} />
                      <Bar dataKey="wasteInr" name="Wasted Over-Provisioning (INR)" fill="#ef4444" radius={[6, 6, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>

                <div className="card">
                  <h3>Replica Trajectory Replay (Reactive vs. Naive ML vs. AegisOps Guard)</h3>
                  <ResponsiveContainer width="100%" height={280}>
                    <LineChart data={simTimelineData}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#263248" />
                      <XAxis dataKey="step" stroke="#94a3b8" fontSize={11} unit="s" />
                      <YAxis allowDecimals={false} domain={[0, 8]} stroke="#94a3b8" fontSize={11} />
                      <Tooltip
                        contentStyle={{ background: "#0f172a", border: "1px solid #334155" }}
                      />
                      <Legend />
                      <Line type="stepAfter" dataKey="hpa" name="Reactive HPA" stroke="#f59e0b" strokeWidth={2} dot={false} />
                      <Line type="stepAfter" dataKey="naiveMl" name="Naive ML" stroke="#ef4444" strokeDasharray="4 4" strokeWidth={2} dot={false} />
                      <Line type="stepAfter" dataKey="aegis" name="AegisOps Guard" stroke="#10b981" strokeWidth={2.5} dot={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>

              <div className="card">
                <h3>3-Way Policy Evaluation Scorecard</h3>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Policy</th>
                        <th>Avg Replicas</th>
                        <th>Peak Replicas</th>
                        <th>False Scale (Faults)</th>
                        <th>SLA Breaches</th>
                        <th>Bill-Shock Blocks</th>
                        <th>Monthly (USD)</th>
                        <th>Monthly (INR)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {[
                        ["reactive_hpa", "Reactive HPA"],
                        ["naive_ml", "Naive ML (Bi-LSTM)"],
                        ["aegisops_guard", "AegisOps Guard"],
                      ].map(([key, name]) => {
                        const row = simReport.summary[key];
                        return (
                          <tr key={key}>
                            <td><strong>{name}</strong></td>
                            <td>{row.avg_replicas}</td>
                            <td>{row.peak_replicas}</td>
                            <td>{row.false_scale_steps_during_faults}</td>
                            <td>{row.sla_breach_steps}</td>
                            <td>{row.bill_shock_blocks}</td>
                            <td>${row.finops.projected_monthly_usd.toFixed(2)}</td>
                            <td><strong>{formatINR(row.finops.projected_monthly_inr)}</strong></td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
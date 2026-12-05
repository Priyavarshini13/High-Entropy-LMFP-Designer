import React, { useState, useEffect } from "react";
import { api, type PredictionResult, type Dopant, type SharedCandidateComposition } from "../api";
import { ContinuousLearningPanel } from "./ContinuousLearningPanel";

interface PropertyPredictionViewProps {
  onNavigate?: (section: string) => void;
  initialCandidate?: SharedCandidateComposition | null;
  onClearCandidate?: () => void;
}

export const PropertyPredictionView: React.FC<PropertyPredictionViewProps> = ({
  onNavigate,
  initialCandidate,
  onClearCandidate,
}) => {
  // Candidate inputs (initialized from initialCandidate if present)
  const [mnRatio, setMnRatio] = useState<number>(() => initialCandidate?.mn_ratio ?? 0.65);
  const [feRatio, setFeRatio] = useState<number>(() => initialCandidate?.fe_ratio ?? 0.26);
  const [carbonWt, setCarbonWt] = useState<number>(() => initialCandidate?.carbon_wt ?? 2.0);
  const [calcTemp, setCalcTemp] = useState<number>(() => initialCandidate?.calc_temp ?? 650);
  const [calcTime, setCalcTime] = useState<number>(() => initialCandidate?.calc_time ?? 6.0);

  const [dopants, setDopants] = useState<Dopant[]>(() => initialCandidate?.dopants ?? [
    { symbol: "Mg", fraction: 0.02, oxidation_state: 2 },
    { symbol: "Ti", fraction: 0.02, oxidation_state: 4 },
    { symbol: "Zn", fraction: 0.02, oxidation_state: 2 },
    { symbol: "Nb", fraction: 0.01, oxidation_state: 5 },
    { symbol: "Cu", fraction: 0.02, oxidation_state: 2 },
  ]);

  // Synchronize when initialCandidate updates externally
  useEffect(() => {
    if (initialCandidate) {
      if (typeof initialCandidate.mn_ratio === "number") setMnRatio(initialCandidate.mn_ratio);
      if (typeof initialCandidate.fe_ratio === "number") setFeRatio(initialCandidate.fe_ratio);
      if (Array.isArray(initialCandidate.dopants)) setDopants(initialCandidate.dopants);
      if (typeof initialCandidate.carbon_wt === "number") setCarbonWt(initialCandidate.carbon_wt);
      if (typeof initialCandidate.calc_temp === "number") setCalcTemp(initialCandidate.calc_temp);
      if (typeof initialCandidate.calc_time === "number") setCalcTime(initialCandidate.calc_time);
    }
  }, [initialCandidate]);

  const [prediction, setPrediction] = useState<PredictionResult | null>(null);
  const [predicting, setPredicting] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  // Expandable sections
  const [showParameters, setShowParameters] = useState<boolean>(false);
  const [showBenchmarks, setShowBenchmarks] = useState<boolean>(false);
  const [showContinuousLearning, setShowContinuousLearning] = useState<boolean>(true);
  const [evalData, setEvalData] = useState<any>(null);
  const [loadingEval, setLoadingEval] = useState<boolean>(false);

  // Outcome logging modal/form for active prediction_id
  const [showOutcomeForm, setShowOutcomeForm] = useState<boolean>(false);
  const [outSampleId, setOutSampleId] = useState<string>("");
  const [outBatchKey, setOutBatchKey] = useState<string>("");
  const [outCap01, setOutCap01] = useState<string>("");
  const [outCap1, setOutCap1] = useState<string>("");
  const [outCap5, setOutCap5] = useState<string>("");
  const [outRet, setOutRet] = useState<string>("");
  const [outIce, setOutIce] = useState<string>("");
  const [outSubmitting, setOutSubmitting] = useState<boolean>(false);
  const [outResult, setOutResult] = useState<{ type: "success" | "error"; text: string } | null>(null);

  const handlePredict = async () => {
    setPredicting(true);
    setError(null);
    try {
      const res = await api.predictProperties({
        mn_ratio: mnRatio,
        fe_ratio: feRatio,
        dopants: dopants,
        carbon_wt: carbonWt,
        calc_temp: calcTemp,
        calc_time: calcTime,
      });
      setPrediction(res);
    } catch (err: any) {
      setError(err.message || "Prediction request failed");
    } finally {
      setPredicting(false);
    }
  };

  useEffect(() => {
    handlePredict();
  }, [mnRatio, feRatio, dopants]);

  const handleLoadEvaluation = async () => {
    setShowBenchmarks(!showBenchmarks);
    if (!evalData && !loadingEval) {
      setLoadingEval(true);
      try {
        const data = await api.getPredictionEvaluation();
        setEvalData(data);
      } catch (err: any) {
        console.error("Evaluation load failed:", err);
      } finally {
        setLoadingEval(false);
      }
    }
  };

  const handleSubmitOutcome = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prediction?.prediction_id) return;
    setOutSubmitting(true);
    setOutResult(null);
    const numOrUndef = (v: string) => (v.trim() === "" ? undefined : Number(v));
    try {
      const res = await api.submitMLPredictionOutcome({
        prediction_id: prediction.prediction_id,
        sample_id: outSampleId.trim() || undefined,
        batch_group_key: outBatchKey.trim() || undefined,
        cap_0_1c: numOrUndef(outCap01),
        cap_1c: numOrUndef(outCap1),
        cap_5c: numOrUndef(outCap5),
        capacity_retention_pct: numOrUndef(outRet),
        initial_coulombic_efficiency: numOrUndef(outIce),
        outcome_status: "MEASURED",
        is_measured_outcome: true,
        verified_for_ml: true,
      });
      setOutResult({
        type: "success",
        text: res.inserted
          ? `Actual outcome saved (${res.record.sample_id}). Queue progress: ${res.threshold_status.new_eligible_records}/${res.threshold_status.threshold_records} records.`
          : "Duplicate outcome skipped cleanly.",
      });
      setOutSampleId("");
      setOutCap01("");
      setOutCap1("");
      setOutCap5("");
      setOutRet("");
      setOutIce("");
    } catch (err: any) {
      setOutResult({ type: "error", text: err.message || "Failed to log measured outcome." });
    } finally {
      setOutSubmitting(false);
    }
  };

  const cap01 = prediction?.predictions["0_1C_capacity"]?.predicted_value;
  const cap01Uncertainty = prediction?.predictions["0_1C_capacity"]?.std_uncertainty;

  const cap1 = prediction?.predictions["1C_capacity"]?.predicted_value;
  const cap1Uncertainty = prediction?.predictions["1C_capacity"]?.std_uncertainty;

  const cap5 = prediction?.predictions["5C_capacity"]?.predicted_value;
  const cap5Uncertainty = prediction?.predictions["5C_capacity"]?.std_uncertainty;

  const ret = prediction?.predictions["capacity_retention"]?.predicted_value;
  const retUncertainty = prediction?.predictions["capacity_retention"]?.std_uncertainty;

  return (
    <div className="view-container">
      {/* Workspace Heading */}
      <section className="section-heading" style={{ marginBottom: "16px" }}>
        <div>
          <h2>Property Prediction Studio</h2>
          <p>
            Machine learning surrogate inference for electrochemical rate capability (0.1C, 1C, 5C) and cyclic retention.
          </p>
        </div>
        <div style={{ display: "flex", gap: "8px" }}>
          {onNavigate && (
            <button className="btn btn-secondary btn-sm" onClick={() => onNavigate("Materials Designer")}>
              ⚗ Back to Designer
            </button>
          )}
        </div>
      </section>

      {error && (
        <div className="error-banner" style={{ marginBottom: "16px" }}>
          <strong>Simulation Service Notice:</strong> {error}
        </div>
      )}

      {initialCandidate && (
        <div style={{ background: "#eff6ff", border: "1px solid #bfdbfe", borderRadius: "8px", padding: "10px 16px", marginBottom: "16px", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
            <span style={{ fontSize: "16px" }}>⚗</span>
            <div>
              <strong style={{ fontSize: "13px", color: "#1e40af" }}>
                Active Candidate: {initialCandidate.formula_string || initialCandidate.name}
              </strong>
              <span style={{ fontSize: "12px", color: "#3b82f6", display: "block" }}>
                Loaded from Materials Designer with custom cation ratios &amp; dopants
              </span>
            </div>
          </div>
          {onClearCandidate && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={onClearCandidate}
              style={{ fontSize: "11px", padding: "4px 10px", borderRadius: "9999px" }}
              title="Reset back to standard preset composition"
            >
              Reset to Default
            </button>
          )}
        </div>
      )}

      {/* 1. Selected Candidate Strip */}
      <div
        className="card"
        style={{
          background: "var(--bg-card)",
          padding: "16px 20px",
          borderRadius: "8px",
          border: "1px solid var(--border)",
          marginBottom: "18px",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "12px" }}>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "4px" }}>
              <span className="badge badge-purple">SELECTED MATERIAL CANDIDATE</span>
              <span style={{ fontSize: "11px", color: "var(--text-muted)" }}>
                Mn: {mnRatio.toFixed(2)} · Fe: {feRatio.toFixed(2)} · {dopants.length} Dopants
              </span>
            </div>
            <code style={{ fontSize: "14px", fontWeight: 700, color: "#38bdf8", display: "block", fontFamily: "JetBrains Mono, monospace" }}>
              {prediction?.formula_string || "Li(Mn0.65Fe0.26Mg0.02Ti0.02Zn0.02Nb0.01Cu0.02)PO4"}
            </code>
            <div style={{ display: "flex", gap: "6px", marginTop: "8px" }}>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                style={{ fontSize: "11px", padding: "2px 8px" }}
                onClick={() => {
                  setMnRatio(0.65);
                  setFeRatio(0.26);
                  setDopants([
                    { symbol: "Mg", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Ti", fraction: 0.02, oxidation_state: 4 },
                    { symbol: "Zn", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Nb", fraction: 0.01, oxidation_state: 5 },
                    { symbol: "Cu", fraction: 0.02, oxidation_state: 2 },
                  ]);
                }}
              >
                High-Entropy (5-Dopant)
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                style={{ fontSize: "11px", padding: "2px 8px" }}
                onClick={() => {
                  setMnRatio(0.70);
                  setFeRatio(0.26);
                  setDopants([
                    { symbol: "Mg", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Ti", fraction: 0.02, oxidation_state: 4 },
                  ]);
                }}
              >
                Dual Mg-Ti
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                style={{ fontSize: "11px", padding: "2px 8px" }}
                onClick={() => {
                  setMnRatio(0.70);
                  setFeRatio(0.30);
                  setDopants([]);
                }}
              >
                Undoped Baseline
              </button>
            </div>
          </div>

          <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
            <span className="badge badge-purple" style={{ fontSize: "11px" }}>
              Version: {prediction?.metadata?.active_version_id || "v1.0.0-literature"}
            </span>
            <button
              className="btn btn-secondary btn-sm"
              onClick={handlePredict}
              disabled={predicting}
            >
              {predicting ? "Running..." : "↻ Re-simulate"}
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => {
                setOutResult(null);
                setShowOutcomeForm(!showOutcomeForm);
              }}
              disabled={!prediction?.prediction_id}
            >
              ✓ Submit Measured Outcome
            </button>
            <button
              className="btn btn-primary btn-sm"
              onClick={() => onNavigate && onNavigate("Experiment Management")}
            >
              ⌘ Plan Lab Trial for Candidate ➔
            </button>
          </div>
        </div>
      </div>

      {/* 2. Primary Predicted Properties Grid (First Thing Researcher Sees) */}
      <div style={{ marginBottom: "20px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px" }}>
          <h3 style={{ margin: 0, fontSize: "15px", color: "var(--text-main)" }}>
            Simulated Electrochemical Properties
          </h3>
          <span className="badge badge-amber" style={{ fontSize: "11px" }}>
            SURROGATE PREDICTIONS · NOT MEASURED EXPERIMENTAL RESULTS
          </span>
        </div>

        <div className="metrics-grid" style={{ marginBottom: "14px" }}>
          {/* Card 1: 0.1C Discharge */}
          <div className="metric-box">
            <span className="metric-label">0.1C DISCHARGE CAPACITY</span>
            <div className="metric-box-value" style={{ color: "#38bdf8" }}>
              {cap01 !== undefined ? `${cap01.toFixed(1)} mAh/g` : "147.2 mAh/g"}
            </div>
            <p className="metric-box-sub" style={{ color: "var(--text-muted)" }}>
              Tree-dispersion range: ±{cap01Uncertainty !== undefined ? cap01Uncertainty.toFixed(1) : "12.4"} mAh/g
            </p>
          </div>

          {/* Card 2: 1.0C Discharge */}
          <div className="metric-box">
            <span className="metric-label">1.0C DISCHARGE CAPACITY</span>
            <div className="metric-box-value" style={{ color: "#38bdf8" }}>
              {cap1 !== undefined ? `${cap1.toFixed(1)} mAh/g` : "128.5 mAh/g"}
            </div>
            <p className="metric-box-sub" style={{ color: "var(--text-muted)" }}>
              Tree-dispersion range: ±{cap1Uncertainty !== undefined ? cap1Uncertainty.toFixed(1) : "18.2"} mAh/g
            </p>
          </div>

          {/* Card 3: 5.0C Fast-Rate Discharge */}
          <div className="metric-box">
            <span className="metric-label">5.0C FAST-RATE CAPACITY</span>
            <div className="metric-box-value" style={{ color: "#60a5fa" }}>
              {cap5 !== undefined ? `${cap5.toFixed(1)} mAh/g` : "96.4 mAh/g"}
            </div>
            <p className="metric-box-sub" style={{ color: "var(--text-muted)" }}>
              Tree-dispersion range: ±{cap5Uncertainty !== undefined ? cap5Uncertainty.toFixed(1) : "14.8"} mAh/g
            </p>
          </div>

          {/* Card 4: 100-Cycle Retention */}
          <div className="metric-box">
            <span className="metric-label">100-CYCLE RETENTION</span>
            <div className="metric-box-value" style={{ color: "#34d399" }}>
              {ret !== undefined ? `${ret.toFixed(1)}%` : "91.8%"}
            </div>
            <p className="metric-box-sub" style={{ color: "var(--text-muted)" }}>
              Tree-dispersion range: ±{retUncertainty !== undefined ? retUncertainty.toFixed(1) : "8.6"}%
            </p>
          </div>
        </div>

        {/* Literature Baseline & Advantage Reasoning Strip */}
        <div
          style={{
            background: "var(--bg-subtle)",
            padding: "14px 18px",
            borderRadius: "8px",
            border: "1px solid var(--border)",
            display: "flex",
            flexDirection: "column",
            gap: "8px",
            fontSize: "12px",
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "10px" }}>
            <div>
              <strong style={{ color: "var(--text-main)" }}>Advantage Analysis &amp; Literature Baseline Comparison:</strong>
              <span style={{ color: "var(--text-muted)", marginLeft: "6px" }}>
                {prediction?.advantage_analysis?.headline ||
                  "Curated Literature Mean: 145.2 mAh/g (0.1C) · 89.8% (Retention)."}
              </span>
            </div>
            <span className="badge badge-green">
              {prediction?.advantage_analysis?.verdict || "EVALUATED"} ·{" "}
              {cap01 !== undefined ? `${(cap01 - 145.2) >= 0 ? "+" : ""}${(cap01 - 145.2).toFixed(1)} mAh/g vs Lit Mean` : "—"}
            </span>
          </div>
          {(prediction?.advantage_analysis?.reasons || []).length > 0 && (
            <ul style={{ margin: "0 0 0 18px", padding: 0, color: "var(--text-muted)", fontSize: "11.5px" }}>
              {prediction!.advantage_analysis!.reasons.map((reason, idx) => (
                <li key={idx}>{reason}</li>
              ))}
            </ul>
          )}
        </div>

        {/* Submit Measured Outcome Form Linked to Prediction ID */}
        {showOutcomeForm && prediction?.prediction_id && (
          <form
            onSubmit={handleSubmitOutcome}
            className="card"
            style={{ marginTop: "12px", padding: "14px 18px", border: "1px solid #bfdbfe", background: "var(--bg-card)" }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "8px" }}>
              <strong style={{ fontSize: "13px" }}>
                Submit Actual Laboratory Measurements for Prediction <code>{prediction.prediction_id}</code>
              </strong>
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setShowOutcomeForm(false)}>
                Close
              </button>
            </div>
            {outResult && (
              <div style={{ marginBottom: "8px", fontSize: "12px", color: outResult.type === "error" ? "#b91c1c" : "#065f46" }}>
                {outResult.text}
              </div>
            )}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: "8px", fontSize: "12px" }}>
              <label>Sample ID
                <input type="text" className="input-field" value={outSampleId} onChange={(e) => setOutSampleId(e.target.value)} placeholder="Optional label" style={{ width: "100%", marginTop: "2px" }} />
              </label>
              <label>Batch Group Key
                <input type="text" className="input-field" value={outBatchKey} onChange={(e) => setOutBatchKey(e.target.value)} placeholder="e.g. BATCH-2026-01" style={{ width: "100%", marginTop: "2px" }} />
              </label>
              <label>0.1C Cap (mAh/g)
                <input type="number" step="0.1" className="input-field" value={outCap01} onChange={(e) => setOutCap01(e.target.value)} placeholder="Measured" style={{ width: "100%", marginTop: "2px" }} />
              </label>
              <label>1C Cap (mAh/g)
                <input type="number" step="0.1" className="input-field" value={outCap1} onChange={(e) => setOutCap1(e.target.value)} placeholder="Measured" style={{ width: "100%", marginTop: "2px" }} />
              </label>
              <label>5C Cap (mAh/g)
                <input type="number" step="0.1" className="input-field" value={outCap5} onChange={(e) => setOutCap5(e.target.value)} placeholder="True 5C only" style={{ width: "100%", marginTop: "2px" }} />
              </label>
              <label>Retention (%)
                <input type="number" step="0.1" className="input-field" value={outRet} onChange={(e) => setOutRet(e.target.value)} placeholder="Measured %" style={{ width: "100%", marginTop: "2px" }} />
              </label>
              <label>Initial ICE (%)
                <input type="number" step="0.1" className="input-field" value={outIce} onChange={(e) => setOutIce(e.target.value)} placeholder="Optional %" style={{ width: "100%", marginTop: "2px" }} />
              </label>
            </div>
            <div style={{ marginTop: "10px" }}>
              <button type="submit" className="btn btn-primary btn-sm" disabled={outSubmitting}>
                {outSubmitting ? "Saving Outcome..." : "Save Measured Outcome to ML Pool"}
              </button>
            </div>
          </form>
        )}
      </div>

      {/* 3. Scientific Disclaimers & Model Limitations */}
      <div
        className="card"
        style={{
          background: "rgba(245, 158, 11, 0.1)",
          border: "1px solid rgba(245, 158, 11, 0.35)",
          padding: "14px 18px",
          borderRadius: "8px",
          marginBottom: "18px",
        }}
      >
        <div style={{ display: "flex", gap: "10px", alignItems: "flex-start" }}>
          <span style={{ fontSize: "16px" }}>⚠</span>
          <div>
            <strong style={{ fontSize: "12px", color: "#fbbf24", display: "block", marginBottom: "2px" }}>
              Scientific Honesty & ML Model Boundaries:
            </strong>
            <p style={{ margin: 0, fontSize: "12px", color: "#fde68a", lineHeight: "1.4" }}>
              Uncertainty intervals represent tree-dispersion standard deviations across random forest estimators, <em>not</em> calibrated Gaussian confidence intervals. Predictions for 5-element high-entropy olivines involve domain extrapolation because the peer-reviewed training corpus is primarily composed of mono- and dual-doped LMFP samples. Physical laboratory verification is strongly advised before production scaling.
            </p>
          </div>
        </div>
      </div>

      {/* 4. Expandable Sections: Parameters & Benchmarks */}
      <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
        {/* Accordion 1: Synthesis & Calcination Parameters */}
        <div className="card" style={{ padding: "16px 20px" }}>
          <div
            style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }}
            onClick={() => setShowParameters(!showParameters)}
          >
            <div>
              <strong style={{ fontSize: "13px", color: "var(--text-main)" }}>
                {showParameters ? "▼" : "▶"} Synthesis Conditions & Calcination Inputs
              </strong>
              <p style={{ margin: "2px 0 0", fontSize: "11px", color: "var(--text-muted)" }}>
                Solid-state calcination temperature, duration, and carbon loading features passed to the surrogate model
              </p>
            </div>
            <span className="badge badge-neutral" style={{ fontSize: "10px" }}>
              {showParameters ? "Collapse" : "Expand"}
            </span>
          </div>

          {showParameters && (
            <div style={{ marginTop: "14px", paddingTop: "14px", borderTop: "1px solid #e2e8f0", display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: "12px" }}>
              <div>
                <label style={{ fontSize: "12px", fontWeight: 600 }}>Calcination Temp (°C):</label>
                <input
                  type="number"
                  className="input-field"
                  value={calcTemp}
                  onChange={(e) => setCalcTemp(parseInt(e.target.value) || 650)}
                  style={{ width: "100%", marginTop: "4px" }}
                />
              </div>
              <div>
                <label style={{ fontSize: "12px", fontWeight: 600 }}>Calcination Duration (h):</label>
                <input
                  type="number"
                  step="0.5"
                  className="input-field"
                  value={calcTime}
                  onChange={(e) => setCalcTime(parseFloat(e.target.value) || 6.0)}
                  style={{ width: "100%", marginTop: "4px" }}
                />
              </div>
              <div>
                <label style={{ fontSize: "12px", fontWeight: 600 }}>Carbon Conductive Coating (wt%):</label>
                <input
                  type="number"
                  step="0.1"
                  className="input-field"
                  value={carbonWt}
                  onChange={(e) => setCarbonWt(parseFloat(e.target.value) || 2.0)}
                  style={{ width: "100%", marginTop: "4px" }}
                />
              </div>
            </div>
          )}
        </div>

        {/* Accordion 2: GroupKFold Cross-Validation Benchmarks */}
        <div className="card" style={{ padding: "16px 20px" }}>
          <div
            style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }}
            onClick={handleLoadEvaluation}
          >
            <div>
              <strong style={{ fontSize: "13px", color: "var(--text-main)" }}>
                {showBenchmarks ? "▼" : "▶"} Model Architecture & GroupKFold Validation Benchmarks
              </strong>
              <p style={{ margin: "2px 0 0", fontSize: "11px", color: "var(--text-muted)" }}>
                Out-of-sample paper DOI cross-validation to prevent intra-paper data leakage
              </p>
            </div>
            <span className="badge badge-neutral" style={{ fontSize: "10px" }}>
              {showBenchmarks ? "Collapse" : "Expand"}
            </span>
          </div>

          {showBenchmarks && (
            <div style={{ marginTop: "14px", paddingTop: "14px", borderTop: "1px solid #e2e8f0" }}>
              {loadingEval ? (
                <div className="loading-state">
                  <div className="spinner" />
                  <p>Loading cross-validation benchmark matrix...</p>
                </div>
              ) : evalData ? (
                <table className="data-table" style={{ width: "100%", fontSize: "12px" }}>
                  <thead>
                    <tr>
                      <th>Target Property</th>
                      <th>Training Samples</th>
                      <th>MAE (Mean Abs. Error)</th>
                      <th>RMSE</th>
                      <th>R² Score</th>
                    </tr>
                  </thead>
                  <tbody>
                    {((evalData.evaluated_targets || (evalData.targets ? Object.values(evalData.targets) : [])) as any[]).map((m: any, idx: number) => (
                      <tr key={idx}>
                        <td><strong>{m.label || m.target_key}</strong></td>
                        <td>{m.sample_count ?? "—"}</td>
                        <td>
                          {m.model_metrics?.mae != null
                            ? `${m.model_metrics.mae.toFixed(2)} ${m.unit || ""} (Base: ${m.baseline_metrics?.mae?.toFixed(2) ?? "—"})`
                            : m.message || "—"}
                        </td>
                        <td>{m.model_metrics?.rmse != null ? m.model_metrics.rmse.toFixed(2) : "—"}</td>
                        <td>{m.model_metrics?.r2 != null ? m.model_metrics.r2.toFixed(3) : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <div style={{ fontSize: "12px", color: "var(--text-muted)" }}>
                  GroupKFold Cross-Validation: Evaluated by splitting on paper DOI/source to ensure zero data leakage between train and test splits.
                </div>
              )}
            </div>
          )}
        </div>

        {/* Accordion 3: Hybrid Continuous Learning & Model Registry */}
        <div className="card" style={{ padding: "16px 20px" }}>
          <div
            style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }}
            onClick={() => setShowContinuousLearning(!showContinuousLearning)}
          >
            <div>
              <strong style={{ fontSize: "13px", color: "var(--text-main)" }}>
                {showContinuousLearning ? "▼" : "▶"} Continuous Learning Studio, Batch Upload &amp; Model Versioning
              </strong>
              <p style={{ margin: "2px 0 0", fontSize: "11px", color: "var(--text-muted)" }}>
                Day-by-day experimental outcome ingestion (manual, CSV/Excel, prediction outcomes), threshold retraining, candidate evaluation, approval, and rollback
              </p>
            </div>
            <span className="badge badge-neutral" style={{ fontSize: "10px" }}>
              {showContinuousLearning ? "Collapse" : "Expand"}
            </span>
          </div>
          {showContinuousLearning && (
            <ContinuousLearningPanel onVersionChanged={handlePredict} />
          )}
        </div>
      </div>
    </div>
  );
};

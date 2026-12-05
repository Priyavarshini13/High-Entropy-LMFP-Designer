import React, { useEffect, useState } from "react";
import { api, type Dopant } from "../api";

interface ContinuousLearningPanelProps {
  onVersionChanged?: () => void;
}

export const ContinuousLearningPanel: React.FC<ContinuousLearningPanelProps> = ({
  onVersionChanged,
}) => {
  const [statusData, setStatusData] = useState<any>(null);
  const [storageHealth, setStorageHealth] = useState<any>(null);
  const [versions, setVersions] = useState<any[]>([]);
  const [selectedVersion, setSelectedVersion] = useState<any>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [actionMsg, setActionMsg] = useState<{ type: "success" | "error"; text: string } | null>(null);

  // Threshold settings state
  const [minNewRecords, setMinNewRecords] = useState<number>(20);
  const [minNewGroups, setMinNewGroups] = useState<number>(5);
  const [autoTrigger, setAutoTrigger] = useState<boolean>(true);
  const [savingConfig, setSavingConfig] = useState<boolean>(false);

  // Manual training entry state
  const [sampleId, setSampleId] = useState<string>("");
  const [batchGroupKey, setBatchGroupKey] = useState<string>("");
  const [mnFrac, setMnFrac] = useState<number>(0.7);
  const [feFrac, setFeFrac] = useState<number>(0.26);
  const [dopantListText, setDopantListText] = useState<string>("Mg:0.02, Ti:0.02");
  const [carbonWt, setCarbonWt] = useState<number>(2.5);
  const [calcTemp, setCalcTemp] = useState<string>("680");
  const [calcTime, setCalcTime] = useState<string>("8.0");
  const [cap005c, setCap005c] = useState<string>("");
  const [cap01c, setCap01c] = useState<string>("");
  const [cap1c, setCap1c] = useState<string>("");
  const [cap5c, setCap5c] = useState<string>("");
  const [retentionPct, setRetentionPct] = useState<string>("");
  const [icePct, setIcePct] = useState<string>("");
  const [isFailedExperiment, setIsFailedExperiment] = useState<boolean>(false);
  const [submittingManual, setSubmittingManual] = useState<boolean>(false);

  // CSV/Excel upload state
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadReport, setUploadReport] = useState<any>(null);
  const [uploading, setUploading] = useState<boolean>(false);

  // Active jobs / version controls
  const [retrainingTriggering, setRetrainingTriggering] = useState<boolean>(false);
  const [promotingId, setPromotingId] = useState<string | null>(null);

  // Daily automation pipeline state
  const [pipelineStatus, setPipelineStatus] = useState<any>(null);
  const [runningPipeline, setRunningPipeline] = useState<boolean>(false);

  const loadAll = async () => {
    setLoading(true);
    try {
      const [st, sh, vers, pipe] = await Promise.all([
        api.getMLContinuousLearningStatus(),
        api.getMLStorageHealth().catch(() => null),
        api.getMLModelVersions(),
        api.getPipelineStatus().catch(() => null),
      ]);
      setStatusData(st);
      setStorageHealth(sh);
      setVersions(vers.versions || []);
      setPipelineStatus(pipe);
      if (st?.config) {
        setMinNewRecords(st.config.min_new_records ?? 20);
        setMinNewGroups(st.config.min_new_groups ?? 5);
        setAutoTrigger(Boolean(st.config.auto_trigger_enabled ?? true));
      }
      if (vers.versions?.length && !selectedVersion) {
        const pendingOrActive =
          vers.versions.find((v: any) => v.status === "pending_approval") ||
          vers.versions.find((v: any) => v.is_active) ||
          vers.versions[0];
        setSelectedVersion(pendingOrActive);
      }
    } catch (err: any) {
      setActionMsg({ type: "error", text: err.message || "Failed to load continuous learning registry." });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  // Poll automatically while a retraining job is queued or running
  useEffect(() => {
    const activeRun = statusData?.active_retraining_run;
    if (!activeRun || !["queued", "running"].includes(activeRun.status)) return;
    const timer = setInterval(() => {
      loadAll();
    }, 3500);
    return () => clearInterval(timer);
  }, [statusData?.active_retraining_run?.run_id, statusData?.active_retraining_run?.status]);

  const parseDopantText = (txt: string): Dopant[] => {
    const res: Dopant[] = [];
    for (const part of txt.split(",")) {
      const clean = part.trim();
      if (!clean) continue;
      const [sym, fracStr] = clean.split(":").map((s) => s.trim());
      const frac = parseFloat(fracStr);
      if (sym && !Number.isNaN(frac) && frac > 0) {
        res.push({ symbol: sym, fraction: frac, oxidation_state: 2 });
      }
    }
    return res;
  };

  const optNum = (s: string): number | undefined => {
    const trimmed = s.trim();
    if (!trimmed) return undefined;
    const n = Number(trimmed);
    return Number.isNaN(n) ? undefined : n;
  };

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingConfig(true);
    setActionMsg(null);
    try {
      await api.updateMLConfig({
        min_new_records: minNewRecords,
        min_new_groups: minNewGroups,
        auto_trigger_enabled: autoTrigger,
      });
      setActionMsg({ type: "success", text: "Retraining threshold configuration updated." });
      await loadAll();
    } catch (err: any) {
      setActionMsg({ type: "error", text: err.message || "Failed to update threshold config." });
    } finally {
      setSavingConfig(false);
    }
  };

  const handleManualSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmittingManual(true);
    setActionMsg(null);
    try {
      const res = await api.ingestManualMLRecord({
        sample_id: sampleId.trim(),
        batch_group_key: batchGroupKey.trim() || undefined,
        mn_frac: mnFrac,
        fe_frac: feFrac,
        dopants: parseDopantText(dopantListText),
        carbon_wt_pct: carbonWt,
        calcination_temp_c: optNum(calcTemp),
        calcination_duration_h: optNum(calcTime),
        cap_0_05c: optNum(cap005c),
        cap_0_1c: optNum(cap01c),
        cap_1c: optNum(cap1c),
        cap_5c: optNum(cap5c),
        capacity_retention_pct: optNum(retentionPct),
        initial_coulombic_efficiency: optNum(icePct),
        outcome_status: isFailedExperiment ? "FAILED_EXPERIMENT" : "MEASURED",
        is_measured_outcome: true,
        is_failed_experiment: isFailedExperiment,
        verified_for_ml: true,
      });
      setActionMsg({
        type: "success",
        text: res.inserted
          ? `Validated & ingested '${res.record.sample_id}' into continuous training pool.`
          : `Duplicate skipped cleanly (matching record '${res.record.sample_id}' already exists).`,
      });
      setSampleId("");
      await loadAll();
    } catch (err: any) {
      setActionMsg({ type: "error", text: err.message || "Validation failed." });
    } finally {
      setSubmittingManual(false);
    }
  };

  const handleTabularUpload = async (dryRun: boolean) => {
    if (!uploadFile) return;
    setUploading(true);
    setActionMsg(null);
    try {
      const res = await api.uploadMLTrainingDataset(uploadFile, dryRun);
      setUploadReport(res);
      setActionMsg({
        type: "success",
        text: dryRun
          ? `Dry-run validation complete: ${res.accepted_count} valid, ${res.duplicate_count} duplicate(s), ${res.rejected_count} rejected.`
          : `Dataset uploaded: ${res.accepted_count} record(s) ingested, ${res.duplicate_count} duplicate(s) skipped, ${res.rejected_count} rejected.`,
      });
      if (!dryRun) {
        await loadAll();
      }
    } catch (err: any) {
      setActionMsg({ type: "error", text: err.message || "Tabular upload failed." });
    } finally {
      setUploading(false);
    }
  };

  const handleTriggerRetrain = async () => {
    setRetrainingTriggering(true);
    setActionMsg(null);
    try {
      const res = await api.triggerMLRetrain("manual");
      setActionMsg({
        type: "success",
        text: `Candidate retraining job '${res.run?.run_id}' queued (candidate only — manual approval required before promotion).`,
      });
      await loadAll();
    } catch (err: any) {
      setActionMsg({ type: "error", text: err.message || "Could not start retraining job." });
    } finally {
      setRetrainingTriggering(false);
    }
  };

  const handleApproveVersion = async (versionId: string) => {
    setPromotingId(versionId);
    setActionMsg(null);
    try {
      const res = await api.approveMLModelVersion(versionId);
      setActionMsg({ type: "success", text: `Model version '${res.active_version_id}' approved and promoted to active serving.` });
      await loadAll();
      onVersionChanged?.();
    } catch (err: any) {
      setActionMsg({ type: "error", text: err.message || "Promotion blocked by gate or permissions." });
    } finally {
      setPromotingId(null);
    }
  };

  const handleRollbackVersion = async (versionId: string) => {
    setPromotingId(versionId);
    setActionMsg(null);
    try {
      const res = await api.rollbackMLModelVersion(versionId);
      setActionMsg({ type: "success", text: `Rolled back active model serving to '${res.active_version_id}'.` });
      await loadAll();
      onVersionChanged?.();
    } catch (err: any) {
      setActionMsg({ type: "error", text: err.message || "Rollback failed." });
    } finally {
      setPromotingId(null);
    }
  };

  const ts = statusData?.threshold_status;
  const activeRun = statusData?.active_retraining_run;
  const progressRecPct = ts ? Math.min(100, Math.round((ts.new_eligible_records / Math.max(1, ts.threshold_records)) * 100)) : 0;
  const progressGrpPct = ts ? Math.min(100, Math.round((ts.new_independent_groups / Math.max(1, ts.threshold_groups)) * 100)) : 0;

  return (
    <div style={{ marginTop: "20px", display: "flex", flexDirection: "column", gap: "16px" }}>
      {actionMsg && (
        <div
          className="card"
          style={{
            padding: "12px 16px",
            background: actionMsg.type === "error" ? "#fef2f2" : "#ecfdf5",
            border: `1px solid ${actionMsg.type === "error" ? "#fecaca" : "#a7f3d0"}`,
            color: actionMsg.type === "error" ? "#991b1b" : "#065f46",
            fontSize: "13px",
          }}
        >
          {actionMsg.text}
        </div>
      )}

      {/* 1. Eligibility, Threshold & Infrastructure Health */}
      <div className="card" style={{ padding: "18px 20px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "10px", marginBottom: "12px" }}>
          <div>
            <h3 style={{ margin: 0, fontSize: "15px", color: "var(--text-main)" }}>
              Continuous Learning Pool &amp; Retraining Threshold
            </h3>
            <p style={{ margin: "2px 0 0", fontSize: "12px", color: "var(--text-muted)" }}>
              Only verified measured outcomes (not planned or predicted values) count toward threshold retraining. Threshold triggers candidate training only.
            </p>
          </div>
          <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
            <span className="badge badge-purple">
              Active Model: {ts?.active_version_id || "v1.0.0-literature"}
            </span>
            <span className={`badge ${storageHealth?.storage?.ready ? "badge-green" : "badge-amber"}`}>
              Bucket ({storageHealth?.storage?.bucket || "ecmt-uploads"}): {storageHealth?.storage?.ready ? "Verified Private" : "Not Provisioned / Local"}
            </span>
            <span className="badge badge-neutral">
              DB: {statusData?.persistence?.engine || "Checking..."}
            </span>
          </div>
        </div>

        {loading && !statusData ? (
          <div style={{ fontSize: "12px", color: "var(--text-muted)" }}>Loading continuous learning status...</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(230px, 1fr))", gap: "14px" }}>
            <div style={{ padding: "12px", borderRadius: "8px", border: "1px solid var(--border)", background: "var(--bg-subtle)" }}>
              <div style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)", textTransform: "uppercase" }}>
                New Eligible Measured Records
              </div>
              <div style={{ fontSize: "20px", fontWeight: 700, color: "#2563eb", margin: "4px 0" }}>
                {ts?.new_eligible_records ?? 0} / {ts?.threshold_records ?? 20}
              </div>
              <div style={{ height: "6px", borderRadius: "999px", background: "#e2e8f0", overflow: "hidden" }}>
                <div style={{ width: `${progressRecPct}%`, height: "100%", background: "#2563eb" }} />
              </div>
              <div style={{ fontSize: "11px", color: "var(--text-muted)", marginTop: "6px" }}>
                Total verified lab pool: {ts?.total_eligible_records ?? 0} records
              </div>
            </div>

            <div style={{ padding: "12px", borderRadius: "8px", border: "1px solid var(--border)", background: "var(--bg-subtle)" }}>
              <div style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)", textTransform: "uppercase" }}>
                New Independent Sample/Batch Groups
              </div>
              <div style={{ fontSize: "20px", fontWeight: 700, color: "#059669", margin: "4px 0" }}>
                {ts?.new_independent_groups ?? 0} / {ts?.threshold_groups ?? 5}
              </div>
              <div style={{ height: "6px", borderRadius: "999px", background: "#e2e8f0", overflow: "hidden" }}>
                <div style={{ width: `${progressGrpPct}%`, height: "100%", background: "#059669" }} />
              </div>
              <div style={{ fontSize: "11px", color: "var(--text-muted)", marginTop: "6px" }}>
                Total lab groups: {ts?.total_independent_lab_groups ?? 0} (Lab eval gate requires ≥ 5)
              </div>
            </div>

            <form onSubmit={handleSaveConfig} style={{ padding: "12px", borderRadius: "8px", border: "1px solid var(--border)", background: "var(--bg-subtle)", display: "flex", flexDirection: "column", gap: "8px" }}>
              <div style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)", textTransform: "uppercase" }}>
                Retraining Policy Settings
              </div>
              <div style={{ display: "flex", gap: "8px" }}>
                <label style={{ fontSize: "11px", flex: 1 }}>
                  Min Records
                  <input type="number" min={1} max={500} className="input-field" value={minNewRecords} onChange={(e) => setMinNewRecords(Number(e.target.value) || 20)} style={{ width: "100%", marginTop: "2px", padding: "4px 6px" }} />
                </label>
                <label style={{ fontSize: "11px", flex: 1 }}>
                  Min Groups
                  <input type="number" min={1} max={100} className="input-field" value={minNewGroups} onChange={(e) => setMinNewGroups(Number(e.target.value) || 5)} style={{ width: "100%", marginTop: "2px", padding: "4px 6px" }} />
                </label>
              </div>
              <label style={{ fontSize: "11px", display: "flex", alignItems: "center", gap: "6px" }}>
                <input type="checkbox" checked={autoTrigger} onChange={(e) => setAutoTrigger(e.target.checked)} />
                Auto-train candidate at threshold (manual promote only)
              </label>
              <div style={{ display: "flex", gap: "8px" }}>
                <button type="submit" className="btn btn-secondary btn-sm" disabled={savingConfig}>
                  {savingConfig ? "Saving..." : "Save Policy"}
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={handleTriggerRetrain}
                  disabled={retrainingTriggering || Boolean(activeRun)}
                >
                  {activeRun ? `Job ${activeRun.status}...` : retrainingTriggering ? "Queueing..." : "Retrain Candidate Now"}
                </button>
              </div>
            </form>
          </div>
        )}
      </div>

      {/* 2. Manual Data Entry + CSV/Excel Batch Upload */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: "16px" }}>
        <form onSubmit={handleManualSubmit} className="card" style={{ padding: "18px 20px" }}>
          <h4 style={{ margin: "0 0 10px", fontSize: "14px" }}>Manual Measured Outcome Entry (For Continuous Learning)</h4>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: "8px", fontSize: "12px" }}>
            <label>Sample ID *
              <input required type="text" className="input-field" value={sampleId} onChange={(e) => setSampleId(e.target.value)} placeholder="e.g. ECMT-LAB-26-01" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>Sample / Batch Group Key
              <input type="text" className="input-field" value={batchGroupKey} onChange={(e) => setBatchGroupKey(e.target.value)} placeholder="e.g. BATCH-2026-A" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>Mn Fraction
              <input type="number" step="0.01" min="0" max="1" className="input-field" value={mnFrac} onChange={(e) => setMnFrac(Number(e.target.value))} style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>Fe Fraction
              <input type="number" step="0.01" min="0" max="1" className="input-field" value={feFrac} onChange={(e) => setFeFrac(Number(e.target.value))} style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label style={{ gridColumn: "span 2" }}>Dopants (Symbol:Fraction, comma-separated)
              <input type="text" className="input-field" value={dopantListText} onChange={(e) => setDopantListText(e.target.value)} placeholder="Mg:0.02, Ti:0.02" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>Carbon wt%
              <input type="number" step="0.1" min="0" max="30" className="input-field" value={carbonWt} onChange={(e) => setCarbonWt(Number(e.target.value))} style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>Calcination Temp (°C) / Time (h)
              <div style={{ display: "flex", gap: "4px", marginTop: "2px" }}>
                <input type="number" className="input-field" value={calcTemp} onChange={(e) => setCalcTemp(e.target.value)} placeholder="680" style={{ width: "55%" }} />
                <input type="number" step="0.5" className="input-field" value={calcTime} onChange={(e) => setCalcTime(e.target.value)} placeholder="8" style={{ width: "45%" }} />
              </div>
            </label>
            <label>0.05C Cap (mAh/g)
              <input type="number" step="0.1" className="input-field" value={cap005c} onChange={(e) => setCap005c(e.target.value)} placeholder="Optional" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>0.1C Cap (mAh/g)
              <input type="number" step="0.1" className="input-field" value={cap01c} onChange={(e) => setCap01c(e.target.value)} placeholder="e.g. 154.6" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>1C Cap (mAh/g)
              <input type="number" step="0.1" className="input-field" value={cap1c} onChange={(e) => setCap1c(e.target.value)} placeholder="e.g. 135.2" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>5C Cap (mAh/g)
              <input type="number" step="0.1" className="input-field" value={cap5c} onChange={(e) => setCap5c(e.target.value)} placeholder="True 5C only" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>Retention (%)
              <input type="number" step="0.1" className="input-field" value={retentionPct} onChange={(e) => setRetentionPct(e.target.value)} placeholder="e.g. 94.5" style={{ width: "100%", marginTop: "2px" }} />
            </label>
            <label>Initial ICE (%)
              <input type="number" step="0.1" className="input-field" value={icePct} onChange={(e) => setIcePct(e.target.value)} placeholder="Optional" style={{ width: "100%", marginTop: "2px" }} />
            </label>
          </div>
          <label style={{ fontSize: "11px", display: "flex", alignItems: "center", gap: "6px", marginTop: "10px" }}>
            <input type="checkbox" checked={isFailedExperiment} onChange={(e) => setIsFailedExperiment(e.target.checked)} />
            Label as Verified Failed Experiment (measured low/failed synthesis outcome retained for ML learning)
          </label>
          <div style={{ marginTop: "10px" }}>
            <button type="submit" className="btn btn-primary btn-sm" disabled={submittingManual}>
              {submittingManual ? "Validating..." : "Validate & Add Measured Record"}
            </button>
          </div>
        </form>

        <div className="card" style={{ padding: "18px 20px", display: "flex", flexDirection: "column", justifyContent: "space-between" }}>
          <div>
            <h4 style={{ margin: "0 0 8px", fontSize: "14px" }}>CSV / Excel (.xlsx / .xls) Batch Upload</h4>
            <p style={{ fontSize: "12px", color: "var(--text-muted)", margin: "0 0 12px" }}>
              Preview validates M2 stoichiometry, units, physical bounds, measured-only status, and SHA-256 duplicates before inserting into the training pool.
            </p>
            <div style={{ display: "flex", gap: "8px", flexWrap: "wrap", marginBottom: "12px" }}>
              <a className="btn btn-secondary btn-sm" href={api.getMLTemplateDownloadUrl("csv")} download="he_lmfp_ml_training_template.csv">
                ⬇ CSV Template
              </a>
              <a className="btn btn-secondary btn-sm" href={api.getMLTemplateDownloadUrl("xlsx")} download="he_lmfp_ml_training_template.xlsx">
                ⬇ Excel (.xlsx) Template
              </a>
            </div>
            <input
              type="file"
              accept=".csv,.xlsx,.xls"
              onChange={(e) => {
                setUploadFile(e.target.files?.[0] || null);
                setUploadReport(null);
              }}
              style={{ fontSize: "12px", marginBottom: "12px", width: "100%" }}
            />
            <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
              <button type="button" className="btn btn-secondary btn-sm" disabled={!uploadFile || uploading} onClick={() => handleTabularUpload(true)}>
                {uploading ? "Processing..." : "Preview / Validate (Dry Run)"}
              </button>
              <button type="button" className="btn btn-primary btn-sm" disabled={!uploadFile || uploading} onClick={() => handleTabularUpload(false)}>
                {uploading ? "Uploading..." : "Commit Valid Rows"}
              </button>
            </div>
          </div>

          {uploadReport && (
            <div style={{ marginTop: "12px", maxHeight: "180px", overflowY: "auto", border: "1px solid var(--border)", borderRadius: "6px", padding: "8px" }}>
              <div style={{ fontSize: "11px", fontWeight: 700, marginBottom: "6px" }}>
                {uploadReport.filename} ({uploadReport.dry_run ? "Dry Run" : "Committed"}): {uploadReport.accepted_count} valid · {uploadReport.duplicate_count} dup · {uploadReport.rejected_count} rejected
              </div>
              <table className="data-table" style={{ width: "100%", fontSize: "11px" }}>
                <thead>
                  <tr><th>Row</th><th>Sample</th><th>Status</th><th>Notes</th></tr>
                </thead>
                <tbody>
                  {(uploadReport.rows || []).slice(0, 20).map((r: any, idx: number) => (
                    <tr key={idx}>
                      <td>{r.row_number}</td>
                      <td>{r.sample_id}</td>
                      <td>{r.status}</td>
                      <td>{r.errors?.length ? r.errors.join("; ") : Object.keys(r.targets || {}).join(", ")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      {/* 3. Model Versions, Candidate vs Active Evaluation & Promotion/Rollback */}
      <div className="card" style={{ padding: "18px 20px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "10px" }}>
          <h4 style={{ margin: 0, fontSize: "14px" }}>Model Versions, Evaluation Gate &amp; Rollback Registry</h4>
          <button type="button" className="btn btn-secondary btn-sm" onClick={loadAll}>↻ Refresh Registry</button>
        </div>

        <div style={{ overflowX: "auto" }}>
          <table className="data-table" style={{ width: "100%", fontSize: "12px" }}>
            <thead>
              <tr>
                <th>Version ID</th>
                <th>Status</th>
                <th>Storage Verified</th>
                <th>Lab Records</th>
                <th>Advantage Decision</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {versions.map((v) => (
                <tr key={v.version_id} onClick={() => setSelectedVersion(v)} style={{ cursor: "pointer", background: selectedVersion?.version_id === v.version_id ? "rgba(59,130,246,0.08)" : undefined }}>
                  <td><code>{v.version_id}</code></td>
                  <td>
                    <span className={`badge ${v.is_active ? "badge-green" : v.status === "pending_approval" ? "badge-amber" : v.status.startsWith("failed") ? "badge-red" : "badge-neutral"}`}>
                      {v.is_active ? "ACTIVE" : v.status}
                    </span>
                  </td>
                  <td>{v.storage_verified ? "SHA-256 Verified" : "Unverified"}</td>
                  <td>{v.included_record_count ?? 0}</td>
                  <td style={{ maxWidth: "280px" }}>{v.advantage_summary?.decision || "—"}: {v.advantage_summary?.headline || ""}</td>
                  <td onClick={(e) => e.stopPropagation()} style={{ display: "flex", gap: "6px" }}>
                    {!v.is_active && v.status === "pending_approval" && (
                      <button type="button" className="btn btn-primary btn-sm" disabled={promotingId === v.version_id} onClick={() => handleApproveVersion(v.version_id)}>
                        Approve &amp; Promote
                      </button>
                    )}
                    {!v.is_active && (v.status === "archived" || v.version_id === "v1.0.0-literature") && (
                      <button type="button" className="btn btn-secondary btn-sm" disabled={promotingId === v.version_id} onClick={() => handleRollbackVersion(v.version_id)}>
                        Rollback
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {selectedVersion && (
          <div style={{ marginTop: "14px", padding: "12px", borderRadius: "8px", border: "1px solid var(--border)", background: "var(--bg-subtle)" }}>
            <div style={{ fontSize: "13px", fontWeight: 700, marginBottom: "6px" }}>
              Version Details: {selectedVersion.version_id}
            </div>
            <p style={{ margin: "0 0 8px", fontSize: "12px" }}>
              <strong>{selectedVersion.advantage_summary?.decision}:</strong> {selectedVersion.advantage_summary?.headline}
            </p>
            {(selectedVersion.advantage_summary?.reasons || []).length > 0 && (
              <ul style={{ margin: "0 0 10px 18px", fontSize: "12px", padding: 0 }}>
                {selectedVersion.advantage_summary.reasons.map((r: string, i: number) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            )}

            <div style={{ fontSize: "12px", marginBottom: "8px" }}>
              <strong>Separate Laboratory Evaluation:</strong>{" "}
              {selectedVersion.lab_evaluation?.message || "No lab holdout evaluation recorded."}
            </div>

            {Object.keys(selectedVersion.comparison_vs_active || {}).length > 0 && (
              <table className="data-table" style={{ width: "100%", fontSize: "11px" }}>
                <thead>
                  <tr>
                    <th>Target</th>
                    <th>Active CV MAE</th>
                    <th>Candidate CV MAE</th>
                    <th>MAE Delta</th>
                    <th>Baseline MAE</th>
                    <th>Gate</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(selectedVersion.comparison_vs_active).map(([tKey, ca]: [string, any]) => {
                    const cb = selectedVersion.comparison_vs_baseline?.[tKey] || {};
                    return (
                      <tr key={tKey}>
                        <td><strong>{tKey}</strong></td>
                        <td>{ca.active_cv_mae}</td>
                        <td>{ca.candidate_cv_mae}</td>
                        <td style={{ color: ca.mae_delta <= 0 ? "#059669" : "#b91c1c" }}>
                          {ca.mae_delta > 0 ? `+${ca.mae_delta}` : ca.mae_delta} ({ca.mae_change_pct}%)
                        </td>
                        <td>{cb.baseline_cv_mae ?? "—"}</td>
                        <td>{ca.passed_regression_gate ? "PASS" : "FAIL"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        )}
      </div>

      {/* 4. Retraining Job History */}
      {(statusData?.recent_retraining_runs || []).length > 0 && (
        <div className="card" style={{ padding: "16px 20px" }}>
          <h4 style={{ margin: "0 0 8px", fontSize: "14px" }}>Retraining Job History</h4>
          <table className="data-table" style={{ width: "100%", fontSize: "11px" }}>
            <thead>
              <tr><th>Run ID</th><th>Trigger</th><th>Status</th><th>Queued Records / Groups</th><th>Candidate Version</th><th>Started</th><th>Notes</th></tr>
            </thead>
            <tbody>
              {statusData.recent_retraining_runs.map((r: any) => (
                <tr key={r.run_id}>
                  <td><code>{r.run_id}</code></td>
                  <td>{r.trigger_type}</td>
                  <td>{r.status}</td>
                  <td>{r.eligible_records_count} / {r.eligible_groups_count}</td>
                  <td>{r.candidate_version_id || "—"}</td>
                  <td>{r.started_at}</td>
                  <td>{r.error_message || "OK"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* 5. Daily Knowledge & Continuous Learning Automation Pipeline */}
      <div className="card" style={{ padding: "16px 20px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "12px", flexWrap: "wrap", marginBottom: "10px" }}>
          <div>
            <h4 style={{ margin: 0, fontSize: "14px" }}>Daily Continuous Learning & Knowledge Pipeline</h4>
            <div style={{ fontSize: "11.5px", color: "var(--text-muted)", marginTop: "2px" }}>
              Scheduler: {pipelineStatus?.scheduler_active ? `Active (${pipelineStatus.interval_hours || 24}h cycle)` : "On-demand / Cron ready"} ·
              Last completed: {pipelineStatus?.last_completed_run?.completed_at || "Not run yet"}
            </div>
          </div>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={runningPipeline}
            onClick={async () => {
              setRunningPipeline(true);
              setActionMsg(null);
              try {
                const res = await api.runDailyPipeline({ trigger_mode: "manual" });
                setActionMsg({
                  type: res.status === "failed" ? "error" : "success",
                  text: `Pipeline ${res.pipeline_run_id} (${res.status}): indexed ${res.indexed_docs_count ?? 0} knowledge passages, eligible pool ${res.eligible_records_count ?? 0} records / ${res.eligible_groups_count ?? 0} groups.`,
                });
                await loadAll();
              } catch (err: any) {
                setActionMsg({ type: "error", text: err.message || "Pipeline execution failed." });
              } finally {
                setRunningPipeline(false);
              }
            }}
          >
            {runningPipeline ? "Running Pipeline..." : "Run Knowledge & ML Pipeline Now"}
          </button>
        </div>

        {(pipelineStatus?.recent_runs || []).length > 0 && (
          <div style={{ overflowX: "auto" }}>
            <table className="data-table" style={{ width: "100%", fontSize: "11px" }}>
              <thead>
                <tr>
                  <th>Pipeline Run</th>
                  <th>Mode</th>
                  <th>Status</th>
                  <th>Collected / Validated</th>
                  <th>Indexed Docs</th>
                  <th>Decision</th>
                  <th>Started</th>
                </tr>
              </thead>
              <tbody>
                {pipelineStatus.recent_runs.slice(0, 8).map((p: any) => (
                  <tr key={p.pipeline_run_id}>
                    <td><code>{p.pipeline_run_id}</code></td>
                    <td>{p.trigger_mode}</td>
                    <td>{p.status}</td>
                    <td>{p.collected_count} / {p.validated_count}</td>
                    <td>{p.indexed_docs_count}</td>
                    <td>{p.evaluation_decision || "—"}</td>
                    <td>{p.started_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};

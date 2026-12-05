import React, { useState, useEffect } from "react";
import {
  api,
  type Dopant,
  type ValidationResponse,
  type SharedCandidateComposition,
} from "../api";

interface AllowedDopantInfo {
  symbol: string;
  name: string;
  allowed_oxidation_states: number[];
  default_oxidation_state: number;
}

interface MaterialsDesignerViewProps {
  onNavigate?: (section: string) => void;
  initialCandidate?: SharedCandidateComposition | null;
  onSimulateCandidate?: (candidate: SharedCandidateComposition) => void;
  onPlanExperiment?: (candidate: SharedCandidateComposition) => void;
}

const PRESET_FORMULAS = [
  { label: "Baseline LMFP", formula: "LiMn0.75Fe0.25PO4", desc: "Binary reference" },
  { label: "3-Dopant HE-LMFP", formula: "LiMn0.70Fe0.20Mg0.04Ti0.03Al0.03PO4", desc: "Ternary dopant" },
  { label: "5-Dopant HE-LMFP", formula: "LiMn0.65Fe0.26Mg0.02Zn0.02Nb0.01Cu0.02Zr0.02PO4", desc: "High-entropy 5-dopant" },
  { label: "Invalid Test", formula: "LiMn0.90Fe0.30PO4", desc: "M2 overflow (1.200)" },
];

export const MaterialsDesignerView: React.FC<MaterialsDesignerViewProps> = ({
  onNavigate,
  initialCandidate,
  onSimulateCandidate,
  onPlanExperiment,
}) => {
  // Direct Formula input bar
  const [formulaInput, setFormulaInput] = useState<string>(
    () => initialCandidate?.formula_string || "LiMn0.70Fe0.20Mg0.04Ti0.03Al0.03PO4"
  );
  const [copiedFormula, setCopiedFormula] = useState<boolean>(false);

  // Primary cation concentrations
  const [mnFrac, setMnFrac] = useState<number>(() => initialCandidate?.mn_ratio ?? 0.70);
  const [feFrac, setFeFrac] = useState<number>(() => initialCandidate?.fe_ratio ?? 0.20);

  // Active dopants
  const [dopants, setDopants] = useState<Dopant[]>(() => initialCandidate?.dopants ?? [
    { symbol: "Mg", fraction: 0.04, oxidation_state: 2 },
    { symbol: "Ti", fraction: 0.03, oxidation_state: 4 },
    { symbol: "Al", fraction: 0.03, oxidation_state: 3 },
  ]);

  // Advanced section & coatings
  const [showAdvanced, setShowAdvanced] = useState<boolean>(false);
  const [showMetricsDetails, setShowMetricsDetails] = useState<boolean>(false);
  const [carbonWt, setCarbonWt] = useState<number>(() => initialCandidate?.carbon_wt ?? 2.0);
  const [cntWt, setCntWt] = useState<number>(() => initialCandidate?.cnt_wt ?? 0.0);

  // Validation state
  const [validation, setValidation] = useState<ValidationResponse | null>(null);
  const [validating, setValidating] = useState<boolean>(false);

  const allowedDopants: AllowedDopantInfo[] = [
    { symbol: "Mg", name: "Magnesium", allowed_oxidation_states: [2], default_oxidation_state: 2 },
    { symbol: "Zn", name: "Zinc", allowed_oxidation_states: [2], default_oxidation_state: 2 },
    { symbol: "Ni", name: "Nickel", allowed_oxidation_states: [2], default_oxidation_state: 2 },
    { symbol: "Cu", name: "Copper", allowed_oxidation_states: [2, 3], default_oxidation_state: 2 },
    { symbol: "Al", name: "Aluminum", allowed_oxidation_states: [3], default_oxidation_state: 3 },
    { symbol: "Ti", name: "Titanium", allowed_oxidation_states: [3, 4], default_oxidation_state: 4 },
    { symbol: "Zr", name: "Zirconium", allowed_oxidation_states: [4], default_oxidation_state: 4 },
    { symbol: "Nb", name: "Niobium", allowed_oxidation_states: [5], default_oxidation_state: 5 },
  ];

  // Listen to external candidate selection
  useEffect(() => {
    if (initialCandidate) {
      if (typeof initialCandidate.mn_ratio === "number") setMnFrac(initialCandidate.mn_ratio);
      if (typeof initialCandidate.fe_ratio === "number") setFeFrac(initialCandidate.fe_ratio);
      if (Array.isArray(initialCandidate.dopants)) setDopants(initialCandidate.dopants);
      if (typeof initialCandidate.carbon_wt === "number") setCarbonWt(initialCandidate.carbon_wt);
      if (typeof initialCandidate.cnt_wt === "number") setCntWt(initialCandidate.cnt_wt);
      if (initialCandidate.formula_string) setFormulaInput(initialCandidate.formula_string);
    }
  }, [initialCandidate]);

  // Validate from sliders
  const handleValidateSliders = () => {
    setValidating(true);
    api
      .validateComposition({
        mn_ratio: mnFrac,
        fe_ratio: feFrac,
        dopants: dopants,
        carbon_wt_percent: carbonWt,
        cnt_wt_percent: cntWt,
      })
      .then((res) => {
        setValidation(res);
        setValidating(false);
        if (res.formula && res.formula.formula_string) {
          setFormulaInput(res.formula.formula_string);
        }
      })
      .catch((err) => {
        console.error("Validation error:", err);
        setValidating(false);
      });
  };

  // Validate from formula text entry
  const handleValidateFormula = (targetFormula?: string) => {
    const formulaToTest = (targetFormula !== undefined ? targetFormula : formulaInput).trim();
    if (!formulaToTest) return;
    setValidating(true);
    api
      .validateComposition({
        formula_string: formulaToTest,
        carbon_wt_percent: carbonWt,
        cnt_wt_percent: cntWt,
      })
      .then((res) => {
        setValidation(res);
        setValidating(false);
        if (res.parsed_constituents) {
          setMnFrac(res.parsed_constituents.mn_ratio);
          setFeFrac(res.parsed_constituents.fe_ratio);
          setDopants(res.parsed_constituents.dopants);
        }
      })
      .catch((err) => {
        console.error("Formula validation error:", err);
        setValidating(false);
      });
  };

  // Initial load validation
  useEffect(() => {
    handleValidateSliders();
  }, [mnFrac, feFrac, dopants, carbonWt, cntWt]);

  const totalDopantFrac = dopants.reduce((sum, d) => sum + d.fraction, 0);
  const m2Occupancy = mnFrac + feFrac + totalDopantFrac;
  const isM2Valid = Math.abs(m2Occupancy - 1.0) <= 0.005;

  const handleAddDopant = (symbol: string) => {
    if (dopants.some((d) => d.symbol === symbol) || dopants.length >= 5) return;
    const elem = allowedDopants.find((e) => e.symbol === symbol);
    if (!elem) return;
    setDopants([...dopants, { symbol, fraction: 0.02, oxidation_state: elem.default_oxidation_state }]);
  };

  const handleRemoveDopant = (symbol: string) => {
    setDopants(dopants.filter((d) => d.symbol !== symbol));
  };

  const handleUpdateDopantFrac = (index: number, newFrac: number) => {
    const updated = [...dopants];
    updated[index] = { ...updated[index], fraction: newFrac };
    setDopants(updated);
  };

  const handleUpdateDopantOxState = (index: number, newOx: number) => {
    const updated = [...dopants];
    updated[index] = { ...updated[index], oxidation_state: newOx };
    setDopants(updated);
  };

  const handleSelectPreset = (formula: string) => {
    setFormulaInput(formula);
    handleValidateFormula(formula);
  };

  const handleCopyFormula = () => {
    if (!validation?.formula?.formula_string) return;
    navigator.clipboard.writeText(validation.formula.formula_string);
    setCopiedFormula(true);
    setTimeout(() => setCopiedFormula(false), 2000);
  };

  return (
    <div className="view-container">
      {/* 1. Header with clear title and purpose */}
      <section className="section-heading" style={{ marginBottom: "16px" }}>
        <div>
          <h2>Materials Designer & Chemistry Validation</h2>
          <p>
            Formulate high-entropy LMFP olivines via direct chemical formula or stoichiometric sliders.
            Evaluated by the deterministic V1 charge-balance & crystallography engine.
          </p>
        </div>
      </section>

      {/* 2. Direct Chemical Formula Entry Bar */}
      <div
        className="card"
        style={{
          padding: "16px 20px",
          marginBottom: "16px",
          background: "linear-gradient(180deg, var(--bg-card) 0%, var(--bg-subtle) 100%)",
          border: "1px solid var(--border)",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "8px" }}>
          <span style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.5px" }}>
            DIRECT CHEMICAL FORMULA ENTRY
          </span>
          <span style={{ fontSize: "11px", color: "var(--text-secondary)" }}>
            Quick Presets:
          </span>
        </div>

        <div style={{ display: "flex", gap: "10px", flexWrap: "wrap", alignItems: "center", marginBottom: "10px" }}>
          <div style={{ flex: 1, minWidth: "280px", position: "relative" }}>
            <input
              type="text"
              value={formulaInput}
              onChange={(e) => setFormulaInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  handleValidateFormula();
                }
              }}
              placeholder="e.g. LiMn0.70Fe0.20Mg0.04Ti0.03Al0.03PO4, LiMn0.75Fe0.25PO4, or LiFePO4"
              style={{
                width: "100%",
                padding: "9px 14px",
                fontSize: "13px",
                fontFamily: "monospace",
                fontWeight: 600,
                borderRadius: "8px",
                border: "1.5px solid var(--border-strong, #cbd5e1)",
                background: "var(--bg-card, #ffffff)",
                color: "var(--text-main, #0f172a)",
                caretColor: "var(--primary, #2563eb)",
              }}
            />
          </div>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => handleValidateFormula()}
            disabled={validating}
            style={{ padding: "9px 18px", fontSize: "12.5px", whiteSpace: "nowrap" }}
          >
            {validating ? "Validating…" : "Validate Formula ➔"}
          </button>
        </div>

        {/* Preset Chips */}
        <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", alignItems: "center" }}>
          <span style={{ fontSize: "11px", color: "var(--text-muted)" }}>Try:</span>
          {PRESET_FORMULAS.map((p, idx) => (
            <button
              key={idx}
              type="button"
              className="btn btn-secondary btn-sm"
              style={{
                fontSize: "11px",
                padding: "3px 9px",
                borderRadius: "14px",
                background: formulaInput === p.formula ? "var(--primary-subtle)" : undefined,
                borderColor: formulaInput === p.formula ? "var(--primary)" : undefined,
                color: formulaInput === p.formula ? "var(--primary)" : undefined,
              }}
              onClick={() => handleSelectPreset(p.formula)}
              title={p.desc}
            >
              {p.label}
            </button>
          ))}
        </div>
      </div>

      {/* 3. Main 2-Column Formulation & Validation Layout */}
      <div className="grid-2col" style={{ gap: "16px", alignItems: "flex-start" }}>
        {/* Left: Stoichiometric Controls */}
        <div className="card" style={{ padding: "20px 22px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "14px" }}>
            <h3 style={{ margin: 0, fontSize: "14px", color: "var(--text-main)" }}>
              Stoichiometric Controls
            </h3>
            <span
              style={{
                fontSize: "11px",
                fontWeight: 700,
                fontFamily: "monospace",
                color: isM2Valid ? "#16a34a" : "#dc2626",
              }}
            >
              M2 Occupancy: {m2Occupancy.toFixed(3)} {isM2Valid ? "✓ (1.000)" : "≠ 1.000"}
            </span>
          </div>

          {/* Mn Concentration */}
          <div style={{ marginBottom: "14px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "12px", marginBottom: "4px" }}>
              <label style={{ fontWeight: 600 }}>Manganese Fraction (Mn):</label>
              <strong style={{ fontFamily: "monospace" }}>{mnFrac.toFixed(3)}</strong>
            </div>
            <input
              type="range"
              min="0.40"
              max="0.85"
              step="0.01"
              value={mnFrac}
              onChange={(e) => setMnFrac(parseFloat(e.target.value))}
              style={{ width: "100%" }}
            />
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "10px", color: "var(--text-muted)" }}>
              <span>Target range: 0.60 – 0.75</span>
              <span>{mnFrac >= 0.60 && mnFrac <= 0.75 ? "✓ In Range" : "⚠ Outside Target"}</span>
            </div>
          </div>

          {/* Fe Concentration */}
          <div style={{ marginBottom: "16px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "12px", marginBottom: "4px" }}>
              <label style={{ fontWeight: 600 }}>Iron Fraction (Fe):</label>
              <strong style={{ fontFamily: "monospace" }}>{feFrac.toFixed(3)}</strong>
            </div>
            <input
              type="range"
              min="0.10"
              max="0.50"
              step="0.01"
              value={feFrac}
              onChange={(e) => setFeFrac(parseFloat(e.target.value))}
              style={{ width: "100%" }}
            />
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "10px", color: "var(--text-muted)" }}>
              <span>Target range: 0.10 – 0.30</span>
              <span>{feFrac >= 0.10 && feFrac <= 0.30 ? "✓ In Range" : "⚠ Outside Target"}</span>
            </div>
          </div>

          {/* Add Dopants Bar */}
          <div style={{ marginBottom: "14px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "6px" }}>
              <span style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)" }}>
                ALLOWED DOPANTS ({dopants.length} of 3–5 selected):
              </span>
              <span style={{ fontSize: "10px", color: dopants.length >= 3 && dopants.length <= 5 ? "#16a34a" : "#d97706" }}>
                {dopants.length >= 3 && dopants.length <= 5 ? "✓ High-Entropy Count" : "⚠ Need 3–5 Dopants"}
              </span>
            </div>
            <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
              {allowedDopants.map((elem) => {
                const isAdded = dopants.some((d) => d.symbol === elem.symbol);
                return (
                  <button
                    key={elem.symbol}
                    type="button"
                    className={`btn btn-sm ${isAdded ? "btn-primary" : "btn-secondary"}`}
                    style={{ fontSize: "11px", padding: "3px 8px" }}
                    onClick={() => (isAdded ? handleRemoveDopant(elem.symbol) : handleAddDopant(elem.symbol))}
                  >
                    {isAdded ? `✓ ${elem.symbol}` : `+ ${elem.symbol}`}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Added Dopants Concentrations */}
          {dopants.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: "8px", marginBottom: "16px" }}>
              <span style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)" }}>
                DOPANT FRACTIONS:
              </span>
              {dopants.map((d, idx) => (
                <div
                  key={d.symbol}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "8px",
                    padding: "6px 10px",
                    background: "var(--bg-subtle)",
                    borderRadius: "6px",
                    border: "1px solid var(--border)",
                  }}
                >
                  <strong style={{ fontSize: "12px", minWidth: "32px" }}>{d.symbol}</strong>
                  <input
                    type="range"
                    min="0.005"
                    max="0.05"
                    step="0.005"
                    value={d.fraction}
                    onChange={(e) => handleUpdateDopantFrac(idx, parseFloat(e.target.value))}
                    style={{ flex: 1 }}
                  />
                  <span style={{ fontFamily: "monospace", fontSize: "11px", minWidth: "40px", textAlign: "right" }}>
                    {d.fraction.toFixed(3)}
                  </span>
                  <button
                    type="button"
                    style={{ border: "none", background: "transparent", color: "#dc2626", cursor: "pointer", fontSize: "12px", padding: "0 4px" }}
                    onClick={() => handleRemoveDopant(d.symbol)}
                    title={`Remove ${d.symbol}`}
                  >
                    ✕
                  </button>
                </div>
              ))}
            </div>
          )}

          {/* Advanced Coatings & Chemistry Accordion */}
          <div style={{ marginTop: "14px", paddingTop: "12px", borderTop: "1px solid var(--border)" }}>
            <div
              style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }}
              onClick={() => setShowAdvanced(!showAdvanced)}
            >
              <span style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-secondary)" }}>
                {showAdvanced ? "▼ HIDE COATINGS & OXIDATION STATES" : "▶ COATINGS & DOPANT OXIDATION STATES"}
              </span>
              <span style={{ fontSize: "10px", color: "var(--text-muted)" }}>{showAdvanced ? "Collapse" : "Expand"}</span>
            </div>

            {showAdvanced && (
              <div style={{ marginTop: "12px", display: "flex", flexDirection: "column", gap: "10px", fontSize: "11px" }}>
                {/* Dopant Oxidation States */}
                {dopants.map((d, idx) => {
                  const elem = allowedDopants.find((e) => e.symbol === d.symbol);
                  return (
                    <div key={d.symbol} style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <span>{d.symbol} Oxidation State:</span>
                      <select
                        value={d.oxidation_state}
                        onChange={(e) => handleUpdateDopantOxState(idx, parseInt(e.target.value))}
                        style={{
                          padding: "3px 8px",
                          fontSize: "11.5px",
                          borderRadius: "6px",
                          border: "1px solid var(--border-strong, #cbd5e1)",
                          background: "var(--bg-card, #ffffff)",
                          color: "var(--text-main, #0f172a)",
                        }}
                      >
                        {elem?.allowed_oxidation_states.map((ox) => (
                          <option key={ox} value={ox}>
                            +{ox}
                          </option>
                        ))}
                      </select>
                    </div>
                  );
                })}

                {/* Carbon & CNT Coatings */}
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span>Carbon Coating (wt%):</span>
                  <input
                    type="number"
                    step="0.5"
                    min="0"
                    max="5"
                    value={carbonWt}
                    onChange={(e) => setCarbonWt(parseFloat(e.target.value) || 0)}
                    style={{
                      width: "65px",
                      padding: "3px 6px",
                      fontSize: "11.5px",
                      borderRadius: "6px",
                      border: "1px solid var(--border-strong, #cbd5e1)",
                      background: "var(--bg-card, #ffffff)",
                      color: "var(--text-main, #0f172a)",
                    }}
                  />
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span>CNT Network (wt%):</span>
                  <input
                    type="number"
                    step="0.1"
                    min="0"
                    max="2"
                    value={cntWt}
                    onChange={(e) => setCntWt(parseFloat(e.target.value) || 0)}
                    style={{
                      width: "65px",
                      padding: "3px 6px",
                      fontSize: "11.5px",
                      borderRadius: "6px",
                      border: "1px solid var(--border-strong, #cbd5e1)",
                      background: "var(--bg-card, #ffffff)",
                      color: "var(--text-main, #0f172a)",
                    }}
                  />
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right: Validation Result & Next Actions */}
        <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
          {validation && (
            <div className="card" style={{ padding: "20px 22px" }}>
              {/* Status Header: Prominent Valid / Invalid Banner */}
              {validation.validation.is_valid ? (
                <div
                  style={{
                    background: "#f0fdf4",
                    border: "1px solid #86efac",
                    borderRadius: "8px",
                    padding: "12px 14px",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    marginBottom: "14px",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                    <span style={{ fontSize: "16px", color: "#16a34a", fontWeight: "bold" }}>✓</span>
                    <div>
                      <strong style={{ color: "#15803d", fontSize: "13px" }}>VALID COMPOSITION</strong>
                      <span style={{ fontSize: "11px", color: "#166534", display: "block" }}>
                        Passes high-entropy olivine site occupancy & electroneutrality rules.
                      </span>
                    </div>
                  </div>
                  <span className="badge badge-green" style={{ fontSize: "11px", fontWeight: 700 }}>
                    PASS
                  </span>
                </div>
              ) : (
                <div
                  style={{
                    background: "#fef2f2",
                    border: "1px solid #fca5a5",
                    borderRadius: "8px",
                    padding: "12px 14px",
                    marginBottom: "14px",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: "6px" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                      <span style={{ fontSize: "16px", color: "#dc2626", fontWeight: "bold" }}>✕</span>
                      <strong style={{ color: "#b91c1c", fontSize: "13px" }}>INVALID COMPOSITION</strong>
                    </div>
                    <span className="badge badge-red" style={{ fontSize: "11px", fontWeight: 700 }}>
                      INVALID
                    </span>
                  </div>

                  {/* Primary Failure Reason Box */}
                  <div
                    style={{
                      background: "#fff",
                      border: "1px solid #fecaca",
                      borderRadius: "6px",
                      padding: "8px 12px",
                      marginTop: "4px",
                    }}
                  >
                    <span style={{ fontSize: "10.5px", fontWeight: 700, color: "#991b1b", textTransform: "uppercase" }}>
                      Primary Failure Reason:
                    </span>
                    <div style={{ fontSize: "12px", color: "#b91c1c", fontWeight: 600, marginTop: "2px" }}>
                      {validation.validation.errors[0] ||
                        validation.charge_balance.error_message ||
                        "Composition violates olivine stoichiometry constraints."}
                    </div>

                    {validation.validation.errors.length > 1 && (
                      <div style={{ marginTop: "6px", paddingTop: "6px", borderTop: "1px dashed #fecaca" }}>
                        <span style={{ fontSize: "10px", fontWeight: 600, color: "#7f1d1d" }}>
                          Additional Violations ({validation.validation.errors.length - 1}):
                        </span>
                        <ul style={{ margin: "4px 0 0", paddingLeft: "16px", fontSize: "11px", color: "#7f1d1d" }}>
                          {validation.validation.errors.slice(1).map((err, i) => (
                            <li key={i}>{err}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* Warnings (if any) */}
              {validation.validation.warnings && validation.validation.warnings.length > 0 && (
                <div
                  style={{
                    background: "#fffbeb",
                    border: "1px solid #fcd34d",
                    borderRadius: "6px",
                    padding: "8px 12px",
                    fontSize: "11.5px",
                    color: "#92400e",
                    marginBottom: "12px",
                  }}
                >
                  <strong>Notice:</strong> {validation.validation.warnings.join("; ")}
                </div>
              )}

              {/* Chemical Formula Box */}
              <div
                style={{
                  background: "var(--bg-subtle)",
                  padding: "10px 12px",
                  borderRadius: "6px",
                  border: "1px solid var(--border)",
                  marginBottom: "14px",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <div>
                  <span style={{ fontSize: "10px", fontWeight: 700, color: "var(--text-muted)", display: "block" }}>
                    FORMULATED CHEMICAL FORMULA:
                  </span>
                  <code style={{ fontSize: "12.5px", fontWeight: 700, color: "var(--primary)", wordBreak: "break-all" }}>
                    {validation.formula.formula_string}
                  </code>
                </div>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={handleCopyFormula}
                  style={{ fontSize: "11px", padding: "4px 8px" }}
                  title="Copy formula to clipboard"
                >
                  {copiedFormula ? "✓ Copied" : "Copy"}
                </button>
              </div>

              {/* Essential Metrics Grid */}
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr",
                  gap: "8px",
                  marginBottom: "16px",
                  fontSize: "12px",
                }}
              >
                <div style={{ background: "var(--bg-subtle)", padding: "10px 12px", borderRadius: "8px", border: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)", fontSize: "11px", display: "block", marginBottom: "2px" }}>
                    Theoretical Capacity
                  </span>
                  <strong style={{ fontSize: "15px", color: "var(--success)" }}>
                    {validation.capacity.project_reference_theoretical.toFixed(1)} mAh/g
                  </strong>
                </div>

                <div style={{ background: "var(--bg-subtle)", padding: "10px 12px", borderRadius: "8px", border: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)", fontSize: "11px", display: "block", marginBottom: "2px" }}>
                    Entropy Classification
                  </span>
                  <strong style={{ fontSize: "12.5px", color: "var(--primary)" }}>
                    {validation.entropy.classification.replace(/_/g, " ")} ({validation.entropy.s_config_over_r.toFixed(3)})
                  </strong>
                </div>

                <div style={{ background: "var(--bg-subtle)", padding: "10px 12px", borderRadius: "8px", border: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)", fontSize: "11px", display: "block", marginBottom: "2px" }}>
                    Net Crystallographic Charge
                  </span>
                  <strong style={{ fontSize: "13px", color: validation.charge_balance.is_charge_balanced ? "#16a34a" : "#dc2626" }}>
                    {validation.charge_balance.net_charge >= 0 ? "+" : ""}
                    {validation.charge_balance.net_charge.toFixed(4)}
                  </strong>
                </div>

                <div style={{ background: "var(--bg-subtle)", padding: "10px 12px", borderRadius: "8px", border: "1px solid var(--border)" }}>
                  <span style={{ color: "var(--text-muted)", fontSize: "11px", display: "block", marginBottom: "2px" }}>
                    M2 Site Total Occupancy
                  </span>
                  <strong style={{ fontSize: "13px", color: validation.formula.m2_occupancy_valid ? "#16a34a" : "#dc2626" }}>
                    {validation.formula.m2_occupancy.toFixed(4)} / 1.000
                  </strong>
                </div>
              </div>

              {/* Next Action Buttons */}
              <div style={{ display: "flex", flexDirection: "column", gap: "8px", marginBottom: "16px" }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  style={{
                    padding: "9px 14px",
                    justifyContent: "center",
                    opacity: validation.validation.is_valid ? 1 : 0.65,
                  }}
                  disabled={!validation.validation.is_valid}
                  onClick={() => {
                    const payload: SharedCandidateComposition = {
                      name: validation.formula.formula_string,
                      formula_string: validation.formula.formula_string,
                      mn_ratio: mnFrac,
                      fe_ratio: feFrac,
                      dopants: dopants,
                      carbon_wt: carbonWt,
                      cnt_wt: cntWt,
                      validation: validation,
                    };
                    if (onSimulateCandidate) {
                      onSimulateCandidate(payload);
                    } else if (onNavigate) {
                      onNavigate("Property Prediction");
                    }
                  }}
                  title={
                    validation.validation.is_valid
                      ? "Transfer validated candidate to Property Prediction studio"
                      : "Candidate must be valid to run property simulation"
                  }
                >
                  ⌁ Run Property Simulation (ML) ➔
                </button>
                <button
                  type="button"
                  className="btn btn-secondary"
                  style={{
                    padding: "9px 14px",
                    justifyContent: "center",
                    opacity: validation.validation.is_valid ? 1 : 0.65,
                  }}
                  disabled={!validation.validation.is_valid}
                  onClick={() => {
                    const payload: SharedCandidateComposition = {
                      name: validation.formula.formula_string,
                      formula_string: validation.formula.formula_string,
                      mn_ratio: mnFrac,
                      fe_ratio: feFrac,
                      dopants: dopants,
                      carbon_wt: carbonWt,
                      cnt_wt: cntWt,
                      validation: validation,
                    };
                    if (onPlanExperiment) {
                      onPlanExperiment(payload);
                    } else if (onNavigate) {
                      onNavigate("Experiment Management");
                    }
                  }}
                  title={
                    validation.validation.is_valid
                      ? "Transfer validated candidate to Experiment Management lab form"
                      : "Candidate must be valid to plan lab experiment"
                  }
                >
                  ⌘ Plan Experiment in Lab ➔
                </button>
              </div>

              {/* Expandable Advanced Crystallographic & Thermodynamic Metrics */}
              <div style={{ paddingTop: "12px", borderTop: "1px solid var(--border)" }}>
                <div
                  style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }}
                  onClick={() => setShowMetricsDetails(!showMetricsDetails)}
                >
                  <span style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-secondary)" }}>
                    {showMetricsDetails
                      ? "▼ ADVANCED CRYSTALLOGRAPHIC & THERMODYNAMIC METRICS"
                      : "▶ ADVANCED CRYSTALLOGRAPHIC & THERMODYNAMIC METRICS"}
                  </span>
                  <span style={{ fontSize: "10px", color: "var(--text-muted)" }}>
                    {showMetricsDetails ? "Hide" : "Show"}
                  </span>
                </div>

                {showMetricsDetails && (
                  <div
                    style={{
                      marginTop: "12px",
                      background: "var(--bg-subtle)",
                      padding: "12px 14px",
                      borderRadius: "6px",
                      border: "1px solid var(--border)",
                      fontSize: "11.5px",
                      display: "flex",
                      flexDirection: "column",
                      gap: "6px",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span style={{ color: "var(--text-muted)" }}>Molar Mass:</span>
                      <code>{validation.formula.molar_mass.toFixed(4)} g/mol</code>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span style={{ color: "var(--text-muted)" }}>Adjusted Lithium (1 - δ):</span>
                      <code>{validation.formula.adjusted_li.toFixed(4)}</code>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span style={{ color: "var(--text-muted)" }}>Li Vacancy Delta (δ):</span>
                      <code>{validation.formula.li_vacancy_delta.toFixed(4)}</code>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span style={{ color: "var(--text-muted)" }}>Total Cation Charge:</span>
                      <code>+{validation.charge_balance.total_positive_charge.toFixed(3)}</code>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span style={{ color: "var(--text-muted)" }}>Total Anion Charge:</span>
                      <code>
                        {validation.charge_balance.total_negative_charge < 0
                          ? validation.charge_balance.total_negative_charge.toFixed(3)
                          : `-${validation.charge_balance.total_negative_charge.toFixed(3)}`}
                      </code>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span style={{ color: "var(--text-muted)" }}>Compensation Strategy:</span>
                      <span style={{ fontWeight: 600 }}>{validation.charge_balance.compensation_strategy}</span>
                    </div>
                    <div style={{ marginTop: "4px", paddingTop: "4px", borderTop: "1px dashed var(--border)" }}>
                      <span style={{ color: "var(--text-muted)", display: "block", marginBottom: "2px" }}>
                        Li Compensation Note:
                      </span>
                      <span style={{ fontSize: "10.5px", color: "var(--text-secondary)" }}>
                        {validation.charge_balance.li_compensation_reason || "Stoichiometric balance maintained."}
                      </span>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

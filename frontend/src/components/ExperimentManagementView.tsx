import React, { useState, useEffect } from "react";
import { api, downloadAuthenticatedFile, type ExperimentRecord, type Dopant, type SharedCandidateComposition } from "../api";
import { AuthenticatedImage } from "./AuthenticatedImage";
import type { AuthUser } from "./AuthView";

const ALLOWED_DOPANTS = [
  { symbol: "Mg", oxidation_state: 2, label: "Magnesium (Mg²⁺)" },
  { symbol: "Zn", oxidation_state: 2, label: "Zinc (Zn²⁺)" },
  { symbol: "Ni", oxidation_state: 2, label: "Nickel (Ni²⁺)" },
  { symbol: "Cu", oxidation_state: 2, label: "Copper (Cu²⁺)" },
  { symbol: "Al", oxidation_state: 3, label: "Aluminum (Al³⁺)" },
  { symbol: "Ti", oxidation_state: 4, label: "Titanium (Ti⁴⁺)" },
  { symbol: "Zr", oxidation_state: 4, label: "Zirconium (Zr⁴⁺)" },
  { symbol: "Nb", oxidation_state: 5, label: "Niobium (Nb⁵⁺)" },
];

interface ExperimentManagementViewProps {
  currentUser?: AuthUser | null;
  onNavigate?: (section: string) => void;
  initialCandidate?: SharedCandidateComposition | null;
  onClearCandidate?: () => void;
}

export const ExperimentManagementView: React.FC<ExperimentManagementViewProps> = ({
  currentUser,
  onNavigate,
  initialCandidate,
  onClearCandidate,
}) => {
  const storedUser: AuthUser | null = currentUser || (() => {
    try {
      const s = localStorage.getItem("ecmt_ai_user");
      return s ? JSON.parse(s) : null;
    } catch {
      return null;
    }
  })();

  const isAdmin = storedUser?.role === "admin";

  const [experiments, setExperiments] = useState<ExperimentRecord[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<boolean>(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Database info & save confirmation banner
  const [dbInfo, setDbInfo] = useState<any>(null);
  const [saveSuccessBanner, setSaveSuccessBanner] = useState<{
    experimentId: string;
    experimentName?: string;
    sampleId: string;
    message: string;
    warnings?: string[];
    timestamp: string;
  } | null>(null);

  // New / Edit experiment form state
  const [showForm, setShowForm] = useState<boolean>(false);
  const [editingExperimentId, setEditingExperimentId] = useState<string | null>(null);
  const [experimentName, setExperimentName] = useState<string>("");
  const [sampleId, setSampleId] = useState<string>("HE-LMFP-EXP-01");
  const [operator, setOperator] = useState<string>("Lab Researcher");
  const [batchId, setBatchId] = useState<string>("B-2026-01");
  const [synthesisRoute, setSynthesisRoute] = useState<string>("sol-gel");
  const [calcTemp, setCalcTemp] = useState<number>(650);
  const [calcDuration, setCalcDuration] = useState<number>(6.0);
  const [mnFrac, setMnFrac] = useState<number>(0.70);
  const [feFrac, setFeFrac] = useState<number>(0.30);
  const [dopants, setDopants] = useState<Dopant[]>([]);
  const [selectedDopantSymbol, setSelectedDopantSymbol] = useState<string>("Mg");
  const [dopantFractionInput, setDopantFractionInput] = useState<number>(0.02);
  const [carbonWt, setCarbonWt] = useState<number>(2.0);

  // Status and measurement toggle
  const [isPlannedOnly, setIsPlannedOnly] = useState<boolean>(false);
  const [dischargeCap, setDischargeCap] = useState<number>(152.4);
  const [retentionPct, setRetentionPct] = useState<number>(93.8);
  const [cycleCount, setCycleCount] = useState<number>(100);
  const [impurityPhases, setImpurityPhases] = useState<string>("None detected (pure olivine)");
  const [observations, setObservations] = useState<string>("Uniform black powder, high tap density");

  // Detailed optional synthesis / characterization / multi-rate electrochemical fields
  const [showDetailedFields, setShowDetailedFields] = useState<boolean>(false);
  const [metalPrecursors, setMetalPrecursors] = useState<string>("");
  const [precursorMassG, setPrecursorMassG] = useState<string>("");
  const [precipitatingAgent, setPrecipitatingAgent] = useState<string>("");
  const [reactionPh, setReactionPh] = useState<string>("");
  const [reactionTempC, setReactionTempC] = useState<string>("");
  const [reactionTimeH, setReactionTimeH] = useState<string>("");
  const [calcAtmosphere, setCalcAtmosphere] = useState<string>("");
  const [yieldPct, setYieldPct] = useState<string>("");
  const [xrdPhasePurityPct, setXrdPhasePurityPct] = useState<string>("");
  const [semMorphology, setSemMorphology] = useState<string>("");
  const [particleSizeNm, setParticleSizeNm] = useState<string>("");
  const [betSurfaceArea, setBetSurfaceArea] = useState<string>("");
  const [conductivityScm, setConductivityScm] = useState<string>("");
  const [tapDensityGcm3, setTapDensityGcm3] = useState<string>("");
  const [charNotes, setCharNotes] = useState<string>("");
  const [cap002c, setCap002c] = useState<string>("");
  const [cap005c, setCap005c] = useState<string>("");
  const [cap1c, setCap1c] = useState<string>("");
  const [cap2c, setCap2c] = useState<string>("");
  const [cap4c, setCap4c] = useState<string>("");
  const [cap5c, setCap5c] = useState<string>("");
  const [verifiedForMl, setVerifiedForMl] = useState<boolean>(false);
  const [voltageMin, setVoltageMin] = useState<string>("");
  const [voltageMax, setVoltageMax] = useState<string>("");
  const [icePct, setIcePct] = useState<string>("");
  const [retention55c, setRetention55c] = useState<string>("");
  const [retentionMinus20c, setRetentionMinus20c] = useState<string>("");
  const [elecNotes, setElecNotes] = useState<string>("");

  // Staged attachments during Create / Edit Save Experiment
  const [stagedImages, setStagedImages] = useState<Array<{ file: File; imageType: string; notes: string }>>([]);
  const [stagedImageType, setStagedImageType] = useState<string>("SEM Micrograph");
  const [stagedImageNotes, setStagedImageNotes] = useState<string>("");
  const [stagedFiles, setStagedFiles] = useState<Array<{ file: File; fileCategory: string; notes: string }>>([]);
  const [stagedFileCategory, setStagedFileCategory] = useState<string>("XRD Data / Report");
  const [stagedFileNotes, setStagedFileNotes] = useState<string>("");

  // Comparison matrix state
  const [selectedExp, setSelectedExp] = useState<ExperimentRecord | null>(null);
  const [comparisonData, setComparisonData] = useState<any>(null);
  const [loadingComp, setLoadingComp] = useState<boolean>(false);

  // Characterization Images & Files Post-Save Modal State
  const [enlargedImage, setEnlargedImage] = useState<string | null>(null);
  const [showAttachModal, setShowAttachModal] = useState<boolean>(false);
  const [attachMode, setAttachMode] = useState<"image" | "file">("image");
  const [attachFile, setAttachFile] = useState<File | null>(null);
  const [attachType, setAttachType] = useState<string>("SEM Micrograph");
  const [attachFileCategory, setAttachFileCategory] = useState<string>("XRD Data / Report");
  const [attachNotes, setAttachNotes] = useState<string>("");
  const [uploadingImage, setUploadingImage] = useState<boolean>(false);

  // Stoichiometry calculations
  const dopantSum = dopants.reduce((acc, d) => acc + (Number(d.fraction) || 0), 0);
  const m2Sum = Number((mnFrac + feFrac + dopantSum).toFixed(4));
  const isM2Valid = Math.abs(m2Sum - 1.0) <= 0.005;

  // Pre-fill form if transferred from Materials Designer or Projects
  useEffect(() => {
    if (initialCandidate) {
      setShowForm(true);
      if (initialCandidate.formula_string) {
        const cleanName = initialCandidate.name || initialCandidate.formula_string;
        setSampleId(`EXP-${cleanName.replace(/[^a-zA-Z0-9]/g, "").slice(0, 12)}`);
      }
      if (typeof initialCandidate.mn_ratio === "number") setMnFrac(initialCandidate.mn_ratio);
      if (typeof initialCandidate.fe_ratio === "number") setFeFrac(initialCandidate.fe_ratio);
      if (Array.isArray(initialCandidate.dopants)) setDopants(initialCandidate.dopants);
      if (typeof initialCandidate.carbon_wt === "number") setCarbonWt(initialCandidate.carbon_wt);
      if (typeof initialCandidate.calc_temp === "number") setCalcTemp(initialCandidate.calc_temp);
      if (typeof initialCandidate.calc_time === "number") setCalcDuration(initialCandidate.calc_time);
    }
  }, [initialCandidate]);

  const fetchExperiments = (selectExperimentId?: string) => {
    setLoading(true);
    api
      .getExperiments()
      .then((data) => {
        setExperiments(data);
        if (selectExperimentId) {
          const found = data.find((x) => x.experiment_id === selectExperimentId);
          if (found) {
            handleSelectExperiment(found);
          }
        } else if (data.length > 0 && !selectedExp) {
          handleSelectExperiment(data[0]);
        }
        setLoading(false);
      })
      .catch((err) => {
        setError(err.message || "Failed to load experiments");
        setLoading(false);
      });
  };

  const resetFormToDefaults = () => {
    setEditingExperimentId(null);
    setExperimentName("");
    setSampleId("HE-LMFP-EXP-01");
    setOperator("Lab Researcher");
    setBatchId("B-2026-01");
    setSynthesisRoute("sol-gel");
    setCalcTemp(650);
    setCalcDuration(6.0);
    setMnFrac(0.70);
    setFeFrac(0.30);
    setDopants([]);
    setCarbonWt(2.0);
    setIsPlannedOnly(false);
    setDischargeCap(152.4);
    setRetentionPct(93.8);
    setCycleCount(100);
    setImpurityPhases("None detected (pure olivine)");
    setObservations("");
    setShowDetailedFields(false);
    setMetalPrecursors("");
    setPrecursorMassG("");
    setPrecipitatingAgent("");
    setReactionPh("");
    setReactionTempC("");
    setReactionTimeH("");
    setCalcAtmosphere("");
    setYieldPct("");
    setXrdPhasePurityPct("");
    setSemMorphology("");
    setParticleSizeNm("");
    setBetSurfaceArea("");
    setConductivityScm("");
    setTapDensityGcm3("");
    setCharNotes("");
    setCap002c("");
    setCap005c("");
    setCap1c("");
    setCap2c("");
    setCap4c("");
    setCap5c("");
    setVerifiedForMl(false);
    setVoltageMin("");
    setVoltageMax("");
    setIcePct("");
    setRetention55c("");
    setRetentionMinus20c("");
    setElecNotes("");
    setStagedImages([]);
    setStagedFiles([]);
    setFormError(null);
  };

  const openEditExperimentForm = (exp: ExperimentRecord, e?: React.MouseEvent) => {
    if (e) e.stopPropagation();
    setFormError(null);
    setEditingExperimentId(exp.experiment_id);
    setExperimentName(exp.experiment_name || "");
    setSampleId(exp.sample_id || "");
    setOperator(exp.operator || "Lab Researcher");
    setBatchId(exp.batch_id || "");
    setSynthesisRoute(exp.synthesis_route || "sol-gel");
    setCalcTemp(exp.synthesis_data?.calcination_temp_c ?? 650);
    setCalcDuration(exp.synthesis_data?.calcination_duration_h ?? 6.0);
    setMnFrac(exp.mn_frac ?? 0.70);
    setFeFrac(exp.fe_frac ?? 0.30);
    setDopants(Array.isArray(exp.dopants) ? exp.dopants : []);
    setCarbonWt(exp.carbon_wt_pct ?? 2.0);

    const isPlanned = exp.status === "SYNTHESIS_PLANNED";
    setIsPlannedOnly(isPlanned);

    const elec = exp.electrochemical_data;
    const cap01Val = elec?.cap_0_1c ?? elec?.initial_discharge_cap;
    setDischargeCap(cap01Val ?? 152.4);
    setRetentionPct((elec?.capacity_retention_pct ?? elec?.retention_25c_pct) ?? 93.8);
    setCycleCount(elec?.cycle_life_cycles ?? 100);

    setImpurityPhases(exp.characterization_data?.impurity_phases || "");
    setObservations(exp.notes || exp.synthesis_data?.observations || "");

    const syn = exp.synthesis_data;
    setMetalPrecursors(syn?.metal_precursors || "");
    setPrecursorMassG(syn?.precursor_mass_g != null ? String(syn.precursor_mass_g) : "");
    setPrecipitatingAgent(syn?.precipitating_agent || "");
    setReactionPh(syn?.reaction_ph != null ? String(syn.reaction_ph) : "");
    setReactionTempC(syn?.reaction_temp_c != null ? String(syn.reaction_temp_c) : "");
    setReactionTimeH(syn?.reaction_time_h != null ? String(syn.reaction_time_h) : "");
    setCalcAtmosphere(syn?.calcination_atmosphere || "");
    setYieldPct(syn?.yield_pct != null ? String(syn.yield_pct) : "");

    const ch = exp.characterization_data;
    setXrdPhasePurityPct(ch?.xrd_phase_purity_pct != null ? String(ch.xrd_phase_purity_pct) : "");
    setSemMorphology(ch?.sem_morphology || "");
    setParticleSizeNm(ch?.particle_size_nm != null ? String(ch.particle_size_nm) : "");
    setBetSurfaceArea(ch?.bet_surface_area_m2g != null ? String(ch.bet_surface_area_m2g) : "");
    setConductivityScm(ch?.electrical_conductivity_scm != null ? String(ch.electrical_conductivity_scm) : "");
    setTapDensityGcm3(ch?.tap_density_gcm3 != null ? String(ch.tap_density_gcm3) : "");
    setCharNotes(ch?.notes || "");

    setCap002c(elec?.cap_0_02c != null ? String(elec.cap_0_02c) : "");
    setCap005c(elec?.cap_0_05c != null ? String(elec.cap_0_05c) : "");
    setCap1c(elec?.cap_1c != null ? String(elec.cap_1c) : "");
    setCap2c(elec?.cap_2c != null ? String(elec.cap_2c) : "");
    setCap4c(elec?.cap_4c != null ? String(elec.cap_4c) : "");
    setCap5c(elec?.cap_5c != null ? String(elec.cap_5c) : "");
    setVerifiedForMl(Boolean(exp.verified_for_ml));
    setVoltageMin(elec?.voltage_min != null ? String(elec.voltage_min) : "");
    setVoltageMax(elec?.voltage_max != null ? String(elec.voltage_max) : "");
    setIcePct(elec?.initial_coulombic_efficiency != null ? String(elec.initial_coulombic_efficiency) : "");
    setRetention55c(elec?.retention_55c_pct != null ? String(elec.retention_55c_pct) : "");
    setRetentionMinus20c(elec?.retention_minus20c_pct != null ? String(elec.retention_minus20c_pct) : "");
    setElecNotes(elec?.notes || "");

    setStagedImages([]);
    setStagedFiles([]);
    setShowDetailedFields(true);
    setShowForm(true);
  };

  const fetchDbInfo = () => {
    api
      .getExperimentDatabaseInfo()
      .then((info) => setDbInfo(info))
      .catch(() => {
        setDbInfo((prev: any) =>
          prev && prev.cloud_connected
            ? prev
            : {
                mode: "CONNECTING",
                engine: "Waking Cloud Database...",
                db_filename: "lab_experiments.db",
                table_name: "lab_experiments",
                sqlite_db_abs_path: "Connecting to backend...",
                cloud_connected: false,
              }
        );
      });
  };

  useEffect(() => {
    fetchExperiments();
    fetchDbInfo();
    const wakeRetry = setTimeout(() => {
      fetchDbInfo();
    }, 5500);
    return () => clearTimeout(wakeRetry);
  }, []);

  const handleSelectExperiment = async (exp: ExperimentRecord) => {
    setSelectedExp(exp);
    setLoadingComp(true);
    try {
      const comp = await api.compareExperiment({
        mn_ratio: exp.mn_frac,
        fe_ratio: exp.fe_frac,
        experiment_id: exp.experiment_id,
      });
      setComparisonData(comp);
    } catch (err: any) {
      console.error("Comparison load error:", err);
    } finally {
      setLoadingComp(false);
    }
  };

  const handleDeleteExperiment = async (expId: string, sampleLabel: string, e: React.MouseEvent) => {
    e.stopPropagation();
    if (!isAdmin) {
      alert("Insufficient permissions: Administrative access required to delete experiments.");
      return;
    }
    if (!window.confirm(`Delete experiment ${sampleLabel} (${expId}) from data/lab_experiments.db?`)) {
      return;
    }
    try {
      await api.deleteExperiment(expId);
      if (selectedExp?.experiment_id === expId) {
        setSelectedExp(null);
        setComparisonData(null);
      }
      fetchExperiments();
      fetchDbInfo();
    } catch (err: any) {
      alert(`Failed to delete experiment: ${err.message}`);
    }
  };

  const handleUploadImageToExperiment = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedExp || !attachFile) return;
    setUploadingImage(true);
    try {
      if (attachMode === "image") {
        const res = await api.uploadExperimentImage(
          attachFile,
          selectedExp.experiment_id,
          attachType,
          attachNotes
        );
        const updatedImages = [...(selectedExp.characterization_images || []), res.image_record];
        const updatedExp = { ...selectedExp, characterization_images: updatedImages };
        setSelectedExp(updatedExp);
        setExperiments(experiments.map((x) => (x.experiment_id === selectedExp.experiment_id ? updatedExp : x)));
      } else {
        const res = await api.uploadExperimentFile(
          attachFile,
          selectedExp.experiment_id,
          attachFileCategory,
          attachNotes
        );
        const updatedFiles = [...(selectedExp.characterization_files || []), res.file_record];
        const updatedExp = { ...selectedExp, characterization_files: updatedFiles };
        setSelectedExp(updatedExp);
        setExperiments(experiments.map((x) => (x.experiment_id === selectedExp.experiment_id ? updatedExp : x)));
      }
      setShowAttachModal(false);
      setAttachFile(null);
      setAttachNotes("");
    } catch (err: any) {
      alert(`Failed to attach ${attachMode}: ${err.message}`);
    } finally {
      setUploadingImage(false);
    }
  };

  const handleDeleteExpFile = async (fileUrl: string, e: React.MouseEvent) => {
    e.stopPropagation();
    if (!selectedExp) return;
    if (!window.confirm("Remove this characterization file from the experiment record?")) return;
    try {
      await api.deleteExperimentFile(selectedExp.experiment_id, fileUrl);
      const updatedFiles = (selectedExp.characterization_files || []).filter((x) => x.url !== fileUrl);
      const updatedExp = { ...selectedExp, characterization_files: updatedFiles };
      setSelectedExp(updatedExp);
      setExperiments(experiments.map((x) => (x.experiment_id === selectedExp.experiment_id ? updatedExp : x)));
    } catch (err: any) {
      alert(`Failed to delete file: ${err.message}`);
    }
  };

  const handleDeleteExpImage = async (imgUrl: string, e: React.MouseEvent) => {
    e.stopPropagation();
    if (!selectedExp) return;
    if (!window.confirm("Remove this characterization image from the experiment record?")) return;
    try {
      await api.deleteExperimentImage(selectedExp.experiment_id, imgUrl);
      const updatedImages = (selectedExp.characterization_images || []).filter((x) => x.url !== imgUrl);
      const updatedExp = { ...selectedExp, characterization_images: updatedImages };
      setSelectedExp(updatedExp);
      setExperiments(experiments.map((x) => (x.experiment_id === selectedExp.experiment_id ? updatedExp : x)));
    } catch (err: any) {
      alert(`Failed to delete image: ${err.message}`);
    }
  };

  const handleAddDopant = () => {
    if (dopants.some((d) => d.symbol === selectedDopantSymbol)) {
      alert(`Dopant ${selectedDopantSymbol} is already added. Edit its fraction or remove it.`);
      return;
    }
    const catalogItem = ALLOWED_DOPANTS.find((d) => d.symbol === selectedDopantSymbol);
    const oxState = catalogItem ? catalogItem.oxidation_state : 2;
    setDopants([
      ...dopants,
      { symbol: selectedDopantSymbol, fraction: Number(dopantFractionInput), oxidation_state: oxState },
    ]);
  };

  const handleRemoveDopant = (symbol: string) => {
    setDopants(dopants.filter((d) => d.symbol !== symbol));
  };

  const handleUpdateDopantFraction = (symbol: string, newFrac: number) => {
    setDopants(
      dopants.map((d) => (d.symbol === symbol ? { ...d, fraction: Number(newFrac) } : d))
    );
  };

  const optNum = (raw: string): number | undefined => {
    const t = raw.trim();
    if (!t) return undefined;
    const n = Number(t);
    return Number.isFinite(n) ? n : undefined;
  };

  const handleCreateExperiment = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);

    if (!sampleId.trim()) {
      setFormError("Sample Identifier (Sample ID) is required.");
      return;
    }
    if (!operator.trim()) {
      setFormError("Operator / Researcher name is required.");
      return;
    }
    if (!synthesisRoute.trim()) {
      setFormError("Synthesis Route is required.");
      return;
    }
    if (!isM2Valid) {
      setFormError(
        `Chemical stoichiometry constraint violated: M2 site cation sum must equal 1.0000 ± 0.005. Current sum: Mn(${mnFrac}) + Fe(${feFrac}) + Dopants(${dopantSum.toFixed(4)}) = ${m2Sum.toFixed(4)}.`
      );
      return;
    }

    setSaving(true);
    try {
      const payload: any = {
        ...(editingExperimentId ? { experiment_id: editingExperimentId } : {}),
        experiment_name: experimentName.trim(),
        sample_id: sampleId.trim(),
        operator: operator.trim(),
        batch_id: batchId.trim(),
        synthesis_route: synthesisRoute.trim(),
        mn_frac: mnFrac,
        fe_frac: feFrac,
        dopants: dopants.map((d) => ({
          symbol: d.symbol,
          fraction: Number(d.fraction),
          oxidation_state: d.oxidation_state,
        })),
        carbon_wt_pct: carbonWt,
        notes: observations,
        status: isPlannedOnly ? "SYNTHESIS_PLANNED" : "ELECTROCHEMICAL_TESTED",
        synthesis_data: {
          metal_precursors: metalPrecursors.trim() || undefined,
          precursor_mass_g: optNum(precursorMassG),
          precipitating_agent: precipitatingAgent.trim() || undefined,
          reaction_ph: optNum(reactionPh),
          reaction_temp_c: optNum(reactionTempC),
          reaction_time_h: optNum(reactionTimeH),
          calcination_temp_c: calcTemp,
          calcination_duration_h: calcDuration,
          calcination_atmosphere: calcAtmosphere.trim() || undefined,
          yield_pct: optNum(yieldPct),
          observations: observations,
        },
        characterization_data: {
          xrd_phase_purity_pct: optNum(xrdPhasePurityPct),
          impurity_phases: impurityPhases || "None detected (pure olivine)",
          sem_morphology: semMorphology.trim() || undefined,
          particle_size_nm: optNum(particleSizeNm),
          bet_surface_area_m2g: optNum(betSurfaceArea),
          electrical_conductivity_scm: optNum(conductivityScm),
          tap_density_gcm3: optNum(tapDensityGcm3),
          notes: charNotes.trim() || undefined,
        },
      };

      if (!isPlannedOnly) {
        payload.electrochemical_data = {
          cap_0_02c: optNum(cap002c),
          cap_0_05c: optNum(cap005c),
          cap_0_1c: Number(dischargeCap),
          initial_discharge_cap: Number(dischargeCap),
          cap_1c: optNum(cap1c),
          cap_2c: optNum(cap2c),
          cap_4c: optNum(cap4c),
          cap_5c: optNum(cap5c),
          voltage_min: optNum(voltageMin),
          voltage_max: optNum(voltageMax),
          initial_coulombic_efficiency: optNum(icePct),
          capacity_retention_pct: Number(retentionPct),
          retention_25c_pct: Number(retentionPct),
          retention_55c_pct: optNum(retention55c),
          retention_minus20c_pct: optNum(retentionMinus20c),
          cycle_life_cycles: Number(cycleCount),
          notes: elecNotes.trim() || undefined,
        };
        payload.measured_cap_0_05c = optNum(cap005c);
        payload.measured_cap_0_1c = Number(dischargeCap);
        payload.measured_cap_1c = optNum(cap1c);
        payload.measured_cap_5c = optNum(cap5c);
        payload.measured_ice = optNum(icePct);
        payload.measured_retention = Number(retentionPct);
        payload.measured_cycles = Number(cycleCount);
        payload.verified_for_ml = verifiedForMl;
      } else {
        payload.electrochemical_data = null;
        payload.verified_for_ml = false;
      }

      const res = await api.createExperiment(payload);
      const attachmentErrors: string[] = [];

      for (const item of stagedImages) {
        try {
          await api.uploadExperimentImage(item.file, res.experiment_id, item.imageType, item.notes);
        } catch (imgErr: any) {
          attachmentErrors.push(`${item.file.name}: ${imgErr.message}`);
        }
      }

      for (const item of stagedFiles) {
        try {
          await api.uploadExperimentFile(item.file, res.experiment_id, item.fileCategory, item.notes);
        } catch (fileErr: any) {
          attachmentErrors.push(`${item.file.name}: ${fileErr.message}`);
        }
      }

      const allWarnings = [...(res.validation_warnings || [])];
      if (attachmentErrors.length > 0) {
        allWarnings.push(`Some attachments failed to upload: ${attachmentErrors.join("; ")}`);
      }

      setSaveSuccessBanner({
        experimentId: res.experiment_id,
        experimentName: res.experiment_name || experimentName.trim(),
        sampleId: payload.sample_id,
        message: res.message || "Experiment successfully saved to database.",
        warnings: allWarnings,
        timestamp: new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit", hour12: true }),
      });
      setShowForm(false);
      setEditingExperimentId(null);
      setStagedImages([]);
      setStagedFiles([]);
      if (onClearCandidate) onClearCandidate();
      fetchExperiments(res.experiment_id);
      fetchDbInfo();
    } catch (err: any) {
      setFormError(err.message || "Failed to save experiment to database.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="view-container">
      <section className="section-heading">
        <div>
          <h2>Experimental Laboratory Management</h2>
          <p>
            Track synthesis routes, XRD phase characterization, and electrochemical cycling with triple comparison analytics.
          </p>
        </div>
        <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
          {onNavigate && (
            <button className="btn btn-secondary btn-sm" onClick={() => onNavigate("Property Prediction")}>
              ⌁ Back to Simulation
            </button>
          )}
          <button
            className="btn-primary"
            onClick={() => {
              if (showForm) {
                setShowForm(false);
                setEditingExperimentId(null);
              } else {
                resetFormToDefaults();
                setShowForm(true);
              }
            }}
          >
            {showForm ? "✕ Cancel" : "+ Log New Experiment"}
          </button>
        </div>
      </section>

      {/* Database Connection & File Location Banner */}
      <div
        className="card"
        style={{
          padding: "14px 20px",
          marginBottom: "18px",
          background: "var(--bg-subtle)",
          border: "1px solid var(--border)",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: "12px",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
          <div
            style={{
              width: "36px",
              height: "36px",
              borderRadius: "8px",
              background: "rgba(37, 99, 235, 0.1)",
              color: "var(--primary)",
              display: "grid",
              placeItems: "center",
              fontSize: "18px",
            }}
          >
            💾
          </div>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              <strong style={{ fontSize: "13.5px", color: "var(--text-main)" }}>
                Database Storage: {dbInfo?.actual_engine || dbInfo?.engine || "SQLite File Database"}
              </strong>
              <span className={`badge ${dbInfo?.cloud_connected ? "badge-blue" : "badge-success"}`}>
                {dbInfo?.cloud_connected ? "CLOUD POSTGRES" : "ACTIVE & PERSISTENT"}
              </span>
            </div>
            <div
              style={{
                fontSize: "12px",
                color: "var(--text-muted)",
                marginTop: "2px",
                fontFamily: "JetBrains Mono, monospace",
              }}
            >
              {dbInfo?.cloud_connected ? (
                <>
                  Connection: <strong style={{ color: "var(--text-main)" }}>PostgreSQL / Supabase</strong> · Table:{" "}
                  <strong style={{ color: "var(--text-main)" }}>{dbInfo?.table_name || "lab_experiments"}</strong>
                </>
              ) : (
                <>
                  File: <strong style={{ color: "var(--text-main)" }}>{dbInfo?.db_path || "data/lab_experiments.db"}</strong> · Table:{" "}
                  <strong style={{ color: "var(--text-main)" }}>{dbInfo?.table_name || "lab_experiments"}</strong>
                </>
              )}
            </div>
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: "12px", fontSize: "12px" }}>
          <div>
            <span style={{ color: "var(--text-muted)" }}>Saved Trials in DB: </span>
            <strong style={{ color: "var(--primary)", fontSize: "14px" }}>
              {experiments.length}
            </strong>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => {
              fetchExperiments();
              fetchDbInfo();
            }}
            title="Refresh experiments from active database"
          >
            ↻ Refresh DB
          </button>
        </div>
      </div>

      {/* Save Success Confirmation Banner */}
      {saveSuccessBanner && (
        <div
          style={{
            background: "rgba(16, 185, 129, 0.1)",
            border: "1px solid rgba(16, 185, 129, 0.35)",
            borderRadius: "10px",
            padding: "16px 20px",
            marginBottom: "20px",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: "12px",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
            <span style={{ fontSize: "24px" }}>✅</span>
            <div>
              <strong style={{ fontSize: "14px", color: "#065f46", display: "block" }}>
                Experiment Successfully Saved to Database!
              </strong>
              <div style={{ fontSize: "12.5px", color: "#047857", marginTop: "2px" }}>
                Assigned ID: <code style={{ fontWeight: 700 }}>{saveSuccessBanner.experimentId}</code>
                {saveSuccessBanner.experimentName ? (
                  <> · Name: <strong>{saveSuccessBanner.experimentName}</strong></>
                ) : null}{" "}
                · Sample: <code style={{ fontWeight: 700 }}>{saveSuccessBanner.sampleId}</code> · Saved to{" "}
                <strong>{dbInfo?.actual_engine || dbInfo?.engine || "data/lab_experiments.db"}</strong> at {saveSuccessBanner.timestamp}
              </div>
              {saveSuccessBanner.warnings && saveSuccessBanner.warnings.length > 0 && (
                <div style={{ fontSize: "12px", color: "#92400e", marginTop: "6px" }}>
                  ⚠ Validation notices: {saveSuccessBanner.warnings.join(" | ")}
                </div>
              )}
            </div>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setSaveSuccessBanner(null)}
          >
            ✕ Dismiss
          </button>
        </div>
      )}

      {/* Active Candidate Transfer Banner */}
      {initialCandidate && (
        <div
          style={{
            background: "#eff6ff",
            border: "1px solid #bfdbfe",
            borderRadius: "8px",
            padding: "10px 16px",
            marginBottom: "16px",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
            <span style={{ fontSize: "16px" }}>🧪</span>
            <div>
              <div style={{ fontWeight: 600, color: "#1e40af", fontSize: "13px" }}>
                Transferred Material Candidate: {initialCandidate.formula_string || initialCandidate.name}
              </div>
              <div style={{ fontSize: "11px", color: "#3b82f6" }}>
                Form pre-filled. Explicit confirmation is required before saving to experiment database.
              </div>
            </div>
          </div>
          {onClearCandidate && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={onClearCandidate}
              style={{ fontSize: "11px", padding: "4px 10px", borderRadius: "9999px" }}
              title="Clear transferred candidate"
            >
              Clear
            </button>
          )}
        </div>
      )}

      {/* New / Edit Experiment Form */}
      {showForm && (
        <div className="card" style={{ marginBottom: 20 }}>
          <div className="card-header">
            <div>
              <h3>
                {editingExperimentId
                  ? `Edit Laboratory Experiment (${editingExperimentId})`
                  : "Log Laboratory Synthesis & Electrochemical Test"}
              </h3>
              <p className="card-subtitle">
                Record experiment identity, synthesis conditions, characterization, observations, and attachments
              </p>
            </div>
            <span className="badge badge-purple">
              {editingExperimentId ? "Update Record" : "Lab Record Ingestion"}
            </span>
          </div>

          <form onSubmit={handleCreateExperiment}>
            <div className="form-grid">
              <div className="form-group">
                <label>Experiment Name</label>
                <input
                  type="text"
                  value={experimentName}
                  onChange={(e) => setExperimentName(e.target.value)}
                  placeholder="e.g. Sol-Gel Mg/Ti High-Rate Trial #1"
                />
              </div>

              <div className="form-group">
                <label>Sample ID *</label>
                <input
                  type="text"
                  required
                  value={sampleId}
                  onChange={(e) => setSampleId(e.target.value)}
                />
              </div>

              <div className="form-group">
                <label>Batch ID</label>
                <input
                  type="text"
                  value={batchId}
                  onChange={(e) => setBatchId(e.target.value)}
                />
              </div>

              <div className="form-group">
                <label>Operator</label>
                <input
                  type="text"
                  value={operator}
                  onChange={(e) => setOperator(e.target.value)}
                />
              </div>

              <div className="form-group">
                <label>Synthesis Route</label>
                <select
                  value={synthesisRoute}
                  onChange={(e) => setSynthesisRoute(e.target.value)}
                >
                  <option value="sol-gel">Sol-Gel Synthesis</option>
                  <option value="solid-state">Solid-State Reaction</option>
                  <option value="co-precipitation">Co-Precipitation</option>
                  <option value="hydrothermal">Hydrothermal / Solvothermal</option>
                </select>
              </div>

              <div className="form-group">
                <label>Calcination Temp (°C)</label>
                <input
                  type="number"
                  value={calcTemp}
                  onChange={(e) => setCalcTemp(parseInt(e.target.value) || 0)}
                />
              </div>

              <div className="form-group">
                <label>Calcination Duration (h)</label>
                <input
                  type="number"
                  step="0.5"
                  value={calcDuration}
                  onChange={(e) => setCalcDuration(parseFloat(e.target.value) || 0)}
                />
              </div>

              <div className="form-group">
                <label>Mn Cation Ratio</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.40"
                  max="0.90"
                  value={mnFrac}
                  onChange={(e) => setMnFrac(parseFloat(e.target.value) || 0)}
                />
              </div>

              <div className="form-group">
                <label>Fe Cation Ratio</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.05"
                  max="0.50"
                  value={feFrac}
                  onChange={(e) => setFeFrac(parseFloat(e.target.value) || 0)}
                />
              </div>

              <div className="form-group">
                <label>Carbon Coating (wt%)</label>
                <input
                  type="number"
                  step="0.1"
                  min="0.0"
                  max="10.0"
                  value={carbonWt}
                  onChange={(e) => setCarbonWt(parseFloat(e.target.value) || 0)}
                />
              </div>

              {/* Dopants Control Box */}
              <div className="form-group span-3" style={{ background: "var(--card-hover-bg, #1a2234)", padding: 14, borderRadius: 8 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
                  <label style={{ margin: 0, fontWeight: 600 }}>Cation Dopants (M2 Site Substitution)</label>
                  <span className={`badge ${isM2Valid ? "badge-green" : "badge-amber"}`}>
                    M2 Sum: {m2Sum.toFixed(4)} {isM2Valid ? "(Valid 1.0000 ± 0.005)" : "(Must = 1.0000 ± 0.005)"}
                  </span>
                </div>

                <div style={{ display: "flex", gap: 10, alignItems: "center", marginBottom: 12 }}>
                  <select
                    value={selectedDopantSymbol}
                    onChange={(e) => setSelectedDopantSymbol(e.target.value)}
                    style={{ flex: 1 }}
                  >
                    {ALLOWED_DOPANTS.map((ad) => (
                      <option key={ad.symbol} value={ad.symbol}>
                        {ad.label}
                      </option>
                    ))}
                  </select>
                  <input
                    type="number"
                    step="any"
                    min="0"
                    max="0.10"
                    placeholder="Fraction (e.g. 0.02)"
                    value={dopantFractionInput}
                    onChange={(e) => setDopantFractionInput(parseFloat(e.target.value) || 0)}
                    style={{ width: 140 }}
                  />
                  <button type="button" className="btn-secondary" onClick={handleAddDopant}>
                    + Add Dopant
                  </button>
                </div>

                {dopants.length === 0 ? (
                  <p className="text-muted" style={{ margin: 0, fontSize: "0.85rem" }}>
                    No dopants configured (undoped baseline composition Li(Mn{mnFrac}Fe{feFrac})PO4).
                  </p>
                ) : (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                    {dopants.map((d) => (
                      <div
                        key={d.symbol}
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 6,
                          background: "var(--bg-card, #232d42)",
                          padding: "4px 10px",
                          borderRadius: 6,
                          fontSize: "0.85rem",
                          border: "1px solid var(--border-color, #334155)",
                        }}
                      >
                        <strong>{d.symbol}</strong>
                        <span>(+{d.oxidation_state}):</span>
                        <input
                          type="number"
                          step="any"
                          min="0"
                          max="0.10"
                          value={d.fraction}
                          onChange={(e) => handleUpdateDopantFraction(d.symbol, parseFloat(e.target.value) || 0)}
                          style={{ width: 65, padding: "2px 4px", fontSize: "0.8rem" }}
                        />
                        <button
                          type="button"
                          onClick={() => handleRemoveDopant(d.symbol)}
                          style={{ background: "transparent", border: "none", color: "#f87171", cursor: "pointer", fontWeight: "bold" }}
                          title="Remove dopant"
                        >
                          ✕
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Status toggle for planned vs tested */}
              <div className="form-group span-3" style={{ marginTop: 4 }}>
                <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={isPlannedOnly}
                    onChange={(e) => setIsPlannedOnly(e.target.checked)}
                  />
                  <strong>Log as Planned Experiment (Testing Pending / Unperformed)</strong>
                </label>
                <span className="text-muted" style={{ fontSize: "0.85rem", marginLeft: 24, display: "block" }}>
                  When checked, the experiment will be registered with status <code>SYNTHESIS_PLANNED</code> and no electrochemical measurements will be fabricated.
                </span>
              </div>

              {/* Electrochemical Testing Inputs (Only when not planned-only) */}
              {!isPlannedOnly ? (
                <>
                  <div className="form-group">
                    <label>0.1C Discharge Capacity (mAh/g)</label>
                    <input
                      type="number"
                      step="0.1"
                      required={!isPlannedOnly}
                      value={dischargeCap}
                      onChange={(e) => setDischargeCap(parseFloat(e.target.value) || 0)}
                    />
                  </div>

                  <div className="form-group">
                    <label>Capacity Retention (%)</label>
                    <input
                      type="number"
                      step="0.1"
                      required={!isPlannedOnly}
                      value={retentionPct}
                      onChange={(e) => setRetentionPct(parseFloat(e.target.value) || 0)}
                    />
                  </div>

                  <div className="form-group">
                    <label>Cycles Tested</label>
                    <input
                      type="number"
                      value={cycleCount}
                      onChange={(e) => setCycleCount(parseInt(e.target.value) || 0)}
                    />
                  </div>
                </>
              ) : null}

              <div className="form-group span-2">
                <label>XRD Impurity Phases</label>
                <input
                  type="text"
                  value={impurityPhases}
                  onChange={(e) => setImpurityPhases(e.target.value)}
                  placeholder="e.g. None detected / Trace Fe2O3"
                />
              </div>

              <div className="form-group span-3">
                <label>Experimental Observations &amp; Notes</label>
                <textarea
                  rows={3}
                  value={observations}
                  onChange={(e) => setObservations(e.target.value)}
                  placeholder="Record synthesis behavior, color/powder appearance, morphology observations, electrode slurry prep notes, or cell testing remarks..."
                />
              </div>

              {/* Collapsible Detailed Synthesis, Characterization & Multi-Rate Parameters */}
              <div className="form-group span-3" style={{ border: "1px solid var(--border)", borderRadius: "8px", padding: "12px 14px", background: "var(--bg-subtle)" }}>
                <div
                  style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer" }}
                  onClick={() => setShowDetailedFields(!showDetailedFields)}
                >
                  <strong style={{ fontSize: "13px", color: "var(--text-main)" }}>
                    {showDetailedFields ? "▼" : "▶"} Detailed Synthesis, Characterization &amp; Multi-Rate Electrochemical Fields (Optional)
                  </strong>
                  <span className="badge badge-neutral" style={{ fontSize: "11px" }}>
                    {showDetailedFields ? "Hide Details" : "Expand"}
                  </span>
                </div>

                {showDetailedFields && (
                  <div className="form-grid" style={{ marginTop: "14px" }}>
                    <div className="form-group">
                      <label>Metal Precursors</label>
                      <input type="text" value={metalPrecursors} onChange={(e) => setMetalPrecursors(e.target.value)} placeholder="e.g. MnCO3, FeC2O4·2H2O, Li2CO3" />
                    </div>
                    <div className="form-group">
                      <label>Precursor Mass (g)</label>
                      <input type="number" step="0.01" value={precursorMassG} onChange={(e) => setPrecursorMassG(e.target.value)} placeholder="e.g. 25.0" />
                    </div>
                    <div className="form-group">
                      <label>Precipitating / Complexing Agent</label>
                      <input type="text" value={precipitatingAgent} onChange={(e) => setPrecipitatingAgent(e.target.value)} placeholder="e.g. Citric acid / NH4OH" />
                    </div>
                    <div className="form-group">
                      <label>Reaction pH (0–14)</label>
                      <input type="number" step="0.1" min="0" max="14" value={reactionPh} onChange={(e) => setReactionPh(e.target.value)} placeholder="e.g. 7.5" />
                    </div>
                    <div className="form-group">
                      <label>Reaction Temp (°C)</label>
                      <input type="number" step="1" value={reactionTempC} onChange={(e) => setReactionTempC(e.target.value)} placeholder="e.g. 60" />
                    </div>
                    <div className="form-group">
                      <label>Reaction Time (h)</label>
                      <input type="number" step="0.5" value={reactionTimeH} onChange={(e) => setReactionTimeH(e.target.value)} placeholder="e.g. 12" />
                    </div>
                    <div className="form-group">
                      <label>Calcination Atmosphere</label>
                      <input type="text" value={calcAtmosphere} onChange={(e) => setCalcAtmosphere(e.target.value)} placeholder="e.g. Ar / 5% H2" />
                    </div>
                    <div className="form-group">
                      <label>Synthesis Yield (%)</label>
                      <input type="number" step="0.1" min="0" max="100" value={yieldPct} onChange={(e) => setYieldPct(e.target.value)} placeholder="e.g. 92.5" />
                    </div>
                    <div className="form-group">
                      <label>XRD Phase Purity (%)</label>
                      <input type="number" step="0.1" min="0" max="100" value={xrdPhasePurityPct} onChange={(e) => setXrdPhasePurityPct(e.target.value)} placeholder="e.g. 99.1" />
                    </div>
                    <div className="form-group">
                      <label>SEM Morphology</label>
                      <input type="text" value={semMorphology} onChange={(e) => setSemMorphology(e.target.value)} placeholder="e.g. Uniform nano-platelets" />
                    </div>
                    <div className="form-group">
                      <label>Primary Particle Size (nm)</label>
                      <input type="number" step="1" min="0" value={particleSizeNm} onChange={(e) => setParticleSizeNm(e.target.value)} placeholder="e.g. 120" />
                    </div>
                    <div className="form-group">
                      <label>BET Surface Area (m²/g)</label>
                      <input type="number" step="0.1" min="0" value={betSurfaceArea} onChange={(e) => setBetSurfaceArea(e.target.value)} placeholder="e.g. 21.4" />
                    </div>
                    <div className="form-group">
                      <label>Electrical Conductivity (S/cm)</label>
                      <input type="number" step="any" min="0" value={conductivityScm} onChange={(e) => setConductivityScm(e.target.value)} placeholder="e.g. 1.2e-3" />
                    </div>
                    <div className="form-group">
                      <label>Tap Density (g/cm³)</label>
                      <input type="number" step="0.01" min="0" value={tapDensityGcm3} onChange={(e) => setTapDensityGcm3(e.target.value)} placeholder="e.g. 1.15" />
                    </div>
                    <div className="form-group">
                      <label>Characterization Notes</label>
                      <input type="text" value={charNotes} onChange={(e) => setCharNotes(e.target.value)} placeholder="XRD / BET / SEM instrument notes" />
                    </div>

                    {!isPlannedOnly && (
                      <>
                        <div className="form-group">
                          <label>0.02C Capacity (mAh/g)</label>
                          <input type="number" step="0.1" value={cap002c} onChange={(e) => setCap002c(e.target.value)} placeholder="e.g. 158.0" />
                        </div>
                        <div className="form-group">
                          <label>0.05C Capacity (mAh/g)</label>
                          <input type="number" step="0.1" value={cap005c} onChange={(e) => setCap005c(e.target.value)} placeholder="e.g. 156.0" />
                        </div>
                        <div className="form-group">
                          <label>1C Capacity (mAh/g)</label>
                          <input type="number" step="0.1" value={cap1c} onChange={(e) => setCap1c(e.target.value)} placeholder="e.g. 136.5" />
                        </div>
                        <div className="form-group">
                          <label>2C Capacity (mAh/g)</label>
                          <input type="number" step="0.1" value={cap2c} onChange={(e) => setCap2c(e.target.value)} placeholder="e.g. 122.0" />
                        </div>
                        <div className="form-group">
                          <label>4C Capacity (mAh/g)</label>
                          <input type="number" step="0.1" value={cap4c} onChange={(e) => setCap4c(e.target.value)} placeholder="e.g. 105.0" />
                        </div>
                        <div className="form-group">
                          <label>5C Capacity (mAh/g)</label>
                          <input type="number" step="0.1" value={cap5c} onChange={(e) => setCap5c(e.target.value)} placeholder="True 5C measured capacity" />
                        </div>
                        <div className="form-group">
                          <label>Voltage Min (V)</label>
                          <input type="number" step="0.1" value={voltageMin} onChange={(e) => setVoltageMin(e.target.value)} placeholder="e.g. 2.5" />
                        </div>
                        <div className="form-group">
                          <label>Voltage Max (V)</label>
                          <input type="number" step="0.1" value={voltageMax} onChange={(e) => setVoltageMax(e.target.value)} placeholder="e.g. 4.3" />
                        </div>
                        <div className="form-group">
                          <label>Initial Coulombic Eff. (%)</label>
                          <input type="number" step="0.1" min="0" max="100" value={icePct} onChange={(e) => setIcePct(e.target.value)} placeholder="e.g. 91.5" />
                        </div>
                        <div className="form-group">
                          <label>55°C Retention (%)</label>
                          <input type="number" step="0.1" min="0" max="100" value={retention55c} onChange={(e) => setRetention55c(e.target.value)} placeholder="e.g. 88.0" />
                        </div>
                        <div className="form-group">
                          <label>-20°C Retention (%)</label>
                          <input type="number" step="0.1" min="0" max="100" value={retentionMinus20c} onChange={(e) => setRetentionMinus20c(e.target.value)} placeholder="e.g. 72.0" />
                        </div>
                        <div className="form-group span-3">
                          <label>Electrochemical Testing Notes</label>
                          <input type="text" value={elecNotes} onChange={(e) => setElecNotes(e.target.value)} placeholder="Electrolyte, active mass loading mg/cm², separator notes" />
                        </div>
                        <div className="form-group span-3" style={{ paddingTop: "4px" }}>
                          <label style={{ display: "flex", alignItems: "center", gap: "8px", cursor: "pointer", fontSize: "12.5px" }}>
                            <input
                              type="checkbox"
                              checked={verifiedForMl}
                              onChange={(e) => setVerifiedForMl(e.target.checked)}
                            />
                            <span>
                              <strong>Verify Measured Outcome &amp; Enroll in Continuous ML Training Pool</strong> (Researcher/Admin only — never checked for planned or simulated entries)
                            </span>
                          </label>
                        </div>
                      </>
                    )}
                  </div>
                )}
              </div>

              {/* Direct SEM/TEM Image & Characterization File Staging inside Save Form */}
              <div className="form-group span-3" style={{ border: "1px solid var(--border)", borderRadius: "8px", padding: "12px 14px" }}>
                <strong style={{ fontSize: "13px", color: "var(--text-main)", display: "block", marginBottom: "8px" }}>
                  Attach SEM / TEM Images &amp; Characterization Files (Uploaded on Save)
                </strong>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: "12px" }}>
                  {/* SEM / TEM / XRD Image Staging */}
                  <div style={{ background: "var(--bg-subtle)", padding: "10px 12px", borderRadius: "6px", border: "1px solid var(--border)" }}>
                    <label style={{ fontSize: "12px", fontWeight: 600 }}>SEM / TEM / XRD Image (.png, .jpg, .webp, .tif)</label>
                    <div style={{ display: "flex", gap: "6px", marginTop: "6px", marginBottom: "6px" }}>
                      <select value={stagedImageType} onChange={(e) => setStagedImageType(e.target.value)} style={{ flex: 1, fontSize: "12px", padding: "5px 8px" }}>
                        <option value="SEM Micrograph">SEM Micrograph</option>
                        <option value="TEM Analysis">TEM Analysis</option>
                        <option value="XRD Pattern">XRD Pattern</option>
                        <option value="Electrode Photo">Electrode Photo</option>
                        <option value="EIS Nyquist Plot">EIS Nyquist Plot</option>
                      </select>
                      <input
                        type="text"
                        value={stagedImageNotes}
                        onChange={(e) => setStagedImageNotes(e.target.value)}
                        placeholder="Mag / voltage note"
                        style={{ flex: 1, fontSize: "12px", padding: "5px 8px" }}
                      />
                    </div>
                    <input
                      type="file"
                      multiple
                      accept=".png,.jpg,.jpeg,.webp,.tiff,.tif"
                      onChange={(e) => {
                        const files = Array.from(e.target.files || []);
                        if (files.length > 0) {
                          setStagedImages((prev) => [
                            ...prev,
                            ...files.map((file) => ({ file, imageType: stagedImageType, notes: stagedImageNotes })),
                          ]);
                          e.target.value = "";
                        }
                      }}
                      style={{ fontSize: "12px", padding: "4px" }}
                    />
                    {stagedImages.length > 0 && (
                      <div style={{ marginTop: "6px", display: "flex", flexWrap: "wrap", gap: "6px" }}>
                        {stagedImages.map((item, i) => (
                          <span key={i} className="badge badge-purple" style={{ display: "inline-flex", alignItems: "center", gap: "4px", fontSize: "11px" }}>
                            📷 {item.file.name} ({item.imageType})
                            <button
                              type="button"
                              onClick={() => setStagedImages(stagedImages.filter((_, idx) => idx !== i))}
                              style={{ background: "none", border: "none", cursor: "pointer", color: "inherit", fontWeight: 700 }}
                            >
                              ✕
                            </button>
                          </span>
                        ))}
                      </div>
                    )}
                  </div>

                  {/* Characterization Data File Staging */}
                  <div style={{ background: "var(--bg-subtle)", padding: "10px 12px", borderRadius: "6px", border: "1px solid var(--border)" }}>
                    <label style={{ fontSize: "12px", fontWeight: 600 }}>Characterization File (.pdf, .csv, .txt, .xlsx, .json, .xy)</label>
                    <div style={{ display: "flex", gap: "6px", marginTop: "6px", marginBottom: "6px" }}>
                      <select value={stagedFileCategory} onChange={(e) => setStagedFileCategory(e.target.value)} style={{ flex: 1, fontSize: "12px", padding: "5px 8px" }}>
                        <option value="XRD Data / Report">XRD Data / Report</option>
                        <option value="BET Isotherm Data">BET Isotherm Data</option>
                        <option value="EIS / Cycling Log">EIS / Cycling Log</option>
                        <option value="Lab Notebook PDF">Lab Notebook PDF</option>
                      </select>
                      <input
                        type="text"
                        value={stagedFileNotes}
                        onChange={(e) => setStagedFileNotes(e.target.value)}
                        placeholder="File note"
                        style={{ flex: 1, fontSize: "12px", padding: "5px 8px" }}
                      />
                    </div>
                    <input
                      type="file"
                      multiple
                      accept=".pdf,.csv,.txt,.xlsx,.xls,.json,.xy,.dat,.png,.jpg,.jpeg"
                      onChange={(e) => {
                        const files = Array.from(e.target.files || []);
                        if (files.length > 0) {
                          setStagedFiles((prev) => [
                            ...prev,
                            ...files.map((file) => ({ file, fileCategory: stagedFileCategory, notes: stagedFileNotes })),
                          ]);
                          e.target.value = "";
                        }
                      }}
                      style={{ fontSize: "12px", padding: "4px" }}
                    />
                    {stagedFiles.length > 0 && (
                      <div style={{ marginTop: "6px", display: "flex", flexWrap: "wrap", gap: "6px" }}>
                        {stagedFiles.map((item, i) => (
                          <span key={i} className="badge badge-blue" style={{ display: "inline-flex", alignItems: "center", gap: "4px", fontSize: "11px" }}>
                            📄 {item.file.name} ({item.fileCategory})
                            <button
                              type="button"
                              onClick={() => setStagedFiles(stagedFiles.filter((_, idx) => idx !== i))}
                              style={{ background: "none", border: "none", cursor: "pointer", color: "inherit", fontWeight: 700 }}
                            >
                              ✕
                            </button>
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            </div>

            {formError && (
              <div
                style={{
                  background: "#fef2f2",
                  border: "1px solid #fca5a5",
                  color: "#b91c1c",
                  padding: "8px 14px",
                  borderRadius: "6px",
                  fontSize: "12px",
                  marginTop: 12,
                  fontWeight: 500,
                }}
              >
                {formError}
              </div>
            )}

            <div style={{ marginTop: 16, display: "flex", justifyContent: "flex-end", gap: 10 }}>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => {
                  setShowForm(false);
                  setEditingExperimentId(null);
                }}
                disabled={saving}
              >
                Cancel
              </button>
              <button type="submit" className="btn-primary" disabled={saving || !isM2Valid}>
                {saving
                  ? "Saving to Database..."
                  : editingExperimentId
                  ? "Update Experiment"
                  : "Save Experiment"}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Onboarding & Empty State when 0 experiments and form is closed */}
      {experiments.length === 0 && !showForm && (
        <div
          className="card"
          style={{
            padding: "32px 36px",
            background: "var(--bg-card)",
            borderRadius: "8px",
            border: "1px solid var(--border)",
            marginBottom: "20px",
          }}
        >
          <div style={{ maxWidth: "750px", marginBottom: "24px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "6px" }}>
              <span className="badge badge-purple">LABORATORY STAGING</span>
              <span style={{ fontSize: "12px", color: "var(--text-muted)" }}>Zero-Fabrication Data Protection</span>
            </div>
            <h2 style={{ fontSize: "20px", fontWeight: 700, color: "#ffffff", margin: "0 0 6px" }}>
              Connect In-Silico Cathode Models to Physical Battery Trials
            </h2>
            <p style={{ fontSize: "13px", color: "var(--text-secondary)", margin: 0, lineHeight: "1.5" }}>
              The Experiment Lab tracks synthesis protocols (calcination temperatures, heating durations, precursor salts) and coin-cell electrochemical testing. Your actual physical lab measurements are triangulated against 1,215 curated literature records and ML surrogate predictions to compute capacity residuals.
            </p>
          </div>

          {/* Planned vs Tested Distinction Guide */}
          <div className="grid-2col" style={{ gap: "14px", marginBottom: "24px" }}>
            <div style={{ background: "var(--bg-subtle)", padding: "16px 20px", borderRadius: "10px", border: "1px solid var(--border)" }}>
              <strong style={{ fontSize: "13px", color: "var(--primary)", display: "block", marginBottom: "4px" }}>
                1. Synthesis Planning (Pre-Lab Registration)
              </strong>
              <p style={{ margin: 0, fontSize: "12px", color: "var(--text-secondary)", lineHeight: "1.4" }}>
                Log target stoichiometry, precursor weights, and furnace profiles before synthesis. Registered with status <code>SYNTHESIS_PLANNED</code>; capacity and retention metrics remain strictly <code>Pending (--)</code> with no fabricated values.
              </p>
            </div>

            <div style={{ background: "var(--bg-subtle)", padding: "16px 20px", borderRadius: "10px", border: "1px solid var(--border)" }}>
              <strong style={{ fontSize: "13px", color: "var(--success)", display: "block", marginBottom: "4px" }}>
                2. Electrochemical Validation (Post-Cycling)
              </strong>
              <p style={{ margin: 0, fontSize: "12px", color: "var(--text-secondary)", lineHeight: "1.4" }}>
                Record physical coin-cell cycling data (0.1C discharge capacity, 100-cycle retention, XRD impurity phases) after testing. Automatically updates the Triple Comparison Matrix to reveal model residuals.
              </p>
            </div>
          </div>

          {/* Quick Start Buttons from Pre-Screened Candidates */}
          <div>
            <span style={{ fontSize: "11px", fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.5px", display: "block", marginBottom: "10px" }}>
              PLAN AN EXPERIMENTAL BATCH FROM PRE-SCREENED CANDIDATES:
            </span>
            <div style={{ display: "flex", gap: "10px", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  setShowForm(true);
                  setIsPlannedOnly(true);
                  setSampleId("HE-LMFP-EXP-01");
                  setMnFrac(0.65);
                  setFeFrac(0.26);
                  setDopants([
                    { symbol: "Mg", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Zn", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Nb", fraction: 0.01, oxidation_state: 5 },
                    { symbol: "Cu", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Zr", fraction: 0.02, oxidation_state: 4 },
                  ]);
                }}
              >
                ⚗ Plan 5-Dopant High-Entropy Batch (Mg/Zn/Nb/Cu/Zr) ➔
              </button>

              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => {
                  setShowForm(true);
                  setIsPlannedOnly(true);
                  setSampleId("RATE-LMFP-EXP-02");
                  setMnFrac(0.70);
                  setFeFrac(0.26);
                  setDopants([
                    { symbol: "Mg", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Ti", fraction: 0.02, oxidation_state: 4 },
                  ]);
                }}
              >
                ⚗ Plan High-Rate Batch (Dual Mg/Ti) ➔
              </button>

              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => {
                  setShowForm(true);
                  setIsPlannedOnly(true);
                  setSampleId("CUSTOM-LMFP-EXP-03");
                  setMnFrac(0.70);
                  setFeFrac(0.30);
                  setDopants([]);
                }}
              >
                + Custom Blank Synthesis Plan
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Main Content: Experiment List and Triple Comparison Matrix (Shown when experiments exist) */}
      {experiments.length > 0 && (
      <div className="grid-two-col">
        {/* Left: Logged Experiments */}
        <div className="card">
          <div className="card-header">
            <div>
              <h3>Logged Lab Batches</h3>
              <p className="card-subtitle">Select an experiment to trigger triple comparison</p>
            </div>
            <span className="badge badge-neutral">{experiments.length} Records</span>
          </div>

          {loading ? (
            <div className="loading-state">
              <div className="spinner" />
              <p>Loading experiments...</p>
            </div>
          ) : error ? (
            <div className="error-banner">{error}</div>
          ) : experiments.length === 0 ? (
            <div className="empty-state" style={{ padding: "30px 20px", textAlign: "center" }}>
              <p style={{ color: "var(--muted)", margin: "0 0 12px" }}>
                No laboratory experiments logged in the active database.
              </p>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => {
                  setShowForm(true);
                  setIsPlannedOnly(true);
                  setSampleId("HE-LMFP-EXP-01");
                  setMnFrac(0.65);
                  setFeFrac(0.26);
                  setDopants([
                    { symbol: "Mg", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Zn", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Nb", fraction: 0.01, oxidation_state: 5 },
                    { symbol: "Cu", fraction: 0.02, oxidation_state: 2 },
                    { symbol: "Zr", fraction: 0.02, oxidation_state: 4 },
                  ]);
                }}
              >
                + Plan High-Entropy Synthesis Trial
              </button>
            </div>
          ) : (
            <div className="experiment-list">
              {experiments.map((exp) => {
                const isPlanned = exp.status === "SYNTHESIS_PLANNED";
                const capVal = exp.electrochemical_data?.cap_0_1c ?? exp.electrochemical_data?.initial_discharge_cap;
                const retVal = exp.electrochemical_data?.capacity_retention_pct ?? exp.electrochemical_data?.retention_25c_pct;
                return (
                  <div
                    key={exp.experiment_id}
                    className={`experiment-list-item ${
                      selectedExp?.experiment_id === exp.experiment_id ? "active" : ""
                    }`}
                    onClick={() => handleSelectExperiment(exp)}
                  >
                    <div className="exp-item-header">
                      <div>
                        <strong>{exp.experiment_name ? `${exp.experiment_name} (${exp.sample_id})` : exp.sample_id}</strong>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                        <span className={`badge ${isPlanned ? "badge-amber" : "badge-green"}`}>
                          {isPlanned ? "Planned (Unperformed)" : exp.status || "Completed"}
                        </span>
                        <button
                          type="button"
                          onClick={(e) => openEditExperimentForm(exp, e)}
                          title="Edit experiment"
                          style={{
                            background: "rgba(37, 99, 235, 0.08)",
                            border: "1px solid rgba(37, 99, 235, 0.25)",
                            color: "var(--primary)",
                            cursor: "pointer",
                            fontSize: "11px",
                            padding: "2px 7px",
                            borderRadius: "4px",
                            fontWeight: 600,
                          }}
                        >
                          ✎ Edit
                        </button>
                        <button
                          type="button"
                          onClick={(e) => handleDeleteExperiment(exp.experiment_id, exp.sample_id, e)}
                          title="Delete experiment from database"
                          style={{
                            background: "rgba(239, 68, 68, 0.08)",
                            border: "1px solid rgba(239, 68, 68, 0.2)",
                            color: "var(--danger)",
                            cursor: "pointer",
                            fontSize: "11px",
                            padding: "2px 6px",
                            borderRadius: "4px",
                          }}
                        >
                          🗑
                        </button>
                      </div>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "4px" }}>
                      <code className="exp-item-formula" style={{ margin: 0 }}>{exp.generated_formula}</code>
                      <span style={{ fontSize: "10.5px", color: "var(--text-muted)", fontFamily: "JetBrains Mono, monospace" }}>
                        {exp.experiment_id}
                      </span>
                    </div>
                    <div className="exp-item-meta">
                      <span>Route: {exp.synthesis_route}</span>
                      <span>
                        0.1C:{" "}
                        <strong>
                          {capVal !== null && capVal !== undefined ? `${capVal} mAh/g` : "Pending"}
                        </strong>
                      </span>
                      <span>
                        Ret:{" "}
                        <strong>
                          {retVal !== null && retVal !== undefined ? `${retVal}%` : "Pending"}
                        </strong>
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Right: Triple Comparison Matrix */}
        <div className="card">
          <div className="card-header">
            <div>
              <h3>Triple Comparison Matrix</h3>
              <p className="card-subtitle">Target Design vs. Literature Master vs. Actual Lab Experiment</p>
            </div>
            <span className="badge badge-blue">Triangulation</span>
          </div>

          {loadingComp ? (
            <div className="loading-state">
              <div className="spinner" />
              <p>Computing residuals against 1,215 literature records...</p>
            </div>
          ) : comparisonData ? (
            <div className="comparison-content">
              {/* Formula & Sample info */}
              <div className="comparison-hero" style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "12px", flexWrap: "wrap" }}>
                <div>
                  <span className="metric-label">ACTIVE SAMPLE UNDER TEST</span>
                  <h4>
                    {selectedExp?.experiment_name
                      ? `${selectedExp.experiment_name} — ${comparisonData.sample_id}`
                      : comparisonData.sample_id}
                  </h4>
                  <code>{comparisonData.formula}</code>
                </div>
                {selectedExp && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => openEditExperimentForm(selectedExp)}
                    style={{ fontSize: "12px", borderRadius: "9999px" }}
                  >
                    ✎ Edit Experiment
                  </button>
                )}
              </div>

              {/* Observations & Detailed Lab Parameters Summary */}
              {selectedExp && (selectedExp.notes || selectedExp.synthesis_data?.observations || selectedExp.synthesis_data?.metal_precursors || selectedExp.characterization_data?.sem_morphology || selectedExp.characterization_data?.bet_surface_area_m2g != null) && (
                <div style={{ marginTop: 14, padding: "12px 14px", borderRadius: "8px", background: "var(--bg-subtle)", border: "1px solid var(--border)", fontSize: "12.5px" }}>
                  {(selectedExp.notes || selectedExp.synthesis_data?.observations) && (
                    <div style={{ marginBottom: "8px" }}>
                      <strong style={{ color: "var(--text-main)", display: "block", marginBottom: "2px" }}>
                        Experimental Observations &amp; Notes:
                      </strong>
                      <div style={{ color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>
                        {selectedExp.notes || selectedExp.synthesis_data?.observations}
                      </div>
                    </div>
                  )}
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", color: "var(--text-muted)", fontSize: "11.5px" }}>
                    {selectedExp.synthesis_data?.calcination_temp_c != null && (
                      <span>Calcination: <strong>{selectedExp.synthesis_data.calcination_temp_c}°C / {selectedExp.synthesis_data.calcination_duration_h ?? "—"}h</strong></span>
                    )}
                    {selectedExp.synthesis_data?.metal_precursors && (
                      <span>Precursors: <strong>{selectedExp.synthesis_data.metal_precursors}</strong></span>
                    )}
                    {selectedExp.synthesis_data?.reaction_ph != null && (
                      <span>pH: <strong>{selectedExp.synthesis_data.reaction_ph}</strong></span>
                    )}
                    {selectedExp.characterization_data?.xrd_phase_purity_pct != null && (
                      <span>XRD Purity: <strong>{selectedExp.characterization_data.xrd_phase_purity_pct}%</strong></span>
                    )}
                    {selectedExp.characterization_data?.sem_morphology && (
                      <span>Morphology: <strong>{selectedExp.characterization_data.sem_morphology}</strong></span>
                    )}
                    {selectedExp.characterization_data?.particle_size_nm != null && (
                      <span>Particle Size: <strong>{selectedExp.characterization_data.particle_size_nm} nm</strong></span>
                    )}
                    {selectedExp.characterization_data?.bet_surface_area_m2g != null && (
                      <span>BET: <strong>{selectedExp.characterization_data.bet_surface_area_m2g} m²/g</strong></span>
                    )}
                    {selectedExp.electrochemical_data?.cap_1c != null && (
                      <span>1C Cap: <strong>{selectedExp.electrochemical_data.cap_1c} mAh/g</strong></span>
                    )}
                    {selectedExp.electrochemical_data?.cap_5c != null && (
                      <span>5C Cap: <strong>{selectedExp.electrochemical_data.cap_5c} mAh/g</strong></span>
                    )}
                    {selectedExp.electrochemical_data?.initial_coulombic_efficiency != null && (
                      <span>ICE: <strong>{selectedExp.electrochemical_data.initial_coulombic_efficiency}%</strong></span>
                    )}
                  </div>
                </div>
              )}

              {/* Comparison Grid */}
              <div className="matrix-grid">
                <div className="matrix-col target-col">
                  <div className="matrix-col-header">
                    <span className="badge badge-purple">Target Design</span>
                    <h4>Theoretical / In Silico</h4>
                  </div>
                  <div className="matrix-stat">
                    <span>Theoretical Metric</span>
                    <strong>{comparisonData.target_design.theoretical_capacity.toFixed(1)} mAh/g</strong>
                  </div>
                  {comparisonData.target_design.ml_predicted_capacity_0_1c !== null &&
                    comparisonData.target_design.ml_predicted_capacity_0_1c !== undefined && (
                      <div className="matrix-stat">
                        <span>ML Predicted (0.1C)</span>
                        <strong>{comparisonData.target_design.ml_predicted_capacity_0_1c.toFixed(1)} mAh/g</strong>
                      </div>
                    )}
                  {comparisonData.target_design.ml_predicted_retention !== null &&
                    comparisonData.target_design.ml_predicted_retention !== undefined && (
                      <div className="matrix-stat">
                        <span>ML Predicted Ret</span>
                        <strong>{comparisonData.target_design.ml_predicted_retention.toFixed(1)}%</strong>
                      </div>
                    )}
                  <div className="matrix-stat">
                    <span>Target Retention</span>
                    <strong>{comparisonData.target_design.target_retention.toFixed(1)}%</strong>
                  </div>
                </div>

                <div className="matrix-col lit-col">
                  <div className="matrix-col-header">
                    <span className="badge badge-blue">Literature Master</span>
                    <h4>Corpus Baseline (N={comparisonData.literature_baseline.sample_count})</h4>
                  </div>
                  <div className="matrix-stat">
                    <span>Avg Discharge Cap</span>
                    <strong>{comparisonData.literature_baseline.avg_discharge_cap.toFixed(1)} mAh/g</strong>
                  </div>
                  <div className="matrix-stat">
                    <span>Avg Retention</span>
                    <strong>{comparisonData.literature_baseline.avg_retention.toFixed(1)}%</strong>
                  </div>
                  <div className="matrix-stat">
                    <span>Reference Scope</span>
                    <strong>Similar Mn/Fe ratio</strong>
                  </div>
                </div>

                {(() => {
                  const isPerformed =
                    comparisonData.actual_experiment?.is_performed &&
                    comparisonData.status !== "SYNTHESIS_PLANNED";
                  const measCap = comparisonData.actual_experiment?.measured_discharge_cap;
                  const measRet = comparisonData.actual_experiment?.measured_retention;
                  const phases = comparisonData.actual_experiment?.impurity_phases;

                  return (
                    <div className="matrix-col lab-col">
                      <div className="matrix-col-header">
                        <span className={`badge ${isPerformed ? "badge-green" : "badge-amber"}`}>
                          {isPerformed ? "Lab Experiment" : "Proposed / Pending"}
                        </span>
                        <h4>{isPerformed ? "Actual Measured" : "Pending Physical Synthesis"}</h4>
                      </div>
                      <div className="matrix-stat">
                        <span>Measured Capacity</span>
                        {measCap !== null && measCap !== undefined ? (
                          <strong>{measCap.toFixed(1)} mAh/g</strong>
                        ) : (
                          <span className="text-muted">Pending Physical Synthesis</span>
                        )}
                      </div>
                      <div className="matrix-stat">
                        <span>Measured Retention</span>
                        {measRet !== null && measRet !== undefined ? (
                          <strong>{measRet.toFixed(1)}%</strong>
                        ) : (
                          <span className="text-muted">Pending Battery Cycling</span>
                        )}
                      </div>
                      <div className="matrix-stat">
                        <span>XRD Phases</span>
                        {phases ? (
                          <strong>{phases}</strong>
                        ) : (
                          <span className="text-muted">Awaiting Characterization</span>
                        )}
                      </div>
                    </div>
                  );
                })()}
              </div>

              {/* Residuals Summary */}
              {(() => {
                const capDelta = comparisonData.residuals?.capacity_vs_lit_delta;
                const retDelta = comparisonData.residuals?.retention_vs_lit_delta;

                if (capDelta !== null && capDelta !== undefined && retDelta !== null && retDelta !== undefined) {
                  return (
                    <div className="residuals-box" style={{ marginTop: 18 }}>
                      <span className="metric-label">RESIDUAL ANALYSIS (MEASURED VS. LITERATURE BASELINE)</span>
                      <div className="residual-item">
                        <span>Capacity Residual:</span>
                        <strong className={capDelta >= 0 ? "text-success" : "text-danger"}>
                          {capDelta >= 0 ? "+" : ""}
                          {capDelta.toFixed(1)} mAh/g
                        </strong>
                      </div>
                      <div className="residual-item">
                        <span>Retention Residual:</span>
                        <strong className={retDelta >= 0 ? "text-success" : "text-danger"}>
                          {retDelta >= 0 ? "+" : ""}
                          {retDelta.toFixed(1)}%
                        </strong>
                      </div>
                    </div>
                  );
                }

                return (
                  <div className="residuals-box" style={{ marginTop: 18 }}>
                    <span className="metric-label">RESIDUAL ANALYSIS</span>
                    <div className="notice-box" style={{ marginTop: 8 }}>
                      <p style={{ margin: 0 }}>
                        <strong>Residuals Pending:</strong> Physical experimental measurements have not yet been recorded for this experiment batch (status: <code>{comparisonData.status || "SYNTHESIS_PLANNED"}</code>). Residual analysis will be calculated upon entry of actual experimental battery cycling data.
                      </p>
                    </div>
                  </div>
                );
              })()}

              {/* Characterization Gallery (XRD / SEM / TEM) & Data Files */}
              <div style={{ marginTop: 24, paddingTop: 18, borderTop: "1px solid var(--border)" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14, flexWrap: "wrap", gap: "8px" }}>
                  <div>
                    <span className="metric-label">CHARACTERIZATION MICROGRAPHS &amp; FILES</span>
                    <h4 style={{ margin: "2px 0 0", fontSize: "15px", color: "var(--text-main)" }}>
                      Physical Evidence ({selectedExp?.characterization_images?.length || 0} images · {selectedExp?.characterization_files?.length || 0} files)
                    </h4>
                  </div>
                  <div style={{ display: "flex", gap: "8px" }}>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        setAttachMode("image");
                        setAttachFile(null);
                        setShowAttachModal(true);
                      }}
                      style={{ fontSize: "12.5px", borderRadius: "9999px" }}
                    >
                      + Attach Micrograph / XRD
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        setAttachMode("file");
                        setAttachFile(null);
                        setShowAttachModal(true);
                      }}
                      style={{ fontSize: "12.5px", borderRadius: "9999px" }}
                    >
                      + Attach Data File
                    </button>
                  </div>
                </div>

                {(!selectedExp?.characterization_images || selectedExp.characterization_images.length === 0) ? (
                  <div
                    style={{
                      padding: "18px 20px",
                      background: "var(--bg-subtle)",
                      borderRadius: "8px",
                      border: "1px dashed var(--border)",
                      textAlign: "center",
                      color: "var(--text-muted)",
                      fontSize: "13px",
                    }}
                  >
                    No characterization images attached yet. Attach SEM/TEM micrographs or XRD diffraction patterns to verify particle morphology and phase purity.
                  </div>
                ) : (
                  <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: 12 }}>
                    {selectedExp.characterization_images.map((img, idx) => (
                      <div
                        key={img.url || idx}
                        className="card"
                        style={{
                          padding: "8px",
                          borderRadius: "8px",
                          border: "1px solid var(--border)",
                          overflow: "hidden",
                          position: "relative",
                        }}
                      >
                        <div
                          style={{
                            height: "120px",
                            borderRadius: "6px",
                            overflow: "hidden",
                            background: "#0f172a",
                            cursor: "pointer",
                            marginBottom: "8px",
                          }}
                          onClick={() => setEnlargedImage(img.url)}
                          title="Click to enlarge"
                        >
                          <AuthenticatedImage
                            src={img.url}
                            alt={img.original_filename || "Micrograph"}
                            style={{ width: "100%", height: "100%", objectFit: "cover" }}
                          />
                        </div>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                          <span
                            className="badge badge-purple"
                            style={{ fontSize: "10.5px", padding: "1px 6px" }}
                          >
                            {img.image_type || "Micrograph"}
                          </span>
                          <button
                            type="button"
                            onClick={(e) => handleDeleteExpImage(img.url, e)}
                            title="Remove image"
                            style={{
                              background: "none",
                              border: "none",
                              color: "#ef4444",
                              cursor: "pointer",
                              fontSize: "12px",
                              padding: "2px",
                            }}
                          >
                            ✕
                          </button>
                        </div>
                        <div
                          style={{
                            fontSize: "11px",
                            color: "var(--text-muted)",
                            marginTop: "4px",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                          title={img.original_filename}
                        >
                          {img.original_filename}
                        </div>
                        {img.notes && (
                          <div style={{ fontSize: "11px", color: "var(--text-secondary)", marginTop: "2px" }}>
                            {img.notes}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {selectedExp?.characterization_files && selectedExp.characterization_files.length > 0 && (
                  <div style={{ marginTop: "14px" }}>
                    <span className="metric-label" style={{ display: "block", marginBottom: "8px" }}>
                      ATTACHED CHARACTERIZATION DATA FILES ({selectedExp.characterization_files.length})
                    </span>
                    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                      {selectedExp.characterization_files.map((cf, idx) => (
                        <div
                          key={cf.url || idx}
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            padding: "8px 12px",
                            borderRadius: "6px",
                            background: "var(--bg-subtle)",
                            border: "1px solid var(--border)",
                            fontSize: "12.5px",
                          }}
                        >
                          <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
                            <span className="badge badge-blue" style={{ fontSize: "10.5px" }}>
                              {cf.file_category || "Data File"}
                            </span>
                            <button
                              type="button"
                              onClick={async () => {
                                try {
                                  await downloadAuthenticatedFile(cf.url, cf.original_filename);
                                } catch (err: any) {
                                  alert(err?.message || "Failed to download file.");
                                }
                              }}
                              style={{
                                background: "none",
                                border: "none",
                                padding: 0,
                                cursor: "pointer",
                                color: "var(--primary)",
                                fontWeight: 600,
                                textAlign: "left",
                                overflow: "hidden",
                                textOverflow: "ellipsis",
                                whiteSpace: "nowrap",
                              }}
                              title={`Download ${cf.original_filename}`}
                            >
                              📄 {cf.original_filename}
                            </button>
                            {cf.modality && (
                              <span className="badge" style={{ fontSize: "10px", background: "#eef2ff", color: "#3730a3" }}>
                                {cf.modality}
                              </span>
                            )}
                            {cf.notes && (
                              <span style={{ color: "var(--text-muted)", fontSize: "11.5px" }}>— {cf.notes}</span>
                            )}
                            {(cf as any).summary_text && (
                              <span style={{ color: "#0369a1", fontSize: "11px" }} title={(cf as any).summary_text}>
                                · {(cf as any).summary_text.slice(0, 90)}{(cf as any).summary_text.length > 90 ? "…" : ""}
                              </span>
                            )}
                          </div>
                          <button
                            type="button"
                            onClick={(e) => handleDeleteExpFile(cf.url, e)}
                            title="Remove file"
                            style={{ background: "none", border: "none", color: "#ef4444", cursor: "pointer", fontSize: "12px", padding: "2px 6px" }}
                          >
                            ✕
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="empty-state">
              <p>Select an experiment to inspect the triple comparison matrix.</p>
            </div>
          )}
        </div>
      </div>
      )}

      {/* Attach Micrograph Modal */}
      {showAttachModal && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            backgroundColor: "rgba(0, 0, 0, 0.6)",
            zIndex: 9999,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: "20px",
          }}
          onClick={() => setShowAttachModal(false)}
        >
          <div
            className="card"
            style={{
              maxWidth: "460px",
              width: "100%",
              padding: "24px",
              borderRadius: "12px",
              backgroundColor: "#ffffff",
              boxShadow: "0 20px 40px rgba(0,0,0,0.2)",
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "16px" }}>
              <h3 style={{ margin: 0, fontSize: "18px", color: "#0f172a" }}>
                {attachMode === "image" ? "Attach Characterization Image" : "Attach Characterization Data File"}
              </h3>
              <button
                type="button"
                onClick={() => setShowAttachModal(false)}
                style={{ background: "none", border: "none", fontSize: "18px", cursor: "pointer", color: "var(--text-muted)" }}
              >
                ✕
              </button>
            </div>

            <form onSubmit={handleUploadImageToExperiment}>
              <div className="form-group" style={{ marginBottom: "14px" }}>
                <label style={{ fontSize: "13px", fontWeight: 600, color: "#0f172a" }}>
                  {attachMode === "image" ? "Select Image File (Max 25MB)" : "Select Characterization File (.pdf, .csv, .txt, .xlsx, .json, .xy)"}
                </label>
                <input
                  type="file"
                  required
                  accept={attachMode === "image" ? ".png,.jpg,.jpeg,.webp,.tiff,.tif" : ".pdf,.csv,.txt,.xlsx,.xls,.json,.xy,.dat,.png,.jpg,.jpeg"}
                  onChange={(e) => setAttachFile(e.target.files?.[0] || null)}
                  style={{ width: "100%", padding: "8px", fontSize: "13px" }}
                />
              </div>

              <div className="form-group" style={{ marginBottom: "14px" }}>
                <label style={{ fontSize: "13px", fontWeight: 600, color: "#0f172a" }}>
                  {attachMode === "image" ? "Image Category" : "File Category"}
                </label>
                {attachMode === "image" ? (
                  <select
                    value={attachType}
                    onChange={(e) => setAttachType(e.target.value)}
                    style={{ width: "100%", padding: "8px", fontSize: "13px", borderRadius: "6px", border: "1px solid var(--border)" }}
                  >
                    <option value="SEM Micrograph">SEM Micrograph (Particle Morphology)</option>
                    <option value="XRD Pattern">XRD Pattern (Phase Purity)</option>
                    <option value="TEM Analysis">TEM Analysis (Atomic Resolution / Lattice Fringes)</option>
                    <option value="Electrode Photo">Electrode / Calendered Foil Photo</option>
                    <option value="EIS Nyquist Plot">EIS Nyquist Plot</option>
                  </select>
                ) : (
                  <select
                    value={attachFileCategory}
                    onChange={(e) => setAttachFileCategory(e.target.value)}
                    style={{ width: "100%", padding: "8px", fontSize: "13px", borderRadius: "6px", border: "1px solid var(--border)" }}
                  >
                    <option value="XRD Data / Report">XRD Data / Report</option>
                    <option value="BET Isotherm Data">BET Isotherm Data</option>
                    <option value="EIS / Cycling Log">EIS / Cycling Log</option>
                    <option value="Lab Notebook PDF">Lab Notebook PDF</option>
                  </select>
                )}
              </div>

              <div className="form-group" style={{ marginBottom: "18px" }}>
                <label style={{ fontSize: "13px", fontWeight: 600, color: "#0f172a" }}>Notes / Instrument Conditions</label>
                <input
                  type="text"
                  placeholder="e.g. 5kV accelerating voltage, 20k magnification, spherical morphology"
                  value={attachNotes}
                  onChange={(e) => setAttachNotes(e.target.value)}
                  style={{ width: "100%", padding: "8px", fontSize: "13px", borderRadius: "6px", border: "1px solid var(--border)" }}
                />
              </div>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setShowAttachModal(false)}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={!attachFile || uploadingImage}
                >
                  {uploadingImage ? "Uploading..." : "Upload & Attach"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Enlarged Image Modal */}
      {enlargedImage && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            backgroundColor: "rgba(0, 0, 0, 0.8)",
            zIndex: 10000,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: "24px",
          }}
          onClick={() => setEnlargedImage(null)}
        >
          <div
            style={{
              position: "relative",
              maxWidth: "90vw",
              maxHeight: "90vh",
              backgroundColor: "#ffffff",
              borderRadius: "12px",
              padding: "16px",
              boxShadow: "0 25px 60px rgba(0,0,0,0.5)",
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              onClick={() => setEnlargedImage(null)}
              style={{
                position: "absolute",
                top: "-12px",
                right: "-12px",
                width: "32px",
                height: "32px",
                borderRadius: "50%",
                backgroundColor: "#0f172a",
                color: "#ffffff",
                fontSize: "16px",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                cursor: "pointer",
                border: "2px solid #ffffff",
              }}
            >
              ✕
            </button>
            <AuthenticatedImage
              src={enlargedImage}
              alt="Enlarged characterization micrograph"
              style={{ maxWidth: "85vw", maxHeight: "80vh", objectFit: "contain", borderRadius: "8px", display: "block" }}
            />
          </div>
        </div>
      )}
    </div>
  );
};

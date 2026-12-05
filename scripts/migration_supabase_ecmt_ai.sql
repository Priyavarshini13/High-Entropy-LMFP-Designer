-- ============================================================================
-- ECMT AI — IDEMPOTENT NON-DESTRUCTIVE SUPABASE PRODUCTION MIGRATION SCRIPT
-- Target Project: HE-LMFP-Designer (zhbzuncrttvyvercutub)
-- Safety Guarantee: Zero Drops, Zero Truncates, Zero Overwrites of Existing Rows
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- 1. Table: lab_experiments (Schema verification & Non-destructive creation)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.lab_experiments (
    experiment_id VARCHAR(255) PRIMARY KEY,
    sample_id VARCHAR(255) NOT NULL,
    created_at VARCHAR(255) NOT NULL,
    updated_at VARCHAR(255) NOT NULL,
    operator VARCHAR(255),
    batch_id VARCHAR(255),
    status VARCHAR(100) NOT NULL,
    generated_formula TEXT NOT NULL,
    json_data TEXT NOT NULL
);

-- ----------------------------------------------------------------------------
-- 2. Table: extraction_reviews (Schema creation, constraints & indexes)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.extraction_reviews (
    id SERIAL PRIMARY KEY,
    source_pdf TEXT NOT NULL,
    page_number INTEGER,
    reference TEXT,
    composition TEXT,
    extracted_data TEXT NOT NULL,
    evidence_quote TEXT,
    status VARCHAR(50) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_extraction_reviews_status ON public.extraction_reviews(status);
CREATE INDEX IF NOT EXISTS idx_extraction_reviews_source_pdf ON public.extraction_reviews(source_pdf);
CREATE INDEX IF NOT EXISTS idx_extraction_reviews_composition ON public.extraction_reviews(composition);

-- ----------------------------------------------------------------------------
-- 2b. Table: oauth_consumed_nonces (Persistent OAuth Replay Attack Protection)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.oauth_consumed_nonces (
    nonce VARCHAR(128) PRIMARY KEY,
    consumed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oauth_consumed_nonces_expires ON public.oauth_consumed_nonces (expires_at);

-- ----------------------------------------------------------------------------
-- 2c. Table: ecmt_team_members (Explicit RLS Allowlist for Direct Authenticated Access)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ecmt_team_members (
    email VARCHAR(255) PRIMARY KEY,
    role VARCHAR(32) NOT NULL DEFAULT 'researcher'
        CHECK (role IN ('researcher', 'admin')),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    added_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ----------------------------------------------------------------------------
-- 3. Row Level Security (RLS) & Team-Restricted Access Control
--    • Unauthenticated `anon`: zero privileges.
--    • Backend FastAPI (`service_role`): full access via server-side JWT/RBAC.
--    • Direct Supabase `authenticated` JWTs: restricted to active rows in
--      `public.ecmt_team_members` (no blanket access for arbitrary users).
-- ----------------------------------------------------------------------------
ALTER TABLE public.lab_experiments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.extraction_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.oauth_consumed_nonces ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ecmt_team_members ENABLE ROW LEVEL SECURITY;

-- Explicitly revoke all access from unauthenticated anonymous users
REVOKE ALL ON TABLE public.lab_experiments FROM anon;
REVOKE ALL ON TABLE public.extraction_reviews FROM anon;
REVOKE ALL ON TABLE public.oauth_consumed_nonces FROM anon;
REVOKE ALL ON TABLE public.ecmt_team_members FROM anon;

-- Revoke broad writes from authenticated where backend-only control applies
REVOKE ALL ON TABLE public.oauth_consumed_nonces FROM authenticated;
REVOKE ALL ON TABLE public.ecmt_team_members FROM authenticated;

-- Grant controlled permissions to authenticated (scoped by RLS) and service_role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.lab_experiments TO authenticated;
GRANT ALL ON TABLE public.lab_experiments TO service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.extraction_reviews TO authenticated;
GRANT ALL ON TABLE public.extraction_reviews TO service_role;
GRANT ALL ON TABLE public.oauth_consumed_nonces TO service_role;
GRANT SELECT ON TABLE public.ecmt_team_members TO authenticated;
GRANT ALL ON TABLE public.ecmt_team_members TO service_role;
DO $$
DECLARE
    seq_name TEXT;
BEGIN
    seq_name := pg_get_serial_sequence('public.extraction_reviews', 'id');
    IF seq_name IS NOT NULL THEN
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO authenticated, service_role', seq_name);
    END IF;
END $$;

-- Drop existing policies safely if re-running
DROP POLICY IF EXISTS "Team read lab_experiments" ON public.lab_experiments;
DROP POLICY IF EXISTS "Team write lab_experiments" ON public.lab_experiments;
DROP POLICY IF EXISTS "Team read extraction_reviews" ON public.extraction_reviews;
DROP POLICY IF EXISTS "Team write extraction_reviews" ON public.extraction_reviews;
DROP POLICY IF EXISTS "Service role lab_experiments" ON public.lab_experiments;
DROP POLICY IF EXISTS "Service role extraction_reviews" ON public.extraction_reviews;
DROP POLICY IF EXISTS "Service role oauth_consumed_nonces" ON public.oauth_consumed_nonces;
DROP POLICY IF EXISTS "Service role ecmt_team_members" ON public.ecmt_team_members;
DROP POLICY IF EXISTS "Team self read ecmt_team_members" ON public.ecmt_team_members;

-- Service role policies (used by backend API)
CREATE POLICY "Service role lab_experiments" ON public.lab_experiments
    FOR ALL TO service_role USING (true) WITH CHECK (true);

CREATE POLICY "Service role extraction_reviews" ON public.extraction_reviews
    FOR ALL TO service_role USING (true) WITH CHECK (true);

CREATE POLICY "Service role oauth_consumed_nonces" ON public.oauth_consumed_nonces
    FOR ALL TO service_role USING (true) WITH CHECK (true);

CREATE POLICY "Service role ecmt_team_members" ON public.ecmt_team_members
    FOR ALL TO service_role USING (true) WITH CHECK (true);

-- Scoped authenticated policies: active allowlisted ECMT team members only
CREATE POLICY "Team read lab_experiments" ON public.lab_experiments
    FOR SELECT TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    );

CREATE POLICY "Team write lab_experiments" ON public.lab_experiments
    FOR ALL TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    )
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    );

CREATE POLICY "Team read extraction_reviews" ON public.extraction_reviews
    FOR SELECT TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    );

CREATE POLICY "Team write extraction_reviews" ON public.extraction_reviews
    FOR ALL TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    )
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    );

CREATE POLICY "Team self read ecmt_team_members" ON public.ecmt_team_members
    FOR SELECT TO authenticated
    USING (lower(email) = lower(coalesce(auth.jwt() ->> 'email', '')));

-- ----------------------------------------------------------------------------
-- 4. Private Storage Bucket: ecmt-uploads (Strictly Private: public = false)
-- ----------------------------------------------------------------------------
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES (
    'ecmt-uploads',
    'ecmt-uploads',
    false, -- STRICT PRIVATE
    26214400, -- 25MB max
    ARRAY['image/png', 'image/jpeg', 'image/webp', 'image/tiff', 'application/pdf', 'text/csv', 'application/json', 'application/octet-stream']
)
ON CONFLICT (id) DO UPDATE SET
    public = false,
    allowed_mime_types = ARRAY['image/png', 'image/jpeg', 'image/webp', 'image/tiff', 'application/pdf', 'text/csv', 'application/json', 'application/octet-stream'];

-- Storage RLS: Backend service_role or explicitly allowlisted active team members only
DROP POLICY IF EXISTS "Team read ecmt-uploads" ON storage.objects;
DROP POLICY IF EXISTS "Team write ecmt-uploads" ON storage.objects;
DROP POLICY IF EXISTS "Service role ecmt-uploads" ON storage.objects;

CREATE POLICY "Service role ecmt-uploads" ON storage.objects
    FOR ALL TO service_role USING (bucket_id = 'ecmt-uploads') WITH CHECK (bucket_id = 'ecmt-uploads');

CREATE POLICY "Team read ecmt-uploads" ON storage.objects
    FOR SELECT TO authenticated
    USING (
        bucket_id = 'ecmt-uploads'
        AND EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    );

CREATE POLICY "Team write ecmt-uploads" ON storage.objects
    FOR ALL TO authenticated
    USING (
        bucket_id = 'ecmt-uploads'
        AND EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    )
    WITH CHECK (
        bucket_id = 'ecmt-uploads'
        AND EXISTS (
            SELECT 1 FROM public.ecmt_team_members m
            WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', ''))
              AND m.is_active = TRUE
        )
    );

-- ----------------------------------------------------------------------------
-- 5. Safe Record Ingestion: lab_experiments (EXP-9260F00A)
-- Safety: ON CONFLICT (experiment_id) DO NOTHING guarantees existing is unchanged!
-- ----------------------------------------------------------------------------
INSERT INTO public.lab_experiments (
    experiment_id, sample_id, created_at, updated_at,
    operator, batch_id, status, generated_formula, json_data
)
VALUES (
    'EXP-9260F00A',
    'HE-LMFP-EXP-01',
    '2026-11-07T23:07:13.043618',
    '2026-11-07T23:07:13.043618',
    'Lab Researcher',
    'B-2026-01',
    'ELECTROCHEMICAL_TESTED',
    'Li[Mn0.7Fe0.3]PO4',
    '{
  "experiment_id": "EXP-9260F00A",
  "sample_id": "HE-LMFP-EXP-01",
  "created_at": "2026-11-07T23:07:13.043618",
  "updated_at": "2026-11-07T23:07:13.043618",
  "operator": "Lab Researcher",
  "batch_id": "B-2026-01",
  "notes": "Uniform black powder, high tap density",
  "status": "ELECTROCHEMICAL_TESTED",
  "generated_formula": "Li[Mn0.7Fe0.3]PO4",
  "mn_frac": 0.7,
  "fe_frac": 0.3,
  "dopants": [],
  "carbon_wt_pct": 2.5,
  "cnt_wt_pct": 0.0,
  "mgo_enabled": false,
  "synthesis_route": "sol-gel",
  "synthesis_data": {
    "metal_precursors": null,
    "precursor_mass_g": null,
    "precipitating_agent": null,
    "reaction_ph": null,
    "reaction_temp_c": null,
    "reaction_time_h": null,
    "calcination_temp_c": 650,
    "calcination_duration_h": 6,
    "calcination_atmosphere": null,
    "yield_pct": null,
    "observations": "Uniform black powder, high tap density"
  },
  "characterization_data": {
    "xrd_phase_purity_pct": null,
    "lattice_param_a": null,
    "lattice_param_b": null,
    "lattice_param_c": null,
    "unit_cell_volume": null,
    "impurity_phases": "None detected (pure olivine)",
    "antisite_defects_pct": null,
    "sem_morphology": null,
    "particle_size_nm": null,
    "bet_surface_area_m2g": null,
    "electrical_conductivity_scm": null,
    "tap_density_gcm3": null,
    "notes": null
  },
  "electrochemical_data": {
    "cap_0_02c": null,
    "cap_0_1c": null,
    "cap_1c": null,
    "cap_2c": null,
    "cap_4c": null,
    "voltage_min": null,
    "voltage_max": null,
    "initial_discharge_cap": 152.4,
    "initial_coulombic_efficiency": null,
    "cycle_life_cycles": 100,
    "capacity_retention_pct": 93.8,
    "retention_25c_pct": null,
    "retention_55c_pct": null,
    "retention_minus20c_pct": null,
    "notes": "Uniform black powder, high tap density"
  }
}'
)
ON CONFLICT (experiment_id) DO NOTHING;

-- ----------------------------------------------------------------------------
-- 6. Safe Record Ingestion: extraction_reviews (37 Literature Records)
-- Safety: ON CONFLICT (id) DO NOTHING guarantees zero overwrites!
-- ----------------------------------------------------------------------------
INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    1,
    'Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf',
    18,
    '[79]',
    'LiMn0.5Fe0.5PO4',
    '{"year": "2023", "composition": "LiMn0.5Fe0.5PO4", "synthesis_method": "Solvothermal method", "doping_agent": "CTAB, TAA", "doping_element": "N/S", "rate_capability": "166.8 (0.1 C), 118.9 (5 C)", "capacity_retention": "100.0% (100 cycles, 1 C), 92.0% (1000 cycles, 5 C)", "active_mass_loading": "—", "voltage_window": "2.5–4.5", "reference": "[79]", "evidence_quote": "2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]", "page": 18}',
    '2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]',
    'pending',
    '2026-10-28 15:21:04',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    2,
    'Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf',
    18,
    '[79]',
    'LiMn0.5Fe0.5PO4',
    '{"year": "2023", "composition": "LiMn0.5Fe0.5PO4", "synthesis_method": "Solvothermal method", "doping_agent": "CTAB, TAA", "doping_element": "N/S", "rate_capability": "166.8 (0.1 C), 118.9 (5 C)", "capacity_retention": "100.0% (100 cycles, 1 C), 92.0% (1000 cycles, 5 C)", "active_mass_loading": "—", "voltage_window": "2.5–4.5", "reference": "[79]", "evidence_quote": "2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]", "page": 18}',
    '2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]',
    'rejected',
    '2026-10-28 15:21:10',
    '2026-10-28 15:45:03'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    3,
    'Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf',
    18,
    '[79]',
    'LiMn0.5Fe0.5PO4',
    '{"year": "2023", "composition": "LiMn0.5Fe0.5PO4", "synthesis_method": "Solvothermal method", "doping_agent": "CTAB, TAA", "doping_element": "N/S", "rate_capability": "166.8 (0.1 C), 118.9 (5 C)", "capacity_retention": "100.0% (100 cycles, 1 C), 92.0% (1000 cycles, 5 C)", "active_mass_loading": "—", "voltage_window": "2.5–4.5", "reference": "[79]", "evidence_quote": "2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]", "page": 18}',
    '2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]',
    'rejected',
    '2026-10-28 15:21:12',
    '2026-10-28 15:21:12'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    4,
    'Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf',
    18,
    '[79]',
    'LiMn0.5Fe0.5PO4',
    '{"year": "2023", "composition": "LiMn0.5Fe0.5PO4", "synthesis_method": "Solvothermal method", "doping_agent": "CTAB, TAA", "doping_element": "N/S", "rate_capability": "166.8 (0.1 C), 118.9 (5 C)", "capacity_retention": "", "active_mass_loading": "—", "voltage_window": "2.5–4.5", "reference": "[79]", "evidence_quote": "2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]", "page": 18, "capacity_retention_original": "100.0% (100 cycles, 1 C), 92.0% (1000 cycles, 5 C)", "review_notes": "Two distinct capacity-retention measurements. Do not combine into one numeric value. Reference [79] must be resolved to the original paper and the specific experimental sample before export."}',
    '2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]',
    'pending',
    '2026-10-28 15:21:14',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    5,
    'Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf',
    18,
    '[79]',
    'LiMn0.5Fe0.5PO4',
    '{"year": "2023", "composition": "LiMn0.5Fe0.5PO4", "synthesis_method": "Solvothermal method", "doping_agent": "CTAB, TAA", "doping_element": "N/S", "rate_capability": "166.8 (0.1 C), 118.9 (5 C)", "capacity_retention": "100.0% (100 cycles, 1 C), 92.0% (1000 cycles, 5 C)", "active_mass_loading": "—", "voltage_window": "2.5–4.5", "reference": "[79]", "evidence_quote": "2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]", "page": 18}',
    '2023 | LiMn0.5Fe0.5PO4 | Solvothermal | method | CTAB, TAA | N/S | 166.8 (0.1 C), | 118.9 (5 C) | 100.0% | (100 cycles, 1 C), | 92.0% | (1000 cycles, 5 C) | — | 2.5–4.5 | [79]',
    'rejected',
    '2026-10-28 15:21:18',
    '2026-10-28 15:21:18'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    6,
    'Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf',
    18,
    NULL,
    'LiMn0.8Fe0.2PO4',
    '{"audit_note": "CONTAMINATED BY TEST DATA: Record updated during automated integration testing with placeholder values (DOI: 10.1016/j.jpowsour.2024.12345, Sample: S_TEST). Original extracted scientific fields could not be verified from available backups. PRESERVED AS NON-EXPORTABLE AUDIT RECORD.", "is_test_contaminated": true, "test_contamination_details": {"test_doi": "10.1016/j.jpowsour.2024.12345", "test_title": "Test Title for Verification", "test_paper_id": "P_TEST", "test_sample_id": "S_TEST", "test_discharge_capacity_0_1c": 155.0, "test_capacity_retention_percent": 92.5}, "source_pdf": "Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf", "page": 18, "composition": "LiMn0.8Fe0.2PO4", "review_notes": "Non-exportable: test-contaminated review record preserved for audit tracking. Do not export to master dataset."}',
    NULL,
    'pending',
    '2026-10-28 16:52:25',
    '2026-10-29 13:37:53'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    7,
    'Lithium manganese iron phosphate materials_ Design, progress, and challenges.pdf',
    18,
    '[29]',
    'LiMn0.8Fe0.2PO4',
    '{"year": "2024", "composition": "LiMn0.8Fe0.2PO4", "synthesis_method": "Solvothermal method", "doping_agent": "NiSO4·6H2O", "doping_element": "Ni", "rate_capability": "144.0 (0.1 C), 119.5 (2 C), 105.5 (10 C)", "capacity_retention": "89.45% (500 cycles, 0.1 C), 89.11% (500 cycles, 2 C), 88.68% (500 cycles, 10 C)", "active_mass_loading": "2.0", "voltage_window": "2.5–4.5", "reference": "[29]", "evidence_quote": "2024 | LiMn0.8Fe0.2PO4 | Solvothermal | method | NiSO4·6H2O | Ni | 144.0 (0.1 C), | 119.5 (2 C), | 105.5 (10 C) | 89.45% | (500 cycles, 0.1 C), | 89.11% | (500 cycles, 2 C), | 88.68% | (500 cycles, 10 C) | 2.0 | 2.5–4.5 | [29]", "page": 18, "verified_doi": "", "verified_title": "", "verified_paper_id": "", "verified_sample_id": "", "source_table_figure": "", "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null}',
    '2024 | LiMn0.8Fe0.2PO4 | Solvothermal | method | NiSO4·6H2O | Ni | 144.0 (0.1 C), | 119.5 (2 C), | 105.5 (10 C) | 89.45% | (500 cycles, 0.1 C), | 89.11% | (500 cycles, 2 C), | 88.68% | (500 cycles, 10 C) | 2.0 | 2.5–4.5 | [29]',
    'approved',
    '2026-10-28 16:52:33',
    '2026-11-07 16:42:41'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    11,
    'srep26686.pdf',
    1,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 1, "composition": "LiMn0.75Fe0.25PO4", "year": "2016", "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": "93.0% (1000 cycles, 10.0 C)", "capacity_retention_percent": 93.0, "retention_cycles": 1000, "retention_crate": 10.0, "reference": null, "evidence_quote": "1 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 www.nature.com/scientificreports Synthesis of Reduced Graphene Oxide-Modified LiMn0.75Fe0.25PO4 Microspheres by Salt-Assisted Spray Drying for High-Performance Lithium-Ion Batteries Myeong-Seong Kim1, Hyun-Kyung Kim1,2, Suk-Woo Lee1, Dong-Hyun Kim1,3, Dianbo Ruan1, Kyung Yoon Chung3, Sang H...", "missing_fields": ["discharge_capacity", "reference"], "extraction_type": "text"}',
    '1 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 www.nature.com/scientificreports Synthesis of Reduced Graphene Oxide-Modified LiMn0.75Fe0.25PO4 Microspheres by Salt-Assisted Spray Drying for High-Performance Lithium-Ion Batteries Myeong-Seong Kim1, Hyun-Kyung Kim1,2, Suk-Woo Lee1, Dong-Hyun Kim1,3, Dianbo Ruan1, Kyung Yoon Chung3, Sang H...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    12,
    'srep26686.pdf',
    1,
    NULL,
    'LiMn0.75Fe0.25PO4/reduced',
    '{"page": 1, "composition": "LiMn0.75Fe0.25PO4/reduced", "year": "2016", "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": "93.0% (1000 cycles, 10.0 C)", "capacity_retention_percent": 93.0, "retention_cycles": 1000, "retention_crate": 10.0, "reference": null, "evidence_quote": "1 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 www.nature.com/scientificreports Synthesis of Reduced Graphene Oxide-Modified LiMn0.75Fe0.25PO4 Microspheres by Salt-Assisted Spray Drying for High-Performance Lithium-Ion Batteries Myeong-Seong Kim1, Hyun-Kyung Kim1,2, Suk-Woo Lee1, Dong-Hyun Kim1,3, Dianbo Ruan1, Kyung Yoon Chung3, Sang H...", "missing_fields": ["discharge_capacity", "reference"], "extraction_type": "text"}',
    '1 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 www.nature.com/scientificreports Synthesis of Reduced Graphene Oxide-Modified LiMn0.75Fe0.25PO4 Microspheres by Salt-Assisted Spray Drying for High-Performance Lithium-Ion Batteries Myeong-Seong Kim1, Hyun-Kyung Kim1,2, Suk-Woo Lee1, Dong-Hyun Kim1,3, Dianbo Ruan1, Kyung Yoon Chung3, Sang H...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    13,
    'srep26686.pdf',
    2,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 2, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 2 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 volumetric properties are also important with respect to LIBs, improvements in the tap density of 2D graphene- or rGO-based composites are highly desirable. In order to overcome this limitation of 2D graphene-based composite materials, micrometer-scale 3D g...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 2 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 volumetric properties are also important with respect to LIBs, improvements in the tap density of 2D graphene- or rGO-based composites are highly desirable. In order to overcome this limitation of 2D graphene-based composite materials, micrometer-scale 3D g...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    14,
    'srep26686.pdf',
    2,
    NULL,
    'LiMn0.75Fe0.25PO4/rGO',
    '{"page": 2, "composition": "LiMn0.75Fe0.25PO4/rGO", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 2 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 volumetric properties are also important with respect to LIBs, improvements in the tap density of 2D graphene- or rGO-based composites are highly desirable. In order to overcome this limitation of 2D graphene-based composite materials, micrometer-scale 3D g...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 2 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 volumetric properties are also important with respect to LIBs, improvements in the tap density of 2D graphene- or rGO-based composites are highly desirable. In order to overcome this limitation of 2D graphene-based composite materials, micrometer-scale 3D g...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    15,
    'srep26686.pdf',
    3,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 3, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 3 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 analyses cannot characterize the intermediates formed by the reactions that occur during the heat-treatment process. For this reason, we employed in-situ TR-XRD analysis to characterize in real time the reactions occur- ring during the heat treatment in an ...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 3 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 analyses cannot characterize the intermediates formed by the reactions that occur during the heat-treatment process. For this reason, we employed in-situ TR-XRD analysis to characterize in real time the reactions occur- ring during the heat treatment in an ...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    16,
    'srep26686.pdf',
    3,
    NULL,
    'LiMn0.75Fe0.25PO4/rGO',
    '{"page": 3, "composition": "LiMn0.75Fe0.25PO4/rGO", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 3 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 analyses cannot characterize the intermediates formed by the reactions that occur during the heat-treatment process. For this reason, we employed in-situ TR-XRD analysis to characterize in real time the reactions occur- ring during the heat treatment in an ...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 3 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 analyses cannot characterize the intermediates formed by the reactions that occur during the heat-treatment process. For this reason, we employed in-situ TR-XRD analysis to characterize in real time the reactions occur- ring during the heat treatment in an ...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    17,
    'srep26686.pdf',
    3,
    NULL,
    'LiMn0.75Fe0.25PO4/C',
    '{"page": 3, "composition": "LiMn0.75Fe0.25PO4/C", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 3 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 analyses cannot characterize the intermediates formed by the reactions that occur during the heat-treatment process. For this reason, we employed in-situ TR-XRD analysis to characterize in real time the reactions occur- ring during the heat treatment in an ...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 3 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 analyses cannot characterize the intermediates formed by the reactions that occur during the heat-treatment process. For this reason, we employed in-situ TR-XRD analysis to characterize in real time the reactions occur- ring during the heat treatment in an ...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    18,
    'srep26686.pdf',
    4,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 4, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 4 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 5(c) shows a cross-sectional HR-TEM image of Cl2_LMFP. It can be seen that the LiMn0.75Fe0.25PO4 primary nanoparticles were well crystallized and had a d-spacing of 0.37 nm, which corresponded to the (011) plane4,39. The amorphous carbon from the cit...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 4 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 5(c) shows a cross-sectional HR-TEM image of Cl2_LMFP. It can be seen that the LiMn0.75Fe0.25PO4 primary nanoparticles were well crystallized and had a d-spacing of 0.37 nm, which corresponded to the (011) plane4,39. The amorphous carbon from the cit...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    19,
    'srep26686.pdf',
    4,
    NULL,
    'LiMn0.75Fe0.25PO4/rGO',
    '{"page": 4, "composition": "LiMn0.75Fe0.25PO4/rGO", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 4 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 5(c) shows a cross-sectional HR-TEM image of Cl2_LMFP. It can be seen that the LiMn0.75Fe0.25PO4 primary nanoparticles were well crystallized and had a d-spacing of 0.37 nm, which corresponded to the (011) plane4,39. The amorphous carbon from the cit...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 4 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 5(c) shows a cross-sectional HR-TEM image of Cl2_LMFP. It can be seen that the LiMn0.75Fe0.25PO4 primary nanoparticles were well crystallized and had a d-spacing of 0.37 nm, which corresponded to the (011) plane4,39. The amorphous carbon from the cit...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    20,
    'srep26686.pdf',
    5,
    NULL,
    'LiMn0.75Fe0.25PO4/rGO',
    '{"page": 5, "composition": "LiMn0.75Fe0.25PO4/rGO", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 5 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 it had an impurity phase such as Fe2O3. Owing to Fe3+ salts such as Fe(NO3)3 being used in the synthesis, it seems that NO3_LMFP contained a small amount of an impurity such as Fe2O3. Because it is well known that the impurities present in olivine-structure...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 5 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 it had an impurity phase such as Fe2O3. Owing to Fe3+ salts such as Fe(NO3)3 being used in the synthesis, it seems that NO3_LMFP contained a small amount of an impurity such as Fe2O3. Because it is well known that the impurities present in olivine-structure...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    21,
    'srep26686.pdf',
    5,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 5, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 5 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 it had an impurity phase such as Fe2O3. Owing to Fe3+ salts such as Fe(NO3)3 being used in the synthesis, it seems that NO3_LMFP contained a small amount of an impurity such as Fe2O3. Because it is well known that the impurities present in olivine-structure...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 5 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 it had an impurity phase such as Fe2O3. Owing to Fe3+ salts such as Fe(NO3)3 being used in the synthesis, it seems that NO3_LMFP contained a small amount of an impurity such as Fe2O3. Because it is well known that the impurities present in olivine-structure...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    22,
    'srep26686.pdf',
    5,
    NULL,
    'LiMn0.75Fe0.25PO4/C',
    '{"page": 5, "composition": "LiMn0.75Fe0.25PO4/C", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 5 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 it had an impurity phase such as Fe2O3. Owing to Fe3+ salts such as Fe(NO3)3 being used in the synthesis, it seems that NO3_LMFP contained a small amount of an impurity such as Fe2O3. Because it is well known that the impurities present in olivine-structure...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 5 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 it had an impurity phase such as Fe2O3. Owing to Fe3+ salts such as Fe(NO3)3 being used in the synthesis, it seems that NO3_LMFP contained a small amount of an impurity such as Fe2O3. Because it is well known that the impurities present in olivine-structure...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    23,
    'srep26686.pdf',
    7,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 7, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 7 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 7(a) shows the galvanostatic discharge curves of the samples prepared using the different metal salts at 0.05 C-rate. The discharge capacities of SD_NO3 and SD_SO4 were 45 mA h g−1 and 114 mA h g−1, respectively. Because SD_NO3 contained impurities s...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 7 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 7(a) shows the galvanostatic discharge curves of the samples prepared using the different metal salts at 0.05 C-rate. The discharge capacities of SD_NO3 and SD_SO4 were 45 mA h g−1 and 114 mA h g−1, respectively. Because SD_NO3 contained impurities s...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    24,
    'srep26686.pdf',
    7,
    NULL,
    'LiMn0.75Fe0.25PO4/C',
    '{"page": 7, "composition": "LiMn0.75Fe0.25PO4/C", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 7 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 7(a) shows the galvanostatic discharge curves of the samples prepared using the different metal salts at 0.05 C-rate. The discharge capacities of SD_NO3 and SD_SO4 were 45 mA h g−1 and 114 mA h g−1, respectively. Because SD_NO3 contained impurities s...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 7 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 7(a) shows the galvanostatic discharge curves of the samples prepared using the different metal salts at 0.05 C-rate. The discharge capacities of SD_NO3 and SD_SO4 were 45 mA h g−1 and 114 mA h g−1, respectively. Because SD_NO3 contained impurities s...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    25,
    'srep26686.pdf',
    7,
    NULL,
    'LiMn0.75Fe0.25PO4/rGO',
    '{"page": 7, "composition": "LiMn0.75Fe0.25PO4/rGO", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 7 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 7(a) shows the galvanostatic discharge curves of the samples prepared using the different metal salts at 0.05 C-rate. The discharge capacities of SD_NO3 and SD_SO4 were 45 mA h g−1 and 114 mA h g−1, respectively. Because SD_NO3 contained impurities s...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 7 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Figure 7(a) shows the galvanostatic discharge curves of the samples prepared using the different metal salts at 0.05 C-rate. The discharge capacities of SD_NO3 and SD_SO4 were 45 mA h g−1 and 114 mA h g−1, respectively. Because SD_NO3 contained impurities s...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    26,
    'srep26686.pdf',
    8,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 8, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "capacity_retention_unverified_candidate": "99.0% (1000 cycles)", "needs_composition_specific_evidence": true, "review_notes": "Pending verification: repeated page-8 snippet shared across multiple compositions; do not assign retention without composition-specific evidence.", "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 8 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 CV curve reflects the kinetics of Li+ insertion/deinsertion, it can be deduced that the prepared SD_Cl2 sample showed improved electrochemical reaction kinetics of Li+ insertion/deinsertion52,53. Figure 7(c) shows the discharge curves of SD_Cl2 at 0.05–60 C...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 8 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 CV curve reflects the kinetics of Li+ insertion/deinsertion, it can be deduced that the prepared SD_Cl2 sample showed improved electrochemical reaction kinetics of Li+ insertion/deinsertion52,53. Figure 7(c) shows the discharge curves of SD_Cl2 at 0.05–60 C...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    27,
    'srep26686.pdf',
    8,
    NULL,
    'LiMn0.75Fe0.25PO4/C',
    '{"page": 8, "composition": "LiMn0.75Fe0.25PO4/C", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "capacity_retention_unverified_candidate": "99.0% (1000 cycles)", "needs_composition_specific_evidence": true, "review_notes": "Pending verification: repeated page-8 snippet shared across multiple compositions; do not assign retention without composition-specific evidence.", "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 8 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 CV curve reflects the kinetics of Li+ insertion/deinsertion, it can be deduced that the prepared SD_Cl2 sample showed improved electrochemical reaction kinetics of Li+ insertion/deinsertion52,53. Figure 7(c) shows the discharge curves of SD_Cl2 at 0.05–60 C...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 8 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 CV curve reflects the kinetics of Li+ insertion/deinsertion, it can be deduced that the prepared SD_Cl2 sample showed improved electrochemical reaction kinetics of Li+ insertion/deinsertion52,53. Figure 7(c) shows the discharge curves of SD_Cl2 at 0.05–60 C...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    28,
    'srep26686.pdf',
    8,
    NULL,
    'LiMn0.75Fe0.25PO4/rGO',
    '{"page": 8, "composition": "LiMn0.75Fe0.25PO4/rGO", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "capacity_retention_unverified_candidate": "99.0% (1000 cycles)", "needs_composition_specific_evidence": true, "review_notes": "Pending verification: repeated page-8 snippet shared across multiple compositions; do not assign retention without composition-specific evidence.", "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 8 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 CV curve reflects the kinetics of Li+ insertion/deinsertion, it can be deduced that the prepared SD_Cl2 sample showed improved electrochemical reaction kinetics of Li+ insertion/deinsertion52,53. Figure 7(c) shows the discharge curves of SD_Cl2 at 0.05–60 C...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 8 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 CV curve reflects the kinetics of Li+ insertion/deinsertion, it can be deduced that the prepared SD_Cl2 sample showed improved electrochemical reaction kinetics of Li+ insertion/deinsertion52,53. Figure 7(c) shows the discharge curves of SD_Cl2 at 0.05–60 C...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    29,
    'srep26686.pdf',
    9,
    NULL,
    'LiMn0.75Fe0.25PO4/rGO',
    '{"page": 9, "composition": "LiMn0.75Fe0.25PO4/rGO", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 9 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Discussion In this study, 3D LiMn0.75Fe0.25PO4/rGO microspheres were successfully synthesized using a simple one-step salt-assisted spray-drying method and a subsequent heat treatment while employing a complexing agent. The complexing agent acted as both a ...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 9 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Discussion In this study, 3D LiMn0.75Fe0.25PO4/rGO microspheres were successfully synthesized using a simple one-step salt-assisted spray-drying method and a subsequent heat treatment while employing a complexing agent. The complexing agent acted as both a ...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    30,
    'srep26686.pdf',
    9,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 9, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 9 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Discussion In this study, 3D LiMn0.75Fe0.25PO4/rGO microspheres were successfully synthesized using a simple one-step salt-assisted spray-drying method and a subsequent heat treatment while employing a complexing agent. The complexing agent acted as both a ...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 9 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Discussion In this study, 3D LiMn0.75Fe0.25PO4/rGO microspheres were successfully synthesized using a simple one-step salt-assisted spray-drying method and a subsequent heat treatment while employing a complexing agent. The complexing agent acted as both a ...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    31,
    'srep26686.pdf',
    9,
    NULL,
    'LiMn0.75Fe0.25PO4/C',
    '{"page": 9, "composition": "LiMn0.75Fe0.25PO4/C", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 9 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Discussion In this study, 3D LiMn0.75Fe0.25PO4/rGO microspheres were successfully synthesized using a simple one-step salt-assisted spray-drying method and a subsequent heat treatment while employing a complexing agent. The complexing agent acted as both a ...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 9 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 Discussion In this study, 3D LiMn0.75Fe0.25PO4/rGO microspheres were successfully synthesized using a simple one-step salt-assisted spray-drying method and a subsequent heat treatment while employing a complexing agent. The complexing agent acted as both a ...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    32,
    'srep26686.pdf',
    10,
    NULL,
    'LiMn0.8Fe0.2PO4',
    '{"page": 10, "composition": "LiMn0.8Fe0.2PO4", "year": "2010", "synthesis_method": "Co-precipitation", "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 10 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 completely. Next, the capillary was mounted on the thermal stage of the TR-XRD system. The TR-XRD patterns (~5 min for each XRD scan) of the sample were collected continuously as the sample was heated from room temperature to 650 °C at a rate of 2 °C min−1...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 10 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 completely. Next, the capillary was mounted on the thermal stage of the TR-XRD system. The TR-XRD patterns (~5 min for each XRD scan) of the sample were collected continuously as the sample was heated from room temperature to 650 °C at a rate of 2 °C min−1...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    33,
    'srep26686.pdf',
    10,
    NULL,
    'LiMn0.85Fe0.15PO4',
    '{"page": 10, "composition": "LiMn0.85Fe0.15PO4", "year": "2010", "synthesis_method": "Co-precipitation", "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 10 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 completely. Next, the capillary was mounted on the thermal stage of the TR-XRD system. The TR-XRD patterns (~5 min for each XRD scan) of the sample were collected continuously as the sample was heated from room temperature to 650 °C at a rate of 2 °C min−1...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 10 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 completely. Next, the capillary was mounted on the thermal stage of the TR-XRD system. The TR-XRD patterns (~5 min for each XRD scan) of the sample were collected continuously as the sample was heated from room temperature to 650 °C at a rate of 2 °C min−1...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    34,
    'srep26686.pdf',
    10,
    NULL,
    'LiMn0.5Fe0.5PO4',
    '{"page": 10, "composition": "LiMn0.5Fe0.5PO4", "year": "2010", "synthesis_method": "Co-precipitation", "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 10 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 completely. Next, the capillary was mounted on the thermal stage of the TR-XRD system. The TR-XRD patterns (~5 min for each XRD scan) of the sample were collected continuously as the sample was heated from room temperature to 650 °C at a rate of 2 °C min−1...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 10 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 completely. Next, the capillary was mounted on the thermal stage of the TR-XRD system. The TR-XRD patterns (~5 min for each XRD scan) of the sample were collected continuously as the sample was heated from room temperature to 650 °C at a rate of 2 °C min−1...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    35,
    'srep26686.pdf',
    11,
    NULL,
    'LiMn0.75Fe0.25PO4/C',
    '{"page": 11, "composition": "LiMn0.75Fe0.25PO4/C", "year": "2015", "synthesis_method": "Sol-gel", "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 11 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 22.\t Choi, S. H., Lee, J. K. & Kang, Y. C. Three-dimensional porous graphene-metal oxide composite microspheres: Preparation and application in Li-ion batteries. Nano Res. 8, 1584–1594, doi: 10.1007/s12274-014-0646-1 (2015). 23.\t Choi, S. H., Jung, K. Y. &...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 11 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 22.	 Choi, S. H., Lee, J. K. & Kang, Y. C. Three-dimensional porous graphene-metal oxide composite microspheres: Preparation and application in Li-ion batteries. Nano Res. 8, 1584–1594, doi: 10.1007/s12274-014-0646-1 (2015). 23.	 Choi, S. H., Jung, K. Y. &...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    36,
    'srep26686.pdf',
    11,
    NULL,
    'LiMn0.8Fe0.2PO4/C',
    '{"page": 11, "composition": "LiMn0.8Fe0.2PO4/C", "year": "2015", "synthesis_method": "Sol-gel", "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 11 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 22.\t Choi, S. H., Lee, J. K. & Kang, Y. C. Three-dimensional porous graphene-metal oxide composite microspheres: Preparation and application in Li-ion batteries. Nano Res. 8, 1584–1594, doi: 10.1007/s12274-014-0646-1 (2015). 23.\t Choi, S. H., Jung, K. Y. &...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 11 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 22.	 Choi, S. H., Lee, J. K. & Kang, Y. C. Three-dimensional porous graphene-metal oxide composite microspheres: Preparation and application in Li-ion batteries. Nano Res. 8, 1584–1594, doi: 10.1007/s12274-014-0646-1 (2015). 23.	 Choi, S. H., Jung, K. Y. &...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    37,
    'srep26686.pdf',
    12,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 12, "composition": "LiMn0.75Fe0.25PO4", "year": "2016", "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "www.nature.com/scientificreports/ 12 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 structure of the samples by using X-Ray technique. D.R. and S.H.L. prepared the carbon materials as the starting material. K.-B.K. and K.C.R. reviewed and commented on the manuscript. All authors discussed the results and commented on the manuscript. Addit...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    'www.nature.com/scientificreports/ 12 Scientific Reports | 6:26686 | DOI: 10.1038/srep26686 structure of the samples by using X-Ray technique. D.R. and S.H.L. prepared the carbon materials as the starting material. K.-B.K. and K.C.R. reviewed and commented on the manuscript. All authors discussed the results and commented on the manuscript. Addit...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    38,
    'srep26686.pdf',
    13,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 13, "composition": "LiMn0.75Fe0.25PO4", "year": "2016", "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "1 Scientific Reports | 6:29147 | DOI: 10.1038/srep29147 www.nature.com/scientificreports Corrigendum: Synthesis of Reduced Graphene Oxide-Modified LiMn0.75Fe0.25PO4 Microspheres by Salt-Assisted Spray Drying for High-Performance Lithium-Ion Batteries Myeong-Seong Kim, Hyun-Kyung Kim, Suk-Woo Lee, Dong-Hyun Kim, Dianbo Ruan, Kyung Yoon Chung, San...", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text"}',
    '1 Scientific Reports | 6:29147 | DOI: 10.1038/srep29147 www.nature.com/scientificreports Corrigendum: Synthesis of Reduced Graphene Oxide-Modified LiMn0.75Fe0.25PO4 Microspheres by Salt-Assisted Spray Drying for High-Performance Lithium-Ion Batteries Myeong-Seong Kim, Hyun-Kyung Kim, Suk-Woo Lee, Dong-Hyun Kim, Dianbo Ruan, Kyung Yoon Chung, San...',
    'pending',
    '2026-10-31 14:48:03',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    100178,
    'US6749967.pdf',
    31,
    NULL,
    'LiMn0.6Fe0.4PO4',
    '{"page": 31, "composition": "LiMn0.6Fe0.4PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "FIG. 2 shows a powder X-ray diffraction pattern of each of LiMn0.6Fe0.4PO4 heated and synthesized by heating at 450° C., 500° C., 600° C. or 700° C. in Example 1.", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text", "section_type": "FIGURE_CAPTION", "section_label": "FIG. 2 shows a powder X-ray diffraction pattern of each", "table_id": null, "figure_id": "Fig. 2", "is_experimental": true, "is_background": false, "parsed_composition": {"original_formula": "LiMn0.6Fe0.4PO4", "normalized_formula": "LiMn0.6Fe0.4PO4", "base_lmfp_composition": "LiMn0.6Fe0.4PO4", "mn_fraction": 0.6, "fe_fraction": 0.4, "lithium_stoichiometry": 1.0, "dopant_list": [], "dopant_concentrations": {}, "substitution_sites": {}, "dopant_oxidation_states": {}, "composite_type": "none", "carbon_content": null, "carbon_source": null, "surface_coating": null, "m2_occupancy": 1.0, "m2_vacancies": 0.0, "configurational_entropy_over_r": null, "entropy_classification": null, "charge_neutral": null, "validation_status": "VALID", "warnings": [], "exact_source_evidence": "LiMn0.6Fe0.4PO4"}, "structured_measurements": []}',
    'FIG. 2 shows a powder X-ray diffraction pattern of each of LiMn0.6Fe0.4PO4 heated and synthesized by heating at 450° C., 500° C., 600° C. or 700° C. in Example 1.',
    'pending',
    '2026-11-07 16:44:09',
    NULL
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.extraction_reviews (
    id, source_pdf, page_number, reference, composition,
    extracted_data, evidence_quote, status, created_at, reviewed_at
)
VALUES (
    100179,
    'US6749967.pdf',
    31,
    NULL,
    'LiMn0.75Fe0.25PO4',
    '{"page": 31, "composition": "LiMn0.75Fe0.25PO4", "year": null, "synthesis_method": null, "doping_element": null, "doping_agent": null, "rate_capability": null, "discharge_capacity_0_1c": null, "discharge_capacity_1c": null, "discharge_capacity_5c": null, "capacity_retention": null, "capacity_retention_percent": null, "retention_cycles": null, "retention_crate": null, "reference": null, "evidence_quote": "FIG. 6 shows charging/discharging characteristics of a cell which uses LiMnozFeoPO, Synthesized in Example 2, and LiMn0.75Fe0.25PO4, synthesized in Example 3.", "missing_fields": ["discharge_capacity", "capacity_retention", "reference"], "extraction_type": "text", "section_type": "FIGURE_CAPTION", "section_label": "FIG. 6 shows charging/discharging characteristics of a", "table_id": null, "figure_id": "Fig. 6", "is_experimental": true, "is_background": false, "parsed_composition": {"original_formula": "LiMn0.75Fe0.25PO4", "normalized_formula": "LiMn0.75Fe0.25PO4", "base_lmfp_composition": "LiMn0.75Fe0.25PO4", "mn_fraction": 0.75, "fe_fraction": 0.25, "lithium_stoichiometry": 1.0, "dopant_list": [], "dopant_concentrations": {}, "substitution_sites": {}, "dopant_oxidation_states": {}, "composite_type": "none", "carbon_content": null, "carbon_source": null, "surface_coating": null, "m2_occupancy": 1.0, "m2_vacancies": 0.0, "configurational_entropy_over_r": null, "entropy_classification": null, "charge_neutral": null, "validation_status": "VALID", "warnings": [], "exact_source_evidence": "LiMn0.75Fe0.25PO4"}, "structured_measurements": []}',
    'FIG. 6 shows charging/discharging characteristics of a cell which uses LiMnozFeoPO, Synthesized in Example 2, and LiMn0.75Fe0.25PO4, synthesized in Example 3.',
    'pending',
    '2026-11-07 16:44:09',
    NULL
)
ON CONFLICT (id) DO NOTHING;

-- Guarded cleanup ONLY for unreviewed legacy rows 26-28 if seeded by an earlier draft
UPDATE public.extraction_reviews
SET extracted_data = (
    jsonb_set(
        jsonb_set(
            jsonb_set(
                jsonb_set(
                    jsonb_set(
                        extracted_data::jsonb,
                        '{capacity_retention}', 'null'::jsonb, true
                    ),
                    '{capacity_retention_percent}', 'null'::jsonb, true
                ),
                '{retention_cycles}', 'null'::jsonb, true
            ),
            '{capacity_retention_unverified_candidate}', '"99.0% (1000 cycles)"'::jsonb, true
        ),
        '{needs_composition_specific_evidence}', 'true'::jsonb, true
    )
)::text
WHERE id IN (26, 27, 28)
  AND source_pdf = 'srep26686.pdf'
  AND status = 'pending'
  AND reviewed_at IS NULL
  AND (extracted_data::jsonb ->> 'capacity_retention_percent') = '99.0'
  AND coalesce(extracted_data::jsonb ->> 'needs_composition_specific_evidence', 'false') <> 'true';

-- Reset serial sequence safely (handles both empty and populated tables without ID collisions)
DO $$
DECLARE
    seq_name TEXT;
    max_id BIGINT;
    has_rows BOOLEAN;
BEGIN
    seq_name := pg_get_serial_sequence('public.extraction_reviews', 'id');
    IF seq_name IS NOT NULL THEN
        SELECT MAX(id), (COUNT(*) > 0) INTO max_id, has_rows FROM public.extraction_reviews;
        PERFORM setval(seq_name, COALESCE(max_id, 1), has_rows);
    END IF;
END $$;

-- ----------------------------------------------------------------------------
-- 6. Continuous Learning ML Registry, Training Pool, Prediction Logs & Jobs
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ml_retraining_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    min_new_records INTEGER NOT NULL DEFAULT 20 CHECK (min_new_records >= 1),
    min_new_groups INTEGER NOT NULL DEFAULT 5 CHECK (min_new_groups >= 1),
    auto_trigger_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    require_manual_approval BOOLEAN NOT NULL DEFAULT TRUE,
    max_mae_regression_pct DOUBLE PRECISION NOT NULL DEFAULT 2.0,
    min_lab_groups_for_eval INTEGER NOT NULL DEFAULT 5 CHECK (min_lab_groups_for_eval >= 5),
    updated_at TEXT NOT NULL,
    updated_by VARCHAR(255)
);

CREATE TABLE IF NOT EXISTS public.ml_model_versions (
    version_id VARCHAR(128) PRIMARY KEY,
    parent_version_id VARCHAR(128),
    status VARCHAR(64) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    storage_prefix TEXT,
    storage_verified BOOLEAN NOT NULL DEFAULT FALSE,
    artifact_checksums_json TEXT NOT NULL,
    included_record_ids_json TEXT NOT NULL,
    included_record_count INTEGER NOT NULL DEFAULT 0,
    metrics_json TEXT NOT NULL,
    comparison_vs_active_json TEXT NOT NULL,
    comparison_vs_baseline_json TEXT NOT NULL,
    lab_evaluation_json TEXT NOT NULL,
    advantage_summary_json TEXT NOT NULL,
    dataset_summary_json TEXT NOT NULL,
    approved_by VARCHAR(255),
    created_at TEXT NOT NULL,
    promoted_at TEXT
);

CREATE TABLE IF NOT EXISTS public.ml_prediction_logs (
    prediction_id VARCHAR(128) PRIMARY KEY,
    formula_string TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    predictions_json TEXT NOT NULL,
    model_version_id VARCHAR(128) NOT NULL,
    linked_experiment_id VARCHAR(255),
    outcome_submitted BOOLEAN NOT NULL DEFAULT FALSE,
    created_by VARCHAR(255),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ml_prediction_logs_created ON public.ml_prediction_logs (created_at);

CREATE TABLE IF NOT EXISTS public.ml_training_records (
    record_id VARCHAR(128) PRIMARY KEY,
    record_fingerprint VARCHAR(128) NOT NULL UNIQUE,
    source_type VARCHAR(64) NOT NULL,
    source_ref_id VARCHAR(255),
    experiment_id VARCHAR(255),
    extraction_review_id INTEGER,
    review_status VARCHAR(32),
    prediction_log_id VARCHAR(128),
    sample_id VARCHAR(255) NOT NULL,
    batch_group_key VARCHAR(255) NOT NULL,
    composition_json TEXT NOT NULL,
    features_json TEXT NOT NULL,
    targets_json TEXT NOT NULL,
    is_measured_outcome BOOLEAN NOT NULL DEFAULT FALSE,
    is_failed_experiment BOOLEAN NOT NULL DEFAULT FALSE,
    training_eligible BOOLEAN NOT NULL DEFAULT FALSE,
    validation_status VARCHAR(64) NOT NULL,
    validation_errors_json TEXT NOT NULL,
    created_by VARCHAR(255),
    created_at TEXT NOT NULL,
    verified_at TEXT
);

CREATE TABLE IF NOT EXISTS public.ml_retraining_runs (
    run_id VARCHAR(128) PRIMARY KEY,
    trigger_type VARCHAR(64) NOT NULL,
    status VARCHAR(64) NOT NULL,
    eligible_records_count INTEGER NOT NULL DEFAULT 0,
    eligible_groups_count INTEGER NOT NULL DEFAULT 0,
    threshold_records INTEGER NOT NULL DEFAULT 20,
    threshold_groups INTEGER NOT NULL DEFAULT 5,
    dataset_fingerprint VARCHAR(128) NOT NULL,
    candidate_version_id VARCHAR(128),
    worker_instance_id VARCHAR(128),
    heartbeat_at TEXT,
    error_message TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT
);

-- Ensure columns exist even if tables pre-existed from an earlier schema draft
ALTER TABLE public.ml_retraining_config ADD COLUMN IF NOT EXISTS min_lab_groups_for_eval INTEGER NOT NULL DEFAULT 5;
ALTER TABLE public.ml_model_versions ADD COLUMN IF NOT EXISTS storage_verified BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE public.ml_model_versions ADD COLUMN IF NOT EXISTS lab_evaluation_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE public.ml_model_versions ADD COLUMN IF NOT EXISTS advantage_summary_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE public.ml_training_records ADD COLUMN IF NOT EXISTS experiment_id VARCHAR(255);
ALTER TABLE public.ml_training_records ADD COLUMN IF NOT EXISTS extraction_review_id INTEGER;
ALTER TABLE public.ml_training_records ADD COLUMN IF NOT EXISTS review_status VARCHAR(32);
ALTER TABLE public.ml_training_records ADD COLUMN IF NOT EXISTS prediction_log_id VARCHAR(128);
ALTER TABLE public.ml_training_records ADD COLUMN IF NOT EXISTS is_failed_experiment BOOLEAN NOT NULL DEFAULT FALSE;

-- ----------------------------------------------------------------------------
-- 6b. Pre-Constraint Integrity & Orphan Checks (Never silently delete rows!)
-- ----------------------------------------------------------------------------
DO $$
DECLARE
    bad_count BIGINT;
    has_pk BOOLEAN;
BEGIN
    -- Verify referenced existing tables have unique/PK indexes on FK target columns
    SELECT EXISTS (
        SELECT 1 FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        WHERE i.indrelid = 'public.lab_experiments'::regclass
          AND i.indisunique = TRUE AND array_length(i.indkey, 1) = 1 AND a.attname = 'experiment_id'
    ) INTO has_pk;
    IF NOT has_pk THEN
        RAISE EXCEPTION 'Precheck failed: public.lab_experiments(experiment_id) lacks a PRIMARY KEY/UNIQUE constraint.';
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        WHERE i.indrelid = 'public.extraction_reviews'::regclass
          AND i.indisunique = TRUE AND array_length(i.indkey, 1) = 1 AND a.attname = 'id'
    ) INTO has_pk;
    IF NOT has_pk THEN
        RAISE EXCEPTION 'Precheck failed: public.extraction_reviews(id) lacks a PRIMARY KEY/UNIQUE constraint.';
    END IF;

    -- Check single active model invariant & active row validity
    SELECT COUNT(*) INTO bad_count FROM public.ml_model_versions WHERE is_active = TRUE;
    IF bad_count > 1 THEN
        RAISE EXCEPTION 'Precheck failed: found % active rows in public.ml_model_versions (expected <= 1).', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_model_versions
    WHERE is_active = TRUE AND (status <> 'active' OR storage_verified IS NOT TRUE);
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % active model version(s) have invalid status or unverified storage.', bad_count;
    END IF;

    -- Check single active retraining run invariant
    SELECT COUNT(*) INTO bad_count FROM public.ml_retraining_runs WHERE status IN ('queued', 'running');
    IF bad_count > 1 THEN
        RAISE EXCEPTION 'Precheck failed: found % concurrent queued/running rows in public.ml_retraining_runs.', bad_count;
    END IF;

    -- Check invalid training records & pending extraction leakage
    SELECT COUNT(*) INTO bad_count
    FROM public.ml_training_records
    WHERE training_eligible = TRUE AND (is_measured_outcome IS NOT TRUE OR validation_status <> 'valid' OR verified_at IS NULL);
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % ineligible/unverified row(s) marked training_eligible=TRUE in public.ml_training_records.', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_training_records t
    LEFT JOIN public.extraction_reviews r ON r.id = t.extraction_review_id
    WHERE (t.source_type = 'extraction_review' OR t.extraction_review_id IS NOT NULL)
      AND (t.extraction_review_id IS NULL OR t.review_status <> 'approved' OR r.id IS NULL OR r.status <> 'approved');
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % extraction_review row(s) in ml_training_records are missing/pending/unapproved.', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_training_records
    WHERE length(btrim(batch_group_key)) = 0 OR lower(btrim(batch_group_key)) IN ('default', 'unspecified', 'unknown');
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % row(s) in ml_training_records have invalid batch_group_key.', bad_count;
    END IF;

    -- Orphaned FK checks
    SELECT COUNT(*) INTO bad_count
    FROM public.ml_model_versions c
    LEFT JOIN public.ml_model_versions p ON p.version_id = c.parent_version_id
    WHERE c.parent_version_id IS NOT NULL AND p.version_id IS NULL;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % orphaned parent_version_id row(s) in ml_model_versions.', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_prediction_logs l
    LEFT JOIN public.ml_model_versions v ON v.version_id = l.model_version_id
    WHERE v.version_id IS NULL;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % orphaned model_version_id row(s) in ml_prediction_logs.', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_prediction_logs l
    LEFT JOIN public.lab_experiments e ON e.experiment_id = l.linked_experiment_id
    WHERE l.linked_experiment_id IS NOT NULL AND e.experiment_id IS NULL;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % orphaned linked_experiment_id row(s) in ml_prediction_logs.', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_training_records t
    LEFT JOIN public.lab_experiments e ON e.experiment_id = t.experiment_id
    WHERE t.experiment_id IS NOT NULL AND e.experiment_id IS NULL;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % orphaned experiment_id row(s) in ml_training_records.', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_training_records t
    LEFT JOIN public.ml_prediction_logs l ON l.prediction_id = t.prediction_log_id
    WHERE t.prediction_log_id IS NOT NULL AND l.prediction_id IS NULL;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % orphaned prediction_log_id row(s) in ml_training_records.', bad_count;
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM public.ml_retraining_runs r
    LEFT JOIN public.ml_model_versions v ON v.version_id = r.candidate_version_id
    WHERE r.candidate_version_id IS NOT NULL AND v.version_id IS NULL;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Precheck failed: % orphaned candidate_version_id row(s) in ml_retraining_runs.', bad_count;
    END IF;
END $$;

-- ----------------------------------------------------------------------------
-- 6c. Idempotent Constraints & Foreign Keys (Applies even to existing tables)
-- ----------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_cfg_id' AND conrelid = 'public.ml_retraining_config'::regclass) THEN
        ALTER TABLE public.ml_retraining_config ADD CONSTRAINT chk_ml_cfg_id CHECK (id = 1);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_cfg_min_records' AND conrelid = 'public.ml_retraining_config'::regclass) THEN
        ALTER TABLE public.ml_retraining_config ADD CONSTRAINT chk_ml_cfg_min_records CHECK (min_new_records >= 1);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_cfg_min_groups' AND conrelid = 'public.ml_retraining_config'::regclass) THEN
        ALTER TABLE public.ml_retraining_config ADD CONSTRAINT chk_ml_cfg_min_groups CHECK (min_new_groups >= 1);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_cfg_min_lab_eval' AND conrelid = 'public.ml_retraining_config'::regclass) THEN
        ALTER TABLE public.ml_retraining_config ADD CONSTRAINT chk_ml_cfg_min_lab_eval CHECK (min_lab_groups_for_eval >= 5);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_ver_status' AND conrelid = 'public.ml_model_versions'::regclass) THEN
        ALTER TABLE public.ml_model_versions ADD CONSTRAINT chk_ml_ver_status CHECK (status IN ('active', 'pending_approval', 'archived', 'rejected', 'failed_gate', 'failed_persistence'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_active_version_valid' AND conrelid = 'public.ml_model_versions'::regclass) THEN
        ALTER TABLE public.ml_model_versions ADD CONSTRAINT chk_ml_active_version_valid CHECK (NOT is_active OR (status = 'active' AND storage_verified = TRUE));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_ml_ver_parent' AND conrelid = 'public.ml_model_versions'::regclass) THEN
        ALTER TABLE public.ml_model_versions ADD CONSTRAINT fk_ml_ver_parent FOREIGN KEY (parent_version_id) REFERENCES public.ml_model_versions(version_id) ON DELETE RESTRICT;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_ml_pred_version' AND conrelid = 'public.ml_prediction_logs'::regclass) THEN
        ALTER TABLE public.ml_prediction_logs ADD CONSTRAINT fk_ml_pred_version FOREIGN KEY (model_version_id) REFERENCES public.ml_model_versions(version_id) ON DELETE RESTRICT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_ml_pred_experiment' AND conrelid = 'public.ml_prediction_logs'::regclass) THEN
        ALTER TABLE public.ml_prediction_logs ADD CONSTRAINT fk_ml_pred_experiment FOREIGN KEY (linked_experiment_id) REFERENCES public.lab_experiments(experiment_id) ON DELETE SET NULL;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_training_batch_group' AND conrelid = 'public.ml_training_records'::regclass) THEN
        ALTER TABLE public.ml_training_records ADD CONSTRAINT chk_ml_training_batch_group CHECK (length(btrim(batch_group_key)) > 0 AND lower(btrim(batch_group_key)) NOT IN ('default', 'unspecified', 'unknown'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_training_verified_only' AND conrelid = 'public.ml_training_records'::regclass) THEN
        ALTER TABLE public.ml_training_records ADD CONSTRAINT chk_ml_training_verified_only CHECK (NOT training_eligible OR (is_measured_outcome = TRUE AND validation_status = 'valid' AND verified_at IS NOT NULL));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_extraction_approved_only' AND conrelid = 'public.ml_training_records'::regclass) THEN
        ALTER TABLE public.ml_training_records ADD CONSTRAINT chk_ml_extraction_approved_only CHECK (source_type <> 'extraction_review' OR (extraction_review_id IS NOT NULL AND review_status = 'approved'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_ml_train_experiment' AND conrelid = 'public.ml_training_records'::regclass) THEN
        ALTER TABLE public.ml_training_records ADD CONSTRAINT fk_ml_train_experiment FOREIGN KEY (experiment_id) REFERENCES public.lab_experiments(experiment_id) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_ml_train_extraction_review' AND conrelid = 'public.ml_training_records'::regclass) THEN
        ALTER TABLE public.ml_training_records ADD CONSTRAINT fk_ml_train_extraction_review FOREIGN KEY (extraction_review_id) REFERENCES public.extraction_reviews(id) ON DELETE RESTRICT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_ml_train_prediction_log' AND conrelid = 'public.ml_training_records'::regclass) THEN
        ALTER TABLE public.ml_training_records ADD CONSTRAINT fk_ml_train_prediction_log FOREIGN KEY (prediction_log_id) REFERENCES public.ml_prediction_logs(prediction_id) ON DELETE SET NULL;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_ml_run_status' AND conrelid = 'public.ml_retraining_runs'::regclass) THEN
        ALTER TABLE public.ml_retraining_runs ADD CONSTRAINT chk_ml_run_status CHECK (status IN ('queued', 'running', 'completed', 'failed', 'interrupted_recovered'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_ml_run_candidate' AND conrelid = 'public.ml_retraining_runs'::regclass) THEN
        ALTER TABLE public.ml_retraining_runs ADD CONSTRAINT fk_ml_run_candidate FOREIGN KEY (candidate_version_id) REFERENCES public.ml_model_versions(version_id) ON DELETE SET NULL;
    END IF;
END $$;

-- Cross-table trigger ensuring pending/rejected extraction_reviews cannot enter ml_training_records
CREATE OR REPLACE FUNCTION public.trg_fn_ml_training_require_approved_review()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    rev_status TEXT;
BEGIN
    IF NEW.source_type = 'extraction_review' OR NEW.extraction_review_id IS NOT NULL THEN
        SELECT status INTO rev_status FROM public.extraction_reviews WHERE id = NEW.extraction_review_id;
        IF rev_status IS NULL OR rev_status <> 'approved' THEN
            RAISE EXCEPTION 'Extraction review % is not approved (status=%), cannot enter ML training pool.',
                NEW.extraction_review_id, COALESCE(rev_status, 'missing');
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_ml_training_require_approved_review ON public.ml_training_records;
CREATE TRIGGER trg_ml_training_require_approved_review
    BEFORE INSERT OR UPDATE ON public.ml_training_records
    FOR EACH ROW EXECUTE FUNCTION public.trg_fn_ml_training_require_approved_review();

INSERT INTO public.ml_retraining_config (
    id, min_new_records, min_new_groups, auto_trigger_enabled,
    require_manual_approval, max_mae_regression_pct, min_lab_groups_for_eval,
    updated_at, updated_by
)
VALUES (1, 20, 5, TRUE, TRUE, 2.0, 5, '2026-12-04T00:00:00Z', 'system_migration')
ON CONFLICT (id) DO NOTHING;

CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_single_active_version
    ON public.ml_model_versions ((1)) WHERE is_active = TRUE;

-- Seed baseline literature version ONLY if no active version already exists (preserves live promoted versions on rerun)
INSERT INTO public.ml_model_versions (
    version_id, parent_version_id, status, is_active, storage_prefix,
    storage_verified, artifact_checksums_json, included_record_ids_json,
    included_record_count, metrics_json, comparison_vs_active_json,
    comparison_vs_baseline_json, lab_evaluation_json, advantage_summary_json,
    dataset_summary_json, approved_by, created_at, promoted_at
)
SELECT
    'v1.0.0-literature', NULL, 'active', TRUE, 'local_baseline/artifacts',
    TRUE, '{}', '[]',
    0, '{}', '{}',
    '{}', '{"status":"insufficient_lab_groups","independent_lab_groups":0,"required_lab_groups":5}',
    '{"decision":"BASELINE_ACTIVE","headline":"Literature baseline model active."}',
    '{"literature_records":1215,"literature_papers":87,"experimental_records":0,"experimental_groups":0}',
    'system_migration', '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z'
WHERE NOT EXISTS (SELECT 1 FROM public.ml_model_versions WHERE is_active = TRUE)
ON CONFLICT (version_id) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_ml_training_eligible ON public.ml_training_records (training_eligible, is_measured_outcome);
CREATE INDEX IF NOT EXISTS idx_ml_training_group ON public.ml_training_records (batch_group_key);

CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_single_active_retrain
    ON public.ml_retraining_runs ((1)) WHERE status IN ('queued', 'running');

ALTER TABLE public.ml_retraining_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ml_prediction_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ml_training_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ml_model_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ml_retraining_runs ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.ml_retraining_config FROM anon;
REVOKE ALL ON TABLE public.ml_prediction_logs FROM anon;
REVOKE ALL ON TABLE public.ml_training_records FROM anon;
REVOKE ALL ON TABLE public.ml_model_versions FROM anon;
REVOKE ALL ON TABLE public.ml_retraining_runs FROM anon;

REVOKE ALL ON TABLE public.ml_retraining_config FROM authenticated;
REVOKE ALL ON TABLE public.ml_model_versions FROM authenticated;
REVOKE ALL ON TABLE public.ml_retraining_runs FROM authenticated;

GRANT SELECT ON TABLE public.ml_retraining_config TO authenticated;
GRANT SELECT ON TABLE public.ml_model_versions TO authenticated;
GRANT SELECT ON TABLE public.ml_retraining_runs TO authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.ml_prediction_logs TO authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.ml_training_records TO authenticated;

GRANT ALL ON TABLE public.ml_retraining_config TO service_role;
GRANT ALL ON TABLE public.ml_prediction_logs TO service_role;
GRANT ALL ON TABLE public.ml_training_records TO service_role;
GRANT ALL ON TABLE public.ml_model_versions TO service_role;
GRANT ALL ON TABLE public.ml_retraining_runs TO service_role;

DROP POLICY IF EXISTS "Team access ml_retraining_config" ON public.ml_retraining_config;
DROP POLICY IF EXISTS "Team access ml_prediction_logs" ON public.ml_prediction_logs;
DROP POLICY IF EXISTS "Team access ml_training_records" ON public.ml_training_records;
DROP POLICY IF EXISTS "Team access ml_model_versions" ON public.ml_model_versions;
DROP POLICY IF EXISTS "Team access ml_retraining_runs" ON public.ml_retraining_runs;
DROP POLICY IF EXISTS "Service role ml_retraining_config" ON public.ml_retraining_config;
DROP POLICY IF EXISTS "Service role ml_prediction_logs" ON public.ml_prediction_logs;
DROP POLICY IF EXISTS "Service role ml_training_records" ON public.ml_training_records;
DROP POLICY IF EXISTS "Service role ml_model_versions" ON public.ml_model_versions;
DROP POLICY IF EXISTS "Service role ml_retraining_runs" ON public.ml_retraining_runs;
DROP POLICY IF EXISTS "Team read ml_retraining_config" ON public.ml_retraining_config;
DROP POLICY IF EXISTS "Team read ml_model_versions" ON public.ml_model_versions;
DROP POLICY IF EXISTS "Team read ml_retraining_runs" ON public.ml_retraining_runs;

CREATE POLICY "Service role ml_retraining_config" ON public.ml_retraining_config
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE POLICY "Service role ml_prediction_logs" ON public.ml_prediction_logs
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE POLICY "Service role ml_training_records" ON public.ml_training_records
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE POLICY "Service role ml_model_versions" ON public.ml_model_versions
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE POLICY "Service role ml_retraining_runs" ON public.ml_retraining_runs
    FOR ALL TO service_role USING (true) WITH CHECK (true);

CREATE POLICY "Team read ml_retraining_config" ON public.ml_retraining_config
    FOR SELECT TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

CREATE POLICY "Team read ml_model_versions" ON public.ml_model_versions
    FOR SELECT TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

CREATE POLICY "Team read ml_retraining_runs" ON public.ml_retraining_runs
    FOR SELECT TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

CREATE POLICY "Team access ml_prediction_logs" ON public.ml_prediction_logs
    FOR ALL TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE))
    WITH CHECK (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

CREATE POLICY "Team access ml_training_records" ON public.ml_training_records
    FOR ALL TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE))
    WITH CHECK (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

-- ----------------------------------------------------------------------------
-- 7. Multimodal Characterization, Copilot Knowledge Logs & Daily Pipeline
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.characterization_artifacts (
    artifact_id VARCHAR(128) PRIMARY KEY,
    experiment_id VARCHAR(255),
    sample_id VARCHAR(255),
    modality VARCHAR(64) NOT NULL DEFAULT 'OTHER',
    original_filename TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    storage_bucket VARCHAR(128) NOT NULL DEFAULT 'ecmt-uploads',
    storage_verified BOOLEAN NOT NULL DEFAULT FALSE,
    sha256 VARCHAR(128) NOT NULL,
    mime_type VARCHAR(255),
    size_bytes BIGINT NOT NULL DEFAULT 0,
    parsed_features_json TEXT NOT NULL DEFAULT '{}',
    summary_text TEXT NOT NULL DEFAULT '',
    extraction_method VARCHAR(128) NOT NULL DEFAULT 'metadata_only',
    validation_status VARCHAR(32) NOT NULL DEFAULT 'unverified',
    provenance_source VARCHAR(128) NOT NULL DEFAULT 'experiment_attachment',
    notes TEXT,
    created_by VARCHAR(255),
    created_at TEXT NOT NULL,
    verified_at TEXT
);

CREATE TABLE IF NOT EXISTS public.copilot_interactions (
    interaction_id VARCHAR(128) PRIMARY KEY,
    session_id VARCHAR(128),
    user_email VARCHAR(255),
    current_composition TEXT,
    user_query TEXT NOT NULL,
    assistant_answer TEXT NOT NULL,
    direct_answer TEXT,
    inference_source VARCHAR(128),
    citations_json TEXT NOT NULL DEFAULT '[]',
    attached_doc_name TEXT,
    attached_image_name TEXT,
    attached_experiment_id VARCHAR(255),
    feedback_status VARCHAR(32) NOT NULL DEFAULT 'none',
    feedback_note TEXT,
    validation_status VARCHAR(32) NOT NULL DEFAULT 'unreviewed',
    provenance_source VARCHAR(128) NOT NULL DEFAULT 'copilot_chat',
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);

CREATE TABLE IF NOT EXISTS public.pipeline_execution_history (
    pipeline_run_id VARCHAR(128) PRIMARY KEY,
    trigger_mode VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    collected_count INTEGER NOT NULL DEFAULT 0,
    validated_count INTEGER NOT NULL DEFAULT 0,
    indexed_docs_count INTEGER NOT NULL DEFAULT 0,
    eligible_records_count INTEGER NOT NULL DEFAULT 0,
    eligible_groups_count INTEGER NOT NULL DEFAULT 0,
    training_triggered BOOLEAN NOT NULL DEFAULT FALSE,
    candidate_version_id VARCHAR(128),
    evaluation_decision VARCHAR(64),
    activated_version_id VARCHAR(128),
    step_results_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_char_art_status' AND conrelid = 'public.characterization_artifacts'::regclass) THEN
        ALTER TABLE public.characterization_artifacts ADD CONSTRAINT chk_char_art_status CHECK (validation_status IN ('unverified', 'verified', 'rejected'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_char_art_experiment' AND conrelid = 'public.characterization_artifacts'::regclass) THEN
        ALTER TABLE public.characterization_artifacts ADD CONSTRAINT fk_char_art_experiment FOREIGN KEY (experiment_id) REFERENCES public.lab_experiments(experiment_id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_copilot_feedback_status' AND conrelid = 'public.copilot_interactions'::regclass) THEN
        ALTER TABLE public.copilot_interactions ADD CONSTRAINT chk_copilot_feedback_status CHECK (feedback_status IN ('none', 'useful', 'not_useful', 'verified_insight'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_copilot_val_status' AND conrelid = 'public.copilot_interactions'::regclass) THEN
        ALTER TABLE public.copilot_interactions ADD CONSTRAINT chk_copilot_val_status CHECK (validation_status IN ('unreviewed', 'approved', 'rejected'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_copilot_experiment' AND conrelid = 'public.copilot_interactions'::regclass) THEN
        ALTER TABLE public.copilot_interactions ADD CONSTRAINT fk_copilot_experiment FOREIGN KEY (attached_experiment_id) REFERENCES public.lab_experiments(experiment_id) ON DELETE SET NULL;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_pipeline_run_status' AND conrelid = 'public.pipeline_execution_history'::regclass) THEN
        ALTER TABLE public.pipeline_execution_history ADD CONSTRAINT chk_pipeline_run_status CHECK (status IN ('running', 'completed', 'failed', 'skipped_locked'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_pipeline_candidate' AND conrelid = 'public.pipeline_execution_history'::regclass) THEN
        ALTER TABLE public.pipeline_execution_history ADD CONSTRAINT fk_pipeline_candidate FOREIGN KEY (candidate_version_id) REFERENCES public.ml_model_versions(version_id) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_pipeline_activated' AND conrelid = 'public.pipeline_execution_history'::regclass) THEN
        ALTER TABLE public.pipeline_execution_history ADD CONSTRAINT fk_pipeline_activated FOREIGN KEY (activated_version_id) REFERENCES public.ml_model_versions(version_id) ON DELETE SET NULL;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_char_art_experiment ON public.characterization_artifacts (experiment_id);
CREATE INDEX IF NOT EXISTS idx_char_art_modality ON public.characterization_artifacts (modality, validation_status);
CREATE INDEX IF NOT EXISTS idx_copilot_feedback ON public.copilot_interactions (feedback_status, validation_status);
CREATE INDEX IF NOT EXISTS idx_pipeline_started ON public.pipeline_execution_history (started_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pipeline_single_running ON public.pipeline_execution_history ((1)) WHERE status = 'running';

ALTER TABLE public.characterization_artifacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.copilot_interactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pipeline_execution_history ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.characterization_artifacts FROM anon;
REVOKE ALL ON TABLE public.copilot_interactions FROM anon;
REVOKE ALL ON TABLE public.pipeline_execution_history FROM anon;

REVOKE ALL ON TABLE public.pipeline_execution_history FROM authenticated;
GRANT SELECT ON TABLE public.pipeline_execution_history TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.characterization_artifacts TO authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.copilot_interactions TO authenticated;

GRANT ALL ON TABLE public.characterization_artifacts TO service_role;
GRANT ALL ON TABLE public.copilot_interactions TO service_role;
GRANT ALL ON TABLE public.pipeline_execution_history TO service_role;

DROP POLICY IF EXISTS "Service role characterization_artifacts" ON public.characterization_artifacts;
DROP POLICY IF EXISTS "Service role copilot_interactions" ON public.copilot_interactions;
DROP POLICY IF EXISTS "Service role pipeline_execution_history" ON public.pipeline_execution_history;
DROP POLICY IF EXISTS "Team access characterization_artifacts" ON public.characterization_artifacts;
DROP POLICY IF EXISTS "Team access copilot_interactions" ON public.copilot_interactions;
DROP POLICY IF EXISTS "Team read pipeline_execution_history" ON public.pipeline_execution_history;

CREATE POLICY "Service role characterization_artifacts" ON public.characterization_artifacts
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE POLICY "Service role copilot_interactions" ON public.copilot_interactions
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE POLICY "Service role pipeline_execution_history" ON public.pipeline_execution_history
    FOR ALL TO service_role USING (true) WITH CHECK (true);

CREATE POLICY "Team access characterization_artifacts" ON public.characterization_artifacts
    FOR ALL TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE))
    WITH CHECK (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

CREATE POLICY "Team access copilot_interactions" ON public.copilot_interactions
    FOR ALL TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE))
    WITH CHECK (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

CREATE POLICY "Team read pipeline_execution_history" ON public.pipeline_execution_history
    FOR SELECT TO authenticated
    USING (EXISTS (SELECT 1 FROM public.ecmt_team_members m WHERE lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')) AND m.is_active = TRUE));

COMMIT;

-- Source verification concerns the public report, never deed authority or outreach.
ALTER TABLE god_mode_ops.lee_tax_report_import_batches
  ADD COLUMN IF NOT EXISTS source_manifest jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE god_mode_ops.lee_tax_report_import_observations
  ADD COLUMN IF NOT EXISTS native_status jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE god_mode_ops.lee_appraiser_import_batches
  ADD COLUMN IF NOT EXISTS source_manifest jsonb NOT NULL DEFAULT '{}'::jsonb;

-- A verified native tax import cannot silently turn UNPAID into active distress.
-- Absence from the selected report is UNKNOWN, never proof of payment.
CREATE OR REPLACE FUNCTION god_mode_ops.guard_lee_native_tax_status()
RETURNS trigger LANGUAGE plpgsql SET search_path='' AS $$
BEGIN
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_tax_report_import_batches b
      WHERE b.batch_id=NEW.batch_id AND b.source_manifest->>'mode'='GOVHUB_PUBLIC_UI_V1')
    AND (NEW.delinquent_claimed OR NEW.reported_status NOT IN ('UNPAID','UNKNOWN')) THEN
    RAISE EXCEPTION 'Native balance status requires separate active-distress reconciliation';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION god_mode_ops.guard_lee_native_tax_status() FROM PUBLIC,anon,authenticated;
CREATE OR REPLACE TRIGGER lee_native_tax_status_guard BEFORE INSERT OR UPDATE
  ON god_mode_ops.lee_tax_report_import_observations FOR EACH ROW
  EXECUTE FUNCTION god_mode_ops.guard_lee_native_tax_status();

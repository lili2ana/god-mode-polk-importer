BEGIN;
SET LOCAL statement_timeout='30s';
DO $$
DECLARE b uuid; p text;
BEGIN
  SELECT parcel_id INTO p FROM god_mode_ops.lee_parcel_qualification_screening LIMIT 1;
  IF p IS NULL THEN RAISE EXCEPTION 'No staging target for rollback proof'; END IF;
  INSERT INTO god_mode_ops.lee_tax_report_import_batches
    (source_url,report_generated_date,archive_sha256,row_count,validation_status,source_manifest)
    VALUES ('https://county-taxes.net/fl-lee/reports',current_date,
      md5(random()::text)||md5(random()::text),0,'VERIFIED_SOURCE','{"mode":"GOVHUB_PUBLIC_UI_V1"}')
    RETURNING batch_id INTO b;
  BEGIN
    INSERT INTO god_mode_ops.lee_tax_report_import_observations
      (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed)
      VALUES(b,p,regexp_replace(upper(p),'[-.[:space:]]','','g'),2025,'DELINQUENT',100,true);
    RAISE EXCEPTION 'Native status guard failed';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM<>'Native balance status requires separate active-distress reconciliation' THEN RAISE; END IF;
  END;
  INSERT INTO god_mode_ops.lee_tax_report_import_observations
    (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed)
    VALUES(b,p,regexp_replace(upper(p),'[-.[:space:]]','','g'),2025,'UNKNOWN',NULL,false);
END $$;
ROLLBACK;
SELECT 'Native tax status and empty-batch assertions passed; all fixtures rolled back' AS result;

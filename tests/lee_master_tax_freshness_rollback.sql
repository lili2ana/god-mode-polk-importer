-- Run after the Lee migrations on the disposable lee_master_test database.
BEGIN;
DO $fixture$
DECLARE
  sample record;
  batch uuid;
  observed record;
  current_tax_year integer := extract(year from CURRENT_DATE)::integer - 2;
  title_parcel constant text := '00000000000000020';
BEGIN
  IF current_database() <> 'lee_master_test' THEN
    RAISE EXCEPTION 'This fixture requires the disposable lee_master_test database';
  END IF;

  FOR sample IN
    SELECT * FROM (VALUES
      ('00000000000000020','0',-91,'VERIFIED_SOURCE','DELINQUENT',100::numeric,true,false,false),
      ('00000000000000021','1',-90,'VERIFIED_SOURCE','DELINQUENT',100,true,true,true),
      ('00000000000000022','2',  0,'PENDING_PROVENANCE_REVIEW','DELINQUENT',100,true,false,false),
      ('00000000000000023','3',  0,'VERIFIED_SOURCE','PAID',0,false,true,false),
      ('00000000000000024','4',  1,'VERIFIED_SOURCE','DELINQUENT',100,true,false,false),
      ('00000000000000025','5',  0,'VERIFIED_SOURCE','DELINQUENT',0,true,true,false),
      ('00000000000000026','6',  0,'VERIFIED_SOURCE','DELINQUENT',NULL,true,true,false),
      ('00000000000000027','7',  0,'VERIFIED_SOURCE','DELINQUENT','NaN'::numeric,true,true,false),
      ('00000000000000028','8',  0,'VERIFIED_SOURCE','DELINQUENT','Infinity'::numeric,true,true,false),
      ('00000000000000029','9',  0,'VERIFIED_SOURCE','UNPAID',100,false,true,false),
      ('00000000000000030','a',  0,'VERIFIED_SOURCE','UNKNOWN',NULL,false,true,false)
    ) AS cases(parcel_id,digest,report_offset,validation_status,reported_status,
               amount_due,claimed,tax_current,delinquency_current)
  LOOP
    INSERT INTO god_mode_ops.lee_parcel_qualification_screening (parcel_id,county,qualification_status)
    VALUES (sample.parcel_id,'Lee County','PENDING_SCREENING');
    INSERT INTO god_mode_ops.lee_tax_report_import_batches
      (source_url,report_generated_date,archive_sha256,row_count,validation_status)
    VALUES ('https://county-taxes.net/fl-lee/reports',CURRENT_DATE+sample.report_offset,
            repeat(sample.digest,64),1,sample.validation_status)
    RETURNING batch_id INTO batch;
    INSERT INTO god_mode_ops.lee_tax_report_import_observations
      (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed)
    VALUES (batch,sample.parcel_id,sample.parcel_id,current_tax_year,sample.reported_status,
            sample.amount_due,sample.claimed);
    SELECT current_tax_verified,current_delinquency_verified INTO STRICT observed
    FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=sample.parcel_id;
    ASSERT observed.current_tax_verified IS NOT DISTINCT FROM sample.tax_current, 'unexpected report freshness';
    ASSERT observed.current_delinquency_verified IS NOT DISTINCT FROM sample.delinquency_current,
      'unexpected delinquency verification';
  END LOOP;

  INSERT INTO god_mode_ops.lee_verified_title_access
    (parcel_id,recorded_title_cleared,recorded_legal_access_verified,paved_road_verified,
     source_url,source_checked_at,verification_status,verified_at)
  VALUES (title_parcel,true,true,true,'https://example.com/fixture',
          now()-interval '1 day','VERIFIED_SOURCE',now());
  ASSERT (SELECT title_access_verified FROM god_mode_ops.v_lee_master_screening_source
          WHERE parcel_id=title_parcel), 'current title and access approval should pass';

  UPDATE god_mode_ops.lee_verified_title_access SET verified_at=now()+interval '1 day'
  WHERE parcel_id=title_parcel;
  ASSERT (SELECT NOT title_access_verified FROM god_mode_ops.v_lee_master_screening_source
          WHERE parcel_id=title_parcel), 'future title approval must hold';

  UPDATE god_mode_ops.lee_verified_title_access SET verified_at=now()-interval '2 days'
  WHERE parcel_id=title_parcel;
  ASSERT (SELECT NOT title_access_verified FROM god_mode_ops.v_lee_master_screening_source
          WHERE parcel_id=title_parcel), 'title approval predating its source must hold';
  RAISE NOTICE 'Lee tax freshness, finite debt, and title approval timestamp checks passed';
END
$fixture$;
ROLLBACK;

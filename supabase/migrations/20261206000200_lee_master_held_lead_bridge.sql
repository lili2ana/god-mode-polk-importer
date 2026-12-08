-- Private staging bridge. These are HELD review leads, never outreach-ready leads.
-- The older county automation functions are deliberately not invoked here.
CREATE TABLE IF NOT EXISTS god_mode_ops.lee_held_lead_bridge (
  parcel_id text PRIMARY KEY REFERENCES god_mode_ops.lee_parcel_qualification_screening(parcel_id),
  property_id uuid NOT NULL REFERENCES public.properties(id),
  lead_id uuid NOT NULL UNIQUE REFERENCES public.leads(id),
  bridge_state text NOT NULL CHECK(bridge_state IN ('ACTIVE_HELD','REVOKED_HELD','MANUAL_CONTROL')),
  reason text NOT NULL,
  checked_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE god_mode_ops.lee_held_lead_bridge ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON god_mode_ops.lee_held_lead_bridge FROM PUBLIC,anon,authenticated;
GRANT SELECT,INSERT,UPDATE ON god_mode_ops.lee_held_lead_bridge TO service_role;

CREATE OR REPLACE VIEW god_mode_ops.v_lee_held_lead_source
WITH (security_invoker=true) AS
SELECT s.parcel_id,s.county,
  CASE
    WHEN s.evidence_screening_status IS DISTINCT FROM 'QUALIFIED_FOR_CONTACT_ENRICHMENT'
      THEN s.evidence_screening_status
    WHEN NOT COALESCE(s.geometry_verified AND s.fema_verified AND s.nwi_verified
      AND s.current_tax_verified AND s.current_delinquency_verified
      AND s.owner_value_verified AND s.title_access_verified,false)
      THEN 'HOLD_SOURCE_VERIFICATION'
    WHEN NOT COALESCE(g.source_checked_at BETWEEN now()-interval '90 days' AND now()
      AND p.parcel_id IS NOT NULL AND p.source_checked_at=g.source_checked_at
      AND f.source_checked_at BETWEEN g.source_checked_at AND now()
      AND fd.retrieved_at BETWEEN now()-interval '90 days' AND now()
      AND fd.product_id='NFHL_12071C'
      AND fd.source_url='https://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C'
      AND fd.layer_name='S_Fld_Haz_Ar'
      AND f.fema_coverage_pct>=99.5 AND NOT f.mixed_zones
      AND f.review_status='EVIDENCE_CAPTURED',false)
      THEN 'HOLD_FRESH_FEMA_GEOMETRY'
    WHEN EXISTS(SELECT 1 FROM god_mode_ops.fema_nfhl_source_quarantine q
      WHERE q.dataset_id=f.local_dataset_id AND extensions.ST_Intersects(p.geom,q.envelope))
      THEN 'HOLD_FEMA_SOURCE_QUARANTINE'
    WHEN NOT COALESCE(n.computed_at BETWEEN g.source_checked_at AND now()
      AND nd.retrieved_at BETWEEN now()-interval '90 days' AND now()
      AND nd.validated_at BETWEEN nd.retrieved_at-interval '1 day' AND now()
      AND nd.source_url='https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip'
      AND nd.spatial_scope='LEE_QUEUE_BBOX',false)
      THEN 'HOLD_FRESH_NWI'
    WHEN NOT COALESCE(s.tax_amount_due>0
      AND tx.report_generated_date BETWEEN current_date-90 AND current_date
      AND tx.loaded_at<=now(),false) THEN 'HOLD_POSITIVE_CURRENT_TAX_DEBT'
    WHEN NOT COALESCE(ov.source_checked_at BETWEEN now()-interval '90 days' AND now()
      AND ov.verified_at BETWEEN ov.source_checked_at AND now()
      AND ab.validation_status='VERIFIED_SOURCE'
      AND ab.source_url=ov.source_url AND ab.archive_sha256 ~ '^[a-f0-9]{64}$'
      AND ab.report_date BETWEEN current_date-90 AND current_date
      AND ab.valuation_year=ov.valuation_year,false)
      THEN 'HOLD_APPRAISER_BATCH_PROVENANCE'
    WHEN NOT COALESCE(ta.source_checked_at BETWEEN now()-interval '90 days' AND now()
      AND ta.verified_at BETWEEN ta.source_checked_at AND now(),false)
      THEN 'HOLD_FRESH_TITLE_ACCESS'
    ELSE 'READY_FOR_HELD_REVIEW'
  END AS bridge_reason
FROM god_mode_ops.v_lee_master_screening_source s
LEFT JOIN god_mode_ops.lee_parcel_geometry_evidence g USING(parcel_id)
LEFT JOIN god_mode_ops.lee_parcel_geometry_postgis p USING(parcel_id)
LEFT JOIN god_mode_ops.lee_parcel_fema_intersections f USING(parcel_id)
LEFT JOIN god_mode_ops.fema_nfhl_static_datasets fd ON fd.dataset_id=f.local_dataset_id
LEFT JOIN god_mode_ops.lee_parcel_nwi_intersections n USING(parcel_id)
LEFT JOIN god_mode_ops.nwi_static_datasets nd ON nd.dataset_id=n.dataset_id
LEFT JOIN god_mode_ops.lee_verified_owner_valuation ov USING(parcel_id)
LEFT JOIN god_mode_ops.lee_appraiser_import_batches ab ON ab.batch_id=ov.import_batch_id
LEFT JOIN god_mode_ops.lee_verified_title_access ta USING(parcel_id)
LEFT JOIN LATERAL (
  SELECT b.report_generated_date,b.loaded_at
  FROM god_mode_ops.lee_tax_report_import_observations o
  JOIN god_mode_ops.lee_tax_report_import_batches b USING(batch_id)
  WHERE o.parcel_id=s.parcel_id AND b.validation_status='VERIFIED_SOURCE'
  ORDER BY b.report_generated_date DESC,o.imported_at DESC LIMIT 1
) tx ON true;
REVOKE ALL ON god_mode_ops.v_lee_held_lead_source FROM PUBLIC,anon,authenticated;
GRANT SELECT ON god_mode_ops.v_lee_held_lead_source TO service_role;

CREATE OR REPLACE FUNCTION god_mode_ops.bridge_lee_master_to_held_leads(p_limit integer DEFAULT 100)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path='' AS $$
DECLARE r record; prop uuid; new_lead uuid;
  created integer:=0; revoked integer:=0; manual integer:=0; reheld integer:=0; changed integer;
  note constant text:='Managed Lee evidence review hold. No contact enrichment, CRM export, acquisition approval or outreach authorized.';
BEGIN
  PERFORM god_mode_ops.require_db_writes_enabled();
  IF current_user NOT IN ('postgres','service_role') THEN RAISE EXCEPTION 'backend only'; END IF;
  IF current_setting('god_mode.staging_project',true) IS DISTINCT FROM 'ltwqgkcblvtscgldxvjw'
    THEN RAISE EXCEPTION 'Pinned staging project required'; END IF;
  IF current_setting('transaction_isolation')<>'repeatable read'
    THEN RAISE EXCEPTION 'Repeatable-read transaction required'; END IF;
  IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 1000 THEN RAISE EXCEPTION 'p_limit must be 1..1000'; END IF;
  IF NOT pg_try_advisory_xact_lock(714426020) THEN RETURN '{"busy":true,"outreach_sent":0}'; END IF;

  -- Snapshot live source evidence, rather than the cached master eligibility flag.
  DROP TABLE IF EXISTS pg_temp.lee_held_bridge_snapshot;
  CREATE TEMP TABLE lee_held_bridge_snapshot ON COMMIT DROP AS
    SELECT * FROM god_mode_ops.v_lee_held_lead_source;
  LOCK TABLE public.leads IN SHARE ROW EXCLUSIVE MODE;

  -- Give up ownership when an operator changes the lead; never overwrite their status.
  UPDATE god_mode_ops.lee_held_lead_bridge b SET bridge_state='MANUAL_CONTROL',
    reason='EXISTING_LEAD_CHANGED',checked_at=now()
  FROM public.leads l WHERE l.id=b.lead_id AND b.bridge_state<>'MANUAL_CONTROL'
    AND (l.property_id<>b.property_id OR l.status NOT IN ('evidence_review_hold','evidence_expired_hold')
      OR l.outreach_status<>'held' OR l.priority<>0 OR l.notes IS DISTINCT FROM note);
  GET DIAGNOSTICS manual=ROW_COUNT;

  FOR r IN SELECT b.*,s.bridge_reason FROM god_mode_ops.lee_held_lead_bridge b
    LEFT JOIN pg_temp.lee_held_bridge_snapshot s USING(parcel_id)
    WHERE b.bridge_state<>'MANUAL_CONTROL'
  LOOP
    IF r.bridge_reason IS DISTINCT FROM 'READY_FOR_HELD_REVIEW' THEN
      UPDATE public.leads SET status='evidence_expired_hold'
        WHERE id=r.lead_id AND status='evidence_review_hold' AND outreach_status='held' AND notes=note;
      GET DIAGNOSTICS changed=ROW_COUNT; revoked:=revoked+changed;
      UPDATE god_mode_ops.lee_held_lead_bridge SET bridge_state='REVOKED_HELD',
        reason=coalesce(r.bridge_reason,'HOLD_SOURCE_ROW_MISSING'),checked_at=now() WHERE parcel_id=r.parcel_id;
    ELSE
      UPDATE public.leads SET status='evidence_review_hold'
        WHERE id=r.lead_id AND status='evidence_expired_hold' AND outreach_status='held' AND notes=note;
      GET DIAGNOSTICS changed=ROW_COUNT; reheld:=reheld+changed;
      UPDATE god_mode_ops.lee_held_lead_bridge SET bridge_state='ACTIVE_HELD',
        reason='READY_FOR_HELD_REVIEW',checked_at=now() WHERE parcel_id=r.parcel_id;
    END IF;
  END LOOP;

  FOR r IN SELECT s.* FROM pg_temp.lee_held_bridge_snapshot s
    WHERE s.bridge_reason='READY_FOR_HELD_REVIEW'
      AND NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_held_lead_bridge b WHERE b.parcel_id=s.parcel_id)
      -- Skip operator-owned leads and county conflicts BEFORE the batch limit,
      -- otherwise a full page of existing work can starve later new parcels.
      AND NOT EXISTS(SELECT 1 FROM public.properties p WHERE p.parcel_id=s.parcel_id
        AND (lower(p.county) NOT IN ('lee','lee county')
          OR EXISTS(SELECT 1 FROM public.leads l WHERE l.property_id=p.id)))
    ORDER BY s.parcel_id LIMIT p_limit
  LOOP
    prop:=NULL;
    INSERT INTO public.properties(parcel_id,county) VALUES(r.parcel_id,'Lee County')
      ON CONFLICT(parcel_id) DO NOTHING RETURNING id INTO prop;
    IF prop IS NULL THEN SELECT id INTO prop FROM public.properties
      WHERE parcel_id=r.parcel_id AND lower(county) IN ('lee','lee county'); END IF;
    IF prop IS NULL THEN CONTINUE; END IF; -- Never repurpose a property from another county.
    -- Coordinate with any other lead writer, without adding a global uniqueness rule.
    IF EXISTS(SELECT 1 FROM public.leads WHERE property_id=prop) THEN CONTINUE; END IF;
    INSERT INTO public.leads(property_id,status,priority,outreach_status,notes)
      VALUES(prop,'evidence_review_hold',0,'held',note) RETURNING id INTO new_lead;
    INSERT INTO god_mode_ops.lee_held_lead_bridge(parcel_id,property_id,lead_id,bridge_state,reason)
      VALUES(r.parcel_id,prop,new_lead,'ACTIVE_HELD','READY_FOR_HELD_REVIEW');
    created:=created+1;
  END LOOP;
  RETURN jsonb_build_object('created_held',created,'revoked_held',revoked,'reactivated_held',reheld,
    'operator_changes_preserved',manual,'outreach_sent',0,'crm_exports',0);
END $$;
REVOKE ALL ON FUNCTION god_mode_ops.bridge_lee_master_to_held_leads(integer) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION god_mode_ops.bridge_lee_master_to_held_leads(integer) TO service_role;

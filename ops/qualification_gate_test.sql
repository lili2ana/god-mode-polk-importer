do $$
declare
  qualifying_checks jsonb := '{"flood":{"result":"FOUND","features":[{"attributes":{"FLD_ZONE":"X","SFHA_TF":"F","ZONE_SUBTY":"AREA OF MINIMAL FLOOD HAZARD"}}]},"wetlands":{"result":"NOT_FOUND","feature_count":0},"road":{"result":"FOUND","paved_candidate_count":2},"legal":true,"distress":true,"initial_checks":true}';
  malformed jsonb;
  actual jsonb;
begin
  assert god_mode_ops.evaluate_gis_gate(
    '{"flood":{"result":"FOUND","features":[{"attributes":{"FLD_ZONE":"AE","SFHA_TF":"T"}}]},"wetlands":{"result":"NOT_FOUND"},"road":{"result":"FOUND","paved_candidate_count":2},"legal":false,"distress":false}') ->> 'status' = 'REJECTED_FLOOD_ZONE';
  assert god_mode_ops.evaluate_gis_gate(
    '{"flood":{"result":"ERROR"},"wetlands":{"result":"NOT_FOUND"},"road":{"result":"FOUND","paved_candidate_count":2},"legal":true,"distress":true}') ->> 'status' = 'HOLD';
  assert god_mode_ops.evaluate_gis_gate(
    '{"flood":{"result":"FOUND","features":[{"attributes":{"FLD_ZONE":"X","SFHA_TF":"F","ZONE_SUBTY":"AREA OF MINIMAL FLOOD HAZARD"}}]},"wetlands":{"result":"NOT_FOUND"},"road":{"result":"FOUND","paved_candidate_count":2},"legal":false,"distress":true}') ->> 'status' = 'HOLD';
  assert god_mode_ops.evaluate_gis_gate('{}')->>'status'='HOLD';
  assert god_mode_ops.evaluate_gis_gate(qualifying_checks) ->> 'status' = 'QUALIFIED_FOR_CONTACT_ENRICHMENT';
  for malformed in select value from jsonb_array_elements('["bad", [], {}, true, null, 0, -1]'::jsonb)
  loop
    actual := god_mode_ops.evaluate_gis_gate(jsonb_set(qualifying_checks, '{road,paved_candidate_count}', malformed));
    assert actual = '{"status":"HOLD","eligible_for_contact":false,"missing":["PAVED_ROAD"]}'::jsonb;
  end loop;
  for malformed in select value from jsonb_array_elements('[{}, "bad", true, null, 0]'::jsonb)
  loop
    actual := god_mode_ops.evaluate_gis_gate(jsonb_set(qualifying_checks, '{flood,features}', malformed));
    assert actual = '{"status":"HOLD","eligible_for_contact":false,"missing":["FLOOD"]}'::jsonb;
  end loop;
  perform set_config('god_mode.writes_enabled', '0', true);
  begin
    perform god_mode_ops.refresh_county_qualification();
    raise exception 'County qualification bypassed the disabled write guard';
  exception when sqlstate '55000' then
    assert sqlerrm = 'Database writes are currently disabled';
  end;
end $$;

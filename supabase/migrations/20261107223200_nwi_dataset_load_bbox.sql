-- Use the PR's canonical scope column. Historical NULL scope stays unknown.
DO $nwi_scope$
DECLARE
  old_scope boolean := EXISTS (
    SELECT 1 FROM pg_catalog.pg_attribute
    WHERE attrelid='god_mode_ops.nwi_static_datasets'::regclass
      AND attname='load_bbox' AND NOT attisdropped
  );
  pr_scope boolean := EXISTS (
    SELECT 1 FROM pg_catalog.pg_attribute
    WHERE attrelid='god_mode_ops.nwi_static_datasets'::regclass
      AND attname='import_scope' AND NOT attisdropped
  );
BEGIN
  IF old_scope AND pr_scope THEN
    RAISE EXCEPTION 'Both NWI scope columns exist; reconcile their provenance before migration';
  ELSIF old_scope THEN
    ALTER TABLE god_mode_ops.nwi_static_datasets RENAME COLUMN load_bbox TO import_scope;
  ELSIF NOT pr_scope THEN
    ALTER TABLE god_mode_ops.nwi_static_datasets ADD COLUMN import_scope extensions.geometry(Polygon,4326);
  END IF;
END
$nwi_scope$;

-- A verified header-only export is a legitimate zero-result report.
-- Preserve source, checksum, provenance and status restrictions.
ALTER TABLE god_mode_ops.lee_tax_report_import_batches
  DROP CONSTRAINT IF EXISTS lee_tax_report_import_batches_row_count_check,
  ADD CONSTRAINT lee_tax_report_import_batches_row_count_check CHECK(row_count>=0);

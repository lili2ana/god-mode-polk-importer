-- Upgrade the installed master view without replacing its branch-specific spatial
-- predicates or changing output columns, grants, or screening precedence.
DO $master_tax_title$
DECLARE
  definition text;
  original text;
  rule record;
  installed_count integer;
BEGIN
  PERFORM set_config('search_path','pg_catalog',true);
  original := pg_get_viewdef('god_mode_ops.v_lee_master_screening_source'::regclass,true);
  definition := original;

  FOR rule IN
    SELECT * FROM (VALUES
      ('report freshness',
       $old$tax\.report_generated_date\s*>=\s*\(CURRENT_DATE\s*-\s*90\)$old$,
       $installed$tax\.report_generated_date\s*>=\s*\(CURRENT_DATE\s*-\s*90\)\s+AND\s+tax\.report_generated_date\s*<=\s*CURRENT_DATE$installed$,
       '(tax.report_generated_date BETWEEN CURRENT_DATE-90 AND CURRENT_DATE)', 2),
      ('finite positive debt',
       $old$AND\s+tax\.delinquent_claimed\s+AND$old$,
       $installed$tax\.amount_due\s*>\s*0(::numeric)?\s+AND\s+tax\.amount_due\s*<\s*'Infinity'::numeric$installed$,
       $new$AND tax.delinquent_claimed
         AND COALESCE(tax.amount_due>0 AND tax.amount_due<'Infinity'::numeric,false) AND$new$, 1),
      ('title approval sequence',
       $old$ta\.verified_at\s+IS\s+NOT\s+NULL$old$,
       $installed$ta\.verified_at\s*>=\s*ta\.source_checked_at\s+AND\s+ta\.verified_at\s*<=\s*now\(\)$installed$,
       '(ta.verified_at BETWEEN ta.source_checked_at AND now())', 1)
    ) AS rules(name, old_pattern, installed_pattern, replacement, expected_count)
  LOOP
    installed_count := regexp_count(definition,rule.installed_pattern);
    IF installed_count=rule.expected_count THEN
      CONTINUE;
    END IF;
    IF installed_count<>0 OR regexp_count(definition,rule.old_pattern)<>rule.expected_count THEN
      RAISE EXCEPTION 'Unexpected Lee master view for %; no predicates changed',rule.name;
    END IF;
    definition := regexp_replace(definition,rule.old_pattern,rule.replacement,'g');
  END LOOP;

  IF definition<>original THEN
    EXECUTE 'CREATE OR REPLACE VIEW god_mode_ops.v_lee_master_screening_source '
      || 'WITH (security_invoker=true) AS ' || definition;
  END IF;
END
$master_tax_title$;

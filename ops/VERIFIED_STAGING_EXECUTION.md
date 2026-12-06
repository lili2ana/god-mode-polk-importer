# Lee staging execution

The `Lee verified staging execution` workflow runs weekly on Sunday at 08:17 UTC
after merge, and can be dispatched manually. Its initial branch push also runs it.
Daily geometry acquisition, master screening and read-only monitoring continue.

Each execution tests the deployed five write guards in a transaction that rolls
back, captures exact aggregate counts, downloads the current official FEMA and
Florida NWI archives independently, and recomputes held staging evidence. It
does not reuse a dataset merely because its status says VALIDATED. Refreshing a
matching archive rebuilds its spatial subset; interrupted NWI loads remain
LOADING. FEMA pagination advances past parcels without adequate coverage.

The final report runs even after a source failure. Its JSON artifacts and job
summary distinguish job outcome, missing evidence, and contact eligibility.
`BLOCKED_INCOMPLETE_EVIDENCE` is not successful ingestion. NWI mapping remains
advisory and FEMA incomplete coverage remains unresolved.

The scheduled write-guard check now uses the established staging-only database
URL instead of the separate failing password. It tests deployed definitions,
without overwriting routines or changing credentials.

No production activation, CRM lead materialization, seller outreach, source
attestation, or title/access approval is performed. Official GovHub export and
LeePA report-date verification remain separate prerequisites; their existing
manual import workflow must not manufacture those confirmations.

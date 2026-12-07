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

## Invalid FEMA source features

Invalid polygon rings are never repaired. Their original WKB hashes, source
feature IDs, validity reasons and conservative bounding envelopes are stored
in private `fema_nfhl_source_quarantine`. Intersection candidates overlapping
any quarantined envelope are excluded and retain missing-evidence holds.
Geometry with no safe finite regional envelope aborts the entire import.
An explicit source refresh invalidates current parcel FEMA results before
recomputation, so results from an older snapshot cannot clear a newly held parcel.

The FEMA-only verification branch runs the same workflow without reimporting
the already completed wetlands layer. The main schedule still runs both layers.


## Native official source execution

The daily native-source workflow downloads the official LeePA monthly archive and
latest linked current/prior final annual roll. Current owner/site fields and the
explicit-year just value must reconcile exactly. Source export dates, both archive
hashes, documented row counts and HTTP publication metadata are retained. This is
appraiser-source verification, never deed vesting, authority or market value.

The tax job uses official public GovHub report controls for the prior-year
Delinquent Real Property report, Unpaid balance, any certificate/deed status. It
requires the native layout and CSV count to match the visible result count. A
human-verification screen stops the job; no challenge bypass or email export is
used. Native UNPAID labels remain UNPAID. Certificate redemption and deed status
are retained; active distress requires separate reconciliation. Missing targets
receive UNKNOWN, never PAID. Raw files remain temporary and are not CI artifacts.

The held-lead bridge reads live evidence in a repeatable-read transaction. It
creates only evidence_review_hold / held rows. Expiry revokes managed rows;
operator edits and existing leads are preserved. Synthetic positive, duplicate,
expiry, override and batch-progress checks run in staging and roll back.

Run manifests and aggregate outcomes are stored as Actions artifacts. The daily
source workflow runs at 08:37 UTC. Existing weekly spatial execution remains
enabled; source defects remain visible as incomplete evidence. Production and
seller outreach remain outside this staging execution.

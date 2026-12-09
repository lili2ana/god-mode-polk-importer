# Lee qualification evidence intake

The recurring tax browser task collects official reports. GitHub checks freshness,
current target coverage and held-lead behavior. This phase adds a private work
queue for older tax certificate observations and recorded documents. It does not
approve active distress, deed ownership, signatory authority or legal access.

Only Supabase staging `ltwqgkcblvtscgldxvjw` is supported. Use the dedicated staging
connection helper or the connector pinned to that project. A session setting or
database name alone does not prove the destination. General pipeline writes stay
disabled; private intake requires a separate transaction-local authorization.

## Older-year tax report

Observe the ordinary official GovHub browser report, its exact filters and its
physical row count. Download the original CSV. Keep a fresh current-target owner
snapshot from staging, including missing owner rows. Prepare the plan with:

```text
python prepare_lee_distress_intake.py --csv <original.csv> --visible-count <count> --tax-year 2024 --observed-at <download-UTC-time> --owner-snapshot-json <snapshot.json> --output-dir <new-private-directory> --observed-official-ui
```

The current portfolio's historical claim year is 2024. Preserve that source
lineage when adding later years. The report is Delinquent Real Property, with
certificate and deed filters Any and balance Unpaid. Source count, selected year,
all 20 native columns, exact parcel identities, original byte hash and a capture
within 60 minutes on the same UTC day are checked before preparing any SQL.

Verify every plan file against its manifest and execute numbered SQL files in
order. Every chunk locks and rechecks the exact current target scope. A replay is
idempotent; conflicting records or extraction payloads remain separate evidence.
Partial captures cannot pass the final validator or the independent receipt
check. A failed chunk stops dependent execution until the database state is read.

```text
python check_lee_qualification_intake_receipt.py --output <aggregate-receipt.json>
```

The independent check uses a read-only connection. It requires full current scope
exactly once, source age at most 26 hours, matching capture/hash/year/filters and
all approval flags false. It confirms intake, including held or absent records.
An absent report row means unknown. Duplicate bill/certificate rows remain held.

April 1 after the tax year is only a preliminary earliest statutory baseline.
The original-notice exception and actual delinquency date are not established by
this CSV. Issuance date, current account reconciliation, redemption/release search,
and current certificate evidence remain explicit work items.

## Ownership binding and review queue

The server replaces caller-supplied ownership comparisons with a snapshot from a
fresh verified appraiser row and its source batch. Exact tax-roll name equality is
only a name comparison. The private `v_lee_qualification_review_queue` rechecks the
live owner, batch, source version and freshness. A later name/batch/source change
invalidates the historical comparison. Conflicting latest records remain visible;
the queue does not silently pick one. No intake routine writes master eligibility,
verified distress/title, CRM status or outreach.

## Recorded documents

Retrieve an actual official record before preparing intake. Generic search pages,
invented document URLs, stale search previews and OCR snippets are not documents.
The existing `ops/recorded_document_review.py` extracts page-indexed candidates.
Use `prepare_lee_qualification_intake.py --help` to bind that review to the original
document, exact record URL, instrument reference, current target and capture time.

The preparer checks original bytes, review hash, page count and excerpt bounds,
and rejects preapproved claims. SQL and hash-only receipts stay in a private local
directory. PDF inspection requires Poppler; JPEG/TIFF inspection also requires
Pillow. Every intake remains REVIEW_REQUIRED, with title, legal access and exact
frontage false. Subsequent easements, vacations, restrictions, vesting and release
records still require reconciliation before any separate approval decision.

Public Clerk access conditions or an actual browser challenge may require user
action. Do not bypass them, buy bulk access, contact a provider, or invent proof.

Existing local attachments use `prepare_lee_local_record_intake.py` and the
distinct `local_clerk_attachment` source kind. Windows download metadata is an
unverified source claim; signed query parameters are removed. Local inspection
time is never presented as a fresh official download. Both evidence and receipt
must retain LOCAL_ATTACHMENT_UNVERIFIED and observed_official_download=false.
This route also requires an exact current target and cannot add a parcel to the
automated batch. The local PB 15 PG 100 file belongs to an older Floyd Avenue
case outside the current target registry; its review remains a separate artifact.

## Verification

The daily native-source workflow runs the parser/receipt tests and both deployed
intake/queue rollback fixtures, then checks the latest browser source receipts.
The weekly spatial workflow also runs the fixtures. Rollback fixtures use
synthetic parcel identities and never retain approvals or contact records.

Aggregate execution artifacts report intake counts separately from qualification.
A successful scheduled source ingestion is not confirmation of an automated
acquisition or seller outreach process.

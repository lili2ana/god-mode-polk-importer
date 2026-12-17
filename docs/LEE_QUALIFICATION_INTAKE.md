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

The current owner snapshot can also be passed as an in-memory JSON envelope to
the preparer or piped into the CLI with `--owner-snapshot-json -`, avoiding an
extra bulk owner file. Standard input is bounded to 25 MB and rejects duplicate
keys and non-object envelopes. The staging project, Lee County, aware capture
time within 60 minutes and exact current target-scope checks remain mandatory.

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

On December 9, 2026 the user specifically authorized the Lee Clerk conditions,
which were accepted through the ordinary public browser. The first current-target
capture retrieved PB 15 page 58 and four deeds (2013000001541, 2014000020644,
2021000291946, 2022000137138): eleven original source-page images from five
instruments. All images were hashed and visually reviewed before private intake.
No OCR result or current title/access clearance was asserted.

The exact observed GetDocumentImage URL route requires a positive document ID,
explicit source page, index zero, normal image type, zero rotation and the public
display time. Duplicate, authentication and signed parameters are rejected. Every
image receipt retains original image page count one, source document total pages,
selected source pages, instrument number, recording date and index cutoff. A
selected plat page 58 of 101 must never be reported as the entire recorded plat.

The pilot's 2021 and 2022 first-indexed legal descriptions referred to other lots
in multi-parcel deeds. Their exhibits expressly include the pilot. Index matching
alone cannot reconcile a deed. The 2014 intermediate deed likewise includes the
pilot in its exhibit; reported transaction prices cover multiple parcels and do
not establish an individual parcel price. The Clerk's displayed verified index
cutoff was November 29, 2026, retained as a limitation rather than a claim that no
later document exists.

`lee_clerk_lookup_queue.py` prepares bounded lookup hints from the official
monthly archive and current verified target/owner snapshot. It does not guess
record URLs or certify vesting. Search those hints through the ordinary Clerk UI,
read every deed/exhibit page, then prepare intake with the observed image URL and
validated source-page metadata. `check_lee_clerk_intake_receipt.py` independently
checks the archive and reports full deed coverage separately from selected plat
pages. Successful archival intake never approves current title or seller contact.

Existing local attachments use `prepare_lee_local_record_intake.py` and the
distinct `local_clerk_attachment` source kind. Windows download metadata is an
unverified source claim; signed query parameters are removed. Local inspection
time is never presented as a fresh official download. Both evidence and receipt
must retain LOCAL_ATTACHMENT_UNVERIFIED and observed_official_download=false.
This route also requires an exact current target and cannot add a parcel to the
automated batch. The local PB 15 PG 100 file belongs to an older Floyd Avenue
case outside the current target registry; its review remains a separate artifact.

## County GIS source comparison

On December 10, 2026 the legacy county ParcelAddress and Data Explorer MapServer
routes returned HTTP 500 HTML responses for layer metadata and empty queries.
The current [county Data Explorer web map](https://www.arcgis.com/home/item.html?id=6d85256505674998a599e1e68ed4991f)
publishes its Parcels layer through the
[official Lee County Parcels service](https://www.arcgis.com/home/item.html?id=a69c335ad6e54fc0872f7ed47208f11e).
That item identifies LeeCountyFLGIS as publisher, LCPA as data maintainer, and
nightly synchronization as its update process.

`lee_source_reconciliation.py` validates the official publisher, pinned service
URL, current web-map layer link, STRAP schema and data-version metadata before
querying. The report identifies one active county-hosted parcel comparison and
lists the two previous routes as migration provenance. The independent LCPA
parcel-fabric comparison remains separate. Source failures retain a failing
status. HTTP errors also include their response status and effective source path;
private query strings stay out of reports.

Current absence claims also require the hosted layer's `dataLastEditDate` to be
within 26 hours. That field records a data edit; it is not an independent nightly
refresh receipt. A fresh GET or later metadata/schema edit cannot renew old data.
An older timestamp, including on a quiet day with no changes, remains an explicit
source failure until recent data or authoritative refresh evidence is available.

The December 10 read-only proof queried all 666 original unresolved IDs through
nine successful HTTP 200 batches: zero exact single matches, zero ambiguous
matches and 666 without an exact match. A separate known current target returned
one exact match as a positive control. The source comparison completed; those 666
identities remain unresolved. Their registry IDs and holds are preserved, and
FEMA quarantine receives no changes or clearance from this check.

The native-source workflow also runs on `codex/tax-source-recovery` when the
reconciliation implementation or its tests change. A branch push verifies that
change; scheduled source collection requires its own observed execution receipt.

## Verification

The daily native-source workflow runs the parser/receipt tests and both deployed
intake/queue rollback fixtures, then checks the latest browser source receipts.
The weekly spatial workflow also runs the fixtures. Rollback fixtures use
synthetic parcel identities and never retain approvals or contact records.

Aggregate execution artifacts report intake counts separately from qualification.
A successful scheduled source ingestion is not confirmation of an automated
acquisition or seller outreach process.

"""Prepare held intake for an existing local Clerk attachment, without remote proof.

Windows download metadata is an unverified source claim. Signed query strings are
never persisted. Observation time means local inspection, not a fresh download.
"""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit,urlunsplit

from prepare_lee_browser_tax_import import read_targets,sql_literal
from prepare_lee_qualification_intake import (PROJECT,MAX_DOCUMENT_BYTES,MAX_REVIEW_BYTES,
    _unique_object,_json_sql,inspect_document,validate_review)

MODE='LEE_LOCAL_CLERK_ATTACHMENT_REVIEW_V1'
PROVENANCE='LOCAL_ATTACHMENT_UNVERIFIED'
HOST='1leecountyclerkfl-govqa.s3.amazonaws.com'


def parse_zone_origin(raw):
    if not isinstance(raw,str) or len(raw)>30000:raise ValueError('Download metadata missing or excessive')
    values=[line.split('=',1)[1] for line in raw.splitlines() if line.startswith('HostUrl=')]
    if len(values)!=1:raise ValueError('One original attachment source claim is required')
    u=urlsplit(values[0])
    if (u.scheme!='https' or u.hostname!=HOST or u.username or u.password or u.port not in (None,443)
        or not re.fullmatch('/[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}[.]pdf',u.path)):
        raise ValueError('Existing Lee Clerk attachment origin is not recognized')
    return urlunsplit(('https',HOST,u.path,'','')),hashlib.sha256(raw.encode()).hexdigest()


def read_zone_origin(document):
    return parse_zone_origin(Path(str(document)+':Zone.Identifier').read_text(encoding='utf-8-sig'))


def prepare_plan(document,review_json,parcel,reference,targets_json,output_dir,
                 observed_existing_local=False,now=None):
    if observed_existing_local is not True:raise ValueError('Existing local file inspection must be observed')
    now=now or datetime.now(timezone.utc)
    if not isinstance(now,datetime) or now.tzinfo is None:raise ValueError('An aware local inspection clock is required')
    now=now.astimezone(timezone.utc)
    if parcel not in read_targets(targets_json):raise ValueError('Exact current target required')
    if not isinstance(reference,str) or not 1<=len(reference.strip())<=300 or '\x00' in reference:
        raise ValueError('Instrument reference required')
    document=Path(document).resolve(strict=True);before=document.stat()
    if not document.is_file() or not 10<=before.st_size<=MAX_DOCUMENT_BYTES:raise ValueError('Invalid original document')
    raw=document.read_bytes();digest=hashlib.sha256(raw).hexdigest()
    origin,zone_digest=read_zone_origin(document)
    pages,mime=inspect_document(document,raw)
    review_path=Path(review_json)
    if not review_path.is_file() or not 2<=review_path.stat().st_size<=MAX_REVIEW_BYTES:raise ValueError('Invalid review file')
    review_raw=review_path.read_bytes()
    review=json.loads(review_raw.decode('utf-8-sig'),object_pairs_hook=_unique_object)
    candidates=validate_review(review,parcel,reference,origin,digest,pages)
    if hashlib.sha256(document.read_bytes()).hexdigest()!=digest or document.stat().st_mtime_ns!=before.st_mtime_ns:
        raise ValueError('Original document changed during inspection')
    receipt=dict(mode=MODE,project_id=PROJECT,provenance_status=PROVENANCE,
        observed_official_download=False,local_observed_at=now.isoformat(),remote_download_at=None,
        source_claim_origin=origin,source_claim_method='UNVERIFIED_WINDOWS_ZONE_IDENTIFIER',
        source_metadata_sha256=zone_digest,original_file_name=document.name,
        original_file_mtime_observation=datetime.fromtimestamp(before.st_mtime,timezone.utc).isoformat(),
        original_document_sha256=digest,original_document_bytes=len(raw),original_page_count=pages,
        document_mime=mime,extracted_review_sha256=hashlib.sha256(review_raw).hexdigest())
    evidence=dict(review,provenance_status=PROVENANCE,observed_official_download=False,
        source_capture_meaning='LOCAL_FILE_INSPECTION_ONLY',title_verified=False,
        owner_match_verified=False,remote_source_authenticated=False,parcel_match_verified=False)
    sql=("BEGIN ISOLATION LEVEL REPEATABLE READ;\nSET LOCAL statement_timeout='60s';\n"
        "SET LOCAL god_mode.staging_project='"+PROJECT+"';\nSET LOCAL god_mode.writes_enabled='0';\n"
        "SET LOCAL god_mode.intake_writes_enabled='1';\n"
        "INSERT INTO god_mode_ops.lee_recorded_document_intake\n"
        "(parcel_id,source_name,source_url,instrument_reference,source_sha256,document_sha256,"
        "source_capture_at,source_receipt,evidence,evidence_candidates) VALUES("+
        ','.join((sql_literal(parcel),"'local_clerk_attachment'",sql_literal(origin),sql_literal(reference),
            sql_literal(digest),sql_literal(digest),sql_literal(now.isoformat())+'::timestamptz',
            _json_sql(receipt),_json_sql(evidence),_json_sql(candidates)))+") ON CONFLICT DO NOTHING;\nCOMMIT;\n")
    out=Path(output_dir)
    if out.exists():raise ValueError('Use a new private output directory')
    out.mkdir(parents=True)
    plan=out/'000_local_attachment_intake.sql';plan.write_text(sql,encoding='utf-8',newline='\n')
    manifest=dict(receipt,status='PREPARED_LOCAL_ATTACHMENT_REVIEW',evidence_candidates=len(candidates),
        qualifying_distress=0,title_or_access_approved=0,outreach_sent=0,
        sql_files=[dict(name=plan.name,sha256=hashlib.sha256(plan.read_bytes()).hexdigest())])
    (out/'source_receipt.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    return manifest


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('document','review-json','parcel','reference','targets-json','output-dir'):p.add_argument('--'+name,required=True)
    p.add_argument('--observed-existing-local',action='store_true');a=p.parse_args()
    print(json.dumps(prepare_plan(a.document,a.review_json,a.parcel,a.reference,a.targets_json,a.output_dir,a.observed_existing_local),sort_keys=True))


if __name__=='__main__':main()

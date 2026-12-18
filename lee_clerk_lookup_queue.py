"""Build bounded Clerk lookup hints from exact current staging parcel identities.

No network, database, Clerk URL construction or approval is performed. Monthly
sale references cover only the latest four sales over $100, not current vesting.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
import zipfile

from lee_appraiser_native import (MONTHLY_URL, MONTHLY_REQUIRED, MAX_ZIP_BYTES,
    NativeAppraiserError, _data_date, _members, _reader, normalize_strap,
    sha256_file, source_url_allowed)
from prepare_lee_browser_tax_import import PROJECT
from prepare_lee_qualification_intake import (CLERK_IMAGE_PATH, MAX_DOCUMENT_BYTES,
    MODE as CAPTURE_MODE, _reject_approval_claims, validate_record_url, validate_review,
    validate_source_metadata)

MODE = 'LEE_CLERK_LOOKUP_HINTS_V1'
MAX_SOURCE_AGE_DAYS = 45
MAX_SNAPSHOT_AGE_HOURS = 26
MAX_CAPTURE_AGE_HOURS = 26
ESTATE_DOCUMENT_TYPES = {
    'WILL', 'LAST WILL AND TESTAMENT', 'ORDER ADMITTING WILL TO PROBATE',
    'LETTERS OF ADMINISTRATION', 'LETTERS TESTAMENTARY',
    'ORDER OF SUMMARY ADMINISTRATION', 'PERSONAL REPRESENTATIVE DEED',
}
SALES_CODE_URL = 'https://www.leepa.org/Docs/Codes/salequalcodes_aft01012020.pdf'


def timestamp(value):
    value = datetime.fromisoformat(value.replace('Z','+00:00')) if isinstance(value,str) else value
    if not isinstance(value,datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('An aware source timestamp is required')
    return value.astimezone(timezone.utc)


def _json(path, maximum=25_000_000):
    path = Path(path)
    if not path.is_file() or not 2 <= path.stat().st_size <= maximum:
        raise ValueError('Source JSON is missing or excessive')
    def unique(pairs):
        obj = {}
        for key,value in pairs:
            if key in obj: raise ValueError('JSON contains a duplicate field')
            obj[key] = value
        return obj
    raw = path.read_bytes()
    return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=unique),hashlib.sha256(raw).hexdigest()


def _snapshot(path, now, project_id):
    if project_id != PROJECT:
        raise ValueError('Pinned staging project required')
    in_memory = isinstance(path,dict)
    if in_memory:
        data = path
        try:
            canonical = json.dumps(data,sort_keys=True,separators=(',',':'),ensure_ascii=True,
                                   allow_nan=False).encode('utf-8')
        except (ValueError,TypeError) as exc:
            raise ValueError('In-memory snapshot must be finite JSON data') from exc
        if not 2<=len(canonical)<=25_000_000:
            raise ValueError('In-memory snapshot exceeds its size cap')
        digest = hashlib.sha256(canonical).hexdigest()
        checked = timestamp(data.get('checked_at'))
        if data.get('county')!='Lee County':
            raise ValueError('In-memory snapshot must explicitly identify Lee County')
    else:
        data,digest = _json(path)
        checked = datetime.fromtimestamp(Path(path).stat().st_mtime,timezone.utc)
    if isinstance(data,dict):
        if data.get('project_id') != PROJECT or data.get('county','Lee County') != 'Lee County':
            raise ValueError('Snapshot identifies another project or county')
        checked = timestamp(data.get('checked_at',checked))
        data = data.get('rows')
    if not now-timedelta(hours=MAX_SNAPSHOT_AGE_HOURS) <= checked <= now:
        raise ValueError('Current target/owner snapshot must be within 26 hours')
    if not isinstance(data,list) or not 1 <= len(data) <= 100000:
        raise ValueError('Current target/owner snapshot must contain 1..100000 rows')
    targets = {}
    for row in data:
        if not isinstance(row,dict) or row.get('county','Lee County') != 'Lee County':
            raise ValueError('Exact Lee County target rows required')
        raw = row.get('parcel_id')
        if not isinstance(raw,str) or not re.fullmatch(r'[A-Za-z0-9 .-]{17,100}',raw):
            raise ValueError('Invalid exact target parcel identity')
        strap = normalize_strap(raw)
        if strap in targets:
            raise ValueError('Duplicate or ambiguous target STRAP')
        targets[strap] = row
    return targets,dict(project_id=PROJECT,checked_at=checked.isoformat(),sha256=digest,
        integrity_hash_kind='CANONICAL_JSON_SHA256' if in_memory else 'SOURCE_FILE_BYTES_SHA256',
        target_count=len(targets))


def _source(path, manifest_path, targets, now):
    manifest,_ = _json(manifest_path,1_000_000)
    if isinstance(manifest,dict) and 'monthly' in manifest:
        manifest = manifest['monthly']
    if not isinstance(manifest,dict): raise ValueError('Monthly source manifest required')
    if manifest.get('source_url') != MONTHLY_URL or not source_url_allowed(manifest.get('source_url')):
        raise ValueError('Exact official monthly archive URL required')
    for key in ('archive_sha256','layout_sha256'):
        if not isinstance(manifest.get(key),str) or not re.fullmatch('[a-f0-9]{64}',manifest[key]):
            raise ValueError('Verified archive and field-layout hashes required')
    expected = manifest.get('source_rows')
    if type(expected) is not int or not 1 <= expected <= 1_500_000:
        raise ValueError('Verified monthly source row count required')
    source_date = date.fromisoformat(manifest.get('source_export_date',''))
    if not now.date()-timedelta(days=MAX_SOURCE_AGE_DAYS) <= source_date <= now.date():
        raise ValueError('Monthly source export is stale or in the future')
    path = Path(path)
    before = path.stat()
    if not path.is_file() or not 1 <= before.st_size <= MAX_ZIP_BYTES:
        raise ValueError('Bounded monthly source archive required')
    if sha256_file(path) != manifest['archive_sha256']:
        raise ValueError('Monthly source archive hash differs from verified receipt')
    found = {}
    with zipfile.ZipFile(path) as archive:
        members = _members(archive)
        data_members = [n for n in members if re.fullmatch(r'LCPA\d{4}\.txt',n)]
        if len(data_members)!=1 or set(members)!={data_members[0],'Field List.txt'}:
            raise NativeAppraiserError('Unexpected native monthly archive inventory')
        member = data_members[0]
        if manifest.get('data_member') != member or _data_date(members[member],now.date()) != source_date.isoformat():
            raise ValueError('Monthly source member/export year differs from verified receipt')
        layout_raw = archive.read('Field List.txt')
        if hashlib.sha256(layout_raw).hexdigest() != manifest['layout_sha256']:
            raise ValueError('Native field layout differs from verified receipt')
        layout = layout_raw.decode('utf-8-sig')
        required = MONTHLY_REQUIRED | {'FolioID','ShortLegal'} | {
            f'Sale{n}{suffix}' for n in range(1,5) for suffix in ('Date','Amount','VI','TC','TOC','ORlocator')}
        if (any(token not in layout for token in ('Tab Delimited','Field Names Are In The First Row',
                'ALL VALUES ARE FROM THE MOST RECENT TAX ROLL','> $100.00','Original Record'))
                or any(field.lower() not in layout.lower() for field in required)):
            raise ValueError('Documented parcel/sale field mapping required')
        stream,reader = _reader(archive,member,'\t',required)
        count = 0
        with stream:
            for row in reader:
                count += 1
                if count>expected or None in row or any(v is None for v in row.values()):
                    raise ValueError('Monthly source count/layout mismatch')
                strap = normalize_strap(row['Strap'])
                if strap not in targets: continue
                if strap in found: raise ValueError('Duplicate exact parcel in monthly source')
                found[strap] = row
        if count != expected: raise ValueError('Monthly source count differs from verified receipt')
    after = path.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns) or sha256_file(path)!=manifest['archive_sha256']:
        raise ValueError('Monthly archive changed during validation')
    proof = {key:manifest[key] for key in ('source_url','archive_sha256','data_member',
                                          'source_export_date','layout_sha256','source_rows')}
    proof.update(local_integrity_checked_at=now.isoformat(),matched_current_targets=len(found),
        downloaded_at=manifest.get('downloaded_at'),http_last_modified=manifest.get('http_last_modified'))
    return found,proof


def _capture_history(path, targets, now):
    if path is None: return {},0
    rows,_ = _json(path)
    if isinstance(rows,dict):
        if rows.get('project_id') != PROJECT: raise ValueError('Clerk receipt snapshot identifies another project')
        rows = rows.get('rows')
    if not isinstance(rows,list) or len(rows)>100000: raise ValueError('Bounded Clerk intake rows required')
    exact = {row['parcel_id'] for row in targets.values()}
    latest_pages = {}; history = {}; ignored = 0
    for row in rows:
        receipt = row.get('source_receipt',{}) if isinstance(row,dict) else {}
        try:
            if (row.get('parcel_id') not in exact or row.get('source_name')!='official_clerk'
                    or receipt.get('project_id')!=PROJECT or receipt.get('mode')!=CAPTURE_MODE
                    or receipt.get('source_name')!='official_clerk'
                    or type(receipt.get('version')) is not int or receipt['version']!=1
                    or type(row.get('source_capture_version')) is not int or row['source_capture_version']!=1
                    or receipt.get('observed_official_record') is not True):
                raise ValueError('Not a current scoped official Clerk capture')
            capture = timestamp(row.get('source_capture_at'))
            if capture>now: raise ValueError('Future capture')
            if timestamp(receipt.get('source_capture_at')) != capture:
                raise ValueError('Capture receipt time differs')
            url = validate_record_url(row.get('source_url'))
            if receipt.get('source_url') != url or urlsplit(url).path!=CLERK_IMAGE_PATH:
                raise ValueError('Exact observed page-image source required')
            digest = row.get('document_sha256')
            if (not isinstance(digest,str) or not re.fullmatch('[a-f0-9]{64}',digest)
                    or row.get('source_sha256')!=digest or receipt.get('original_document_sha256')!=digest
                    or any(not isinstance(value,str) or not re.fullmatch('[a-f0-9]{64}',value)
                        for value in (row.get('source_capture_sha256'),row.get('payload_sha256'),
                                      receipt.get('extracted_review_sha256')))):
                raise ValueError('Source hash differs')
            reference = row.get('instrument_reference')
            if (not isinstance(reference,str) or not 1<=len(reference)<=300 or reference!=reference.strip()
                    or any(ord(char)<32 for char in reference) or receipt.get('instrument_reference')!=reference):
                raise ValueError('Instrument receipt differs')
            evidence = row.get('evidence')
            flags = ('title_verified','legal_access_verified','exact_frontage_verified','owner_match_verified')
            if (not isinstance(evidence,dict) or row.get('verification_status')!='REVIEW_REQUIRED'
                    or any(item.get(flag) is not False for item in (row,receipt,evidence) for flag in flags)
                    or evidence.get('current_restrictions_checked') is not False
                    or type(receipt.get('original_page_count')) is not int or receipt['original_page_count']!=1
                    or type(receipt.get('original_document_bytes')) is not int
                    or not 10<=receipt['original_document_bytes']<=MAX_DOCUMENT_BYTES
                    or receipt.get('document_mime') not in {'image/png','image/jpeg','image/tiff','application/pdf'}):
                raise ValueError('Single-page capture and mandatory review holds required')
            _reject_approval_claims(receipt)
            review = dict(evidence,parcel_id=row['parcel_id'],instrument_reference=reference,
                document_url=url,document_sha256=digest,evidence_candidates=row.get('evidence_candidates'))
            validate_review(review,row['parcel_id'],reference,url,digest,1)
            metadata = validate_source_metadata(receipt,url,1)
            if metadata!=validate_source_metadata(evidence,url,1):
                raise ValueError('Receipt and evidence source metadata differ')
            if (receipt.get('observed_official_download') is False
                    or any(item.get('provenance_status')=='LOCAL_ATTACHMENT_UNVERIFIED' for item in (receipt,evidence))):
                raise ValueError('Local provenance is not an observed official capture')
            parcel = row['parcel_id']
            state = history.setdefault(parcel,dict(last_capture=capture,complete_deeds=[],estate_hints=[]))
            state['last_capture'] = max(state['last_capture'],capture)
            doc_type = metadata.get('clerk_document_type')
            doc_type = ' '.join(doc_type.upper().split()) if doc_type else None
            binding = (row.get('owner_source_batch_id'),row.get('owner_source_checked_at'),
                       row.get('owner_name_snapshot'),metadata.get('lookup_monthly_references_sha256'))
            key = (parcel,int(metadata['source_document_id']),metadata['source_page_numbers'][0])
            item = dict(reference=reference,total=metadata['source_document_total_pages'],
                        doc_type=doc_type,binding=binding,last_capture=capture,
                        record_date=metadata.get('record_date'))
            if key not in latest_pages or capture>latest_pages[key][0]['last_capture']:
                latest_pages[key] = [item]
            elif capture==latest_pages[key][0]['last_capture']:
                latest_pages[key].append(item)
        except (ValueError,TypeError,AttributeError):
            ignored += 1
    groups = {}
    for key,items in latest_pages.items():
        groups.setdefault(key[:2],[]).append((key[2],items))
    for key,pages in groups.items():
        if any(len(items)!=1 for _,items in pages): continue
        items = [items[0] for _,items in pages]
        first = items[0]
        if any(any(item[field]!=first[field] for field in ('reference','total','doc_type','binding'))
               for item in items): continue
        if (first['doc_type'] in ESTATE_DOCUMENT_TYPES
                and all(item['record_date'] == first['record_date'] for item in items)):
            covered = {page for page,_ in pages}
            history[key[0]]['estate_hints'].append(dict(
                parcel_id=key[0], instrument_reference=first['reference'],
                document_type=first['doc_type'], record_date=first['record_date'],
                captured_at=min(item['last_capture'] for item in items).isoformat(),
                captured_pages=len(covered), document_pages=first['total'],
                verification_status='REVIEW_REQUIRED'))
        if first['doc_type'] not in {'DEED','QUITCLAIM DEED','QUIT CLAIM DEED','WARRANTY DEED',
                'SPECIAL WARRANTY DEED','TAX DEED','CORRECTIVE DEED','PERSONAL REPRESENTATIVE DEED',
                'TRUSTEE DEED','CERTIFICATE OF TITLE'}: continue
        if {page for page,_ in pages}==set(range(1,first['total']+1)):
            history[key[0]]['complete_deeds'].append(dict(
                last_capture=min(item['last_capture'] for item in items),
                owner_source_batch_id=first['binding'][0],owner_source_checked_at=first['binding'][1],
                owner_name_snapshot=first['binding'][2],monthly_references_sha256=first['binding'][3]))
    return history,ignored


def monthly_reference_sha256(source):
    """Version only the lookup hints, not the entire county archive or sale prices."""
    values = [[source.get(f'Sale{n}{suffix}','') for suffix in ('ORlocator','Date','TC','TOC')]
              for n in range(1,5)]
    return hashlib.sha256(json.dumps(values,separators=(',',':')).encode()).hexdigest()


def _capture_binding_current(capture, owner, source):
    try:
        return (bool(owner.get('import_batch_id'))
            and capture['owner_source_batch_id']==owner['import_batch_id']
            and timestamp(capture['owner_source_checked_at'])==timestamp(owner.get('source_checked_at'))
            and capture['owner_name_snapshot']==owner.get('owner_name')
            and capture['monthly_references_sha256']==monthly_reference_sha256(source))
    except (ValueError,TypeError): return False


def _owner_current(row, now):
    try:
        checked,verified = timestamp(row.get('source_checked_at')),timestamp(row.get('verified_at'))
        return (row.get('verification_status')=='VERIFIED_SOURCE'
            and isinstance(row.get('owner_name'),str) and bool(row['owner_name'].strip())
            and now-timedelta(days=45)<=checked<=verified<=now
            and isinstance(row.get('import_batch_id'),str) and bool(row['import_batch_id']))
    except (ValueError,TypeError): return False


def _hints(source, now):
    hints = {}; holds = []
    for n in range(1,5):
        raw_date,raw_ref = source[f'Sale{n}Date'],source[f'Sale{n}ORlocator']
        if not raw_date and not raw_ref: continue
        try:
            sale_date = datetime.strptime(raw_date,'%Y%m%d').date()
            if sale_date>now.date(): raise ValueError('Future sale date')
        except ValueError:
            holds.append('SALE_DATE_MISSING_OR_INVALID'); sale_date = None
        if re.fullmatch(r'[0-9]{13}',raw_ref):
            reference = dict(reference_type='DOCUMENT_NUMBER',document_number=raw_ref)
        else:
            match = re.fullmatch(r'-B([0-9]+)-P([0-9]+)-',raw_ref)
            if not match:
                holds.append('RECORDING_REFERENCE_MISSING_OR_UNRECOGNIZED'); continue
            reference = dict(reference_type='BOOK_PAGE',book=match[1],page=match[2])
        if raw_ref not in hints:
            hints[raw_ref] = dict(reference,raw_reference=raw_ref,sales=[],clerk_document_url=None,
                verification_status='LOOKUP_HINT_ONLY',individual_parcel_sale_price=None)
        hints[raw_ref]['sales'].append(dict(sale_rank=n,sale_date=sale_date.isoformat() if sale_date else None,
            transaction_code=source[f'Sale{n}TC'],override_code=source[f'Sale{n}TOC'],
            multiple_parcel_transaction=source[f'Sale{n}TC']=='05'))
    if not hints: holds.append('NO_DOCUMENTED_RECORDING_HINT')
    return list(hints.values()),holds


def build_queue(targets_owners_json, monthly_archive, source_manifest_json, limit=1,
                existing_intake_json=None, project_id=PROJECT, now=None):
    now = timestamp(now or datetime.now(timezone.utc))
    if type(limit) is not int or not 1<=limit<=10: raise ValueError('Lookup limit must be 1..10')
    targets,snapshot = _snapshot(targets_owners_json,now,project_id)
    sources,proof = _source(monthly_archive,source_manifest_json,targets,now)
    history,ignored = _capture_history(existing_intake_json,targets,now)
    work = []; skipped = 0
    for strap,row in targets.items():
        prior = history.get(row['parcel_id'])
        phase,label = 0,'NEVER_CAPTURED'
        latest = None
        if prior:
            phase,label = 1,'INCOMPLETE_OR_NON_DEED_CAPTURE'
            latest = max(prior['complete_deeds'],key=lambda item:item['last_capture']) if prior['complete_deeds'] else None
            if latest:
                source = sources.get(strap)
                same = bool(source) and _capture_binding_current(latest,row,source)
                if same and _owner_current(row,now) and latest['last_capture']>=now-timedelta(hours=MAX_CAPTURE_AGE_HOURS):
                    skipped += 1; continue
                phase,label = (2,'OLDEST_MATCHING_DEED_CAPTURE_REFRESH') if same else (1,'OWNER_OR_SOURCE_CHANGED_OR_UNBOUND')
        work.append((strap,row,prior,latest,phase,label))
    entries = []
    for strap,row,prior,latest,phase,label in work:
        source = sources.get(strap)
        holds = []
        if not _owner_current(row,now): holds.append('CURRENT_VERIFIED_OWNER_SOURCE_MISSING')
        if not row.get('master_status'): holds.append('CURRENT_MASTER_STATUS_NOT_PROVIDED')
        if label=='OWNER_OR_SOURCE_CHANGED_OR_UNBOUND':
            holds.append('CAPTURE_OWNER_OR_MONTHLY_SOURCE_RECONCILIATION_REQUIRED')
        hints,legal,plats = [],None,[]
        source_owner = None
        if not source:
            holds.append('EXACT_MONTHLY_PARCEL_MISSING')
        else:
            source_owner = ' '.join(value.strip() for value in (source['OwnerName'],source['OwnerOthers']) if value.strip())
            if not source_owner or source_owner!=row.get('owner_name'):
                holds.append('EXACT_APPRAISER_OWNER_RECONCILIATION_REQUIRED')
            legal = source['ShortLegal'] or None
            if not legal: holds.append('SOURCE_LEGAL_DESCRIPTION_MISSING')
            hints,ref_holds = _hints(source,now); holds.extend(ref_holds)
            if legal:
                plats = [dict(book=match[0],page=match[1],reference_type='PLAT_BOOK_PAGE_HINT')
                    for match in re.findall(r'\bPB\s+(\d+)\s+PG\s+(\d+)\b',legal,re.I)]
        entries.append(dict(parcel_id=row['parcel_id'],normalized_strap=strap,
            collection_status='HELD_SOURCE_REVIEW' if holds else 'READY_FOR_BOUNDED_CLERK_LOOKUP',
            hold_reasons=sorted(set(holds)),master_status=row.get('master_status'),
            appraiser_owner_name=source_owner,source_legal=legal,
            collection_priority=label,previous_clerk_capture_at=prior['last_capture'].isoformat() if prior else None,
            previous_complete_deed_capture_at=latest['last_capture'].isoformat() if latest else None,
            lookup_monthly_references_sha256=monthly_reference_sha256(source) if source else None,
            lookup_owner_source_batch_id=row.get('import_batch_id'),
            lookup_owner_source_checked_at=row.get('source_checked_at'),
            recording_hints=hints,plat_hints=plats,source_folio_id=source.get('FolioID') if source else None,
            deed_vesting_verified=False,owner_match_verified=False,title_verified=False,
            legal_access_verified=False,exact_frontage_verified=False,qualifying_distress=False))
    metadata = {item[1]['parcel_id']:item for item in work}
    def rank(item):
        _,owner,prior,latest,phase,_ = metadata[item['parcel_id']]
        # Actionable work gets the slots. Within actionable (and held) work,
        # never-captured targets precede follow-ups and oldest historical refresh.
        # Permanently missing hints must not starve ready follow-ups either.
        return (bool(item['hold_reasons']),phase,
            not (_owner_current(owner,now) and owner.get('master_status')=='HOLD_NO_VERIFIED_DISTRESS'),
            not _owner_current(owner,now),
            latest['last_capture'] if latest else prior['last_capture'] if prior else datetime(1970,1,1,tzinfo=timezone.utc),
            item['parcel_id'])
    queue = sorted(entries,key=rank)[:limit]
    estate_hints = [hint for item in history.values() for hint in item['estate_hints']]
    # Prefer recent recorded instruments, then fresh captures. An older
    # instrument can still matter and remains available for case review.
    def estate_rank(hint):
        record_date = date.fromisoformat(hint['record_date']) if hint['record_date'] else date.min
        if record_date > now.date():
            record_date = date.min
        return (record_date, hint['captured_at'])

    estate_queue = sorted(estate_hints,key=estate_rank,reverse=True)[:limit]
    return dict(schema_version=1,mode=MODE,project_id=PROJECT,prepared_at=now.isoformat(),
        target_snapshot=snapshot,monthly_source=proof,limit=limit,queue=queue,estate_review_queue=estate_queue,
        summary=dict(current_targets=len(targets),selected=len(queue),
            ready_for_lookup=sum(not item['hold_reasons'] for item in queue),
            held=sum(bool(item['hold_reasons']) for item in queue),
            skipped_current_complete_clerk_capture=skipped,ignored_clerk_receipt_rows=ignored,
            never_captured_waiting=sum(item[4]==0 for item in work),
            followup_waiting=sum(item[4]==1 for item in work),historical_refresh_waiting=sum(item[4]==2 for item in work),
            ready_lookup_waiting=sum(not item['hold_reasons'] for item in entries),
            estate_hints_waiting=len(estate_hints),
            held_waiting=sum(bool(item['hold_reasons']) for item in entries),
            held_waiting_reasons=dict(Counter(reason for item in entries for reason in item['hold_reasons'])),
            database_writes=0,remote_calls=0,ownership_or_access_approvals=0,outreach_sent=0),
        sales_code_reference_url=SALES_CODE_URL,
        limitations=['APPRAISER_REFERENCES_ARE_LOOKUP_HINTS_ONLY',
            'LATEST_FOUR_SALES_OVER_100_ARE_NOT_COMPLETE_CURRENT_VESTING_HISTORY',
            'CODE_05_FULL_TRANSACTION_PRICE_IS_NOT_AN_INDIVIDUAL_PARCEL_PRICE',
            'CLERK_SINGLE_LEGAL_INDEX_MAY_OMIT_ADDITIONAL_PARCELS_REVIEW_ALL_PAGES',
            'CURRENT_CAPTURE_SKIP_IS_COLLECTION_DEDUPLICATION_NOT_TITLE_OR_RELEASE_VERIFICATION'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--targets-owners-json',type=Path,required=True)
    parser.add_argument('--monthly-archive',type=Path,required=True)
    parser.add_argument('--source-manifest-json',type=Path,required=True)
    parser.add_argument('--existing-intake-json',type=Path)
    parser.add_argument('--project-id',default=PROJECT)
    parser.add_argument('--limit',type=int,default=1)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args(argv)
    result = build_queue(args.targets_owners_json,args.monthly_archive,args.source_manifest_json,
        args.limit,args.existing_intake_json,args.project_id)
    if args.output.exists(): raise ValueError('Output already exists; preserve previous lookup plans')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2,sort_keys=True)+'\n',encoding='utf-8',newline='\n')
    print(json.dumps(result['summary'],sort_keys=True))


if __name__=='__main__': main()

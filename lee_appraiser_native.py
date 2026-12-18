"""Read documented LeePA monthly and explicit-year annual native parcel sources.

Appraiser source verification never establishes deed vesting, signatory authority,
recorded access, market price, or acquisition eligibility. Only requested parcel
IDs are returned. Native source details and dates are retained in the manifest.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import io
from pathlib import Path, PurePosixPath
import re
from urllib.parse import unquote, urljoin, urlsplit
import zipfile

MONTHLY_URL = 'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip'
ROLL_INDEX_URL = 'https://www.leepa.org/Roll/NalZip.aspx'
SOURCE_PAGE = 'https://www.leepa.org/Roll/TaxRoll.aspx'
MAX_ZIP_BYTES = 250_000_000
MAX_TEXT_BYTES = 400_000_000
MONTHLY_REQUIRED = {'Strap', 'OwnerName', 'OwnerOthers', 'SiteAddress', 'SiteCity', 'SiteZip', 'Just'}
ANNUAL_REQUIRED = {'CountyNumber', 'Strap', 'RollType', 'RollYear', 'JustValue', 'Confidential'}


class NativeAppraiserError(ValueError):
    pass


class _RollLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == 'a':
            self.hrefs.extend(value for key,value in attrs if key.lower() == 'href' and value)


def discover_annual_roll_candidates(session, today: date | None = None) -> list[dict]:
    """Read actual official links, bounded to the current/prior assessment years.

    Discovery alone does not prove a final roll. download_latest_final_roll checks
    the linked archive's own field list before selecting it.
    """
    today = today or datetime.now(timezone.utc).date()
    response = session.get(ROLL_INDEX_URL, stream=True, timeout=(15,45), allow_redirects=False)
    try:
        response.raise_for_status()
        if response.url != ROLL_INDEX_URL or response.is_redirect:
            raise NativeAppraiserError('Official annual roll index redirected unexpectedly')
        raw = bytearray()
        for block in response.iter_content(64*1024):
            raw.extend(block)
            if len(raw) > 2_000_000:
                raise NativeAppraiserError('Official annual roll index exceeds size cap')
        parser = _RollLinks()
        parser.feed(raw.decode('utf-8-sig'))
        found = {}
        for href in parser.hrefs:
            url = urljoin(ROLL_INDEX_URL, href)
            if not source_url_allowed(url):
                continue
            match = re.fullmatch(r'/TaxRoll/nalzip/(20\d{2}) Tax Roll NAL12D8\.zip',unquote(urlsplit(url).path))
            if match and int(match[1]) in (today.year,today.year-1):
                year = int(match[1])
                found[year] = dict(valuation_year=year,source_url=url)
        if not found:
            raise NativeAppraiserError('No current/prior annual roll is linked by the official index')
        return [found[year] for year in sorted(found,reverse=True)]
    finally:
        response.close()


def download_latest_final_roll(session, dest: Path, today: date | None = None) -> dict:
    """Select a linked current/prior archive only after its own final-roll proof.

    A documented preliminary current-year archive may yield to the linked prior
    final roll. Connection, identity, unknown-layout and validation errors stop
    execution; they are never relabeled as an unavailable assessment year.
    """
    today = today or datetime.now(timezone.utc).date()
    for candidate in discover_annual_roll_candidates(session,today):
        year = candidate['valuation_year']
        manifest = download_source(session,candidate['source_url'],dest,today)
        with zipfile.ZipFile(dest) as z:
            members = _members(z)
            layout_name = f'Field_List_NAL12D8_{year}.txt'
            if layout_name not in members or f'{year}_NAL12D8.txt' not in members:
                raise NativeAppraiserError('Linked annual archive does not match its declared year')
            layout = z.read(layout_name).decode('utf-8-sig')
            final = re.search(rf'{year} Final NAL12D8\s*=\s*([\d,]+) Records',layout)
            if final and 'Field Names Are In The First Row' in layout:
                count = int(final[1].replace(',',''))
                if not 1 <= count <= 1_500_000:
                    raise NativeAppraiserError('Linked final-roll documented row count exceeds bounds')
                return dict(manifest,valuation_year=year,final_roll_documented_rows=count,
                            discovered_from=ROLL_INDEX_URL)
            if re.search(rf'{year} Preliminary NAL12D8\b',layout,re.IGNORECASE):
                continue
            raise NativeAppraiserError('Linked annual archive lacks recognized final/preliminary evidence')
    raise NativeAppraiserError('No linked current/prior archive proves a published final roll')


def annual_url(year: int) -> str:
    if not 2020 <= year <= 2100:
        raise NativeAppraiserError('Invalid annual roll year')
    return f'https://www.leepa.org/TaxRoll/nalzip/{year}%20Tax%20Roll%20NAL12D8.zip'


def source_url_allowed(url: str) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme == 'https' and p.hostname == 'www.leepa.org'
                and p.port in (None,443) and not p.username and not p.password
                and not p.query and not p.fragment
                and (p.path == '/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip'
                     or bool(re.fullmatch(r'/TaxRoll/nalzip/20\d{2} Tax Roll NAL12D8\.zip', unquote(p.path)))))
    except (TypeError, ValueError):
        return False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def download_source(session, url: str, dest: Path, today: date | None = None) -> dict:
    """Download an exact official source; never attest an arbitrary local ZIP."""
    if not source_url_allowed(url):
        raise NativeAppraiserError('Official LeePA native source URL required')
    today = today or datetime.now(timezone.utc).date()
    dest = Path(dest)
    temp = dest.with_suffix(dest.suffix + '.incomplete')
    dest.parent.mkdir(parents=True, exist_ok=True)
    response = session.get(url, stream=True, timeout=(20,120), allow_redirects=True)
    try:
        response.raise_for_status()
        if any(not source_url_allowed(h.url) for h in [*response.history, response]):
            raise NativeAppraiserError('Native source redirect left the official allowlist')
        modified = response.headers.get('Last-Modified')
        if not modified:
            raise NativeAppraiserError('Official source lacks publication metadata')
        try:
            published = parsedate_to_datetime(modified).astimezone(timezone.utc).date()
        except (TypeError, ValueError) as exc:
            raise NativeAppraiserError('Invalid official publication metadata') from exc
        if published > today:
            raise NativeAppraiserError('Official publication date is in the future')
        declared = response.headers.get('Content-Length')
        if declared and int(declared) > MAX_ZIP_BYTES:
            raise NativeAppraiserError('Official parcel archive exceeds the download cap')
        size = 0
        with temp.open('wb') as out:
            for block in response.iter_content(128*1024):
                if not block:
                    continue
                size += len(block)
                if size > MAX_ZIP_BYTES:
                    raise NativeAppraiserError('Official parcel archive exceeds the download cap')
                out.write(block)
        if not zipfile.is_zipfile(temp):
            raise NativeAppraiserError('Official source did not return a ZIP')
        temp.replace(dest)
        return dict(source_url=url, archive_sha256=sha256_file(dest), bytes=size,
                    http_last_modified=modified, http_publication_date=published.isoformat(),
                    downloaded_at=datetime.now(timezone.utc).isoformat())
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    finally:
        response.close()


def normalize_strap(value: str) -> str:
    value = re.sub(r'[-.\s]', '', str(value)).upper()
    if not re.fullmatch(r'[A-Z0-9]{17}', value):
        raise NativeAppraiserError('Native source contains an invalid parcel ID')
    return value


def _members(z: zipfile.ZipFile) -> dict:
    members = z.infolist()
    if not 1 <= len(members) <= 10:
        raise NativeAppraiserError('Unexpected native archive inventory')
    names = {}
    total = 0
    for m in members:
        p = PurePosixPath(m.filename.replace('\\', '/'))
        if (p.is_absolute() or '..' in p.parts or len(p.parts) != 1 or m.is_dir()
                or m.flag_bits & 1 or m.filename in names
                or (m.external_attr >> 16) & 0o170000 == 0o120000):
            raise NativeAppraiserError('Unsafe native archive member')
        total += m.file_size
        if (m.file_size > MAX_TEXT_BYTES or total > 410_000_000
                or (m.compress_size and m.file_size / m.compress_size > 200)):
            raise NativeAppraiserError('Native archive exceeds decompression caps')
        names[m.filename] = m
    return names


def _reader(z, member, delimiter, required):
    stream = io.TextIOWrapper(z.open(member), encoding='utf-8-sig', errors='strict', newline='')
    reader = csv.DictReader(stream, delimiter=delimiter)
    names = reader.fieldnames or []
    if len(names) != len(set(names)) or not required.issubset(names):
        stream.close()
        raise NativeAppraiserError('Native source headers do not match the documented layout')
    return stream, reader


def _amount(value: str) -> Decimal:
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise NativeAppraiserError('Invalid native just value') from exc
    if not d.is_finite() or d < 0 or d.as_tuple().exponent < -2:
        raise NativeAppraiserError('Invalid native just value')
    return d.quantize(Decimal('.01'))


def _data_date(member, today):
    try:
        d = date(*member.date_time[:3])
    except ValueError as exc:
        raise NativeAppraiserError('Invalid source export timestamp') from exc
    if not date(2020,1,1) <= d <= today:
        raise NativeAppraiserError('Source export timestamp outside the permitted range')
    return d.isoformat()


def read_monthly(path: Path, target_straps: set[str], today: date | None = None) -> tuple[dict, dict]:
    today = today or datetime.now(timezone.utc).date()
    targets = {normalize_strap(s) for s in target_straps}
    with zipfile.ZipFile(path) as z:
        members = _members(z)
        data = [n for n in members if re.fullmatch(r'LCPA\d{4}\.txt', n)]
        if len(data) != 1 or set(members) != {data[0], 'Field List.txt'}:
            raise NativeAppraiserError('Monthly archive requires one native parcel file and its field list')
        layout = z.read('Field List.txt').decode('utf-8-sig')
        for expected in ('Tab Delimited', 'Field Names Are In The First Row',
                         'ALL VALUES ARE FROM THE MOST RECENT TAX ROLL',
                         'OwnerName', 'OwnerOthers', 'SiteAddress', 'SiteCity', 'Just'):
            if expected not in layout:
                raise NativeAppraiserError('Monthly field documentation does not prove the native mapping')
        stream, reader = _reader(z, data[0], '\t', MONTHLY_REQUIRED)
        found = {}
        count = 0
        with stream:
            for row in reader:
                count += 1
                if count > 1_500_000 or None in row or any(v is None for v in row.values()):
                    raise NativeAppraiserError('Malformed or excessive monthly source rows')
                strap = normalize_strap(row['Strap'])
                if strap not in targets:
                    continue
                if strap in found:
                    raise NativeAppraiserError('Target parcel is ambiguous in monthly source')
                primary = row['OwnerName'].strip()
                others = row['OwnerOthers'].strip()
                address, city, postcode = (row[k].strip() for k in ('SiteAddress','SiteCity','SiteZip'))
                if not primary or not address or not city or len(primary + others) > 300:
                    raise NativeAppraiserError('Target monthly owner/site evidence is incomplete')
                found[strap] = dict(normalized_strap=strap, owner_name=' '.join(x for x in (primary,others) if x),
                                    owner_name_primary=primary, owner_name_others=others,
                                    site_address=', '.join(x for x in (address,city,'FL '+postcode) if x),
                                    site_city=city, monthly_just_value=str(_amount(row['Just'])))
        if count == 0:
            raise NativeAppraiserError('Monthly parcel source is empty')
        return found, dict(source_url=MONTHLY_URL, archive_sha256=sha256_file(Path(path)),
                           data_member=data[0], source_export_date=_data_date(members[data[0]],today),
                           layout_sha256=hashlib.sha256(z.read('Field List.txt')).hexdigest(),
                           source_rows=count, matched_target_rows=len(found))


def read_annual(path: Path, target_straps: set[str], year: int,
                today: date | None = None, *, include_land_attributes: bool = False) -> tuple[dict, dict]:
    today = today or datetime.now(timezone.utc).date()
    if not 2020 <= year <= today.year:
        raise NativeAppraiserError('Annual roll year is invalid')
    targets = {normalize_strap(s) for s in target_straps}
    with zipfile.ZipFile(path) as z:
        members = _members(z)
        data_name, layout_name = f'{year}_NAL12D8.txt', f'Field_List_NAL12D8_{year}.txt'
        allowed = {data_name, layout_name, f'DOR_NAL_Exemption_Codes_{year}.pdf', f'DOR_NAL_Field_Info_{year}.pdf'}
        if not {data_name, layout_name}.issubset(members) or not set(members).issubset(allowed):
            raise NativeAppraiserError('Annual archive inventory does not match the documented year')
        layout = z.read(layout_name).decode('utf-8-sig')
        marker = re.search(rf'{year} Final NAL12D8\s*=\s*([\d,]+) Records', layout)
        if not marker or 'Field Names Are In The First Row' not in layout:
            raise NativeAppraiserError('Annual field list lacks the final-roll year and record count')
        expected = int(marker[1].replace(',',''))
        if not 1 <= expected <= 1_500_000:
            raise NativeAppraiserError('Annual documented row count exceeds bounds')
        required = ANNUAL_REQUIRED
        if include_land_attributes:
            required = required | {'DORland', 'BuildingCount'}
        stream, reader = _reader(z, data_name, ',', required)
        found = {}
        count = 0
        with stream:
            for row in reader:
                count += 1
                if count > expected or None in row or any(v is None for v in row.values()):
                    raise NativeAppraiserError('Malformed or excessive annual source rows')
                if row['CountyNumber'] != '46' or row['RollType'] != 'R' or row['RollYear'] != str(year):
                    raise NativeAppraiserError('Annual source county/type/year mismatch')
                strap = normalize_strap(row['Strap'])
                if strap not in targets:
                    continue
                if strap in found:
                    raise NativeAppraiserError('Target parcel is ambiguous in annual source')
                if row['Confidential'].strip() not in ('','0'):
                    continue
                found[strap] = dict(annual_just_value=str(_amount(row['JustValue'])), valuation_year=year)
                if include_land_attributes:
                    found[strap].update(dor_code=row['DORland'].strip(), building_count=row['BuildingCount'].strip())
        if count != expected:
            raise NativeAppraiserError('Annual row count does not reconcile to its field list')
        return found, dict(source_url=annual_url(year),archive_sha256=sha256_file(Path(path)),
                           data_member=data_name,source_export_date=_data_date(members[data_name],today),
                           layout_sha256=hashlib.sha256(z.read(layout_name)).hexdigest(),
                           source_rows=count,matched_target_rows=len(found),valuation_year=year)


def reconcile_sources(monthly_path: Path, annual_path: Path, target_straps: set[str], year: int,
                      today: date | None = None) -> tuple[list[dict], dict]:
    """Keep current appraiser owner/site separate from explicit-year valuation proof."""
    monthly, monthly_manifest = read_monthly(monthly_path,target_straps,today)
    annual, annual_manifest = read_annual(annual_path,target_straps,year,today)
    records = []
    for strap, m in sorted(monthly.items()):
        a = annual.get(strap)
        consistent = a is not None and m['monthly_just_value'] == a['annual_just_value']
        positive = Decimal(m['monthly_just_value']) > 0
        record = dict(m, just_value=m['monthly_just_value'],
                      valuation_year=a['valuation_year'] if a else None,
                      valuation_consistent=consistent,
                      appraiser_source_reconciled=consistent and positive,
                      source_report_date=monthly_manifest['source_export_date'],
                      annual_valuation_date=annual_manifest['source_export_date'],
                      deed_vesting_verified=False, signatory_authority_verified=False)
        if not a:
            record['review_reason'] = 'ANNUAL_PARCEL_MATCH_MISSING'
        elif not consistent:
            record['review_reason'] = 'MONTHLY_ANNUAL_VALUE_MISMATCH'
        elif not positive:
            record['review_reason'] = 'NONPOSITIVE_JUST_VALUE'
        else:
            record['review_reason'] = None
        records.append(record)
    return records, dict(monthly=monthly_manifest,annual=annual_manifest,
                         requested_targets=len({normalize_strap(s) for s in target_straps}),
                         matched_monthly=len(monthly),matched_annual=len(annual),
                         reconciled=sum(r['appraiser_source_reconciled'] for r in records),
                         missing_monthly=len({normalize_strap(s) for s in target_straps}-monthly.keys()))

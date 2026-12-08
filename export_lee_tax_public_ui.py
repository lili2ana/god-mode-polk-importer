"""Export a public Lee GovHub report using its visible controls, without a login.

No payment, email, undocumented endpoint or persistent session is used. A changed
UI or count fails closed. The raw CSV stays temporary; manifests contain no PII.
"""
from datetime import datetime, timezone
from pathlib import Path
import re
from urllib.parse import urlsplit

PORTAL = 'https://county-taxes.net/fl-lee/reports/real-estate'
FRAME = 'https://county-taxes.net/iframe-taxsys/lee.county-taxes.com/govhub/reports/real-estate'


class PublicReportChallengeError(ValueError):
    """The official portal requires human verification; never bypass it."""


def export_report(destination: Path, year: int):
    from playwright.sync_api import sync_playwright
    started = datetime.now(timezone.utc)
    if not 2000 <= year < started.year:
        raise ValueError('Prior tax year required')
    destination.parent.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(accept_downloads=True)
            page.set_default_timeout(60000)
            page.goto(PORTAL,wait_until='domcontentloaded',timeout=90000)
            if page.title() in ('Just a moment...','Attention Required! | Cloudflare'):
                raise PublicReportChallengeError('Official portal requires human verification')
            notice=page.get_by_role('button',name='Close Public notifications',exact=True)
            if notice.is_visible():
                notice.click()
            frame_element = page.locator('iframe[title="Main Content"]')
            frame_element.wait_for()
            src = urlsplit(frame_element.get_attribute('src') or '')
            if src.scheme!='https' or src.netloc!='county-taxes.net' or src.path!=urlsplit(FRAME).path:
                raise ValueError('Official Lee report frame changed')
            frame = page.frame_locator('iframe[title="Main Content"]')
            search = frame.get_by_role('searchbox',name='Shared report search.')
            search.fill('Delinquent')
            frame.get_by_role('menuitem',name='Delinquent Real Property',exact=True).wait_for()
            search.press('ArrowDown')
            search.press('Enter')
            tax_year = frame.get_by_role('textbox',name=re.compile('^Tax Yr'))
            tax_year.fill(str(year))
            tax_year.press('Tab')
            frame.get_by_role('combobox',name='Balance Status',exact=True).select_option(label='Unpaid')
            frame.get_by_role('combobox',name='Cert Status',exact=True).select_option(label='-- Any --')
            frame.get_by_role('combobox',name='Deed Status',exact=True).select_option(label='-- Any --')
            frame.get_by_role('button',name='Search',exact=True).press('Enter')
            # Only the visible result count is used; export and CSV must agree.
            frame.get_by_text('Click Search to run the report.',exact=True).wait_for(state='hidden',timeout=90000)
            count_text = frame.get_by_text(re.compile(r'^\s*[\d,]+ search results found\.\s*$')).first
            count_text.wait_for(timeout=90000)
            match = re.search(r'([\d,]+)\s+search results found\.',count_text.inner_text())
            if not match:
                raise ValueError('Visible report count unavailable')
            expected = int(match[1].replace(',',''))
            frame.get_by_role('button',name='Download (Text/CSV format).',exact=True).press('Enter')
            download_button = frame.locator('#download-report')
            download_button.wait_for()
            with page.expect_download(timeout=90000) as event:
                download_button.press('Enter')
            download = event.value
            if download.failure():
                raise ValueError('Official report download failed')
            download.save_as(destination)
        finally:
            browser.close()
    return dict(mode='GOVHUB_PUBLIC_UI_V1',portal=PORTAL,report_name='Delinquent Real Property',
        tax_year=year,balance_filter='Unpaid',certificate_filter='Any',deed_filter='Any',
        expected_rows=expected,started_at=started.isoformat(),
        completed_at=datetime.now(timezone.utc).isoformat(),active_distress_verified=False)

import requests
from bs4 import BeautifulSoup
import json
import time
import unicodedata
from urllib.parse import urljoin
import os
import re, html
import truststore
import urllib3

def decode_cloak(tag):
    """Decode a Joomla-cloaked email from the <script> beside the placeholder span.
    Returns the address, or None if there's no cloak script."""
    for script in tag.find_all('script'):
        js = script.get_text()
        if 'addy' not in js:
            continue
        vids = [v for v in set(re.findall(r'addy(\w+)', js)) if not v.startswith('_')]
        for vid in vids:
            literals = []
            for line in js.splitlines():
                if re.search(rf'addy{re.escape(vid)}\s*=', line) and "'" in line:
                    literals += re.findall(r"'([^']*)'", line)
            decoded = html.unescape("".join(literals)).replace('mailto:', '').strip()
            if re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', decoded):
                return decoded
    return None

def extract_email(container):
    if container is None:
        return None
    a = container.find('a', href=re.compile(r'^mailto:', re.I))
    if a:
        return clean(a.get_text()) or a['href'].replace('mailto:', '')
    return decode_cloak(container)   # cloaked case

VERIFY_SSL = True
try:
    
    truststore.inject_into_ssl()
    print("truststore active: using the OS certificate store.")
except ImportError:
    print("truststore not installed; falling back to default verification")

if not VERIFY_SSL:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

BASE = "https://www.ece.upatras.gr"

DELAY = 5
MAX_RETRIES = 3
HEADERS = {
    "User-Agent": "ECE-NavBot-Seeder/1.0 (student project; contact: you@upatras.gr)"
}

DICT_STAFF = {
    # 'administrative_staff': 'administrative-staff',
    # 'dep': 'didaktiko-prosopiko',
    # 'edip': 'edip',
    'etep': 'etep',
    'omotimoi': 'emeriti'
}

# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def safe(fn, default=None):
    """
    Run a brittle scraping expression and swallow any failure.
    Lets one missing element degrade to a default instead of crashing
    the whole member. Usage: safe(lambda: tag.find('a')['href'], '')
    """
    try:
        return fn()
    except Exception:
        return default

def clean(text):
    """
    Normalize a scraped string: turn \xa0 (&nbsp;) into a real space,
    collapse runs of whitespace, and return None if nothing is left.
    """
    if text is None:
        return None
    text = unicodedata.normalize('NFKC', text)   # \xa0 -> ' '
    text = ' '.join(text.split())                # collapse whitespace
    return text or None

def blank_record(firstname, lastname, link):
    
    print("HELLO",firstname, lastname, link)
    """
    A staff record with everything we couldn't scrape set to None.
    Used when a member's page fails entirely, so the person is still
    kept in the output instead of being dropped.
    """
    return {
        'firstname': firstname,
        'lastname': lastname,
        'lab': None,
        'google_scholar': None,
        'email': None,
        'telephone': None,
        'contact_hours': None,
        'description': None,
        'personal_website': None,
        'link': f'{BASE}{link}',
        'courses': [],
    }


def fetch(session, url):
    """GET with retries. Raises only after MAX_RETRIES network failures."""
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            url_ = url.split('www.ece.upatras.gr')
            url_new = 'https://www.ece.upatras.gr' + url_[-1]
            r = session.get(url_new, headers=HEADERS, timeout=20)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            last_err = e
            print(f"   attempt {attempt}/{MAX_RETRIES} failed: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(DELAY)
    raise last_err


# ----------------------------------------------------------------------
# Stage 1: collect the roster (name + link) from the index page
# ----------------------------------------------------------------------
def get_links(session, field):
    FACULTY_INDEX = f"{BASE}/index.php/el/{DICT_STAFF[field]}.html"
    r = fetch(session, FACULTY_INDEX)
    soup = BeautifulSoup(r.text, 'html.parser')
    links = []
    faculty_members = soup.find_all('div', class_='sppb-addon-wrapper')

    for member in faculty_members:
        try:
            member_info = member.find('div', class_='sppb-addon-content') \
                                .find('div', class_='sppb-person-information')
            member_title = safe(
                lambda: member_info.find('span', class_='sppb-person-designation').text, '')
            font = member_info.find('span', class_='sppb-person-name').find('font')
            parts = list(font.stripped_strings)          # ['First', 'Last']
            firstname = parts[0] if parts else ''
            lastname = parts[1] if len(parts) > 1 else ''
            member_link = member_info.find('span', class_='sppb-person-name').find('a')['href']
            links.append([member_link, firstname, lastname, member_title, None])
        except Exception as e:
            # Not every wrapper is a person card; skip the ones that aren't.
            member_info = member.find('div', class_='sppb-addon-content') \
                                .find('div', class_='sppb-person-information')
            member_title = safe(
                lambda: member_info.find('span', class_='sppb-person-designation').text, '')
            font = member_info.find('span', class_='sppb-person-name').find('font')
            parts = list(font.stripped_strings)          # ['First', 'Last']
            firstname = parts[0] if parts else ''
            lastname = parts[1] if len(parts) > 1 else ''
            email = extract_email(member_info.find('span', class_='sppb-person-email'))
            tel = member.find('div', class_='sppb-addon-content')\
                .find('div', class_='sppb-person-introtext').text
            more_info = {'email': email, 'telephone': tel}
            links.append([None,firstname, lastname, member_title, more_info])
    print(links)
    return links


# ----------------------------------------------------------------------
# Stage 2: scrape one member's detail page
# ----------------------------------------------------------------------
def scrape_member(session, field, link, firstname, lastname, member_title, more_info):
    print(field, link, member_title)

    print(field, link, firstname, lastname, member_title, more_info)

    if link is None:
        record = {
            'firstname': firstname,
            'lastname': lastname,
            'lab': None,
            'google_scholar': None,
            'email': more_info.get('email'),
            'telephone': more_info.get('telephone'),
            'contact_hours': None,
            'office': None,
            'description': None,
            'personal_website': None,
            'link': None,
            'member_title': member_title,
            'courses': None,
        }
        return record, [], None


    member_index = urljoin(BASE, link)          # handles absolute or relative hrefs
    r = fetch(session, member_index)
    soup = BeautifulSoup(r.text, 'html.parser')
 
    tabs = soup.find_all('div', class_='sppb-col-md-6')
 
    # --- lab / person-email span (kept as your original mapping) ---
    lab = safe(lambda: soup.find('div', class_='sppb-addon-content')
               .find('div', class_='sppb-person-information')
               .find('span', class_='sppb-person-email'))
    lab_text = safe(lambda: lab.find('a').text, None) if lab else None
    lab_link = safe(lambda: lab.find('a')['href'], None) if lab else None
    print(lab_text, lab_link)
    # --- google scholar link (may simply not exist) ---
    google_scholar_link = safe(lambda: soup.find('div', class_='sppb-addon-content')
                               .find('div', class_='sppb-person-information-wrap')
                               .find('div', class_='sppb-person-introtext')
                               .find('a')['href'], None)
 
    # --- tab panes: [0] description, [1] courses, [2] contact ---
    tabs_2 = safe(lambda: tabs[1].find_all('div', class_='sppb-tab-pane'), [])
    
    description = None
    print(tabs_2[0])
    if tabs_2:
        paras = [clean(p.get_text(' ')) for p in tabs_2[0].find_all('p')]
        paras = [p for p in paras if p]          # drop empty / &nbsp;-only <p>
        description = '\n\n'.join(paras) if paras else None
    print(description)
    contact_info, courses_table = None, None
    CONTACT_LABELS = ('e-mail', 'email', 'τηλ', 'ιστοσελίδα', 'ώρες', 'γραφείo')

    for pane in tabs_2[1:]:
        ttext = pane.get_text(' ',strip=True).lower()
        if any(lbl in ttext for lbl in CONTACT_LABELS):
            contact_info = pane
        else:
            courses_table = pane

    # --- courses ---
    member_courses = []
    # list of {'name', 'link'} for this member
    if courses_table:
        courses_table = safe(lambda: tabs_2[1].find('table')) if len(tabs_2) > 1 else None
        if courses_table:
            for row in courses_table.find_all('tr'):
                td = row.find('td')
                if not td:
                    continue
                a = td.find('a')
                if a:
                    member_courses.append({'name': clean(a.text), 'link': a.get('href')})
                else:
                    text = clean(td.get_text())
                    if text:
                        member_courses.append({'name': text, 'link': None})
        else:
            courses = safe(lambda: tabs_2[1].find('div', class_='sppb-addon-content')) if len(tabs_2) > 1 else None
            courses_p = courses.find_all('p') if courses else []
            for p in courses_p:
                if len(p.get_text()) < 2: continue
                a = p.find('a')
                # print({'name': clean(a.text), 'link': a.get('href')})
                if a:
                    member_courses.append({'name': clean(a.text), 'link': a.get('href')})
                else:
                    text = clean(p.get_text())
                    if text:
                        member_courses.append({'name': text, 'link': None})
            if not courses_p:
                courses_div = courses.find_all('div')
                for div in courses_div:
                    a = div.find('a')
                    # print({'name': clean(a.text), 'link': a.get('href')})
                    if a:
                        member_courses.append({'name': clean(a.text), 'link': a.get('href')})
    else: pass

    # --- contact info table ---
    member_contact = {'website': None, 'email': None, 'telephone': None, 'contact_hours': None, 'office': None}
    if contact_info:
        for row in contact_info.find_all('tr'):
            cells = row.find_all('td')
            if len(cells) < 2:
                continue
 
            # Label may be split across <div>s; use a space separator so
            # "Ώρες γραφείου" + "για φοιτητές:" doesn't glue together.
            label = cells[0].get_text(' ', strip=True).lower()
 
            # Value isn't at a fixed index (rows have a trailing spacer cell).
            # Take the first cell after the label that actually has content.
            value_cell = None
            for c in cells[1:]:
                if c.get_text(strip=True) or c.find('a'):
                    value_cell = c
                    break
            if value_cell is None:          # skip blank spacer rows (row level!)
                continue
 
            a = value_cell.find('a')
            link_ = a.get('href') if a else None
            # separator='\n' turns <br> into line breaks we can split on
            text_value = (a.get_text(strip=True) if a
                          else value_cell.get_text(separator='\n', strip=True))
 
            if 'e-mail' in label or 'email' in label:
                member_contact['email'] = clean(text_value)
            elif 'τηλ' in label or 'τηλέφωνο' in label:
                member_contact['telephone'] = clean(text_value)
            elif 'γραφείου' in label:
                hours = [clean(h) for h in text_value.split('\n')]
                hours = [h for h in hours if h]  # remove empty strings
                member_contact['contact_hours'] = '; '.join(hours) if hours else None
            elif 'γραφείο' in label:                    # office/room (after ώρες!)
                member_contact['office'] = clean(text_value)
            elif 'ιστοσελίδα' in label:
                member_contact['website'] = clean(link_ or text_value)
 
    lab_entry = {'name': lab_text, 'link': lab_link}
 
    record = {
        'firstname': firstname,
        'lastname': lastname,
        'lab': lab_text,
        'google_scholar': google_scholar_link,
        'email': member_contact['email'],
        'telephone': member_contact['telephone'],
        'contact_hours': member_contact['contact_hours'],
        'office': member_contact['office'],
        'description': description,
        'personal_website': member_contact['website'],
        'link': member_index,
        'member_title': member_title,
        'courses': [c['name'] for c in member_courses],
    }
    return record, member_courses, lab_entry

# ----------------------------------------------------------------------
# Orchestration
# ----------------------------------------------------------------------
def get_data(field: str):
    session = requests.Session()
    session.verify = VERIFY_SSL

    staff = []
    failed = []
    all_courses = {}   # key -> {'name', 'link'}, deduplicated
    all_labs = {}      # key -> {'name', 'link'}, deduplicated

    def remember(store, entry):
        if store is None or entry is None: return
        # dedupe on name, falling back to link; skip empty entries
        key = (entry.get('name') or entry.get('link') or '').strip()
        if key and key not in store:
            store[key] = entry

    try:
        links = get_links(session, field)

        # links = [links[-9]]
        print(f"Found {len(links)} faculty links.\n")

        for link, lastname, firstname, member_title, more_info in links:
            print(f"-> {firstname} {lastname} ({link})")
            try:
                record, member_courses, lab_entry = scrape_member(
                    session, field, link, firstname, lastname, member_title, more_info)
                staff.append(record)
                for c in member_courses:
                    remember(all_courses, c)
                remember(all_labs, lab_entry)
            except Exception as e:
                print(f"   !! FAILED (kept with null fields): {e}")
                staff.append(blank_record(firstname, lastname, link))
                failed.append({
                    'name': f'{firstname} {lastname}',
                    'link': link,
                    'error': str(e),
                })
            time.sleep(DELAY)

    finally:
        final_path = './scrape_data/files/staff'
        os.makedirs(final_path,exist_ok=True)
        # Always write whatever was collected, even on an unexpected crash
        # or a Ctrl-C partway through.
        with open(f'{final_path}/{field}_academic_staff.json', 'w', encoding='utf-8') as f:
            json.dump(staff, f, ensure_ascii=False, indent=2)
        # with open(f'{final_path}/{field}_courses.json', 'w', encoding='utf-8') as f:
        #     json.dump(list(all_courses.values()), f, ensure_ascii=False, indent=2)
        # with open(f'{final_path}/{field}_labs.json', 'w', encoding='utf-8') as f:
        #     json.dump(list(all_labs.values()), f, ensure_ascii=False, indent=2)

        print(f"\nDone. {len(staff)} staff, {len(all_courses)} unique courses, "
              f"{len(all_labs)} unique labs, {len(failed)} failed.")
        if failed:
            print("Failed members:")
            for fl in failed:
                print(f"   - {fl['name']}: {fl['error']}")
            with open('failed.json', 'w', encoding='utf-8') as f:
                json.dump(failed, f, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    # get_data(field = 'administrative_staff')
    # get_data(field = 'dep')
    # get_data(field = 'edip')
    # get_data(field = 'etep')
    get_data(field = 'omotimoi')
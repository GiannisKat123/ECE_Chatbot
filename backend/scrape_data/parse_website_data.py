import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import json
import time
from bs4 import Tag
import os
from uuid import uuid4

VERIFY_SSL = True

try:
    import truststore
    truststore.inject_into_ssl()
    print("truststore active: using the OS certificate store.")
except ImportError:
    print("truststore not installed; falling back to default verification")

if not VERIFY_SSL:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    
# BASE = "https://www.ece.upatras.gr"

DELAY = 5
MAX_RETRIES = 3
HEADERS = {"User-Agent": 'ECE-NavBot-Seeded/1.0 (student project; contact: you@upatras.gr)'}

BASE_URL = 'http://150.140.184.148/'


def fetch(session, url):
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = session.get(url, headers = HEADERS, timeout = 20)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            last_err = e
            print(f"Attempt {attempt}/{MAX_RETRIES} failed: {e}")
            if attempt < MAX_RETRIES: time.sleep(DELAY)
    raise last_err

data = []

BASE_URL = 'http://150.140.184.148/hm-ty/'
session = requests.Session()
session.verify == VERIFY_SSL
r = fetch(session, BASE_URL)
soup = BeautifulSoup(r.text, 'html.parser')
menu_lis = soup.find('ul', id = 'menu-main-navigation-1').find_all('li',class_='kingster-normal-menu') + soup.find('ul', id = 'menu-main-navigation-1').find_all('li',class_='kingster-mega-menu')
for li in menu_lis:
    uls = li.find_all('ul', class_='sub-menu')
    for ul in uls:
        as_ = ul.find_all('a')
        for a in as_:
            try:
                new_session = requests.Session()
                new_session.verify == VERIFY_SSL
                r = fetch(new_session, a['href'])
                soup_a = BeautifulSoup(r.text, 'html.parser')
                print(soup_a.find('div', class_ = 'kingster-page-wrapper').text)
                id = uuid4()
                data.append({
                    'id': str(id),
                    'page_context': soup_a.find('div', class_ = 'kingster-page-wrapper').text,
                    'metadata':{
                        'title': a.text,
                        'page_link': a['href'],
                        'kind': 'navigation page',
                        "source_file": "navigation_page_info.json"
                    }
                    
                    
                })
            except Exception as e: continue
    print()

new_session = requests.Session()
new_session.verify == VERIFY_SSL
r = fetch(new_session, 'http://150.140.184.148/hm-ty/')
soup_a = BeautifulSoup(r.text, 'html.parser')
data.append({
    'page_title': 'Χαιρετισμός του Προέδρου του Τμήματος',
    'page_link': 'http://150.140.184.148/hm-ty/',
    'text': soup_a.find('div', class_ = 'kingster-page-wrapper').text
})


new_session = requests.Session()
new_session.verify == VERIFY_SSL
r = fetch(new_session, 'http://150.140.184.148/announcements/')
soup_a = BeautifulSoup(r.text, 'html.parser')
data.append({
    'page_title': 'Ανακοινώσεις',
    'page_link': 'http://150.140.184.148/announcements/',
    'text': soup_a.find('div', class_ = 'kingster-page-wrapper').text
})

def coerce(o):
    if isinstance(o, Tag):
        return o.get_text(strip=True)   # or o.get('href','') if these are links
    raise TypeError(f'Not serializable: {type(o).__name__}')


os.makedirs('./scrape_data/files/website', exist_ok=True)

with open('./scrape_data/files/website/navigation_page_info.json', 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=2, default=coerce)
        

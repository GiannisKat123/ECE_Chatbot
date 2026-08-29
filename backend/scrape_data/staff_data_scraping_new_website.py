import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import json
import time
from bs4 import Tag
import os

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

BASE_URL = 'http://150.140.184.148/didaktiko-prosopiko/'
session = requests.Session()
session.verify == VERIFY_SSL
r = fetch(session, BASE_URL)
soup = BeautifulSoup(r.text, 'html.parser')
divs = soup.find('div', class_='gdlr-core-text-box-item-content').find('div').find('div').find_all('div', recursive=False)
print(len(divs))
count = 0
for div in divs:
    tomeas = div.find('h3').text
    ps = div.find_all('p')
    for p in ps:
        if p.has_attr("style"): 
            lab = p.get_text(strip=True).replace('\xa0', ' ')
            continue
        if lab == 'Μέλη ΔΕΠ': continue
        as_ = p.find_all('a')
        for a in as_:
            link = f'http://150.140.184.148/{a['href']}'
            print(link)
            new_session = requests.Session()
            new_session.verify == VERIFY_SSL
            try:
                r = fetch(new_session, link)
                new_soup = BeautifulSoup(r.text, 'html.parser')
                name = new_soup.find('h3', class_='gdlr-core-title-item-title').text
                member_title = new_soup.find('span', class_='gdlr-core-title-item-caption').text
                new_divs = new_soup.find_all('div', class_='gdlr-core-pbf-element')
                description = new_divs[5].text + new_divs[8].text + new_divs[10].text + new_divs[11].text
                office_hours = new_divs[-1].text
                email = new_divs[1].find('div',class_='kingster-type-email').text
                telephone = new_divs[1].find('div',class_='kingster-type-phone').text
                try: google_scholar = new_soup.find('div', class_='ece-scholar-header').find('a')['href']
                except Exception as e: google_scholar = None
                data.append({
                    'firstname': name.split(' ')[1],
                    'lastname': name.split(' ')[0],
                    'lab': tomeas,
                    'google_scholar': google_scholar,
                    'email':email,
                    'telephone':telephone,
                    'contact_hours':office_hours,
                    'description': description,
                    'office':None,
                    'personal_website': None,
                    'link':link,
                    'member_title':member_title,
                    'courses': []                
                })
            except Exception as e: continue
            
final_path = './scrape_data/files/staff'
os.makedirs(final_path,exist_ok=True)
# Always write whatever was collected, even on an unexpected crash
# or a Ctrl-C partway through.
with open(f'{final_path}/edip_academic_staff.json', 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=2)          
    

data = []

BASE_URL = 'http://150.140.184.148/didaktiko-prosopiko/'
session = requests.Session()
session.verify == VERIFY_SSL
r = fetch(session, BASE_URL)
soup = BeautifulSoup(r.text, 'html.parser')
divs = soup.find('div', class_='gdlr-core-text-box-item-content').find('div').find('div').find_all('div', recursive=False)
print(len(divs))
count = 0
for div in divs:
    tomeas = div.find('h3').text
    ps = div.find_all('p')
    for p in ps:
        if p.has_attr("style"): 
                    lab = p.get_text(strip=True).replace('\xa0', ' ')
                    continue
        if lab != 'Μέλη ΔΕΠ': continue
        as_ = p.find_all('a')
        for a in as_:
            link = f'http://150.140.184.148/{a['href']}'
            print(link)
            new_session = requests.Session()
            new_session.verify == VERIFY_SSL
            try:
                r = fetch(new_session, link)
                new_soup = BeautifulSoup(r.text, 'html.parser')
                name = new_soup.find('h3', class_='gdlr-core-title-item-title').text
                member_title = new_soup.find('span', class_='gdlr-core-title-item-caption').text
                new_divs = new_soup.find_all('div', class_='gdlr-core-pbf-element')
                description = new_divs[5].text + new_divs[8].text + new_divs[10].text + new_divs[11].text
                office_hours = new_divs[-1].text
                email = new_divs[1].find('div',class_='kingster-type-email').text
                telephone = new_divs[1].find('div',class_='kingster-type-phone').text
                try: google_scholar = new_soup.find('div', class_='ece-scholar-header').find('a')['href']
                except Exception as e: google_scholar = None
                data.append({
                    'firstname': name.split(' ')[1],
                    'lastname': name.split(' ')[0],
                    'lab': tomeas,
                    'google_scholar': google_scholar,
                    'email':email,
                    'telephone':telephone,
                    'contact_hours':office_hours,
                    'description': description,
                    'office':None,
                    'personal_website': None,
                    'link':link,
                    'member_title':member_title,
                    'courses': []                
                })
            except Exception as e: continue
            
final_path = './scrape_data/files/staff'
os.makedirs(final_path,exist_ok=True)
# Always write whatever was collected, even on an unexpected crash
# or a Ctrl-C partway through.
with open(f'{final_path}/dep_academic_staff.json', 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=2)     
            
data = []
BASE_URL = 'http://150.140.184.148/dioikitiko-prosopiko/'
session = requests.Session()
session.verify == VERIFY_SSL
r = fetch(session, BASE_URL)
soup = BeautifulSoup(r.text, 'html.parser')
divs = soup.find_all('div',style=lambda s: s and "background: white" in s)
for div in divs:
    staff_divs = div.find_all('div')
    if len(staff_divs) == 2:
        member_title = staff_divs[0].text
        name = div.find('h3').text
        email = staff_divs[1].find_all('a')[0].text
        telephone = staff_divs[1].find_all('a')[1].text
    else:
        member_title = None
        name = div.find('h4').text
        email = staff_divs[0].find_all('a')[0].text
        telephone = staff_divs[0].find_all('a')[1].text
    print()
    data.append({
        'firstname': name.split(' ')[1],
        'lastname': name.split(' ')[0],
        'lab': None,
        'google_scholar': None,
        'email':email,
        'telephone':telephone,
        'contact_hours':None,
        'description': None,
        'office':None,
        'personal_website': None,
        'link': BASE_URL,
        'member_title':member_title,
        'courses': None                
    })
        
final_path = './scrape_data/files/staff'
os.makedirs(final_path,exist_ok=True)
# Always write whatever was collected, even on an unexpected crash
# or a Ctrl-C partway through.
with open(f'{final_path}/administrative_staff_academic_staff.json', 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

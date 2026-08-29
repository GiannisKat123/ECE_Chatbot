import json
from uuid import uuid4
list_of_files = ['administrative_staff', 'dep', 'edip', 'etep', 'omotimoi']

staff_links = {
    'Ομότιμοι Καθηγητές': 'http://150.140.184.148/omotimoi-kathigites/',
    'Μέλη Εργαστηριακού Διδακτικού Προσωπικού': 'http://150.140.184.148/didaktiko-prosopiko/',
    'Διοικητικό Προσωπικό': 'http://150.140.184.148/dioikitiko-prosopiko/',
    'Μέλη Διδακτικού Ερευνητικού Προσωπικού': 'http://150.140.184.148/didaktiko-prosopiko/',
    'Μέλη Ειδικού Τεχνικού Εργαστηριακού Προσωπικού': 'http://150.140.184.148/didaktiko-prosopiko/'
}

file_to_category = {
    'administrative_staff': 'Διοικητικό Προσωπικό',
    'dep': 'Μέλη Διδακτικού Ερευνητικού Προσωπικού',
    'edip': 'Μέλη Εργαστηριακού Διδακτικού Προσωπικού',
    'etep': 'Μέλη Ειδικού Τεχνικού Εργαστηριακού Προσωπικού',
    'omotimoi': 'Ομότιμοι Καθηγητές',
}

def academic_staff_text_builder(entry: dict) -> str:
    parts = [entry.get('firstname'), entry.get('lastname')]
    print(parts)
    if entry.get('staff_rank') is not None:
        parts.append(f"Βαθμίδα: {entry.get('staff_rank')}")
    if entry.get('staff_category') is not None:
        parts.append(f"Κατηγορία Προσωπικού: {entry.get('staff_category')}")
    if entry.get('lab') is not None:
        parts.append(f"Εργαστήριο: {entry.get('lab')}")
    if entry.get('courses') is not None:
        parts.append(f"Μαθήματα: {entry.get('courses')}")
    if entry.get('description') is not None:
        parts.append(f"Βιογραφία: {entry.get('description')}")
    return '\n'.join(parts)

staff_data_list = []
for name in list_of_files:
    with open(f'./scrape_data/files/staff/{name}_academic_staff.json', 'r', encoding = 'utf-8') as f:
        data = json.load(f)
        
    for staff in data:
        id = uuid4()
        page_context = academic_staff_text_builder(staff)
        metadata = {
            'kind': 'staff',
            'name': f'{staff.get('firstname')} {staff.get('lastname')}',
            'email': staff.get('email'),
            'telephone': staff.get('telephone'),
            'office': staff.get('office'),
            'contact_hours': staff.get('contact_hours'),
            'link': staff.get('link'),
            'personal_website': staff.get('personal_website'),
            'google_scholar': staff.get('google_scholar'),
            'staff_category': file_to_category[name],
            'staff_rank': staff.get('member_title'),
            'lab': staff.get('lab'),
            'courses': staff.get('courses'),
            'source': staff_links[file_to_category[name]],
            "source_file": "staff.json"
        }
        
        staff_data_list.append({
            'id': str(id),
            'page_context': page_context,
            'metadata': metadata
        })
        

with open(f'./scrape_data/files/staff/staff.json', 'w', encoding = 'utf-8') as f:
    json.dump(staff_data_list, f, ensure_ascii=False, indent=2)
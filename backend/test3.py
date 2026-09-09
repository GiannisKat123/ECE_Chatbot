from doc_parsing.registry import pick_route
from pathlib import Path
from pprint import pprint


# doc_name = '1695e362-94fd-490f-963e-a01bc6cdfbae.pdf'
# doc_name = '34ec8f09-fb4d-4360-b344-d65a5f04b582.pdf'
# doc_name = '7d51585f-37ec-4187-a93c-2c1d6df2a4e6.json'

doc_name = 'Αναλυτικός_πίνακας_ανώτατης_διάρκειας_φοίτησης_ανά_ακαδ_έτος_5ετούς.pdf'

backend_dir = Path(__file__).resolve().parent
path = backend_dir / "storage" / "uploads" / doc_name

route = pick_route(path)

print(route)

res = list(route.parser(str(path)))

print(f"Records: {len(res)}")

for record in res:
    print(record.text)
    # pprint(record.clean_metadata(), sort_dicts=False)
    print("-" * 80)

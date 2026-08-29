from doc_parsing import exam_schedule, generic, json_sources, study_guide, registry
from doc_parsing.registry import pick_route
from pathlib import Path

doc_name = '14dbd22b-8eae-4554-a69a-fca10867db18.pdf'

path = Path(f'storage/uploads/{doc_name}')

route = pick_route(path)

print("ROUTE",route)

res = list(route.parser(str(path)))

for record in res:
    print(record)
    print()
    print()
    print()
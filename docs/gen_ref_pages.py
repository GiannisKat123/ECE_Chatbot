"""Generate the API reference pages at build time (run by the mkdocs-gen-files plugin).

* Backend: one page per ``backend/**/*.py`` module, rendered by mkdocstrings
  from the module's docstrings, under ``reference/backend/``.
* Frontends: the pages are written by TypeDoc into ``docs/reference/<app>/``
  (``npm run docs`` in ``admin_frontend/`` and ``chat_frontend/``). This script
  only builds their navigation, or adds a placeholder page explaining how to
  generate them when they are missing.

Each of the three folders gets its own ``SUMMARY.md``, which the
mkdocs-literate-nav plugin expands where ``mkdocs.yml`` points its nav at the
folder.
"""
from pathlib import Path

import mkdocs_gen_files

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
DOCS = ROOT / "docs"
SKIP_DIRS = {"__pycache__", "storage", "vector_indexes", ".venv", "venv"}

FRONTENDS = {
    "admin_frontend": "Admin dashboard",
    "chat_frontend": "Chat widget",
}


def write_nav(folder: str, nav: mkdocs_gen_files.Nav) -> None:
    """Write ``reference/<folder>/SUMMARY.md`` from ``nav``."""
    with mkdocs_gen_files.open(f"reference/{folder}/SUMMARY.md", "w") as fd:
        fd.writelines(nav.build_literate_nav())


# ---------------------------------------------------------------- backend
backend_nav = mkdocs_gen_files.Nav()
with mkdocs_gen_files.open("reference/backend/index.md", "w") as fd:
    fd.write("# Backend API Reference\n\n"
             "One page per module of `backend/`, generated from the docstrings. "
             "Module paths are written as the backend imports them: it runs from "
             "inside `backend/`, so `backend/funcs/indexing.py` is `funcs.indexing`.\n\n"
             "For what each package is for, see the "
             "[backend overview](../../backend.md#api-reference).\n")
backend_nav[("Backend API Reference",)] = "index.md"

for path in sorted(BACKEND.rglob("*.py")):
    rel = path.relative_to(BACKEND)
    if SKIP_DIRS.intersection(rel.parts):
        continue
    parts = rel.with_suffix("").parts
    doc_path = Path(*parts).with_suffix(".md")

    if parts[-1] == "__init__":
        parts = parts[:-1]
        if not parts:  # backend/__init__.py: covered by the landing page above
            continue
        doc_path = doc_path.with_name("index.md")

    identifier = ".".join(parts)
    full_path = Path("reference", "backend", doc_path)
    with mkdocs_gen_files.open(full_path, "w") as fd:
        fd.write(f"# `{identifier}`\n\n::: {identifier}\n")
    mkdocs_gen_files.set_edit_path(full_path, path.relative_to(ROOT).as_posix())
    backend_nav[parts] = doc_path.as_posix()

write_nav("backend", backend_nav)

# ---------------------------------------------------------------- frontends
for app, title in FRONTENDS.items():
    nav = mkdocs_gen_files.Nav()
    out = DOCS / "reference" / app
    nav[(title,)] = "index.md"
    if (out / "index.md").exists():
        for page in sorted(out.rglob("*.md"), key=lambda p: p.as_posix().lower()):
            rel = page.relative_to(out)
            if rel.as_posix() == "index.md":
                continue
            nav[rel.with_suffix("").parts] = rel.as_posix()
    else:
        with mkdocs_gen_files.open(f"reference/{app}/index.md", "w") as fd:
            fd.write(f"# {title}\n\n"
                     "!!! warning \"Not generated\"\n"
                     "    The TypeScript reference is produced by TypeDoc. Run\n"
                     f"    `npm install && npm run docs` in `{app}/` and rebuild the site.\n")
    write_nav(app, nav)

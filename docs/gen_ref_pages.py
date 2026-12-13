"""Generate the code reference pages at build time (run by the mkdocs-gen-files plugin).

* Backend: one page per ``backend/**/*.py`` module, rendered by mkdocstrings
  from the module's docstrings.
* Frontends: the pages are written by TypeDoc into ``docs/reference/<app>/``
  (``npm run docs`` in ``admin_frontend/`` and ``chat_frontend/``). This script
  only links them into the navigation, or adds a placeholder page explaining
  how to generate them when they are missing.

The navigation of the whole "Code reference" section is written to
``reference/SUMMARY.md`` for the mkdocs-literate-nav plugin.
"""
from pathlib import Path

import mkdocs_gen_files

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
DOCS = ROOT / "docs"
SKIP_DIRS = {"__pycache__", "storage", "vector_indexes", ".venv", "venv"}

FRONTENDS = {
    "admin_frontend": "Admin dashboard (admin_frontend)",
    "chat_frontend": "Chat widget (chat_frontend)",
}

nav = mkdocs_gen_files.Nav()

# ---------------------------------------------------------------- backend
for path in sorted(BACKEND.rglob("*.py")):
    rel = path.relative_to(BACKEND)
    if SKIP_DIRS.intersection(rel.parts):
        continue
    parts = rel.with_suffix("").parts
    doc_path = Path("reference", "backend", *parts).with_suffix(".md")

    if parts[-1] == "__init__":
        parts = parts[:-1]
        doc_path = doc_path.with_name("index.md")
        if not parts:  # backend/__init__.py: the section landing page
            with mkdocs_gen_files.open(doc_path, "w") as fd:
                fd.write("# Backend\n\n"
                         "One page per module of `backend/`, generated from the "
                         "docstrings. Module paths are given as the backend "
                         "imports them (it runs from inside `backend/`).\n")
            nav[("Backend",)] = doc_path.relative_to("reference").as_posix()
            continue

    identifier = ".".join(parts)
    with mkdocs_gen_files.open(doc_path, "w") as fd:
        fd.write(f"# `{identifier}`\n\n::: {identifier}\n")
    mkdocs_gen_files.set_edit_path(doc_path, path.relative_to(ROOT).as_posix())
    nav[("Backend", *parts)] = doc_path.relative_to("reference").as_posix()

# ---------------------------------------------------------------- frontends
for app, title in FRONTENDS.items():
    out = DOCS / "reference" / app
    if (out / "index.md").exists():
        nav[(title,)] = f"{app}/index.md"
        for page in sorted(out.rglob("*.md")):
            rel = page.relative_to(out)
            if rel.name == "index.md" and rel.parent == Path("."):
                continue
            nav[(title, *rel.with_suffix("").parts)] = f"{app}/{rel.as_posix()}"
    else:
        placeholder = Path("reference", app, "index.md")
        with mkdocs_gen_files.open(placeholder, "w") as fd:
            fd.write(f"# {title}\n\n"
                     "!!! warning \"Not generated\"\n"
                     "    The TypeScript reference is produced by TypeDoc. Run\n"
                     f"    `npm install && npm run docs` in `{app}/` and rebuild the site.\n")
        nav[(title,)] = f"{app}/index.md"

with mkdocs_gen_files.open("reference/SUMMARY.md", "w") as nav_file:
    nav_file.writelines(nav.build_literate_nav())

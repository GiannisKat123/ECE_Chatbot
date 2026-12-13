# Admin dashboard

`admin_frontend/` is a React + TypeScript single-page app (Vite, Tailwind).
Department staff use it to manage what the chatbot knows and how it answers.
In production nginx serves it at the site root, on the same origin as the API
(`/api`), so the login cookie is first-party.

## Roles

| Role | Can do |
|---|---|
| `editor` | Everything below except **Admins** |
| `admin` | Everything, including creating and deleting accounts |

The **Admins** tab is hidden from editors, and the API enforces the same rule.

## Pages

### Documents (`/documents`)
The landing page after sign-in.

- **Upload** a file with an index name, a source link (required) and a
  description. The description matters: it is how questions are routed to
  documents (see [Answering a question](answering.md#2-choose-the-documents)).
- **Register** of all documents with status (`pending`, `processing`,
  `ready`, `failed`), chunk count, size and upload date.
- Per document: a **use** toggle (include it in retrieval or not),
  **Reindex** and **Delete**. Click a chunk count to inspect the chunks and
  their metadata, which is the quickest way to see whether a parser
  understood a document.

### Chunking (`/chunking`)
Strategy (characters or tokens), chunk size, minimum size and overlap. Saving
can optionally rebuild every document. Settings apply to prose only; table
rows, exams and staff records are always one chunk each (see
[Document ingestion](ingestion.md#chunking)).

### Retrieval (`/retrieval`)
The retrieval rules: language handling, identifier rules, facet boosts,
sibling groups and per-source citation labels. Load a preset (`generic` or
`ece_upatras`) as a starting point. Invalid rules are rejected on save with a
message. See [Retrieval rules](answering.md#retrieval-rules).

### Prompt (`/prompt`)
One tab per prompt type (`system`, `condense`, `guard`, `off_topic`,
`refusal`, `router_system`, `router_user`), with a live check of the required
placeholders. See [Prompts](answering.md#prompts).

### Playground (`/playground`)
Ask the live pipeline a question and see the streamed answer together with
the exact passages it used, numbered as the answer cites them. A side panel
limits retrieval to one source, adds metadata filters (e.g. `kind = exam`) and
sets how many passages reach the model. Use it to check a change to
documents, prompts or rules before visitors see it.

### Admins (`/admins`, admin only)
Create `admin` or `editor` accounts (password at least 12 characters) and
delete accounts. Your own account cannot be deleted from here.

## Code layout

```text
admin_frontend/src/
├── App.tsx              routes; protected and role-restricted sections
├── api/                 fetch client (cookie credentials) and endpoint functions
├── context/             auth state (current user, sign-in, sign-out)
├── components/          layout, header/footer, route guards, UI primitives
├── pages/               one file per page (markup)
├── utilities/           one hook per page (state and behaviour)
└── models/Type.ts       shared TypeScript types
```

Pages contain markup only; each page's state and API calls live in a matching
hook in `utilities/` (e.g. `documents.tsx` ↔ `document_utilities.ts`).

## Commands

```bash
npm run dev       # dev server on :5173, proxies /api to the backend
npm run build     # type-check and build to dist/
npm run lint      # oxlint
```

`VITE_API_BASE` (default `/api`) is inlined at build time; rebuild after
changing it.

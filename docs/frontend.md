# Frontend TypeScript Documentation

This section documents the two **frontends** of the ECE Chatbot. Both are
written in **TypeScript** with **React 19**, built with **Vite** and styled with
**Tailwind CSS**, and both talk only to the backend's HTTP API.

| App | Folder | Who uses it |
|---|---|---|
| **Admin dashboard** | `admin_frontend/` | Department staff: upload documents, tune chunking, retrieval rules and prompts, test questions, manage accounts. |
| **Chat widget** | `chat_frontend/` | Visitors of the department website: ask questions and read cited answers. |

## Overview

- [Admin dashboard](admin-dashboard.md): roles, what each page does, the code
  layout and the commands to run and build it.
- [Chat widget](chat-widget.md): how it is embedded in the WordPress site, how a
  question is streamed, its configuration and how to build and test it.

In short:

- The **dashboard** is a single-page app routed with React Router. Each page in
  `src/pages/` keeps its state and API calls in a hook in `src/utilities/`
  (for example `pages/documents.tsx` and `utilities/document_utilities.ts`), and
  every backend call goes through the typed wrappers in `src/api/endpoints.ts`.
- The **widget** is built into a single script, `ece-chat-widget.js`, that
  mounts itself inside a shadow root, so the host page's CSS cannot break it.
  `useChat.ts` holds the conversation and the streaming logic; `ChatWidget.tsx`
  only renders it.

## API Reference

Generated with [TypeDoc](https://typedoc.org/) from the TSDoc comments in the
source, one page per file:

- [Admin dashboard API reference](reference/admin_frontend/index.md)
- [Chat widget API reference](reference/chat_frontend/index.md)

To regenerate them locally, run `npm run docs` in `admin_frontend/` and
`chat_frontend/` before building the site.

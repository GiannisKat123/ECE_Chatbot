/**
 * @file main.tsx
 * @description Browser entry point of the admin frontend (Vite). Mounts the root
 * {@link App} component into the `#root` element of `index.html` and loads the global
 * Tailwind stylesheet. All providers (router, auth) live inside App, so this file stays
 * a plain mount.
 */
import React from 'react';
import {createRoot} from 'react-dom/client';
import './index.css';
import App from './App';

// FIX (critical): this file rendered <BrowserRouter> and <AuthProvider>, and App.tsx
// renders its own <BrowserRouter> and <AuthProvider> inside them. React Router throws
// on a nested Router — "You cannot render a <Router> inside another <Router>" — which
// is a blank screen, not a warning. The duplicated AuthProvider was a second bug behind
// the first: two independent auth contexts, two GET /auth/me calls on boot, and every
// useAuth() inside App resolving to the inner provider while the outer one sat there
// holding a second copy of the session. App is self-contained, so the entry point just
// mounts it.
//
// If you would rather own the providers here, delete them from App.tsx instead — but
// exactly one of the two files can have them.

// FIX: the old import was `from '../src/App.tsx'` — climbing out of src/ and back in,
// with an explicit .tsx extension. It resolves, but it breaks the moment the file moves
// and it is inconsistent with the './index.css' on the line above it.

// NOTE: @tanstack/react-query was set up here with a QueryClientProvider, but nothing in
// the app uses it — every screen does its own fetching through the hooks in utilities/.
// I have dropped the provider since it wrapped nothing. Either remove the dependency, or
// keep this line and start migrating the hooks to it:
//   import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// Mount the app. The `!` asserts that index.html always contains <div id="root">.
// StrictMode double-invokes renders and effects in development only, to surface
// impure components and missing effect cleanups; it has no effect in production.
createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
        <App/>
    </React.StrictMode>
)

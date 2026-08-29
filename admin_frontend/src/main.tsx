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

createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
        <App/>
    </React.StrictMode>
)

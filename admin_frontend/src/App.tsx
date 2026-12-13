/**
 * @file App.tsx
 * @description Root component and route table of the admin dashboard.
 *
 * Provider order (outermost first):
 *  1. `BrowserRouter`  - HTML5 history routing.
 *  2. `AuthProvider`   - session state (`useAuth()`); must sit inside the router because
 *                        it may navigate, and outside every route that reads the session.
 *
 * Route tree:
 *  - `/login`            public, rendered inside {@link UnprotectedLayout}.
 *  - everything else     gated by {@link ProtectedRoute} (redirects to /login when there
 *                        is no session) and framed by {@link Layout} (header, tabs, footer).
 *    - `/`               redirects to `/documents`.
 *    - `/documents`, `/chunking`, `/retrieval`, `/prompt`, `/playground`
 *                        one page per admin tab.
 *    - `/admins`         additionally gated by {@link RoleRoute}: only the `admin` role;
 *                        anyone else is redirected to /documents.
 *    - `*`               in-app 404 ({@link NotFound}), shown only to signed-in users.
 */
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom"
import { AuthProvider } from "./context/auth_context"
import { ProtectedRoute } from "./components/protected_route"
import { RoleRoute } from "./components/role_route"
import Chunking from "./pages/chunking"
import Retrieval from "./pages/retrieval"
import Playground from "./pages/playground"
import Documents from "./pages/documents"
import { Layout } from "./components/layout"
import Login from "./pages/login"
import Prompt from "./pages/prompt"
import Admins from "./pages/admins"
import { UnprotectedLayout } from "./components/unprotected_layout"

/**
 * Fallback page for unknown paths inside the protected area.
 * Unauthenticated visitors never see it: ProtectedRoute redirects them first.
 */
const NotFound = () => (
    <div className = 'sheet px-6 py-14 text-center'>
        <p className = 'font-mono text-[11px] uppercase tracking-[0.12em] text-crimson'>404</p>
        <p className = 'mt-3 text-[13px] text-muted'>Αυτή η σελίδα δεν υπάρχει</p>
    </div>
)

/** Root component: router + auth provider + the full route table. */
const App = () => (
    <BrowserRouter>
        <AuthProvider>
            <Routes>
                
                {/* Public routes: no session required. */}
                <Route element={<UnprotectedLayout />}><Route path='/login' element = {<Login />} /></Route>
                    
                {/* Protected routes: ProtectedRoute renders its <Outlet/> only for a signed-in user,
                    and Layout wraps every admin page in the shared chrome. */}
                <Route element = {<ProtectedRoute/>}>
                    <Route element={<Layout />}>
                        
                        <Route index element = {<Navigate to='/documents' replace/>} />
                        <Route path='/documents' element = {<Documents />} />
                        <Route path='/chunking' element = {<Chunking />} />
                        <Route path='/retrieval' element = {<Retrieval />} />
                        <Route path='/prompt' element = {<Prompt />} />
                        <Route path='/playground' element = {<Playground />} />
                        {/* Admin-only: RoleRoute sits inside ProtectedRoute, so the session check has
                            already finished, and sends editors back to /documents. The API enforces
                            the same rule independently. */}
                        <Route element = {<RoleRoute role='admin' />}>
                            <Route path='/admins' element = {<Admins />} />
                        </Route>
                        <Route path='*' element = {<NotFound />} />
                    </Route>
                </Route>
            </Routes>
        </AuthProvider>
    </BrowserRouter>
)

export default App;
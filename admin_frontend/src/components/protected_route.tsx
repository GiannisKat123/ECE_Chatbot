/**
 * @file protected_route.tsx
 * @description Route guard for the signed-in area. Used as a layout route in App.tsx:
 * every child route renders only when a user is signed in.
 */
import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../context/auth_context";
import { Spinner } from "./ui/primitives";

/**
 * Authentication guard.
 * - While the boot-time session check runs, shows a full-screen spinner (rendering the
 *   redirect too early would bounce a valid session to /login on every refresh).
 * - Signed out: redirects to /login, remembering the requested URL in `state.from`
 *   so the login page can send the user back after signing in.
 * - Signed in: renders the child routes through `<Outlet/>`.
 */
export const ProtectedRoute = () => {
    const {user, checking} = useAuth();
    const location = useLocation();
    if (checking){
        return (
            <div className = 'flex min-h-screen items-center justify-center gap-2 text-muted'>
                <Spinner />
                <span className = 'font-mono text-[11px] uppercase tracking-[0.12em]'>Έλεγχος συνεδρίας</span>
            </div>
        )
    }

    // FIX: only the pathname was preserved, so a session that expired on
    // /documents?index_name=syllabus sent the user back to /documents with the query
    // string gone. login_utilities reads this `from` value verbatim.
    if (!user) return <Navigate to = '/login' replace state = {{ from: `${location.pathname}${location.search}${location.hash}` }}/>
    return <Outlet/>
}

import { Navigate, Outlet } from "react-router-dom";
import { useAuth } from "../context/auth_context";
import { Spinner } from "./ui/primitives";

/**
 * Restrict a route subtree to one role.
 *
 * Wrap it INSIDE ProtectedRoute, not instead of it: this answers "may this
 * signed-in person be here", and ProtectedRoute answers "is anyone signed in".
 * Used alone, `user` is null while the session check is still running and an
 * admin would be bounced on every refresh.
 *
 * The API refuses an editor independently — see `require_admin`. This exists so
 * they get sent somewhere useful instead of a screen of failed requests.
 */
export const RoleRoute = ({ role, redirectTo = '/documents' }: {
    role: string
    redirectTo?: string
}) => {
    const { user, checking } = useAuth()

    if (checking) {
        return (
            <div className='flex min-h-screen items-center justify-center gap-2 text-muted'>
                <Spinner />
                <span className='font-mono text-[11px] uppercase tracking-[0.12em]'>
                    Έλεγχος δικαιωμάτων
                </span>
            </div>
        )
    }

    // `replace` so the blocked URL does not sit in history: pressing Back would
    // otherwise land here again and bounce, which reads as a broken button.
    if (user?.role !== role) return <Navigate to={redirectTo} replace />
    return <Outlet />
}
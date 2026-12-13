/**
 * @file auth_context.tsx
 * @description Authentication state for the whole app.
 *
 * {@link AuthProvider} restores the session once on boot (`GET /auth/me`, which works
 * off the session cookie / token the API client sends) and exposes `signIn` / `signOut`.
 * Components read it with {@link useAuth}.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import type { UserDetails } from "../models/Type";
import { auth } from "../api/endpoints";


/** Value exposed by the auth context (read it with {@link useAuth}). */
export interface AuthValue {
    /** The signed-in user, or null when signed out (or not yet known, see `checking`). */
    user: UserDetails | null
    /** True until the initial session check has finished; guards should wait for it. */
    checking: boolean
    /** Logs in with credentials, stores the user and returns it. Rejects on bad credentials. */
    signIn: (username:string, password:string) => Promise<UserDetails>
    /** Logs out on the server and always clears the local user, even if the request fails. */
    signOut: () => Promise<void>
}

// null default: lets useAuth detect use outside the provider.
const AuthContext = createContext<AuthValue | null>(null)

/**
 * Provides {@link AuthValue} to its subtree. Render it once, near the root (see App.tsx).
 * @param children - The app subtree that may call {@link useAuth}.
 */
export const AuthProvider = ({children}: {children: ReactNode}) => {
    const [user, setUser] = useState<UserDetails|null>(null)
    const [checking, setChecking] = useState(true)

    // Restore an existing session on mount. `alive` guards against setting state after
    // unmount (and against the duplicate effect run of React StrictMode in development).
    useEffect(() => {
        let alive = true
        auth.me()
            .then((u) => alive && setUser(u))
            .catch(() => alive && setUser(null))
            .finally(() => alive && setChecking(false))
        return () => {alive = false}
    }, [])

    // Stable identities (useCallback) so consumers' effects don't re-run on every render.
    const signIn = useCallback(async(username:string, password:string) =>{
        const u = await auth.login(username, password)
        setUser(u)
        return u
    }, [])

    const signOut = useCallback(async() =>{
        try{await auth.logout()}
        finally{setUser(null)}
    },[])
    
    // Memoised so context consumers re-render only when one of these actually changes.
    const value = useMemo(() => ({user, checking, signIn, signOut}), [user, checking, signIn, signOut])

    return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>

}

/**
 * Reads the auth context.
 * @returns The current {@link AuthValue}.
 * @throws Error when called outside an {@link AuthProvider}.
 */
export const useAuth = (): AuthValue => {
    const ctx = useContext(AuthContext);
    if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
    return ctx
}

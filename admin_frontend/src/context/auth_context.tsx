import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import type { UserDetails } from "../models/Type";
import { auth } from "../api/endpoints";


interface AuthValue {
    user: UserDetails | null
    checking: boolean
    signIn: (username:string, password:string) => Promise<UserDetails>
    signOut: () => Promise<void>
}

const AuthContext = createContext<AuthValue | null>(null)

export const AuthProvider = ({children}: {children: ReactNode}) => {
    const [user, setUser] = useState<UserDetails|null>(null)
    const [checking, setChecking] = useState(true)

    useEffect(() => {
        let alive = true
        auth.me()
            .then((u) => alive && setUser(u))
            .catch(() => alive && setUser(null))
            .finally(() => alive && setChecking(false))
        return () => {alive = false}
    }, [])

    const signIn = useCallback(async(username:string, password:string) =>{
        const u = await auth.login(username, password)
        setUser(u)
        return u
    }, [])

    const signOut = useCallback(async() =>{
        try{await auth.logout()}
        finally{setUser(null)}
    },[])
    
    const value = useMemo(() => ({user, checking, signIn, signOut}), [user, checking, signIn, signOut])

    return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>

}

export const useAuth = (): AuthValue => {
    const ctx = useContext(AuthContext);
    if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
    return ctx
}

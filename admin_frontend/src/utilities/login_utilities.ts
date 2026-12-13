/**
 * @file login_utilities.ts
 * @description State and behaviour of the login page ({@link useLoginLogic}), kept
 * separate from the markup in pages/login.tsx.
 */
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from '../context/auth_context';
import { ApiError } from "../api/client";

/** Router state set by ProtectedRoute: the URL the user tried to open before being sent to /login. */
interface LocationState{ from?: string};

/**
 * Login form logic.
 *
 * - Holds the controlled field values, the error message and the busy flag.
 * - Focuses the username field on mount and moves focus to the error message when
 *   one appears, so screen-reader and keyboard users notice it.
 * - Redirects to the originally requested page (`state.from`, default /documents)
 *   after a successful sign-in, and immediately if a session already exists.
 *
 * @returns Field values and setters, refs for the username input and the error
 *          paragraph, and the form's submit handler.
 */
const useLoginLogic = () => {
    const {signIn, user} = useAuth();
    const navigate = useNavigate();
    const location = useLocation();

    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [errorMsg, setErrorMsg] = useState('');
    const [isLoading, setIsLoading] = useState(false);

    const userRef = useRef<HTMLInputElement>(null);
    const errRef = useRef<HTMLParagraphElement>(null);
    // FIX: a successful sign-in navigates away and unmounts this component, but the
    // `finally` block still ran setIsLoading on it. React logs a warning and, on a
    // failed-then-successful retry, the stale write could re-enable a form that is
    // already gone.
    const mounted = useRef(true);

    // Where to go after signing in.
    const from = (location.state as LocationState | null)?.from ?? '/documents';

    useEffect(() => {
        mounted.current = true
        return () => { mounted.current = false }
    }, [])

    // Autofocus the username field.
    useEffect(() => {
        userRef.current?.focus()
    }, [])

    // Move focus to a new error message.
    useEffect(() => {
        if (errorMsg) errRef.current?.focus()
    }, [errorMsg])

    // Already signed in (e.g. opened /login with a valid session): leave the page.
    // `replace` keeps /login out of the history so Back doesn't return here.
    useEffect(() => {
        if (user) navigate(from, {replace:true})
    }, [user, from, navigate])

    /**
     * Submit handler: validates, signs in through the auth context and navigates.
     * On failure shows the API's message and clears the password field.
     */
    const handleSubmit = async(event: FormEvent<HTMLFormElement>) =>{
        event.preventDefault();
        if (isLoading) return; // ignore double submits

        const name = username.trim();
        // CORRECTION: I previously said an empty form reached the API. It does not —
        // login.tsx puts `required` on both inputs, so the browser blocks that. What
        // `required` does NOT catch is a whitespace-only username: it passes validation,
        // then trims to '' here and gets posted. This guard covers that case.
        if (!name || !password){
            setErrorMsg("Enter both a username and a password");
            return;
        }

        setIsLoading(true);
        setErrorMsg('');
        try{
            await signIn(name, password);
            if (!mounted.current) return;
            navigate(from, {replace: true})
        }catch(err){
            if (!mounted.current) return;
            console.log(err);
            const message = err instanceof ApiError ? err.message : "Something went wrong. Try again in a moment"
            setErrorMsg(message);
            setPassword('');
        }finally{
            if (mounted.current) setIsLoading(false)
        }
    }

    return {
        /** Username field. */
        username,
        /** Setter of `username`. */
        setUsername,
        /** Password field. */
        password,
        /** Setter of `password`. */
        setPassword,
        /** Sign-in error message; empty when there is none. */
        errorMsg,
        /** Setter of `errorMsg`. */
        setErrorMsg,
        /** True while the sign-in request runs. */
        isLoading,
        /** Setter of `isLoading`. */
        setIsLoading,
        /** Username input, focused on mount. */
        userRef,
        /** Error message element, focused when an error appears so screen readers announce it. */
        errRef,
        handleSubmit
    }
}

export default useLoginLogic;

import { useEffect, useRef, useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from '../context/auth_context';
import { ApiError } from "../api/client";

interface LocationState{ from?: string};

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

    const from = (location.state as LocationState | null)?.from ?? '/documents';

    useEffect(() => {
        mounted.current = true
        return () => { mounted.current = false }
    }, [])

    useEffect(() => {
        userRef.current?.focus()
    }, [])

    useEffect(() => {
        if (errorMsg) errRef.current?.focus()
    }, [errorMsg])

    useEffect(() => {
        if (user) navigate(from, {replace:true})
    }, [user, from, navigate])

    const handleSubmit = async(event: FormEvent<HTMLFormElement>) =>{
        event.preventDefault();
        if (isLoading) return;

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
        username, setUsername,
        password, setPassword,
        errorMsg, setErrorMsg,
        isLoading, setIsLoading,
        userRef, errRef,
        handleSubmit
    }
}

export default useLoginLogic;

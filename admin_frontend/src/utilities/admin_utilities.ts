/**
 * @file admin_utilities.ts
 * @description State and behaviour of the administrator-accounts page
 * ({@link useAdminLogic}), plus the client-side validators used by its form.
 */
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import type { UserDetails } from "../models/Type";
import { admins } from "../api/endpoints";
import { ApiError } from "../api/client";

/** The ApiError's message when there is one, otherwise `fallback` (for unexpected errors). */
const message = (err: unknown, fallback: string) =>
    err instanceof ApiError ? err.message : fallback

// Mirrors api/models.py AdminCreate. Kept here as well as on the server so the
// person gets told before a round trip, not because the client is trusted --
// the server rejects the same cases regardless.
/** Minimum password length for new accounts. */
export const MIN_PASSWORD = 12

/**
 * Validates a new password: at least {@link MIN_PASSWORD} characters and at least three
 * of the four classes lowercase, uppercase, digit, symbol (Latin or Greek letters).
 * @returns A Greek error message, or `''` when the password is acceptable.
 */
export const passwordProblem = (value: string): string => {
    if (value.length < MIN_PASSWORD) return `Ο κωδικός χρειάζεται τουλάχιστον ${MIN_PASSWORD} χαρακτήρες`
    // Count how many character classes appear (true values survive the filter).
    const classes = [
        /[a-zα-ω]/.test(value),
        /[A-ZΑ-Ω]/.test(value),
        /[0-9]/.test(value),
        /[^\p{L}\p{N}]/u.test(value),
    ].filter(Boolean).length
    // Length alone lets through "aaaaaaaaaaaa".
    if (classes < 3) return 'Ο κωδικός χρειάζεται πεζά, κεφαλαία, αριθμούς ή σύμβολα (τουλάχιστον τρία από τα τέσσερα)'
    return ''
}

/**
 * Validates a username: at least 3 characters after trimming, Latin letters, digits and `. _ -` only.
 * @returns A Greek error message, or `''` when the username is acceptable.
 */
export const usernameProblem = (value: string): string => {
    const name = value.trim()
    if (name.length < 3) return 'Το όνομα χρήστη χρειάζεται τουλάχιστον 3 χαρακτήρες'
    if (!/^[A-Za-z0-9._-]+$/.test(name)) return 'Το όνομα χρήστη δέχεται μόνο λατινικούς χαρακτήρες, αριθμούς και . _ -'
    return ''
}

/**
 * Logic of the Admins page: loads the account list, drives the "create account" form
 * and the two-step delete confirmation.
 *
 * State overview:
 * - `accounts`      current list, kept sorted by username after a create.
 * - form fields     `username`, `email`, `password`, `confirm`, `role`.
 * - `isLoading`     list is loading; `isSaving` create request in flight.
 * - `busy`          username of the account currently being deleted (or null).
 * - `pendingDelete` account whose row shows the "Delete? Yes / Cancel" prompt.
 * - `errorMsg` / `notice`  error and success messages shown above the buttons.
 *
 * @returns The state above with setters, `validationError` (first problem of the
 *          form, or ''), the `create` / `remove` / `reset` actions, `reload`, and
 *          `userRef` (the username input, focused on mount and after a create).
 */
const useAdminLogic = () => {
    const [accounts, setAccounts] = useState<UserDetails[]>([])
    const [username, setUsername] = useState('')
    // Least privilege by default, matching the server's own default. Someone
    // who does not consciously choose "admin" should not create one.
    const [role, setRole] = useState<'admin' | 'editor'>('editor')
    const [email, setEmail] = useState('')
    const [password, setPassword] = useState('')
    const [confirm, setConfirm] = useState('')
    const [isLoading, setIsLoading] = useState(true)
    const [isSaving, setIsSaving] = useState(false)
    const [busy, setBusy] = useState<string | null>(null)
    const [pendingDelete, setPendingDelete] = useState<UserDetails | null>(null)
    const [errorMsg, setErrorMsg] = useState('')
    const [notice, setNotice] = useState('')

    const userRef = useRef<HTMLInputElement>(null)
    // Same guard login_utilities uses: the request can outlive the component if
    // the person navigates away mid-save.
    const mounted = useRef(true)

    useEffect(() => {
        mounted.current = true
        return () => { mounted.current = false }
    }, [])

    useEffect(() => { userRef.current?.focus() }, [])

    /** Fetches the account list. Stable identity, so it can be an effect dependency. */
    const load = useCallback(async () => {
        setIsLoading(true)
        try {
            setAccounts(await admins.list())
            setErrorMsg('')
        }
        catch (err) { setErrorMsg(message(err, 'Δεν ήταν δυνατή η φόρτωση των λογαριασμών')) }
        finally { if (mounted.current) setIsLoading(false) }
    }, [])

    useEffect(() => { void load() }, [load])

    // Everything wrong with the form, in the order the fields appear. The button
    // reads the first one; showing all four at once is noise while typing.
    const validationError =
        usernameProblem(username)
        || (!email.trim() ? 'Συμπλήρωσε ένα email' : '')
        || passwordProblem(password)
        || (password !== confirm ? 'Οι δύο κωδικοί δεν ταιριάζουν' : '')

    /** Clears the form back to its initial state, including messages. */
    const reset = () => {
        setUsername(''); setEmail(''); setPassword(''); setConfirm('')
        setRole('editor')
        setErrorMsg(''); setNotice('')
    }

    /** Deletes an account (called from the confirmation prompt) and drops it from the list. */
    const remove = async (account: UserDetails) => {
        setBusy(account.username)
        setErrorMsg(''); setNotice('')
        try {
            await admins.remove(account.username)
            if (!mounted.current) return
            setAccounts((prev) => prev.filter((a) => a.username !== account.username))
            setNotice(`Ο λογαριασμός ${account.username} διαγράφηκε`)
        }
        catch (err) {
            if (!mounted.current) return
            // The server refuses self-deletion and removing the last
            // administrator; both come back as a message worth showing verbatim.
            setErrorMsg(message(err, 'Δεν ήταν δυνατή η διαγραφή του λογαριασμού'))
        }
        finally {
            if (mounted.current) { setBusy(null); setPendingDelete(null) }
        }
    }

    /**
     * Creates an account from the form. Validates first, then posts; on success the
     * returned account is added to the list and the form is reset.
     */
    const create = async (event?: FormEvent) => {
        event?.preventDefault()
        if (isSaving) return
        if (validationError) {
            setErrorMsg(validationError)
            return
        }

        // Snapshot before the await, as config_utilities does: the fields are
        // cleared on success and reading them afterwards would race the user.
        const payload = {
            username: username.trim().toLowerCase(),
            email: email.trim(),
            password,
            role,
        }

        setIsSaving(true)
        setErrorMsg('')
        setNotice('')
        try {
            const created = await admins.create(payload)
            if (!mounted.current) return
            // Trust the response rather than the payload: the server lower-cases
            // the username and may normalise the email.
            setAccounts((prev) => [...prev, created].sort((a, b) => a.username.localeCompare(b.username)))
            reset()
            setNotice(`Ο λογαριασμός ${created.username} δημιουργήθηκε και μπορεί να συνδεθεί άμεσα`)
            userRef.current?.focus()
        }
        catch (err) {
            if (!mounted.current) return
            setErrorMsg(message(err, 'Δεν ήταν δυνατή η δημιουργία του λογαριασμού'))
            // The username may be taken, so it stays. The passwords do not: a
            // failed submit leaving them on screen is the one field worth clearing.
            setPassword('')
            setConfirm('')
        }
        finally { if (mounted.current) setIsSaving(false) }
    }

    return {
        /** Administrator accounts, as listed by the server. */
        accounts,
        /** Username field of the create form. */
        username,
        /** Setter of `username`. */
        setUsername,
        /** Role picked for the new account (default `editor`). */
        role,
        /** Setter of `role`. */
        setRole,
        /** Username of the account being deleted, or null. */
        busy,
        /** Account whose delete confirmation is showing, or null. */
        pendingDelete,
        /** Setter of `pendingDelete`. */
        setPendingDelete,
        remove,
        /** Email field of the create form. */
        email,
        /** Setter of `email`. */
        setEmail,
        /** Password field of the create form. */
        password,
        /** Setter of `password`. */
        setPassword,
        /** Password confirmation field. */
        confirm,
        /** Setter of `confirm`. */
        setConfirm,
        /** True while the account list loads. */
        isLoading,
        /** True while a new account is being created. */
        isSaving,
        /** Error message shown on the page; empty when there is none. */
        errorMsg,
        /** Setter of `errorMsg`. */
        setErrorMsg,
        /** Success message shown on the page; empty when there is none. */
        notice,
        /** Username input; focused on mount and after a create. */
        userRef,
        /** First problem with the form, or an empty string when it can be submitted. */
        validationError,
        create,
        reset,
        /** Reloads the account list. */
        reload: load,
    }
}

export default useAdminLogic

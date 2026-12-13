/**
 * @file admins.tsx
 * @description Admins page (`/admins`): create administrator / editor accounts and
 * delete existing ones. Logic lives in {@link useAdminLogic}; this file is markup.
 * The tab is only shown to the `admin` role, and the API enforces the same rule.
 */
import { Eyebrow, EmptyState, Loading, Notice, SectionHead, Sheet, Spinner } from "../components/ui/primitives";
import useAdminLogic, { MIN_PASSWORD } from "../utilities/admin_utilities";
import { useAuth } from "../context/auth_context";

/** Shared Tailwind classes: text input, label wrapper, label text. */
const field = 'w-full border border-rule bg-white px-3 py-2 text-[13px] text-ink outline-none transition-colors focus:border-crimson'
const label = 'grid gap-1.5'
const labelText = 'font-mono text-[10.5px] uppercase tracking-[0.12em] text-muted'

/** The Admins page component. Two cards: the "new account" form and the account list. */
export const Admins = () => {
    // The signed-in user, to mark their own row and hide its delete button.
    const { user } = useAuth()
    const {
        accounts, username, setUsername, email, setEmail,
        password, setPassword, confirm, setConfirm,
        role, setRole, busy, pendingDelete, setPendingDelete, remove,
        isLoading, isSaving, errorMsg, notice, userRef,
        validationError, create, reset,
    } = useAdminLogic()

    return (
        <div className='grid gap-6'>
            <Sheet>
                <SectionHead
                    label='Admins'
                    title='Νέος διαχειριστής'
                    action={
                        <Eyebrow className='text-muted'>
                            {accounts.length} {accounts.length === 1 ? 'λογαριασμός' : 'λογαριασμοί'}
                        </Eyebrow>
                    }
                />

                <form onSubmit={(e) => void create(e)} className='grid gap-4 px-6 pb-6'>
                    <p className='max-w-prose text-[12.5px] leading-relaxed text-muted'>
                        Ο νέος λογαριασμός αποκτά πλήρη πρόσβαση σε όλες τις ενότητες αυτής της
                        σελίδας — έγγραφα, οδηγίες και ρυθμίσεις ανάκτησης. Δώσ&apos; τον μόνο σε
                        άτομα που πρέπει να τα αλλάζουν.
                    </p>

                    <div className='grid gap-4 sm:grid-cols-2'>
                        <label className={label}>
                            <span className={labelText}>Όνομα χρήστη</span>
                            <input
                                ref={userRef}
                                className={field}
                                value={username}
                                onChange={(e) => setUsername(e.target.value)}
                                autoComplete='off'
                                spellCheck={false}
                                required
                            />
                        </label>

                        <label className={label}>
                            <span className={labelText}>Email</span>
                            <input
                                className={field}
                                type='email'
                                value={email}
                                onChange={(e) => setEmail(e.target.value)}
                                autoComplete='off'
                                required
                            />
                        </label>

                        <label className={label}>
                            <span className={labelText}>Κωδικός</span>
                            <input
                                className={field}
                                type='password'
                                value={password}
                                onChange={(e) => setPassword(e.target.value)}
                                // new-password, not current-password: this form creates an
                                // account, and the browser must not offer the signed-in
                                // admin's own saved credentials here.
                                autoComplete='new-password'
                                required
                            />
                        </label>

                        <label className={label}>
                            <span className={labelText}>Επιβεβαίωση κωδικού</span>
                            <input
                                className={field}
                                type='password'
                                value={confirm}
                                onChange={(e) => setConfirm(e.target.value)}
                                autoComplete='new-password'
                                required
                            />
                        </label>
                    </div>

                    {/* Role picker: two radio cards, the selected one outlined in crimson. */}
                    <fieldset className='grid gap-2'>
                        <legend className={labelText}>Ρόλος</legend>
                        <div className='grid gap-2 sm:grid-cols-2'>
                            {([
                                { value: 'editor', el: 'Συντάκτης',
                                  hint: 'Έγγραφα, οδηγίες, ρυθμίσεις και δοκιμή. Δεν βλέπει τους λογαριασμούς.' },
                                { value: 'admin', el: 'Διαχειριστής',
                                  hint: 'Ό,τι και ο συντάκτης, συν δημιουργία και διαγραφή λογαριασμών.' },
                            ] as const).map((option) => (
                                <label
                                    key={option.value}
                                    className={`grid cursor-pointer gap-1 border p-3 transition-colors ${
                                        role === option.value
                                            ? 'border-crimson bg-crimson/5'
                                            : 'border-rule hover:border-neutral-300'
                                    }`}
                                >
                                    <span className='flex items-center gap-2'>
                                        <input
                                            type='radio'
                                            name='role'
                                            value={option.value}
                                            checked={role === option.value}
                                            onChange={() => setRole(option.value)}
                                            className='accent-crimson'
                                        />
                                        <span className='text-[13px] text-ink'>{option.el}</span>
                                    </span>
                                    <span className='text-[11.5px] leading-relaxed text-muted'>
                                        {option.hint}
                                    </span>
                                </label>
                            ))}
                        </div>
                    </fieldset>

                    <p className='text-[11.5px] leading-relaxed text-muted'>
                        Τουλάχιστον {MIN_PASSWORD} χαρακτήρες, με τρία τουλάχιστον από: πεζά,
                        κεφαλαία, αριθμούς, σύμβολα. Ο κωδικός δεν εμφανίζεται ξανά μετά τη
                        δημιουργία — δώσ&apos; τον στο άτομο με ασφαλή τρόπο.
                    </p>

                    {/* Result of the last action. */}
                    {errorMsg && <Notice tone='error'>{errorMsg}</Notice>}
                    {notice && <Notice tone='info'>{notice}</Notice>}

                    <div className='flex flex-wrap items-center gap-3'>
                        <button
                            type='submit'
                            disabled={isSaving || Boolean(validationError)}
                            className='inline-flex items-center gap-2 bg-crimson px-4 py-2 font-mono text-[10.5px] uppercase tracking-[0.12em] text-white transition-opacity disabled:opacity-40'
                        >
                            {isSaving && <Spinner />}
                            {isSaving ? 'Δημιουργία…' : 'Δημιουργία λογαριασμού'}
                        </button>
                        <button
                            type='button'
                            onClick={reset}
                            disabled={isSaving}
                            className='font-mono text-[10.5px] uppercase tracking-[0.08em] text-muted transition-colors hover:text-crimson disabled:opacity-40'
                        >
                            Καθαρισμός
                        </button>
                        {/* Shown only once something has been typed, so the form does not
                            open with a complaint about fields nobody has touched. */}
                        {validationError && (username || password) && (
                            <span className='text-[11.5px] text-muted'>{validationError}</span>
                        )}
                    </div>
                </form>
            </Sheet>

            <Sheet accent={false}>
                <SectionHead label='Accounts' title='Υπάρχοντες λογαριασμοί' />
                {/* Loading -> empty state -> list. */}
                {isLoading ? (
                    <Loading label='Φόρτωση λογαριασμών' />
                ) : accounts.length === 0 ? (
                    <EmptyState
                        title='Κανένας λογαριασμός'
                        hint='Δεν βρέθηκαν λογαριασμοί διαχειριστή. Δημιούργησε τον πρώτο από την παραπάνω φόρμα.'
                    />
                ) : (
                    <ul className='divide-y divide-rule border-t border-rule'>
                        {accounts.map((a) => (
                            <li key={a.username} className='flex flex-wrap items-center justify-between gap-3 px-6 py-3'>
                                <div className='grid gap-0.5'>
                                    <span className='text-[13px] text-ink'>
                                        {a.username}
                                        {a.username === user?.username && (
                                            <span className='ml-2 font-mono text-[9.] uppercase tracking-[0.12em] text-crimson'>
                                                εσύ
                                            </span>
                                        )}
                                    </span>
                                    <span className='text-[12px] text-muted'>{a.email || '—'}</span>
                                </div>
                                <div className='flex items-center gap-3'>
                                    <span className={`font-mono text-[10.5px] uppercase tracking-[0.08em] ${
                                        a.role === 'admin' ? 'text-crimson' : 'text-muted'
                                    }`}>
                                        {a.role === 'admin' ? 'Διαχειριστής' : 'Συντάκτης'}
                                    </span>
                                    {/* No delete button on your own row. The server refuses it
                                        anyway, but offering an action that always fails is worse
                                        than not offering it. */}
                                    {a.username !== user?.username && (
                                        // Two-step delete: the first click turns the button into an inline "Delete? Yes / Cancel" prompt.
                                        pendingDelete?.username === a.username ? (
                                            <span className='flex items-center gap-2'>
                                                <span className='text-[11.5px] text-muted'>Διαγραφή;</span>
                                                <button
                                                    type='button'
                                                    onClick={() => void remove(a)}
                                                    disabled={busy === a.username}
                                                    className='font-mono text-[10.5px] uppercase tracking-[0.08em] text-crimson disabled:opacity-40'
                                                >
                                                    {busy === a.username ? 'Διαγραφή…' : 'Ναι'}
                                                </button>
                                                <button
                                                    type='button'
                                                    onClick={() => setPendingDelete(null)}
                                                    disabled={busy === a.username}
                                                    className='font-mono text-[10.5px] uppercase tracking-[0.08em] text-muted disabled:opacity-40'
                                                >
                                                    Άκυρο
                                                </button>
                                            </span>
                                        ) : (
                                            <button
                                                type='button'
                                                onClick={() => setPendingDelete(a)}
                                                className='font-mono text-[10.5px] uppercase tracking-[0.08em] text-muted transition-colors hover:text-crimson'
                                            >
                                                Διαγραφή
                                            </button>
                                        )
                                    )}
                                </div>
                            </li>
                        ))}
                    </ul>
                )}
            </Sheet>
        </div>
    )
}

export default Admins

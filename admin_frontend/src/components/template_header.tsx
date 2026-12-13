/**
 * @file template_header.tsx
 * @description Sticky site header: department logo on the left; title, signed-in
 * user and the sign-out button on the right.
 */
import ece_logo from '../assets/images/ece_logo.png'
import { useAuth } from '../context/auth_context'

/**
 * Header shown by both layouts. Reads the session from {@link useAuth}; the status dot
 * is green when signed in, and the sign-out button only appears for a signed-in user.
 */
export const TemplateHeader = () => {
    const { user, signOut } = useAuth()

    return (
        <header className='sticky top-0 z-40 border-b border-rule bg-white/90 backdrop-blur-sm'>
            {/* masthead rule */}
            <div className='h-[3px] w-full bg-crimson' />

            <div className='mx-auto flex w-full max-w-[1180px] items-center justify-between gap-4 px-6 py-4'>
                <div className='flex items-center gap-4'>
                    <img
                        className='h-[72px] w-auto shrink-0'
                        src={ece_logo}
                        alt='Logo Πανεπιστημίου Πατρών - Τμήμα Ηλεκτρολόγων Μηχανικών και Τεχνολογίας Υπολογιστών'
                    />
                    <span aria-hidden className='hidden h-10 w-px bg-rule sm:block' />
                    <span className='hidden font-mono text-[10px] uppercase leading-[1.5] tracking-[0.18em] text-muted sm:block'>
                        ECE
                        <br />
                        UPatras
                    </span>
                </div>

                <div className='grid gap-1 text-right'>
                    <span className='font-mono text-[11px] uppercase tracking-[0.16em] text-crimson'>
                        Σελίδα Διαχείρισης Chatbot
                    </span>
                    <span className='flex items-center justify-end gap-2 text-[12.5px] text-muted'>
                        {/* Session indicator dot. */}
                        <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${user? 'bg-emerald-500' : 'bg-neutral-300'}`} />
                        {/* Email on wider screens, username on phones. When signed out the email slot shows a placeholder address. */}
                        <span className='hidden sm:inline'>{user?.email ?? 'admin@upatras.gr'}</span>
                        <span className='sm:hidden'>{user?.username ?? '—'}</span>
                        {user && (
                            <>
                                <span aria-hidden className='h-3 w-px bg-rule' />
                                <button
                                    type='button'
                                    onClick={() => void signOut()} // `void` marks the promise as intentionally not awaited
                                    className='font-mono text-[10.5px] uppercase tracking-[0.08em] text-muted transition-colors hover:text-crimson'
                                >
                                    Έξοδος
                                </button>
                            </>
                        )}
                    </span>
                </div>
            </div>
        </header>
    )
}

/**
 * @file template_footer.tsx
 * @description Site footer: department and university name, plus the current year.
 */
/** Footer shown at the bottom of both layouts. `mt-auto` pins it to the bottom of short pages. */
export const TemplateFooter = () => {
    return (
        <footer className='mt-auto border-t border-rule'>
            <div className='mx-auto w-full max-w-[1180px] px-6 pt-6 pb-8'>
                <p className='text-center font-mono text-[10.5px] uppercase leading-[1.7] tracking-[0.08em] text-muted'>
                    Τμήμα Ηλεκτρολόγων Μηχανικών &amp; Τεχνολογίας Υπολογιστών
                    <span aria-hidden className='mx-2 hidden text-rule sm:inline'>|</span>
                    {/* On small screens the separator is hidden and the two names wrap onto two lines. */}
                    <br className='sm:hidden' />
                    Πανεπιστήμιο Πατρών
                </p>

                <div className='mx-auto mt-5 h-px w-16 bg-crimson/40' />

                <p className='mt-4 text-center text-[11px] text-muted'>
                    © {new Date().getFullYear()} — Σελίδα Διαχείρισης Chatbot
                </p>
            </div>
        </footer>
    )
}

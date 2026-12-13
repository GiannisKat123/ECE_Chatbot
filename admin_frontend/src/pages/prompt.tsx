/**
 * @file prompt.tsx
 * @description Instructions page (`/prompt`): edit the prompt templates the chatbot
 * uses, one tab per prompt kind, with a live check of the required placeholders.
 * Logic lives in {@link usePromptLogic}.
 */
import usePromptLogic, { OPTIONAL, PROMPT_KINDS, REQUIRED } from '../utilities/prompt_utilities'
import { Loading, Notice, Rule, SectionHead, Sheet, Spinner } from '../components/ui/primitives'

/** Prompt editor page component: tab strip, placeholder chips, textarea and actions. */
const Prompt = () => {
    const {
        kind,
        setKind,
        text,
        setText,
        isDirty,
        isLoading,
        isSaving,
        errorMsg,
        notice,
        updatedOn,
        missing,
        save,
        reset
    } = usePromptLogic()

    // Tab metadata of the selected kind. The `!` assumes `kind` always has a tab,
    // which holds because kind can only be set from PROMPT_KINDS.
    const active = PROMPT_KINDS.find((k) => k.key === kind)!

    return (
        <Sheet>
            {/*
              Control styles, scoped to this page.

              Here rather than index.css because `btn`, `btn-quiet`, `crimson`
              and `warn` are custom tokens, and while the theme is not
              compiling they produce nothing -- which left the buttons as bare
              text, the active tab indistinguishable from the inactive ones,
              and the "Unsaved" flag the same colour as body copy.

              Two button weights here:
                quiet    outlined   Discard -- reversible
                primary  filled     Save prompt -- the one action that persists
            */}
            <style>{`
                .ui-btn {
                    --crimson: var(--color-crimson, #9b1b30);
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    gap: 0.4rem;
                    padding: 0.45rem 0.95rem;
                    border: 1px solid transparent;
                    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                    font-size: 10.5px;
                    text-transform: uppercase;
                    letter-spacing: 0.09em;
                    line-height: 1.4;
                    cursor: pointer;
                    transition: background-color 140ms ease, color 140ms ease,
                                border-color 140ms ease, transform 90ms ease, filter 140ms ease;
                }
                .ui-btn:focus-visible { outline: 2px solid var(--crimson); outline-offset: 2px; }
                .ui-btn:not(:disabled):active { transform: translateY(1px); }
                .ui-btn:disabled { opacity: 0.4; cursor: not-allowed; }

                .ui-quiet { background: #ffffff; border-color: #e5e5e5; color: #1a1a1a; }
                .ui-quiet:not(:disabled):hover { background: #f5f5f5; border-color: #9a9a9a; }

                .ui-primary { background: var(--crimson); border-color: var(--crimson); color: #ffffff; }
                .ui-primary:not(:disabled):hover { filter: brightness(1.18); }

                /*
                 * The prompt tabs (one per PromptKind). Each is a different job, not a
                 * variant, so the active one carries a solid crimson underline
                 * and the inactive ones get a hover underline -- enough to
                 * read as clickable before you click.
                 */
                .ui-tab {
                    border-bottom: 2px solid transparent;
                    padding: 0.75rem 1.5rem;
                    text-align: left;
                    background: transparent;
                    cursor: pointer;
                    transition: background-color 140ms ease, border-color 140ms ease;
                }
                .ui-tab:hover { background: #fafafa; border-bottom-color: #d4d4d4; }
                .ui-tab:focus-visible {
                    outline: 2px solid var(--color-crimson, #9b1b30);
                    outline-offset: -2px;
                }
                .ui-tab-on,
                .ui-tab-on:hover { border-bottom-color: var(--color-crimson, #9b1b30); }

                /* A required placeholder that is missing from the prompt. */
                .ui-token-missing {
                    border-color: var(--color-crimson, #9b1b30);
                    background: rgba(155, 27, 48, 0.06);
                    color: var(--color-crimson, #9b1b30);
                }
            `}</style>

            <SectionHead
                label='Instructions'
                title='Τι λέμε στο chatbot'
                action={
                    updatedOn && (
                        <span className='eyebrow'>
                            Updated {new Date(updatedOn).toLocaleString('el-GR')}
                        </span>
                    )
                }
            />
            <Rule />

            {/* The three prompts are distinct jobs, not variations, so they get
                a real switch rather than a dropdown buried in the form. */}
            <div className='flex flex-wrap gap-0 border-b border-rule'>
                {PROMPT_KINDS.map((k) => {
                    const on = k.key === kind
                    return (
                        <button
                            key={k.key}
                            type='button'
                            onClick={() => setKind(k.key)}
                            aria-current={on}
                            className={`ui-tab ${on ? 'ui-tab-on' : ''}`}
                        >
                            <span className={`block text-[13px] ${on ? 'text-ink' : 'text-muted'}`}>
                                {k.el}
                            </span>
                            <span
                                style={on ? { color: 'var(--color-crimson, #9b1b30)' } : undefined}
                                className={`mt-0.5 block font-mono text-[9.5px] uppercase tracking-[0.14em] ${
                                    on ? '' : 'text-neutral-400'
                                }`}
                            >
                                {k.key}
                            </span>
                        </button>
                    )
                })}
            </div>

            {/* Editor body: spinner while loading the selected prompt. */}
            {isLoading ? (
                <Loading label='Φόρτωση' />
            ) : (
                <div className='px-6 py-6'>
                    <p className='max-w-2xl text-[12.5px] leading-relaxed text-muted'>
                        {active.hint}
                    </p>

                    {/* Placeholder chips: required ones turn crimson while missing; optional ones are dashed. */}
                    {(REQUIRED[kind].length > 0 || OPTIONAL[kind].length > 0) && (
                        <div className='mt-4 flex flex-wrap items-center gap-1.5'>
                            <span className='eyebrow mr-1'>Placeholders</span>
                            {REQUIRED[kind].map((token) => {
                                const present = text.includes(token)
                                return (
                                    <span
                                        key={token}
                                        title={present ? 'Present' : 'Required — the prompt will not save without it'}
                                        className={`border px-2 py-0.5 font-mono text-[10.5px] ${
                                            present ? 'border-rule text-muted' : 'ui-token-missing'
                                        }`}
                                    >
                                        {token}
                                    </span>
                                )
                            })}
                            {OPTIONAL[kind].map((token) => (
                                <span
                                    key={token}
                                    title='Optional'
                                    className='border border-dashed border-rule px-2 py-0.5 font-mono text-[10.5px] text-neutral-400'
                                >
                                    {token}
                                </span>
                            ))}
                        </div>
                    )}

                    <div className='mt-5 grid gap-1.5'>
                        <label htmlFor='prompt' className='eyebrow'>
                            Prompt text
                        </label>
                        <textarea
                            id='prompt'
                            value={text}
                            onChange={(e) => setText(e.target.value)}
                            rows={14}
                            spellCheck={false}
                            placeholder='Γράψτε τις οδηγίες εδώ…'
                            className='field resize-y font-mono text-[12.5px] leading-relaxed'
                        />
                        {/* Character count and unsaved-changes flag. */}
                        <div className='flex items-center justify-between'>
                            <span className='font-mono text-[10px] uppercase tracking-[0.08em] text-neutral-400'>
                                {text.length} characters
                            </span>
                            {isDirty && (
                                <span
                                    className='font-mono text-[10px] uppercase tracking-[0.08em]'
                                    style={{ color: 'var(--color-warn, #b45309)' }}
                                >
                                    Unsaved
                                </span>
                            )}
                        </div>
                    </div>

                    {(errorMsg || notice) && (
                        <div className='mt-5'>
                            {errorMsg ? <Notice>{errorMsg}</Notice> : <Notice tone='info'>{notice}</Notice>}
                        </div>
                    )}
                </div>
            )}

            <Rule />

            {/* Actions: Discard (only with edits) and Save (disabled until dirty and complete). */}
            <div className='flex flex-wrap items-center justify-end gap-2 px-6 py-4'>
                {isDirty && (
                    <button
                        type='button'
                        onClick={reset}
                        title='Put the prompt back to the last saved version'
                        className='ui-btn ui-quiet'
                    >
                        Discard
                    </button>
                )}
                <button
                    type='button'
                    onClick={() => void save()}
                    disabled={isSaving || !isDirty || missing.length > 0}
                    title={
                        missing.length > 0
                            ? `Add ${missing.join(' and ')} before saving`
                            : 'Save this prompt. The chatbot uses it from the next question onward.'
                    }
                    className='ui-btn ui-primary'
                >
                    {isSaving && <Spinner />}
                    {isSaving ? 'Saving' : 'Save prompt'}
                </button>
            </div>
        </Sheet>
    )
}

export default Prompt

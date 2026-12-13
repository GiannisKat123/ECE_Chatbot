/**
 * @file chunking.tsx
 * @description Chunking page (`/chunking`): edit how uploaded documents are split into
 * retrievable chunks (strategy, chunk size, minimum size, overlap) and optionally
 * rebuild every document after saving. Logic lives in {@link useConfigLogic}.
 */
import useConfigLogic from '../utilities/config_utilities'
import { Loading, Notice, Rule, SectionHead, Sheet, Spinner } from '../components/ui/primitives'
import type { ChunkStrategy } from '../models/Type'

/** The two chunking strategies offered as radio cards, with the unit label shown in the size inputs. */
const STRATEGIES: { key: ChunkStrategy; el: string; unit: string; hint: string }[] = [
    {
        key: 'token',
        el: 'Με tokens',
        unit: 'tokens',
        hint: 'Sizes chunks the way the embedding model counts them. Use this when you are working to a hard model limit.'
    },
    {
        key: 'char',
        el: 'Με χαρακτήρες',
        unit: 'characters',
        hint: 'Fully deterministic and needs no tokenizer. Roughly four characters to a token for Greek and English prose.'
    }
]

/**
 * Chunking page component. Layout: the settings card on the left and a sticky
 * "Reference" card explaining the trade-offs on the right (stacked on small screens).
 */
const Chunking = () => {
    const {
        draft,
        setField,
        reindex,
        setReindex,
        isLoading,
        isSaving,
        isDirty,
        validationError,
        errorMsg,
        notice,
        save,
        reset
    } = useConfigLogic()

    // The selected strategy; its unit is shown inside the three number inputs.
    const active = STRATEGIES.find((s) => s.key === draft.strategy) ?? STRATEGIES[0]

    if (isLoading) {
        return (
            <Sheet>
                <Loading label='Φόρτωση' />
            </Sheet>
        )
    }

    return (
        <div className='grid gap-6 lg:grid-cols-[1fr_20rem] lg:items-start'>
            {/*
              Control styles, scoped to this page.

              They live here rather than in index.css because the `btn`,
              `btn-quiet` and `crimson` tokens these pages were written against
              are custom, and while the theme is not compiling they produce
              nothing -- which is how Reindex ended up looking identical to
              Delete, and the login button rendered white-on-white.

              The three buttons are different KINDS of control, not three
              colours of one control:
                quiet    outlined, neutral        reversible
                danger   outlined, fills on hover destructive -- the hover IS
                                                  the warning
                primary  filled                   what the screen is asking for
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
                .ui-primary[aria-disabled="true"] { opacity: 0.55; }

                /*
                 * Number inputs carrying a unit suffix. The browser's spin
                 * buttons sit in the same right-hand gutter as the unit label,
                 * which is half of why "characters" collided with the value.
                 */
                .ui-num { -moz-appearance: textfield; appearance: textfield; }
                .ui-num::-webkit-outer-spin-button,
                .ui-num::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }

                .ui-unit {
                    position: absolute;
                    top: 0; bottom: 0; right: 0.7rem;
                    display: flex;
                    align-items: center;
                    pointer-events: none;
                    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                    font-size: 10px;
                    text-transform: uppercase;
                    letter-spacing: 0.08em;
                    color: #a3a3a3;
                }
            `}</style>
            <Sheet>
                <SectionHead label='Chunking' title='Πώς τεμαχίζονται τα έγγραφα' />
                <Rule />

                <div className='px-6 py-6'>
                    <fieldset>
                        <legend className='eyebrow'>Strategy</legend>
                        <div className='mt-3 grid gap-3 sm:grid-cols-2'>
                            {STRATEGIES.map((s) => {
                                const on = draft.strategy === s.key
                                return (
                                    <label
                                        key={s.key}
                                        // Explicit colours: border-crimson and
                                        // bg-crimson/[0.03] are theme tokens, so
                                        // while the theme is not compiling the
                                        // selected card looked identical to the
                                        // unselected one.
                                        style={
                                            on
                                                ? {
                                                      borderColor: 'var(--color-crimson, #9b1b30)',
                                                      backgroundColor: 'rgba(155,27,48,0.035)'
                                                  }
                                                : undefined
                                        }
                                        className={`cursor-pointer border p-4 transition-colors ${
                                            on ? '' : 'border-rule hover:border-neutral-400'
                                        }`}
                                    >
                                        <span className='flex items-center gap-2'>
                                            <input
                                                type='radio'
                                                name='strategy'
                                                value={s.key}
                                                checked={on}
                                                onChange={(e) => setField('strategy', e.target.value)}
                                                style={{ accentColor: 'var(--color-crimson, #9b1b30)' }}
                                                className='h-3.5 w-3.5'
                                            />
                                            <span className='text-[13px] text-ink'>{s.el}</span>
                                        </span>
                                        <span className='mt-2 block text-[11.5px] leading-relaxed text-muted'>
                                            {s.hint}
                                        </span>
                                    </label>
                                )
                            })}
                        </div>
                    </fieldset>

                    <Rule className='my-6' />

                    {/* The three numeric settings, rendered from a small field list. */}
                    <div className='grid gap-5 sm:grid-cols-3'>
                        {(
                            [
                                {
                                    key: 'max_num' as const,
                                    label: 'Chunk size',
                                    hint: `Hard ceiling, overlap included.`
                                },
                                {
                                    key: 'min_num' as const,
                                    label: 'Minimum size',
                                    hint: 'Smaller pieces get folded into their neighbour.'
                                },
                                {
                                    key: 'overlap' as const,
                                    label: 'Overlap',
                                    hint: 'Carried over only at size-driven cuts, never at section breaks.'
                                }
                            ]
                        ).map((f) => (
                            <div key={f.key} className='grid min-w-0 gap-1.5'>
                                <label htmlFor={f.key} className='eyebrow'>
                                    {f.label}
                                </label>
                                {/*
                                  The unit sat NEXT to the input in a flex row.
                                  A flex item will not shrink below its content
                                  width by default, so in three columns the
                                  input kept its intrinsic size, the unit was
                                  shrink-0, and "characters" ran straight over
                                  the value.

                                  Putting the unit inside the field as a
                                  suffix removes the competition for width
                                  entirely: it can never collide, because the
                                  input's right padding is reserved for it.
                                  .ui-num also strips the browser's spin
                                  buttons, which were sitting in that same
                                  gutter.
                                */}
                                <div className='relative'>
                                    <input
                                        id={f.key}
                                        type='number'
                                        min={0}
                                        value={draft[f.key]}
                                        onChange={(e) => setField(f.key, e.target.value)}
                                        className='field ui-num w-full min-w-0 font-mono'
                                        style={{ paddingRight: '5.75rem' }}
                                    />
                                    <span className='ui-unit'>{active.unit}</span>
                                </div>
                                <p className='text-[11.5px] leading-relaxed text-muted'>{f.hint}</p>
                            </div>
                        ))}
                    </div>

                    {validationError && (
                        <div className='mt-5'>
                            <Notice>{validationError}</Notice>
                        </div>
                    )}
                </div>

                <Rule />

                {/* Re-chunk-everything toggle, sent as ?reindex= on save. */}
                <div className='px-6 py-5'>
                    <label className='flex cursor-pointer items-start gap-3'>
                        <input
                            type='checkbox'
                            checked={reindex}
                            onChange={(e) => setReindex(e.target.checked)}
                            style={{ accentColor: 'var(--color-crimson, #9b1b30)' }}
                            className='mt-0.5 h-3.5 w-3.5'
                        />
                        <span>
                            <span className='text-[13px] text-ink'>
                                Rebuild every document after saving
                            </span>
                            <span className='mt-1 block text-[11.5px] leading-relaxed text-muted'>
                                Leave this on unless you have a reason not to. Turning it off leaves
                                the index holding two different chunk sizes at once, which makes
                                retrieval inconsistent.
                            </span>
                        </span>
                    </label>
                </div>

                <Rule />

                {/* Actions: Discard appears only with unsaved edits; Save is disabled until there is a valid change. */}
                <div className='flex flex-wrap items-center justify-end gap-2 px-6 py-4'>
                    {isDirty && (
                        <button
                            type='button'
                            onClick={reset}
                            title='Put every field back to the last saved values'
                            className='ui-btn ui-quiet'
                        >
                            Discard
                        </button>
                    )}
                    <button
                        type='button'
                        onClick={() => void save()}
                        disabled={isSaving || !isDirty || !!validationError}
                        className='ui-btn ui-primary'
                    >
                        {isSaving && <Spinner />}
                        {isSaving ? 'Saving' : 'Save settings'}
                    </button>
                </div>

                {/* Result of the last save / load; an error takes precedence over a success notice. */}
                {(errorMsg || notice) && (
                    <>
                        <Rule />
                        <div className='px-6 py-4'>
                            {errorMsg ? <Notice>{errorMsg}</Notice> : <Notice tone='info'>{notice}</Notice>}
                        </div>
                    </>
                )}
            </Sheet>

            {/* Reference panel: the numbers above are meaningless without this. */}
            <Sheet accent={false} className='lg:sticky lg:top-28'>
                <div className='px-6 pb-4 pt-5'>
                    <span
                        className='font-mono text-[10.5px] uppercase tracking-[0.16em]'
                        style={{ color: 'var(--color-crimson, #9b1b30)' }}
                    >
                        Reference
                    </span>
                </div>
                <Rule />
                <dl className='grid gap-4 px-6 py-5 text-[12px] leading-relaxed'>
                    <div>
                        <dt className='eyebrow'>What a chunk is</dt>
                        <dd className='mt-1 text-muted'>
                            One passage the chatbot can retrieve and quote. Tables are kept whole and
                            repeat their header when split; page and section labels travel with each
                            piece.
                        </dd>
                    </div>
                    <div>
                        <dt className='eyebrow'>Bigger chunks</dt>
                        <dd className='mt-1 text-muted'>
                            More context per answer, fewer and blunter matches.
                        </dd>
                    </div>
                    <div>
                        <dt className='eyebrow'>Smaller chunks</dt>
                        <dd className='mt-1 text-muted'>
                            Sharper matches, but an answer may miss what sat just outside the cut.
                        </dd>
                    </div>
                    <div>
                        <dt className='eyebrow'>Overlap</dt>
                        <dd className='mt-1 text-muted'>
                            Repeats the tail of the previous chunk so a sentence split across a cut
                            is still findable. Capped at half the chunk size.
                        </dd>
                    </div>
                </dl>
            </Sheet>
        </div>
    )
}

export default Chunking

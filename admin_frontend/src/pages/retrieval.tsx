/**
 * @file retrieval.tsx
 * @description Retrieval page (`/retrieval`): configure the rule engine that adjusts
 * hybrid search for this document collection: language handling, identifier rules,
 * facet boosts, grouped (sibling) chunks and per-source citation formats. Presets can
 * be loaded as a starting point. Logic lives in {@link useRetrievalLogic}.
 */
import useRetrievalLogic from '../utilities/retrieval_utilities'
import { Eyebrow, Loading, Notice, Rule, SectionHead, Sheet, Spinner } from '../components/ui/primitives'
import type { RuleLanguage } from '../models/Type'

/** Language options of the rule engine, shown as radio cards. */
const LANGUAGES: { key: RuleLanguage; label: string; hint: string }[] = [
    { key: 'auto', label: 'Auto', hint: 'Detected from the corpus itself.' },
    { key: 'greek', label: 'Greek', hint: 'Greek stemming and accent folding.' },
    { key: 'generic', label: 'Generic', hint: 'Accent folding only, no stemming, any script.' }
]

/**
 * Section wrapper for one rule list: title, explanatory hint, an "+ Add" button and the list itself.
 * @param onAdd - Appends a new empty rule to the list.
 */
const RowShell = ({
    title,
    hint,
    onAdd,
    children
}: {
    title: string
    hint: string
    onAdd: () => void
    children: React.ReactNode
}) => (
    <div className='px-6 py-6'>
        <div className='flex items-baseline justify-between gap-3'>
            <div>
                <Eyebrow>{title}</Eyebrow>
                <p className='mt-1.5 max-w-2xl text-[12px] leading-relaxed text-muted'>{hint}</p>
            </div>
            <button type='button' onClick={onAdd} className='ui-btn ui-quiet shrink-0'>
                + Add
            </button>
        </div>
        {children}
    </div>
)

/**
 * Small labelled text input used inside rule rows.
 * @param mono - Use a monospace font (for regexes and metadata keys).
 */
const Field = ({
    label,
    value,
    onChange,
    placeholder,
    mono = false
}: {
    label: string
    value: string
    onChange: (v: string) => void
    placeholder?: string
    mono?: boolean
}) => (
    <label className='grid gap-1'>
        <span className='font-mono text-[9.5px] uppercase tracking-[0.1em] text-neutral-400'>
            {label}
        </span>
        <input
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={placeholder}
            className={`field px-2 py-1 text-[12px] ${mono ? 'font-mono' : ''}`}
        />
    </label>
)

/** Retrieval rules page component. */
const Retrieval = () => {
    const {
        rules,
        config,
        presets,
        isLoading,
        isSaving,
        isDirty,
        problems,
        errorMsg,
        notice,
        setLanguage,
        addIdentifier,
        addFacet,
        addSibling,
        updateIdentifier,
        updateFacet,
        updateSibling,
        removeAt,
        setLabel,
        removeLabel,
        applyPreset,
        save,
        reset
    } = useRetrievalLogic()

    if (isLoading) {
        return (
            <Sheet>
                <Loading label='Φόρτωση' />
            </Sheet>
        )
    }

    // Every section is optional in RuleSet; default to empty lists for rendering.
    const identifiers = rules.identifier_boosts ?? []
    const facets = rules.facet_boosts ?? []
    const siblings = rules.sibling_groups ?? []
    const labels = Object.entries(rules.source_labels ?? {})

    return (
        <div className='grid gap-6'>
            {/*
              Control styles, scoped to this page.

              Here rather than index.css because `btn`, `btn-quiet` and
              `crimson` are custom tokens, and while the theme is not compiling
              they produce nothing at all -- which left every button on this
              page as bare text and the selected language card identical to the
              unselected ones.

              This page has four kinds of control, and they are deliberately
              different weights:
                quiet    outlined     Add, Discard, presets -- all reversible
                primary  filled       Save rules
                ghost    text only    the row × removers; one row is a small
                                      loss and should not compete with Save
            */}
            <style>{`
                .ui-btn {
                    --crimson: var(--color-crimson, #9b1b30);
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    gap: 0.4rem;
                    padding: 0.4rem 0.85rem;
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
                 * Row removers. Text-only until hovered, then they take a
                 * crimson chip -- enough to confirm what you are about to
                 * delete without a wall of red buttons down the page.
                 */
                .ui-x {
                    --crimson: var(--color-crimson, #9b1b30);
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    width: 1.6rem;
                    height: 1.6rem;
                    border: 1px solid transparent;
                    background: transparent;
                    color: #7a7a7a;
                    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                    font-size: 13px;
                    line-height: 1;
                    cursor: pointer;
                    transition: background-color 130ms ease, color 130ms ease, border-color 130ms ease;
                }
                .ui-x:hover {
                    background: var(--crimson);
                    border-color: var(--crimson);
                    color: #ffffff;
                }
                .ui-x:focus-visible { outline: 2px solid var(--crimson); outline-offset: 2px; }

                /* Selected option cards. */
                .ui-card {
                    border: 1px solid #e5e5e5;
                    cursor: pointer;
                    transition: border-color 140ms ease, background-color 140ms ease;
                }
                .ui-card:hover { border-color: #9a9a9a; }
                .ui-card-on {
                    border-color: var(--color-crimson, #9b1b30);
                    background: rgba(155, 27, 48, 0.035);
                }
                .ui-card-on:hover { border-color: var(--color-crimson, #9b1b30); }
            `}</style>

            <Sheet>
                <SectionHead
                    label='Retrieval'
                    title='Τι ξέρει το σύστημα για τα έγγραφά σου'
                    action={
                        config && (
                            <Eyebrow>
                                {config.preset} · {new Date(config.updated_on).toLocaleString('el-GR')}
                            </Eyebrow>
                        )
                    }
                />
                <Rule />

                <div className='px-6 py-6'>
                    <p className='max-w-3xl text-[12.5px] leading-relaxed text-muted'>
                        Everything here is optional. With no rules at all you get plain hybrid
                        search, which is the right starting point for a collection nobody has
                        described yet. Add rules when retrieval keeps missing something specific
                        about your documents.
                    </p>

                    {/* Preset buttons: load a preset into the editor (not saved until Save). */}
                    {Object.keys(presets).length > 0 && (
                        <div className='mt-5 flex flex-wrap items-center gap-2'>
                            <span className='eyebrow'>Start from</span>
                            {Object.keys(presets).map((name) => (
                                <button
                                    key={name}
                                    type='button'
                                    onClick={() => applyPreset(name)}
                                    title={`Load the ${name} preset. Nothing is saved until you press Save rules.`}
                                    className='ui-btn ui-quiet'
                                >
                                    {name}
                                </button>
                            ))}
                        </div>
                    )}
                </div>

                <Rule />

                {/* ------------------------------------------------------ language */}
                <div className='px-6 py-6'>
                    <Eyebrow>Language</Eyebrow>
                    <div className='mt-3 grid gap-3 sm:grid-cols-3'>
                        {LANGUAGES.map((l) => {
                            const on = (rules.language ?? 'auto') === l.key
                            return (
                                <label
                                    key={l.key}
                                    className={`ui-card block p-3 ${on ? 'ui-card-on' : ''}`}
                                >
                                    <span className='flex items-center gap-2'>
                                        <input
                                            type='radio'
                                            name='language'
                                            checked={on}
                                            onChange={() => setLanguage(l.key)}
                                            style={{ accentColor: 'var(--color-crimson, #9b1b30)' }}
                                            className='h-3.5 w-3.5'
                                        />
                                        <span className='text-[13px] text-ink'>{l.label}</span>
                                    </span>
                                    <span className='mt-1.5 block text-[11.5px] leading-relaxed text-muted'>
                                        {l.hint}
                                    </span>
                                </label>
                            )
                        })}
                    </div>
                </div>

                <Rule />

                {/* --------------------------------------------------- identifiers */}
                <RowShell
                    title='Identifiers'
                    hint='A code that names one exact record — a course code, an invoice number, a clause. When a question contains one, those chunks are forced into the results even if the ranking missed them.'
                    onAdd={addIdentifier}
                >
                    <ul className='mt-4 grid gap-3'>
                        {identifiers.length === 0 && (
                            <li className='text-[12px] text-muted'>None. Ranking decides on its own.</li>
                        )}
                        {identifiers.map((r, i) => (
                            // Index keys: rows have no stable id. Fine for append/remove-at-end editing.
                            <li key={i} className='border border-rule bg-neutral-50/60 p-3'>
                                <div className='grid gap-2 sm:grid-cols-[1fr_2fr_1fr_auto]'>
                                    <Field label='Name' value={r.name} onChange={(v) => updateIdentifier(i, { name: v })} placeholder='course_code' />
                                    <Field label='Pattern' value={r.pattern} onChange={(v) => updateIdentifier(i, { pattern: v })} placeholder='ECE_[A-Z]{1,4}\d{3,4}' mono />
                                    <Field label='Metadata key' value={r.metadata_key} onChange={(v) => updateIdentifier(i, { metadata_key: v })} placeholder='course_code' mono />
                                    <button type='button' onClick={() => removeAt('identifier_boosts', i)} aria-label={`Remove identifier ${i + 1}`} title='Remove this identifier' className='ui-x self-end'>
                                        ×
                                    </button>
                                </div>
                                <label className='mt-2 flex items-center gap-2'>
                                    <span className='font-mono text-[9.5px] uppercase tracking-[0.1em] text-neutral-400'>
                                        Normalise
                                    </span>
                                    <select
                                        value={r.normalise ?? 'none'}
                                        onChange={(e) => updateIdentifier(i, { normalise: e.target.value as never })} // option values are exactly the Normalise union
                                        className='field w-auto px-2 py-1 font-mono text-[11px]'
                                    >
                                        <option value='none'>none</option>
                                        <option value='upper'>upper</option>
                                        <option value='lower'>lower</option>
                                        <option value='greek_upper'>greek_upper</option>
                                    </select>
                                    <span className='text-[11px] text-muted'>
                                        greek_upper folds Greek capitals onto their Latin lookalikes,
                                        so ECE_ΑΚ705 and ECE_AK705 match.
                                    </span>
                                </label>
                            </li>
                        ))}
                    </ul>
                </RowShell>

                <Rule />

                {/* -------------------------------------------------------- facets */}
                <RowShell
                    title='Facets'
                    hint='A phrase that names a value of some metadata field — "7ου εξαμήνου", "revision 2015". Chunks carrying that value get lifted. Soft: it reorders results, it never removes any. The pattern needs a capture group around the value.'
                    onAdd={addFacet}
                >
                    <ul className='mt-4 grid gap-3'>
                        {facets.length === 0 && <li className='text-[12px] text-muted'>None.</li>}
                        {facets.map((r, i) => (
                            <li key={i} className='grid gap-2 border border-rule bg-neutral-50/60 p-3 sm:grid-cols-[1fr_2fr_1fr_auto_auto]'>
                                <Field label='Name' value={r.name} onChange={(v) => updateFacet(i, { name: v })} placeholder='semester' />
                                <Field label='Pattern' value={r.pattern} onChange={(v) => updateFacet(i, { pattern: v })} placeholder='(\d{1,2})\s*ου\s+εξαμην' mono />
                                <Field label='Metadata key' value={r.metadata_key} onChange={(v) => updateFacet(i, { metadata_key: v })} placeholder='semester' mono />
                                <label className='grid gap-1'>
                                    <span className='font-mono text-[9.5px] uppercase tracking-[0.1em] text-neutral-400'>Type</span>
                                    <select
                                        value={r.cast ?? 'int'}
                                        onChange={(e) => updateFacet(i, { cast: e.target.value as never })}
                                        className='field px-2 py-1 font-mono text-[11px]'
                                    >
                                        <option value='int'>int</option>
                                        <option value='str'>str</option>
                                    </select>
                                </label>
                                <button type='button' onClick={() => removeAt('facet_boosts', i)} aria-label={`Remove facet ${i + 1}`} title='Remove this facet' className='ui-x self-end'>
                                    ×
                                </button>
                            </li>
                        ))}
                    </ul>
                </RowShell>

                <Rule />

                {/* ------------------------------------------------------ siblings */}
                <RowShell
                    title='Grouped chunks'
                    hint='Chunks that only make sense together. A course description split across two chunks puts the hours in one and the credits in the other; grouping them means retrieving either one brings the rest.'
                    onAdd={addSibling}
                >
                    <ul className='mt-4 grid gap-3'>
                        {siblings.length === 0 && <li className='text-[12px] text-muted'>None.</li>}
                        {siblings.map((r, i) => (
                            <li key={i} className='grid gap-2 border border-rule bg-neutral-50/60 p-3 sm:grid-cols-[1fr_2fr_auto]'>
                                <Field label='Group by' value={r.group_by} onChange={(v) => updateSibling(i, { group_by: v })} placeholder='course_code' mono />
                                <Field
                                    label='Only when (key=value, comma separated)'
                                    // `when` is edited as text "k=v, k2=v2" and parsed back to an object on every keystroke;
                                    // only complete key=value pairs survive the parse.
                                    value={Object.entries(r.when ?? {}).map(([k, v]) => `${k}=${v}`).join(', ')}
                                    onChange={(v) =>
                                        updateSibling(i, {
                                            when: Object.fromEntries(
                                                v.split(',').map((p) => p.split('=').map((x) => x.trim()))
                                                    .filter((p) => p.length === 2 && p[0] && p[1])
                                            )
                                        })
                                    }
                                    placeholder='type=course_description'
                                    mono
                                />
                                <button type='button' onClick={() => removeAt('sibling_groups', i)} aria-label={`Remove group ${i + 1}`} title='Remove this group' className='ui-x self-end'>
                                    ×
                                </button>
                            </li>
                        ))}
                    </ul>
                </RowShell>

                <Rule />

                {/* -------------------------------------------------------- labels */}
                <RowShell
                    title='Citations'
                    hint='How a passage from each source describes itself in the prompt. Placeholders in braces are filled from the chunk metadata; an empty bracketed group is dropped. Leave a source out and it cites itself from its document name, section and pages.'
                    onAdd={() => setLabel('', '')} // adds a row with an empty source name
                >
                    <ul className='mt-4 grid gap-2'>
                        {labels.length === 0 && <li className='text-[12px] text-muted'>None.</li>}
                        {labels.map(([source, template], i) => (
                            <li key={i} className='grid grid-cols-[1fr_2fr_auto] gap-2'>
                                <input
                                    value={source}
                                    // Renaming a source = delete the old key and add the new one with the same template.
                                    onChange={(e) => {
                                        removeLabel(source)
                                        setLabel(e.target.value, template)
                                    }}
                                    placeholder='source name'
                                    aria-label={`Source ${i + 1}`}
                                    className='field px-2 py-1 font-mono text-[11.5px]'
                                />
                                <input
                                    value={template}
                                    onChange={(e) => setLabel(source, e.target.value)}
                                    placeholder='{document_name}, σελ. {pages}'
                                    aria-label={`Template ${i + 1}`}
                                    className='field px-2 py-1 font-mono text-[11.5px]'
                                />
                                <button type='button' onClick={() => removeLabel(source)} aria-label={`Remove label ${i + 1}`} title='Remove this citation format' className='ui-x'>
                                    ×
                                </button>
                            </li>
                        ))}
                    </ul>
                </RowShell>

                {/* Pattern problems: show the first, with a count when there are several. */}
                {problems.length > 0 && (
                    <div className='px-6 pb-5'>
                        <Notice>
                            {problems.length === 1 ? problems[0] : `${problems.length} problems: ${problems[0]}`}
                        </Notice>
                    </div>
                )}

                <Rule />

                {/* Actions: Discard (only with edits) and Save (disabled until dirty and valid). */}
                <div className='flex flex-wrap items-center justify-end gap-2 px-6 py-4'>
                    {isDirty && (
                        <button
                            type='button'
                            onClick={reset}
                            title='Put every rule back to the last saved state'
                            className='ui-btn ui-quiet'
                        >
                            Discard
                        </button>
                    )}
                    <button
                        type='button'
                        onClick={() => void save()}
                        disabled={isSaving || !isDirty || problems.length > 0}
                        className='ui-btn ui-primary'
                    >
                        {isSaving && <Spinner />}
                        {isSaving ? 'Saving' : 'Save rules'}
                    </button>
                </div>

                {(errorMsg || notice) && (
                    <>
                        <Rule />
                        <div className='px-6 py-4'>
                            {errorMsg ? <Notice>{errorMsg}</Notice> : <Notice tone='info'>{notice}</Notice>}
                        </div>
                    </>
                )}
            </Sheet>
        </div>
    )
}

export default Retrieval

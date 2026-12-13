/**
 * @file documents.tsx
 * @description Documents page (`/documents`), the landing page after sign-in.
 *
 * Sections:
 *  1. Upload card: file, index name, source link (required) and description (optional).
 *  2. Register: table of all documents with their status, chunk count, size and
 *     upload date; per-row "use" toggle, Reindex and Delete; a chunk inspector
 *     opens under the table when a chunk count is clicked.
 *  3. Delete confirmation dialog.
 *
 * Data and actions come from {@link useDocumentsLogic}; this component owns only the
 * upload form fields and the delete dialog state.
 */
import { useState } from 'react'
import useDocumentsLogic from '../utilities/document_utilities'
import {
    EmptyState,
    Eyebrow,
    Loading,
    Notice,
    Rule,
    SectionHead,
    Sheet,
    Spinner,
    StatusTag,
    formatBytes,
    formatDate
} from '../components/ui/primitives'
import type { Doc } from '../models/Type'

/** Documents page component. */
const Documents = () => {
    const {
        documents,
        isLoading,
        errorMsg,
        notice,
        isUploading,
        busyIds,
        fileRef,
        openId,
        chunks,
        chunksLoading,
        selectedCount,
        upload,
        toggleSelected,
        reindex,
        remove,
        openChunks
    } = useDocumentsLogic()

    // The picked file is held here rather than uploaded on selection. Upload
    // used to fire straight from onChange, which left no point in the flow at
    // which anything else could be required.
    const [pendingDelete, setPendingDelete] = useState<Doc | null>(null)
    const [file, setFile] = useState<File | null>(null)
    const [indexName, setIndexName] = useState('')
    const [link, setLink] = useState('')
    const [description, setDescription] = useState('')
    const [touched, setTouched] = useState(false)

    // Trimmed copies of the form fields, used for validation and the upload call.
    const trimmedIndex = indexName.trim()
    const trimmedLink = link.trim()
    const trimmedDescription = description.trim()

    // A link that is not fetchable is worse than no link: it goes into chunk
    // metadata and gets cited to students as the place to read more.
    const linkLooksValid = (() => {
        if (!trimmedLink) return false
        try {
            const parsed = new URL(trimmedLink)
            return parsed.protocol === 'http:' || parsed.protocol === 'https:'
        } catch {
            return false
        }
    })()

    // Per-field validation messages ('' = OK).
    const problems = {
        file: !file ? 'Choose a file' : '',
        index: !trimmedIndex ? 'Index name is required' : '',
        link: !trimmedLink
            ? 'Source link is required'
            : !linkLooksValid
              ? 'Enter a full URL, starting with http:// or https://'
              : ''
    }
    const canUpload = !problems.file && !problems.index && !problems.link && !isUploading

    /**
     * Upload button handler. Marks the form as touched (to reveal field errors) and, if
     * valid, starts the upload and clears the file and description fields right away
     * (index name and link are kept, since consecutive uploads usually share them).
     */
    const submit = () => {
        setTouched(true)
        if (!canUpload || !file) return
        void upload(file, trimmedIndex, trimmedLink, trimmedDescription)
        setFile(null)
        setDescription('')
        setTouched(false)
        // The hook clears the input element itself in its finally block; this
        // keeps our copy of the selection in step with it.
    }

    // Only show a field's complaint once the person has tried to submit, so an
    // empty form is not shouting before anyone has typed anything.
    const show = (key: keyof typeof problems) => (touched ? problems[key] : '')

    return (
        <div className='grid gap-6'>
            {/*
              These live here so they work whether or not the `btn` component
              classes exist in index.css -- the same reason the login page
              inlines its crimson. Move them to index.css once the theme
              tokens are compiling and delete this block.

              The three buttons are deliberately different SHAPES of button,
              not three colours of the same one:
                quiet  -- outlined, neutral. Reversible.
                danger -- outlined in crimson, FILLS crimson on hover. The
                          hover itself is the warning: the button commits to
                          looking dangerous before you commit to clicking it.
                primary-- filled. The one action the screen is asking for.
            */}
            <style>{`
                .ui-btn {
                    --crimson: var(--color-crimson, #9b1b30);
                    display: inline-flex;
                    align-items: center;
                    gap: 0.4rem;
                    padding: 0.4rem 0.9rem;
                    border: 1px solid transparent;
                    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                    font-size: 10.5px;
                    text-transform: uppercase;
                    letter-spacing: 0.09em;
                    line-height: 1.4;
                    cursor: pointer;
                    transition: background-color 140ms ease, color 140ms ease,
                                border-color 140ms ease, transform 90ms ease;
                }
                .ui-btn:focus-visible {
                    outline: 2px solid var(--crimson);
                    outline-offset: 2px;
                }
                .ui-btn:not(:disabled):active { transform: translateY(1px); }
                .ui-btn:disabled {
                    opacity: 0.4;
                    cursor: not-allowed;
                }

                .ui-quiet {
                    background: #ffffff;
                    border-color: #e5e5e5;
                    color: #1a1a1a;
                }
                .ui-quiet:not(:disabled):hover {
                    background: #f5f5f5;
                    border-color: #9a9a9a;
                }

                .ui-danger {
                    background: #ffffff;
                    border-color: var(--crimson);
                    color: var(--crimson);
                }
                .ui-danger:not(:disabled):hover {
                    background: var(--crimson);
                    color: #ffffff;
                }

                .ui-primary {
                    background: var(--crimson);
                    border-color: var(--crimson);
                    color: #ffffff;
                }
                .ui-primary:not(:disabled):hover { filter: brightness(1.18); }
                .ui-primary[aria-disabled="true"] { opacity: 0.55; }

                /* The Use column while a document is not yet answerable. */
                .use-busy {
                    display: inline-block;
                    width: 14px;
                    height: 14px;
                    border: 2px solid #e5e5e5;
                    border-top-color: var(--color-crimson, #9b1b30);
                    border-radius: 50%;
                    animation: use-spin 850ms linear infinite;
                }
                @keyframes use-spin { to { transform: rotate(360deg); } }

                /* Queued: same footprint, but stepping rather than spinning --
                   nothing is happening to this document yet. */
                .use-queued {
                    display: inline-block;
                    width: 14px;
                    height: 14px;
                    border: 2px dashed #cfcfcf;
                    border-radius: 50%;
                    animation: use-pulse 2.2s ease-in-out infinite;
                }
                @keyframes use-pulse {
                    0%, 100% { opacity: 0.45; }
                    50%      { opacity: 1; }
                }

                @media (prefers-reduced-motion: reduce) {
                    .use-busy, .use-queued { animation: none; }
                }
            `}</style>
            {/* ---------------------------------------------------------- upload */}
            <Sheet>
                <SectionHead
                    label='Upload'
                    title='Προσθήκη εγγράφου στο ευρετήριο'
                    action={
                        <Eyebrow>
                            {selectedCount} of {documents.length} in use
                        </Eyebrow>
                    }
                />
                <Rule />

                <div className='grid gap-5 px-6 py-5'>
                    <div className='grid gap-4 sm:grid-cols-2'>
                        <div className='grid gap-1.5'>
                            <label htmlFor='file' className='eyebrow'>
                                File <span className='text-crimson'>*</span>
                            </label>
                            <input
                                ref={fileRef}
                                id='file'
                                type='file'
                                disabled={isUploading}
                                aria-invalid={!!show('file')}
                                onChange={(e) => setFile(e.target.files?.[0] ?? null)} // single file only
                                className='field file:mr-3 file:border-0 file:bg-neutral-100 file:px-3 file:py-1 file:font-mono file:text-[10.5px] file:uppercase file:tracking-[0.08em] file:text-muted'
                            />
                            {show('file') ? (
                                <p className='text-[11.5px] text-crimson'>{show('file')}</p>
                            ) : (
                                <p className='text-[11.5px] text-muted'>
                                    PDF, Word, PowerPoint, Excel, HTML, Markdown, plain text and
                                    more. Scanned PDFs are rejected — they need OCR first.
                                </p>
                            )}
                        </div>

                        <div className='grid content-start gap-1.5'>
                            <label htmlFor='index' className='eyebrow'>
                                Index <span className='text-crimson'>*</span>
                            </label>
                            <input
                                id='index'
                                type='text'
                                required
                                value={indexName}
                                disabled={isUploading}
                                aria-invalid={!!show('index')}
                                onChange={(e) => setIndexName(e.target.value)}
                                placeholder='guide, staff, website…'
                                className='field'
                            />
                            {show('index') ? (
                                <p className='text-[11.5px] text-crimson'>{show('index')}</p>
                            ) : (
                                <p className='text-[11.5px] text-muted'>
                                    Groups documents that belong to the same subject area. The
                                    chatbot can be scoped to one index at a time.
                                </p>
                            )}
                        </div>
                    </div>

                    <div className='grid gap-1.5'>
                        <label htmlFor='link' className='eyebrow'>
                            Source link <span className='text-crimson'>*</span>
                        </label>
                        <input
                            id='link'
                            type='url'
                            required
                            inputMode='url'
                            value={link}
                            disabled={isUploading}
                            aria-invalid={!!show('link')}
                            onChange={(e) => setLink(e.target.value)}
                            placeholder='https://www.ece.upatras.gr/…'
                            className='field'
                        />
                        {show('link') ? (
                            <p className='text-[11.5px] text-crimson'>{show('link')}</p>
                        ) : (
                            <p className='text-[11.5px] text-muted'>
                                Where this document lives online. Answers cite it, so students can
                                check the original.
                            </p>
                        )}
                    </div>

                    <div className='grid gap-1.5'>
                        <label htmlFor='description' className='eyebrow'>
                            Description
                        </label>
                        <textarea
                            id='description'
                            rows={3}
                            value={description}
                            disabled={isUploading}
                            onChange={(e) => setDescription(e.target.value)}
                            placeholder='Undergraduate study guide 2025-2026 — curriculum, regulations, course syllabi'
                            className='field resize-y'
                        />
                        <div className='flex flex-wrap items-baseline justify-between gap-2'>
                            <p className='text-[11.5px] text-muted'>
                                Optional. What this document covers, for whoever manages the corpus
                                later — it is not shown to students.
                            </p>
                            {/* Only once it is worth knowing about; a 0/500 counter on an
                                untouched optional field is noise. */}
                            {/* {description.length > 400 && (
                                <span className='font-mono text-[10.5px] tabular-nums text-muted'>
                                    {description.length}/500
                                </span>
                            )} */}
                        </div>
                    </div>

                    <div className='flex items-center justify-end gap-3'>
                        {isUploading && (
                            <span className='flex items-center gap-2 font-mono text-[10.5px] uppercase tracking-[0.08em] text-crimson'>
                                <Spinner />
                                Uploading
                            </span>
                        )}
                        <button
                            type='button'
                            onClick={submit}
                            disabled={isUploading}
                            // Not disabled on validity: a dead button gives no
                            // reason. Clicking with something missing marks the
                            // form touched and points at the field to fix.
                            aria-disabled={!canUpload}
                            className='ui-btn ui-primary'
                        >
                            Upload document
                        </button>
                    </div>
                </div>

                {(errorMsg || notice) && (
                    <>
                        <Rule />
                        <div className='px-6 py-4'>
                            {errorMsg ? (
                                <Notice>{errorMsg}</Notice>
                            ) : (
                                <Notice tone='info'>{notice}</Notice>
                            )}
                        </div>
                    </>
                )}
            </Sheet>

            {/* -------------------------------------------------------- register */}
            <Sheet accent={false}>
                <SectionHead label='Register' title='Έγγραφα του chatbot' />
                <Rule />

                {/* Loading -> empty state -> table. */}
                {isLoading ? (
                    <Loading label='Φόρτωση' />
                ) : documents.length === 0 ? (
                    <EmptyState
                        title='Κανένα έγγραφο'
                        hint='Upload the first document above. It is chunked and indexed automatically, and becomes answerable as soon as it reports Ready.'
                    />
                ) : (
                    <div className='overflow-x-auto'>
                        <table className='w-full min-w-[860px] border-collapse text-left'>
                            <thead>
                                <tr className='border-b border-rule'>
                                    {['Use', 'Document', 'Status', 'Chunks', 'Size', 'Added', ''].map(
                                        (h, i) => (
                                            <th
                                                key={h || i}
                                                scope='col'
                                                className='px-6 py-3 font-mono text-[10px] uppercase tracking-[0.12em] text-muted'
                                            >
                                                {h}
                                            </th>
                                        )
                                    )}
                                </tr>
                            </thead>
                            <tbody>
                                {documents.map((doc) => {
                                    // busy: a reindex/delete request for this row is in flight; open: its chunks are shown below.
                                    const busy = busyIds.has(doc.id)
                                    const open = openId === doc.id
                                    return (
                                        <tr
                                            key={doc.id}
                                            className='border-b border-rule align-top last:border-b-0 hover:bg-neutral-50/70'
                                        >
                                            <td className='px-6 py-4'>
                                                {/*
                                                  A disabled checkbox says "you
                                                  cannot tick this" and nothing
                                                  about why. While a document is
                                                  queued or indexing, the cell
                                                  shows the reason instead: it is
                                                  not that the control is off, it
                                                  is that the document is not
                                                  answerable yet.
                                                */}
                                                {doc.status === 'processing' ? (
                                                    <span
                                                        className='use-busy'
                                                        role='status'
                                                        aria-label={`Indexing ${doc.name}`}
                                                        title='Indexing — available as soon as it finishes'
                                                    />
                                                ) : doc.status === 'pending' ? (
                                                    <span
                                                        className='use-queued'
                                                        role='status'
                                                        aria-label={`Queued: ${doc.name}`}
                                                        title='Queued — indexing has not started yet'
                                                    />
                                                ) : doc.status === 'failed' ? (
                                                    <span
                                                        aria-label={`Failed: ${doc.name}`}
                                                        title='Indexing failed — see the message below the name'
                                                        className='font-mono text-[12px] text-crimson'
                                                        style={{ color: 'var(--color-crimson, #9b1b30)' }}
                                                    >
                                                        !
                                                    </span>
                                                ) : (
                                                    <label className='flex cursor-pointer items-center'>
                                                        <input
                                                            type='checkbox'
                                                            checked={doc.selected}
                                                            onChange={() => void toggleSelected(doc)}
                                                            className='h-3.5 w-3.5 cursor-pointer accent-crimson'
                                                            style={{ accentColor: 'var(--color-crimson, #9b1b30)' }}
                                                        />
                                                        <span className='sr-only'>
                                                            Χρήση του {doc.name} από το chatbot
                                                        </span>
                                                    </label>
                                                )}
                                            </td>

                                            <td className='px-6 py-4'>
                                                <p className='text-[13px] text-ink'>{doc.name}</p>
                                                <p className='mt-0.5 font-mono text-[10px] uppercase tracking-[0.1em] text-neutral-400'>
                                                    {doc.type} · {doc.index_name}
                                                </p>
                                                {doc.link && (
                                                    <a
                                                        href={doc.link}
                                                        target='_blank'
                                                        rel='noreferrer noopener'
                                                        className='mt-1 block max-w-md truncate text-[11.5px] text-muted underline decoration-rule underline-offset-4 transition-colors hover:text-crimson hover:decoration-crimson'
                                                    >
                                                        {doc.link}
                                                    </a>
                                                )}
                                                {doc.description && (
                                                    <p className='mt-1.5 max-w-md text-[11.5px] leading-relaxed text-muted'>
                                                        {doc.description}
                                                    </p>
                                                )}
                                                {doc.status === 'failed' && doc.error_message && (
                                                    <p className='mt-1.5 max-w-md text-[11.5px] leading-relaxed text-crimson'>
                                                        {doc.error_message}
                                                    </p>
                                                )}
                                            </td>

                                            <td className='px-6 py-4'>
                                                {/* Status column. */}
                                                <StatusTag status={doc.status} />
                                            </td>

                                            <td className='px-6 py-4'>
                                                {/* Chunk count; clickable to open the chunk inspector when there are chunks. */}
                                                {doc.n_chunks > 0 ? (
                                                    <button
                                                        type='button'
                                                        onClick={() => void openChunks(doc)}
                                                        aria-expanded={open}
                                                        className='font-mono text-[12px] text-ink underline decoration-rule underline-offset-4 transition-colors hover:decoration-crimson'
                                                    >
                                                        {doc.n_chunks}
                                                    </button>
                                                ) : (
                                                    <span className='font-mono text-[12px] text-neutral-400'>
                                                        —
                                                    </span>
                                                )}
                                            </td>

                                            <td className='px-6 py-4 font-mono text-[12px] text-muted'>
                                                {formatBytes(doc.size_bytes)}
                                            </td>

                                            <td className='px-6 py-4 font-mono text-[12px] text-muted'>
                                                {formatDate(doc.created_on)}
                                            </td>

                                            <td className='px-6 py-4'>
                                                <div className='flex items-center justify-end gap-2'>
                                                    {/* Row actions. Delete only opens the confirmation dialog. */}
                                                    {busy && <Spinner className='h-3 w-3 text-muted' />}
                                                    <button
                                                        type='button'
                                                        disabled={busy}
                                                        onClick={() => void reindex(doc)}
                                                        title='Rebuild this document with the current chunking settings'
                                                        className='ui-btn ui-quiet'
                                                    >
                                                        Reindex
                                                    </button>
                                                    <button
                                                        type='button'
                                                        disabled={busy}
                                                        onClick={() => setPendingDelete(doc)}
                                                        title='Remove this document and its chunks'
                                                        className='ui-btn ui-danger'
                                                    >
                                                        Delete
                                                    </button>
                                                </div>
                                            </td>
                                        </tr>
                                    )
                                })}
                            </tbody>
                        </table>

                        {/* chunk inspector, pinned under the table so the row layout stays intact */}
                        {openId && (
                            <div className='border-t border-rule bg-neutral-50/60 px-6 py-5'>
                                <div className='flex items-baseline justify-between gap-3'>
                                    <Eyebrow>
                                        First {chunks.length} chunks ·{' '}
                                        {documents.find((d) => d.id === openId)?.name}
                                    </Eyebrow>
                                    <button
                                        type='button'
                                        // openChunks on the open document toggles it closed.
                                        onClick={() => {
                                            const doc = documents.find((d) => d.id === openId)
                                            if (doc) void openChunks(doc)
                                        }}
                                        className='font-mono text-[10.5px] uppercase tracking-[0.08em] text-muted hover:text-crimson'
                                    >
                                        Close
                                    </button>
                                </div>

                                {chunksLoading ? (
                                    <Loading label='Φόρτωση' />
                                ) : (
                                    <ol className='mt-4 grid gap-3'>
                                        {chunks.map((c) => (
                                            <li
                                                key={c.id}
                                                className='grid grid-cols-[2.5rem_1fr] gap-3 border border-rule bg-white p-3'
                                            >
                                                {/* Chunk number, zero-padded; then a 400-character preview and its metadata line (kind, pages, length). */}
                                                <span className='font-mono text-[11px] text-crimson'>
                                                    {String(c.chunk_id).padStart(3, '0')}
                                                </span>
                                                <div>
                                                    <p className='whitespace-pre-wrap text-[12.5px] leading-relaxed text-neutral-700'>
                                                        {c.text.slice(0, 400)}
                                                        {c.text.length > 400 && '…'}
                                                    </p>
                                                    <p className='mt-2 font-mono text-[10px] uppercase tracking-[0.08em] text-neutral-400'>
                                                        {String(c.chunk_metadata.kind ?? 'prose')}
                                                        {Array.isArray(c.chunk_metadata.pages) &&
                                                            ` · p. ${(c.chunk_metadata.pages as number[]).join('–')}`}
                                                        {` · ${c.text.length} chars`}
                                                    </p>
                                                </div>
                                            </li>
                                        ))}
                                    </ol>
                                )}
                            </div>
                        )}
                    </div>
                )}
            </Sheet>

            {/* --------------------------------------------------- delete confirm */}
            {pendingDelete && (
                <div
                    role='dialog'
                    aria-modal='true'
                    aria-labelledby='del-title'
                    className='fixed inset-0 z-50 flex items-center justify-center bg-ink/30 px-6'
                    // Clicking the backdrop cancels; clicks inside the panel are stopped below.
                    onClick={() => setPendingDelete(null)}
                >
                    <div
                        onClick={(e) => e.stopPropagation()}
                        className='w-full max-w-md border border-rule bg-white shadow-sheet'
                    >
                        <div aria-hidden className='h-[3px] w-full bg-crimson' />
                        <div className='px-6 py-6'>
                            <h3
                                id='del-title'
                                className='font-mono text-[12px] uppercase tracking-[0.14em] text-crimson'
                            >
                                Delete document
                            </h3>
                            <p className='mt-3 text-[13px] leading-relaxed text-neutral-700'>
                                <span className='text-ink'>{pendingDelete.name}</span> and its{' '}
                                {pendingDelete.n_chunks} chunks will be removed from the index. The
                                chatbot stops using it immediately. This cannot be undone.
                            </p>
                            <Rule className='mt-5' />
                            <div className='mt-5 flex justify-end gap-2'>
                                <button
                                    type='button'
                                    onClick={() => setPendingDelete(null)}
                                    className='ui-btn ui-quiet'
                                >
                                    Keep it
                                </button>
                                <button
                                    type='button'
                                    // Close the dialog immediately; the row shows its own busy state while the delete runs.
                                    onClick={() => {
                                        void remove(pendingDelete)
                                        setPendingDelete(null)
                                    }}
                                    className='ui-btn ui-primary'
                                    style={{ background: 'var(--color-crimson, #9b1b30)' }}
                                >
                                    Delete
                                </button>
                            </div>
                        </div>
                    </div>
                </div>
            )}
        </div>
    )
}

export default Documents

/**
 * @file primitives.tsx
 * @description Small presentational building blocks shared by all admin pages
 * (cards, section headings, status tags, spinners, notices, empty/loading states)
 * plus two display formatters. None of them hold state or fetch data.
 */
import { type ReactNode } from "react";
import type { DocStatus } from "../../models/Type";

/** Horizontal 1px divider line. @param className - Extra classes (e.g. margins). */
export const Rule = ({className = ''}: {className?:string}) => (<div aria-hidden className={`h-px w-full bg-rule ${className}`} />)

/** Small label rendered above a heading ("eyebrow" text). Styled by the global `.eyebrow` class. */
export const Eyebrow = ({children, className = ''}: {children: ReactNode; className?:string}) => ( <span className={`eyebrow ${className}`}>{children}</span>)

/**
 * Card container that every page section is placed in.
 * @param props           - Card props.
 * @param props.children  - Card content.
 * @param props.className - Extra classes added to the global `.sheet` class.
 * @param props.accent    - Draw the 3px crimson strip on top (default true).
 */
export const Sheet = ({children, className='', accent = true}:{
    children: ReactNode
    className?:string
    accent?:boolean
}) => (
    <section className = {`sheet ${className}`}>
        {accent && <div aria-hidden className='h-[3px] w-full bg-crimson'/>}
        {children}
    </section>
)

/**
 * Header row of a {@link Sheet}: small crimson label above a title, with an optional
 * action (usually a button) aligned to the right.
 */
export const SectionHead = ({label, title, action}:{
    label:string
    title:string
    action?:ReactNode
}) => (
    <div className = 'flex flex-wrap items-end justify-between gap-3 px-6 pb-4 pt-5'>
        <div className = 'grid gap-1'>
            <span className = 'font-mono text-[10.5px] uppercase tracking-[0.16em] text-crimson'>
                {label}
            </span>
            <h2 className = 'text-[15px] font-medium text-ink'>{title}</h2>
        </div>
        {action}
    </div>
)

/** Label and colour classes for each document status. */
const STATUS: Record<DocStatus, {label:string, dot:string, text:string}> = {
    ready: {label:"Ready", dot:"bg-ok", text:'text-ok'},
    processing: {label:"Indexing", dot:"bg-warn animate-pulse", text:'text-warn'},
    pending: {label:"Queued", dot:"bg-neutral-400", text:'text-muted'},
    failed: {label:"Failed", dot:"bg-crimson", text:'text-crimson'},
}

/** Coloured dot + label for a {@link DocStatus}. Unknown values fall back to "Queued". */
export const StatusTag = ({status}: {status: DocStatus}) =>{
    const s = STATUS[status] ?? STATUS.pending
    return (
        <span className = {`inline-flex items-center gap-1.5 font-mono text-[10.5px] uppercase tracking-[0.08em] ${s.text}`}>
            <span aria-hidden className = {`h-1.5 w-1.5 shrink-0 ${s.dot}`}/>
            {s.label}
        </span>
    )
}

/** Small rotating SVG spinner; inherits the text colour (`currentColor`). */
export const Spinner = ({className = 'h-3.5 w-3.5'}:{className?:string}) => (
    <svg aria-hidden className={`${className} animate-spin`} viewBox="0 0 24 24" fill='none'>
        <circle cx='12' cy='12' r='10' stroke='currentColor' strokeWidth='3' opacity='0.3'/>
        <path d='M12 2a10 10 0 0 1 10 10' stroke='currentColor' strokeWidth = '3' strokeLinecap="round"/>
    </svg>
)

/**
 * Inline message box, announced to screen readers.
 * @param tone - `error` (crimson, role="alert", assertive) or `info` (grey, role="status", polite).
 */
export const Notice = ({tone = 'error', children}: {
    tone?: 'error' | 'info' 
    children:ReactNode
}) => (
    // FIX: this was aria-label, not aria-live. aria-label overrides the accessible
    // name, so a screen reader announced the literal word "assertive" and never read
    // the error text at all. aria-live is the attribute that takes those values.
    <p role = {tone === 'error' ? 'alert' : 'status'} aria-live={tone === 'error'? 'assertive' : 'polite'}
        className = {`border-l-2 px-3 py-2 text-[12.5px] leading-relaxed ${tone === 'error' ? 'border-crimson bg-crimson/5 text-crimson' : 'border-neutral-300 bg-neutral-50 text-muted'}`}
    >
        {children}
    </p>
)


/** Placeholder shown in place of an empty list: a title and a hint on what to do next. */
export const EmptyState = ({title, hint}: {title:string, hint:string}) =>(
    <div className = 'px-6 py-14 text-center'>
        <p className='font-mono text-[11px] uppercase tracking-[0.12em] text-muted'>{title}</p>
        <div aria-hidden className='mx-auto mt-4 h-px w-16 bg-crimson/40'/>
        <p className='mx-auto mt-4 max-w-sm text-[12.5px] leading-relaxed text-muted'>{hint}</p>
    </div>
)

/** Centred spinner with a caption, used while a section's data is loading. */
export const Loading = ({label = 'Loading'}: {label?:string}) => (
    <div className='flex items-center justify-center gap-2 px-6 py-14 text-muted'>
        <Spinner />
        <span className='font-mono text-[11px] uppercase tracking-[0.12em]'>{label}</span>
    </div>
)

/**
 * Formats a byte count for display using 1024-based units, e.g. `1536 -> "1.5 KB"`.
 * Values of 10 or more (and plain bytes) are rounded to whole numbers.
 * @param n - Size in bytes, or null when unknown.
 * @returns The formatted size, or `'-'` when the size is unknown.
 */
export const formatBytes = (n: number | null): string => {
    // FIX: `if (!n)` treated 0 as absent, so a genuinely empty file rendered as '-'
    // exactly like a null size. Doc.size_bytes is `number | null`; only null is absent.
    if (n === null || !Number.isFinite(n)) return '-'
    if (n === 0) return '0 B'
    const units = ['B', "KB", "MB", "GB"]
    let value = n
    let i =0
    while (value >= 1024 && i < units.length - 1){
        value /= 1024  
        i += 1
    }
    return `${value >= 10 || i === 0 ? Math.round(value) : value.toFixed(1)} ${units[i]}`
}

/**
 * Formats an ISO-8601 timestamp as a Greek short date (`dd/mm/yyyy`) in the browser's time zone.
 * @param iso - Timestamp from the API.
 */
export const formatDate = (iso:string): string => new Date(iso).toLocaleDateString('el-GR', {day: '2-digit', month:'2-digit', year:'numeric'})
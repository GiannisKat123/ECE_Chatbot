/**
 * @file pormpt_utilities.ts
 * @description State and behaviour of the Instructions (prompt editor) page
 * ({@link usePromptLogic}), plus the per-kind placeholder rules and tab definitions.
 * (The filename's "pormpt" spelling is kept because other files import it by that name.)
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { PromptKind } from "../models/Type";
import { prompts } from "../api/endpoints";
import { ApiError } from "../api/client";

/**
 * Placeholders each prompt kind must contain. The backend fills them in with
 * Python-style `str.format`, so a missing one means that piece of data never
 * reaches the model. Save is blocked until all are present.
 */
export const REQUIRED: Record<PromptKind,string[]> = {
    system: ['{retrieved_context}', '{query}'],
    condense: ['{query}'],
    refusal: [],
    guard: ['{query}'],
    off_topic: [],
    router_system: [],
    router_user: ['{question}', '{catalogue}'],
}

/** Placeholders a prompt kind may use; shown as hints only, not enforced. */
export const OPTIONAL: Record<PromptKind, string[]> = {
    system: ['{history}', '{department_website}'],
    condense: [],
    refusal: [],
    guard: [],
    off_topic: [],
    router_system: [],
    router_user: [],
}

/**
 * Tabs of the prompt editor, in display order: kind, Greek label and a help text.
 * Every {@link PromptKind} has a tab, so every stored prompt can be edited from the UI.
 */
export const PROMPT_KINDS: {
    /** The prompt kind the tab edits. */
    key: PromptKind
    /** Greek tab label. */
    el: string
    /** Help text shown with the editor. */
    hint: string
}[] = [
    {
        key: 'system',
        el: 'Βασικές οδηγίες',
        hint: 'Sent with every question, ahead of the retrieved passages. Sets what the assistant is and what it may say.'
    },
    {
        key: 'condense',
        el: 'Σύνοψη ιστορικού',
        hint: 'Used to rewrite a follow-up question into a standalone one before retrieval.'
    },
    {
        key: 'refusal',
        el: 'Απάντηση άγνοιας',
        hint: 'What the assistant falls back to when the documents do not answer the question.'
    },
    {
        key: 'guard',
        el: 'Έλεγχος συνάφειας',
        hint: 'Runs before retrieval and decides whether the question is about the department at all. It must contain {query}. If it fails, the question is let through.'
    },
    {
        key: 'off_topic',
        el: 'Απάντηση εκτός θέματος',
        hint: 'What the assistant says when the relevance check rejects a question.'
    },
    {
        key: 'router_system',
        el: 'Στόχευση σε συγκεκριμένα αρχεία',
        hint: 'Document Routing for better retrieval.'
    },
    {
        key: 'router_user',
        el: 'Στόχευση: μήνυμα ερώτησης',
        hint: 'The message the document router receives for each question. It must contain {question} (the user question) and {catalogue} (the list of available documents to choose from).'
    }
]

/**
 * Prompt editor logic.
 *
 * Loads the prompt of the selected `kind` whenever the tab changes, tracks the edited
 * `text` against the last `saved` text, and checks for missing required placeholders.
 *
 * @returns The selected kind and its setter, the editor text and setter, `isDirty`,
 *          `missing` (required placeholders not in the text), loading / saving flags,
 *          messages, `updatedOn`, and the `save` / `reset` actions.
 */
const usePromptLogic = () =>{
    const [kind, setKind] = useState<PromptKind>('system')
    const [text, setText] = useState('')
    const [saved, setSaved] = useState('')
    const [isLoading, setIsLoading] = useState(true)
    const [isSaving, setIsSaving] = useState(false)
    const [errorMsg, setErrorMsg] = useState('')
    const [notice, setNotice] = useState('')
    const [updatedOn, setUpdatedOn] = useState<string|null>(null)

    // FIX: token for the in-flight load. Switching tabs quickly could let the slower
    // response for the previous kind land last, dropping the wrong prompt text into
    // the editor. Saving from that state would then overwrite one prompt with another.
    const loadReq = useRef(0)

    // The kind selected *right now*. `save` is a closure over the `kind` of the render
    // that created it, so comparing against `kind` after an await always compared a
    // value with itself. A ref is shared by every render, so after the await it holds
    // the tab the user is actually looking at.
    // Synced in an effect rather than during render, which React's hook lint rules forbid.
    const kindRef = useRef(kind)
    useEffect(() => { kindRef.current = kind }, [kind])

    /**
     * Loads one prompt into the editor. A 404 means that kind has never been saved,
     * so the editor starts empty instead of showing an error.
     */
    const load = useCallback(async(which:PromptKind) => {
        const req = ++loadReq.current
        setIsLoading(true)
        setNotice('')
        setErrorMsg('')
        try{
            const p = await prompts.get(which)
            if (req !== loadReq.current) return // a newer load superseded this one
            setText(p.context)
            setSaved(p.context)
            setUpdatedOn(p.updated_on)
        }
        catch(err){
            if (req !== loadReq.current) return
            if (err instanceof ApiError && err.status === 404){
                setText('')
                setSaved('')
                setUpdatedOn(null)
            }
            else{setErrorMsg(err instanceof ApiError ? err.message : "Could not load this prompt")}
        }
        finally{
            if (req === loadReq.current) setIsLoading(false)
        }
    }, [])

    // Reload whenever the selected tab changes (unsaved edits of the previous tab are dropped).
    useEffect(() => {
        void load(kind)
    }, [kind, load])

    // Required placeholders not yet present in the text.
    const missing = REQUIRED[kind].filter((p) => !text.includes(p))

    /** Validates (non-empty, all required placeholders) and saves the current text. */
    const save = async() =>{
        // FIX: Save was reachable while the prompt was still loading, which could
        // persist the placeholder empty string over a real stored prompt.
        if (isLoading || isSaving) return

        if(!text.trim()){
            setErrorMsg("The prompt cannot be empty")
            return
        }
        if (missing.length){
            setErrorMsg(`The prompt must contain ${missing.join(' and ')}`)
            return 
        }
        // FIX: capture which prompt is being saved. If the user switched tabs mid-save,
        // the response was applied to whatever kind was selected by then.
        const which = kind
        setIsSaving(true)
        setErrorMsg('')
        setNotice('')
        try{
            const p = await prompts.save(which,text)
            // FIX: compare with the ref, not `kind` (see kindRef). If the user switched tabs
            // mid-save, the save still happened, but its result must not touch this editor.
            if (which !== kindRef.current) return
            setSaved(p.context)
            setUpdatedOn(p.updated_on)
            setNotice('Saved. The chatbot uses this from the next question onward')
        }
        catch(err){
            if (which !== kindRef.current) return
            setErrorMsg(err instanceof ApiError ? err.message : "Could not save the prompt")
        }
        finally{setIsSaving(false)}
    }

    return {
        /** Prompt kind of the open tab. */
        kind,
        /** Setter of `kind`. */
        setKind,
        /** Template text being edited. */
        text,
        /** Setter of `text`. */
        setText,
        /** True when the text differs from the saved version. */
        isDirty: text !== saved,
        /** Required placeholders the text does not contain. */
        missing,
        /** True while the template loads. */
        isLoading,
        /** True while the template is being saved. */
        isSaving,
        /** Error message shown on the page; empty when there is none. */
        errorMsg,
        /** Success message shown on the page; empty when there is none. */
        notice,
        /** When the stored template was last saved (ISO-8601), or null. */
        updatedOn,
        save,
        /** Discards edits, back to the last saved text. */
        // Discard edits, back to the last saved text.
        reset: () => {
            setText(saved)
            setNotice('')
            setErrorMsg('')
        }
    }
}

export default usePromptLogic;

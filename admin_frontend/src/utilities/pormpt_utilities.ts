import { useCallback, useEffect, useRef, useState } from "react";
import type { PromptKind } from "../models/Type";
import { prompts } from "../api/endpoints";
import { ApiError } from "../api/client";

export const REQUIRED: Record<PromptKind,string[]> = {
    system: ['{retrieved_context}', '{query}'],
    condense: ['{query}'],
    refusal: [],
    router_system: [],
    router_user: ['{question}', '{catalogue}'],
}

export const OPTIONAL: Record<PromptKind, string[]> = {
    system: ['{history}', '{department_website}'],
    condense: [],
    refusal: [],
    router_system: [],
    router_user: [],
}

export const PROMPT_KINDS: { key: PromptKind; el: string; hint: string }[] = [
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
        key: 'router_system',
        el: 'Στόχευση σε συγκεκριμένα αρχεία',
        hint: 'Document Routing for better retrieval.'
    }
]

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

    const load = useCallback(async(which:PromptKind) => {
        const req = ++loadReq.current
        setIsLoading(true)
        setNotice('')
        setErrorMsg('')
        try{
            const p = await prompts.get(which)
            if (req !== loadReq.current) return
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

    useEffect(() => {
        void load(kind)
    }, [kind, load])

    const missing = REQUIRED[kind].filter((p) => !text.includes(p))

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
            if (which !== kind) return
            setSaved(p.context)
            setUpdatedOn(p.updated_on)
            setNotice('Saved. The chatbot uses this from the next question onward')
        }
        catch(err){
            if (which !== kind) return
            setErrorMsg(err instanceof ApiError ? err.message : "Could not save the prompt")
        }
        finally{setIsSaving(false)}
    }

    return {
        kind,
        setKind,
        text,
        setText,
        isDirty: text !== saved,
        missing,
        isLoading,
        isSaving,
        errorMsg,
        notice,
        updatedOn,
        save,
        reset: () => {
            setText(saved)
            setNotice('')
            setErrorMsg('')
        }
    }
}

export default usePromptLogic;
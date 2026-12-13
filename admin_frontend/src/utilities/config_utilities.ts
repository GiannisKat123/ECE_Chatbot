/**
 * @file config_utilities.ts
 * @description State and behaviour of the Chunking page ({@link useConfigLogic}):
 * loads the chunking configuration, edits it as a draft, validates and saves it.
 */
import type { ChunkStrategy, ConfigDraft } from "../models/Type";
import { useCallback, useEffect, useState } from "react";
import {configuration} from '../api/endpoints'
import { ApiError } from "../api/client";

/** Placeholder values shown until the stored configuration has loaded. */
const BLANK: ConfigDraft = {max_num: 512, min_num: 32, overlap: 64, strategy: 'token'};

/**
 * Checks a chunking draft for values the backend would reject or that make no sense
 * (non-numeric, negative, min >= max, overlap >= max).
 * @param d - The draft to check.
 * @returns The first problem as an English message, or `''` when the draft is valid.
 */
export const validateDraft = (d: ConfigDraft) =>{
    if (!Number.isFinite(d.max_num) || d.max_num <= 0) return "Chunk size must be a positive number";
    if (!Number.isFinite(d.min_num) || d.min_num < 0) return "Minimum size cannot be negative";
    if (d.min_num >= d.max_num) return "Minimum size must be smaller than the chunk size";
    // FIX: overlap was never checked with Number.isFinite. A NaN overlap (empty or
    // non-numeric input) failed both `< 0` and `>= max_num`, so it passed validation
    // and was posted to the API.
    if (!Number.isFinite(d.overlap) || d.overlap < 0) return "Overlap must be a number and cannot be negative";
    if (d.overlap >= d.max_num) return "Overlap must be smaller than the chunk size"
    return ''
}

/**
 * Chunking page logic.
 *
 * Keeps two copies of the settings: `saved` (what the server holds) and `draft`
 * (what the form shows). `isDirty` compares them to enable Save / Discard.
 *
 * @returns The draft and saved values, the `reindex` flag (re-chunk all documents on
 *          save), loading / saving flags, messages, `setField`, `save`, `reset`
 *          (discard edits), `isDirty` and `validationError`.
 */
const useConfigLogic = () =>{
    const [draft, setDraft] = useState<ConfigDraft>(BLANK);
    const [saved, setSaved] = useState<ConfigDraft>(BLANK);
    const [reindex, setReindex] = useState(true);
    const [isLoading, setIsLoading] = useState(true);
    const [isSaving, setIsSaving] = useState(false);
    const [errorMsg, setErrorMsg] = useState('');
    const [notice, setNotice] = useState('');

    /** Fetches the stored configuration and uses it as both draft and saved state. */
    const load = useCallback(async() => {
        setIsLoading(true);
        try{
            const c = await configuration.get()
            const next: ConfigDraft = {
                max_num: c.max_num,
                min_num: c.min_num,
                overlap: c.overlap,
                strategy: c.strategy
            }
            setDraft(next);
            setSaved(next);
            setErrorMsg('');
        }
        catch(err){setErrorMsg(err instanceof ApiError ? err.message: "Could not load the chunking strategy")}
        finally{setIsLoading(false)}
    }, [])

    useEffect(() => {
        void load()
    }, [load])

    /**
     * Updates one draft field from an input's string value: `strategy` is kept as a
     * string, every other field is converted with Number() (an empty input becomes 0,
     * non-numeric text becomes NaN and is caught by validateDraft).
     */
    const setField = (key: keyof ConfigDraft, value:string) => {
        setNotice('')
        // FIX: a stale error stayed on screen while the user was already correcting
        // the field it referred to.
        setErrorMsg('')
        setDraft((prev) => ({
            ...prev,
            [key]: key === 'strategy' ? (value as ChunkStrategy) : Number(value)
        }))
    }

    // True when any field differs from the stored configuration.
    const isDirty = (Object.keys(draft) as (keyof ConfigDraft)[]).some((k) => draft[k] !== saved[k]);
    const validationError = validateDraft(draft);

    /** Validates and saves the draft (optionally triggering a full re-chunk). */
    const save = async() => {
        if (validationError){
            setErrorMsg(validationError)
            return 
        }
        // FIX: snapshot the values being sent. Previously `setSaved(draft)` read the
        // draft as it was *after* the await, so edits made while the request was in
        // flight were silently marked as saved (isDirty went false without them
        // ever reaching the server). Same for `reindex` and the notice it drives.
        const payload = draft;
        const withReindex = reindex;

        setIsSaving(true);
        setErrorMsg('');
        setNotice('');
        try{
            // FIX: configuration.save returns the stored ChunkingConfig and that return
            // value was being thrown away. If the server clamps or rounds anything
            // (min_num floor, overlap cap), `saved` recorded what we asked for rather
            // than what was stored, so isDirty read false while the form disagreed with
            // the database. Trust the response.
            const stored = await configuration.save(payload, withReindex)
            const next: ConfigDraft = {
                max_num: stored.max_num,
                min_num: stored.min_num,
                overlap: stored.overlap,
                strategy: stored.strategy
            }
            setSaved(next)
            setDraft(next)
            setNotice(
                withReindex 
                ? 'Settings saved. Every document is being re-chunked in the background.'
                : 'Settings saved. Existing documents keep their current chunks until you reindex them.'
            )
        }
        catch(err){setErrorMsg(err instanceof ApiError ? err.message : "Could not save the settings")}
        finally{setIsSaving(false)}
    }

    return {
        /** Form values being edited. */
        draft,
        /** Setter of `draft`. */
        setDraft,
        /** Values as last loaded from or saved to the server. */
        saved,
        /** Setter of `saved`. */
        setSaved,
        /** Whether saving also re-chunks every document (default true). */
        reindex,
        /** Setter of `reindex`. */
        setReindex,
        /** True while the stored settings load. */
        isLoading,
        /** Setter of `isLoading`. */
        setIsLoading,
        /** True while the settings are being saved. */
        isSaving,
        /** Setter of `isSaving`. */
        setIsSaving,
        /** Error message shown on the page; empty when there is none. */
        errorMsg,
        /** Setter of `errorMsg`. */
        setErrorMsg,
        /** Success message shown on the page; empty when there is none. */
        notice,
        /** Setter of `notice`. */
        setNotice,
        save,
        setField,
        /** True when the draft differs from the saved values. */
        isDirty,
        /** Discards unsaved edits and clears the messages. */
        // Discard unsaved edits.
        reset: () => {
            setDraft(saved)
            setNotice('')
            setErrorMsg('')
        },
        /** First problem with the draft, or an empty string when it is valid. */
        validationError
    }
}

export default useConfigLogic

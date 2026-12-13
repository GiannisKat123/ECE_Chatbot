/**
 * @file retrieval_utilities.ts
 * @description State and behaviour of the Retrieval rules page ({@link useRetrievalLogic}):
 * loads the stored rule set and the presets, edits the rule lists immutably, validates
 * the regex patterns and saves.
 */
import { useCallback, useEffect, useState } from "react";
import { type RetrievalConfig, type FacetBoost, type IdentifierBoost, type RuleLanguage, type RuleSet, type SiblingGroup } from "../models/Type";
import { retrieval } from "../api/endpoints";
import { ApiError } from "../api/client";

/** Empty rule set (plain hybrid search), used before load and when the server sends none. */
const BLANK: RuleSet = {language: 'auto'};

/**
 * Validates every regex in the rule set the way the browser compiles it (case-insensitive).
 * Facet patterns must also contain a capture group (checked loosely as "contains `(`").
 * Note that JavaScript and Python regex syntax differ slightly, so a pattern that passes
 * here can still be rejected by the backend.
 * @param rules - Rule set to check.
 * @returns One message per problem, prefixed with the rule's name (or its position).
 */
export const badPatterns = (rules: RuleSet): string[] =>{
    const problems: string[] = [];
    const check = (label:string, pattern:string) =>{
        if (!pattern.trim()){
            problems.push(`${label}: pattern is empty`)
            return 
        }
        try{new RegExp(pattern, 'i')}
        catch(err){problems.push(`${label}: ${(err as Error).message}`)}
    }
    rules.identifier_boosts?.forEach((r,i) => check(r.name || `identifier ${i + 1}`, r.pattern))
    rules.facet_boosts?.forEach((r,i) => {
        check(r.name || `facet ${i+1}`, r.pattern)
        if (r.pattern && !r.pattern.includes('(')){problems.push(`${r.name || `facet ${i+1}`}: needs a capture group around the value`)}
    })
    return problems 
}

/**
 * Retrieval rules page logic.
 *
 * Keeps the edited `rules` and the last `saved` rules (compared via JSON to compute
 * `isDirty`), the stored `config` (preset name + timestamp) and the available `presets`.
 *
 * @returns The rules and metadata, flags and messages, `problems` (validation), and the
 *          editing actions: `setLanguage`, `add*` / `update*` per rule list, `removeAt`,
 *          `setLabel` / `removeLabel` for citation templates, `applyPreset`, `save`, `reset`.
 */
const useRetrievalLogic = () =>{
    const [rules, setRules] = useState<RuleSet>(BLANK)
    const [saved, setSaved] = useState<RuleSet>(BLANK)
    const [config, setConfig] = useState<RetrievalConfig | null>(null)
    const [presets, setPresets] = useState<Record<string , RuleSet>>({})
    const [isLoading, setIsLoading] = useState(true)
    const [isSaving, setIsSaving] = useState(false)
    const [errorMsg, setErrorMsg] = useState('')
    const [notice, setNotice] = useState('')

    /** Loads the current configuration and the presets in parallel. */
    const load = useCallback(async() => {
        setIsLoading(true)
        try{
            const [current, available] = await Promise.all([retrieval.get(), retrieval.presets()])
            setConfig(current)
            setRules(current.rules ?? BLANK)
            setSaved(current.rules ?? BLANK)
            setPresets(available)
            setErrorMsg('')
        }
        catch(err){setErrorMsg(err instanceof ApiError ? err.message : "Could not load the retrieval rules")}
        finally{setIsLoading(false)}
    }, [])

    useEffect(() =>{
        void load()
    }, [load])

    // FIX: patch now accepts an updater so every list edit is computed from the latest
    // state rather than from the `rules` captured when the handler was created. The old
    // version called setRules with a functional updater but built `next` from the stale
    // closure, so two quick clicks on "Add" produced one row, and an edit landing in the
    // same tick as another edit reverted it.
    const patch = (next: Partial<RuleSet> | ((prev: RuleSet) => Partial<RuleSet>)) =>{
        setNotice('')
        setRules((prev) => ({...prev, ...(typeof next === 'function' ? next(prev) : next)}))
    }

    // ---- Editing actions. Each one returns only the changed key; patch merges it. ----

    const setLanguage = (language: RuleLanguage) => patch({language})

    /** Appends an empty identifier rule with default normalise / weight. */
    const addIdentifier = () =>
        patch((prev) => ({identifier_boosts:[...(prev.identifier_boosts ?? []), {name:'', pattern:'', metadata_key: '', normalise: 'none', weight:1}]}))

    /** Appends an empty facet rule (int cast, small default weight). */
    const addFacet = () =>
        patch((prev) => ({facet_boosts: [...(prev.facet_boosts ?? []), {name:'', pattern:'', metadata_key: '', cast: 'int', weight: 0.02}]}))

    /** Appends an empty sibling group with no `when` condition. */
    const addSibling = () =>
        patch((prev) => ({sibling_groups: [...(prev.sibling_groups ?? []), {group_by:'', when:{}}]}))

    /** Merges `next` into the i-th rule of the list (same pattern for facets and siblings). */
    const updateIdentifier = (i:number, next:Partial<IdentifierBoost>) => 
        patch((prev) => ({identifier_boosts: (prev.identifier_boosts ?? []).map((r, idx) => idx === i ? {...r, ...next} : r)}))

    const updateFacet = (i:number, next:Partial<FacetBoost>) => 
        patch((prev) => ({facet_boosts: (prev.facet_boosts ?? []).map((r, idx) => idx === i ? {...r, ...next} : r)}))

    const updateSibling = (i:number, next: Partial<SiblingGroup>) =>
        patch((prev) => ({sibling_groups: (prev.sibling_groups ?? []).map((r, idx) => idx === i ? {...r, ...next} : r)}))

    /** Removes the i-th entry of one of the three rule lists. */
    const removeAt = (key: 'identifier_boosts' | 'facet_boosts' | 'sibling_groups', i:number) =>
        patch((prev) => ({ [key]: (prev[key] ?? []).filter((_, idx) => idx !== i)} as Partial<RuleSet>))

    /** Sets (adds or replaces) the citation template of one source. */
    const setLabel = (source: string, template:string) =>
        patch((prev) => ({source_labels: {...(prev.source_labels ?? {}), [source]: template}}))

    /** Deletes the citation template of one source. */
    const removeLabel = (source:string) => {
        patch((prev) => {
            const nextLabels = {...(prev.source_labels ?? {})}
            delete nextLabels[source]
            return {source_labels: nextLabels}
        })
    }

    /** Replaces the editor contents with a copy of a preset. Not saved until Save. */
    const applyPreset = (name:string) => {
        const preset = presets[name]
        if (!preset) return
        // FIX: the preset object from the presets map was stored directly in `rules`.
        // Every edit path here is immutable so nothing was corrupted today, but one
        // in-place mutation anywhere would permanently poison the cached preset. Clone
        // it on the way in.
        setRules(JSON.parse(JSON.stringify(preset)) as RuleSet)
        setNotice(`Loaded the ${name} preset. Nothing is saved until you press Save`)
    }

    // Recomputed on every render; cheap for the handful of rules involved.
    const problems = badPatterns(rules)
    const isDirty = JSON.stringify(rules) !== JSON.stringify(saved)

    /**
     * Saves the rules. Blocked while any pattern problem exists.
     * @param preset - Preset name recorded with the save. The page always calls it
     *                 without arguments, so it is stored as `custom` even right after
     *                 applying a preset.
     */
    const save = async(preset = 'custom') =>{
        if (problems.length){
            setErrorMsg(problems[0])
            return
        }
        setIsSaving(true)
        setErrorMsg('')
        setNotice('')
        try{
            const next = await retrieval.save(rules, preset)
            setConfig(next)
            // NOTE: RetrievalConfig.rules is a required field, so `setSaved(next.rules)`
            // was type-safe. The `?? BLANK` here is defensive only, matching the guard
            // `load` already uses, and covers a server that sends null in practice.
            const nextRules = next.rules ?? BLANK
            setSaved(nextRules)
            // FIX: `rules` was left as the locally-typed version. If the server
            // normalised anything (trimmed a pattern, defaulted a weight) the form
            // stayed permanently dirty because rules never matched saved.
            setRules(nextRules)
            setNotice('Saved. The retriever rebuilds on the next question')
        }
        catch(err){setErrorMsg(err instanceof ApiError ? err.message : "Could not save the rules")}
        finally{setIsSaving(false)}
    }

    return {
        /** Rule set being edited. */
        rules,
        /** Setter of `rules`. */
        setRules,
        /** Stored configuration as last loaded or saved; null before the first load. */
        config,
        /** Built-in rule sets, by preset name. */
        presets,
        /** True while the configuration loads. */
        isLoading,
        /** True while the rules are being saved. */
        isSaving,
        /** True when the rules differ from the saved ones. */
        isDirty,
        /** Invalid patterns in the rule set, one message each (see {@link badPatterns}). */
        problems,
        /** Error message shown on the page; empty when there is none. */
        errorMsg,
        /** Success message shown on the page; empty when there is none. */
        notice,
        /** Sets the language mode of the rule set. */
        setLanguage,
        addIdentifier,
        addFacet,
        addSibling,
        updateIdentifier,
        /** Merges `next` into the i-th facet rule. */
        updateFacet,
        /** Merges `next` into the i-th sibling group. */
        updateSibling,
        removeAt,
        setLabel,
        removeLabel,
        applyPreset,
        save,
        /** Discards edits, back to the last saved rules. */
        // Discard edits, back to the last saved rules.
        reset: () => {
            setRules(saved)
            setErrorMsg('')
            setNotice('')
        }
    }
}

export default useRetrievalLogic;

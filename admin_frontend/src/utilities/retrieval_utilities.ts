import { useCallback, useEffect, useState } from "react";
import { type RetrievalConfig, type FacetBoost, type IdentifierBoost, type RuleLanguage, type RuleSet, type SiblingGroup } from "../models/Type";
import { retrieval } from "../api/endpoints";
import { ApiError } from "../api/client";

const BLANK: RuleSet = {language: 'auto'};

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

const useRetrievalLogic = () =>{
    const [rules, setRules] = useState<RuleSet>(BLANK)
    const [saved, setSaved] = useState<RuleSet>(BLANK)
    const [config, setConfig] = useState<RetrievalConfig | null>(null)
    const [presets, setPresets] = useState<Record<string , RuleSet>>({})
    const [isLoading, setIsLoading] = useState(true)
    const [isSaving, setIsSaving] = useState(false)
    const [errorMsg, setErrorMsg] = useState('')
    const [notice, setNotice] = useState('')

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

    const setLanguage = (language: RuleLanguage) => patch({language})

    const addIdentifier = () =>
        patch((prev) => ({identifier_boosts:[...(prev.identifier_boosts ?? []), {name:'', pattern:'', metadata_key: '', normalise: 'none', weight:1}]}))

    const addFacet = () =>
        patch((prev) => ({facet_boosts: [...(prev.facet_boosts ?? []), {name:'', pattern:'', metadata_key: '', cast: 'int', weight: 0.02}]}))

    const addSibling = () =>
        patch((prev) => ({sibling_groups: [...(prev.sibling_groups ?? []), {group_by:'', when:{}}]}))

    const updateIdentifier = (i:number, next:Partial<IdentifierBoost>) => 
        patch((prev) => ({identifier_boosts: (prev.identifier_boosts ?? []).map((r, idx) => idx === i ? {...r, ...next} : r)}))

    const updateFacet = (i:number, next:Partial<FacetBoost>) => 
        patch((prev) => ({facet_boosts: (prev.facet_boosts ?? []).map((r, idx) => idx === i ? {...r, ...next} : r)}))

    const updateSibling = (i:number, next: Partial<SiblingGroup>) =>
        patch((prev) => ({sibling_groups: (prev.sibling_groups ?? []).map((r, idx) => idx === i ? {...r, ...next} : r)}))

    const removeAt = (key: 'identifier_boosts' | 'facet_boosts' | 'sibling_groups', i:number) =>
        patch((prev) => ({ [key]: (prev[key] ?? []).filter((_, idx) => idx !== i)} as Partial<RuleSet>))

    const setLabel = (source: string, template:string) =>
        patch((prev) => ({source_labels: {...(prev.source_labels ?? {}), [source]: template}}))

    const removeLabel = (source:string) => {
        patch((prev) => {
            const nextLabels = {...(prev.source_labels ?? {})}
            delete nextLabels[source]
            return {source_labels: nextLabels}
        })
    }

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

    const problems = badPatterns(rules)
    const isDirty = JSON.stringify(rules) !== JSON.stringify(saved)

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
        rules,
        setRules,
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
        reset: () => {
            setRules(saved)
            setErrorMsg('')
            setNotice('')
        }
    }
}

export default useRetrievalLogic;
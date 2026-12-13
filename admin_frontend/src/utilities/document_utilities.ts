/**
 * @file document_utilities.ts
 * @description State and behaviour of the Documents page ({@link useDocumentsLogic}):
 * listing, uploading, activating/deactivating, reindexing and deleting documents,
 * polling while ingestion runs, and loading a document's chunks for inspection.
 */
import { ApiError } from "../api/client";
import type { Doc, Chunk } from "../models/Type";
import { useCallback, useEffect, useRef, useState } from "react";
import {docs} from '../api/endpoints'

/** Refresh interval (ms) of the document list while any document is still being ingested. */
const POLL_MS = 4000
/** True while a document is queued or being chunked / indexed. */
const isBusy = (d: Doc) => d.status === 'pending' || d.status === 'processing';
/** The ApiError's message when there is one, otherwise `fallback`. */
const message = (err:unknown, fallback:string) => err instanceof ApiError ? err.message : fallback

/**
 * Documents page logic.
 *
 * State overview:
 * - `documents`               the list (newest uploads are prepended locally).
 * - `isLoading` / `isUploading`  list load / upload in flight.
 * - `busyIds`                 ids with a reindex or delete request in flight (disables their buttons).
 * - `openId`, `chunks`, `chunksLoading`  the document whose chunk panel is open and its chunks.
 * - `errorMsg` / `notice`     error and success messages.
 * - `fileRef`                 the hidden file input, cleared after each upload attempt.
 *
 * While any document is pending/processing, the list is re-fetched quietly every
 * `POLL_MS` (4000) ms so status changes appear without a reload.
 *
 * @returns The state above, `selectedCount` (active and ready documents), and the
 *          actions `upload`, `toggleSelected`, `reindex`, `remove`, `openChunks`, `reload`.
 */
const useDocumentsLogic = () =>{
    const [documents, setDocuments] = useState<Doc[]>([]);
    const [isLoading, setIsLoading] = useState(true);
    const [errorMsg, setErrorMsg] = useState('');
    const [notice, setNotice] = useState('');
    const [isUploading, setIsUploading] = useState(false);
    const [busyIds, setBusyIds] = useState<Set<string>>(new Set())
    const [openId, setOpenId] = useState<string|null>(null)
    const [chunks, setChunks] = useState<Chunk[]>([]);
    const [chunksLoading, setChunksLoading] = useState(false);

    const fileRef = useRef<HTMLInputElement>(null);
    // FIX: token for the in-flight chunk request, so a slow response for document A
    // cannot land after the user has already opened document B.
    const chunkReq = useRef(0);

    /** Adds or removes a document id from `busyIds` (immutably, so React sees a new Set). */
    const markBusy = (id: string, busy: boolean) =>{
        setBusyIds((prev) => {
            const next = new Set(prev)
            // FIX: was `busy ? next.add(id) : next.delete(id)` — an expression used as
            // a statement. Works, but it is an easy thing to misread and most lint
            // configs reject it.
            if (busy) next.add(id)
            else next.delete(id)
            return next
        })
    }

    /**
     * Fetches the document list.
     * @param quiet - Background poll: no spinner and no error banner.
     */
    const load = useCallback(async(quiet = false) => {
        if (!quiet) setIsLoading(true);
        try{
            setDocuments(await docs.list())
            if (!quiet) setErrorMsg('');
        }
        catch(err){
            // FIX: a failed background poll used to blast an error banner over the
            // screen every 4 seconds, even though the user had not asked for anything.
            // Only surface failures the user actually triggered.
            if (!quiet) setErrorMsg(message(err, "Could not load the document list"))
        }
        finally {if (!quiet) setIsLoading(false)}
    }, [])

    useEffect(() => {
        void load()
    }, [load])

    // FIX: the polling effect depended on `documents`. Every poll replaced the array
    // with a new reference, which tore down and recreated the interval on each tick —
    // the timer never got to run out normally and an extra fetch could fire during the
    // swap. Depend on the boolean instead, so the interval is created once and lives
    // until nothing is busy.
    const hasBusy = documents.some(isBusy)
    useEffect(() => {
        if (!hasBusy) return
        const id = window.setInterval(() => void load(true), POLL_MS)
        return () => window.clearInterval(id)
    }, [hasBusy, load])

    // Index name and link are both required now. The `|| 'default'` fallback is
    // deliberately gone: silently substituting a value the person did not type
    // is how documents end up in the wrong index.
    /**
     * Uploads a file with its index name, source link (both required) and an optional
     * description. The created document is added to the top of the list; ingestion
     * then runs server-side and the poller picks up its progress.
     */
    const upload = async(file:File, indexName:string, link:string, description:string) =>{
        const index = indexName.trim();
        const url = link.trim();
        // Optional, unlike index and link: a description helps whoever manages
        // the corpus later, but refusing an upload without one would stop
        // people indexing a document they can describe afterwards.
        const summary = description.trim();
        if (!index || !url){
            setErrorMsg('Add an index name and a source link before uploading');
            return;
        }
        setIsUploading(true);
        setErrorMsg('');
        setNotice('');
        try{
            const created = await docs.upload({file, index_name: index, link: url, description: summary});
            setDocuments((prev) => [created, ...prev]);
            setNotice(`${created.name} uploaded. Indexing starts automatically`);
        }
        catch(err){setErrorMsg(message(err,'Upload failed'))}
        finally{
            setIsUploading(false)
            // FIX: the input was only cleared on success. documents.tsx fires upload from
            // onChange, and re-picking the same file does not fire onChange while the
            // input still holds it — so after a failed upload the user could not retry
            // the same file at all without picking something else first. Clear either way.
            if (fileRef.current) fileRef.current.value = ''
        }
    }

    /**
     * Activates / deactivates a document for retrieval. Optimistic: the row flips
     * immediately, is replaced by the server's copy on success, and is reverted on failure.
     */
    const toggleSelected = async(doc: Doc) =>{
        const next = !doc.selected;
        setDocuments((prev) => prev.map((d) => (d.id === doc.id ? {...d, selected:next}: d)))
        setErrorMsg('')
        try{
            // FIX: setSelected returns the updated Doc and it was being discarded. The
            // optimistic row stayed in place even if the server stored something else,
            // and any other field the write touched (updated_on, status) went stale.
            const updated = await docs.setSelected(doc.id, next)
            setDocuments((prev) => prev.map((d) => (d.id === doc.id ? updated : d)))
        }
        catch(err){
            setDocuments((prev) => prev.map((d) => (d.id === doc.id ? {...d, selected: doc.selected} : d)))
            setErrorMsg(message(err, "Could not change which documents the chatbot uses"))
        }
    }

    /** Re-chunks and re-indexes one document with the current chunking settings. */
    const reindex = async(doc:Doc) =>{ 
        markBusy(doc.id, true)
        setNotice('');
        // FIX: cleared the notice but not the error, so a previous failure sat next to
        // the new success message.
        setErrorMsg('');

        // Flip the row to a busy state before the request goes out.
        //
        // The server is authoritative and its reply overwrites this a moment
        // later, but without it the row shows 'ready' for the whole round trip
        // — and `hasBusy` stays false, so the poller does not start either.
        // The status tag and the poller both read the same field, so a stale
        // 'ready' here means the UI has no reason to look again and the
        // document appears to do nothing until something else refetches it.
        setDocuments((prev) =>
            prev.map((d) => (d.id === doc.id ? {...d, status: 'pending', error_message: null} : d))
        )

        try{
            // FIX: reindex returns the updated Doc; the code discarded it and hardcoded
            // status:'processing'. If the server queued the job as 'pending', the row
            // showed the wrong state, and n_chunks/error_message stayed at their old
            // values until the next poll happened to correct them.
            const updated = await docs.reindex(doc.id);
            setDocuments((prev) => prev.map((d) => (d.id === doc.id ? updated : d)))
            setNotice(`${doc.name} is being rebuilt with the current chunking settings`)
        }
        catch(err){
            // Put the row back: nothing was queued, so leaving it 'pending'
            // would show a spinner that never resolves and start a poller with
            // nothing to wait for.
            setDocuments((prev) => prev.map((d) => (d.id === doc.id ? doc : d)))
            setErrorMsg(message(err, "Could not start reindexing"))
        }
        finally{markBusy(doc.id, false)}
    }

    /** Deletes a document (and its chunks); closes its chunk panel if it was open. */
    const remove = async(doc:Doc) =>{
        markBusy(doc.id, true);
        setNotice('');
        setErrorMsg('');
        try{
            await docs.remove(doc.id);
            setDocuments((prev) => prev.filter((d) => d.id !== doc.id));
            if (openId === doc.id){
                setOpenId(null)
                // FIX: the chunk panel kept showing the deleted document's chunks.
                chunkReq.current += 1
                setChunks([])
            }
            setNotice(`${doc.name} and its ${doc.n_chunks} chunks were deleted`)
        }
        catch(err){setErrorMsg(message(err, "Could not delete the document"))}
        finally{markBusy(doc.id, false)}
    }

    /**
     * Toggles the chunk panel of a document: closes it if already open, otherwise
     * opens it and loads the chunks. Bumping `chunkReq` invalidates older responses.
     */
    const openChunks = async(doc:Doc) => {
        if (openId === doc.id){
            setOpenId(null)
            chunkReq.current += 1
            setChunks([])
            return
        }
        const req = ++chunkReq.current
        setOpenId(doc.id)
        setChunks([])
        setChunksLoading(true)
        try{
            const rows = await docs.chunks(doc.id)
            // FIX: without this guard, clicking B while A was still loading left B open
            // showing A's chunks.
            if (req === chunkReq.current) setChunks(rows)
        }
        catch(err){
            if (req === chunkReq.current) setErrorMsg(message(err, "Could not load the chunks for this document"))
        }
        finally{
            if (req === chunkReq.current) setChunksLoading(false)
        }
    }

    // Documents the chatbot actually answers from: active AND finished ingesting.
    const selectedCount = documents.filter((d) => d.selected && d.status === 'ready').length

    return {
        /** Documents in the knowledge base. */
        documents,
        /** True while the document list loads. */
        isLoading,
        /** Error message shown on the page; empty when there is none. */
        errorMsg,
        /** Setter of `errorMsg`. */
        setErrorMsg,
        /** Success message shown on the page; empty when there is none. */
        notice,
        /** Setter of `notice`. */
        setNotice,
        /** True while a file is uploading. */
        isUploading,
        /** Ids of documents with a reindex or delete request in flight. */
        busyIds,
        /** The file input of the upload form. */
        fileRef,
        /** Id of the document whose chunk panel is open, or null. */
        openId,
        /** Chunks of the open document. */
        chunks,
        /** True while those chunks load. */
        chunksLoading,
        /** Number of documents that are ready and take part in retrieval. */
        selectedCount,
        upload,
        toggleSelected,
        reindex,
        remove,
        openChunks,
        /** Reloads the document list. */
        reload: load
    }
}

export default useDocumentsLogic;
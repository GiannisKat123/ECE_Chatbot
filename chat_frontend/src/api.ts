import type { WidgetConfig } from './Types'

export const CONFIG: WidgetConfig = {
    api: (window.ECE_CHAT_API ?? '').replace(/\/$/, ''),
    title: 'Βοηθός Τμήματος',
    subtitle: 'ΗΜΤΥ — Πανεπιστήμιο Πατρών',
    greeting:
        'Καλώς ήρθατε. Απαντώ σε ερωτήσεις σχετικά με το πρόγραμμα σπουδών, τα '
        + 'μαθήματα, τις εξετάσεις, το διδακτικό προσωπικό και τις διαδικασίες '
        + 'του Τμήματος, με βάση τα επίσημα έγγραφα.',
    placeholder: 'Διατυπώστε την ερώτησή σας…',
    maxHistory: 8,
    // Time to the FIRST FRAME, not the first token. The server sends a
    // `status` frame before it starts retrieving, so this only has to cover
    // connect + handshake -- not retrieval and reranking, which can take far
    // longer than any sane value here.
    firstTokenTimeoutMs: 20_000,
    // Silence this long after a frame counts as a dropped connection. It
    // has to exceed the gap between the `status` frame and the first token,
    // which is retrieval + reranking: 35s observed on CPU, so leave headroom.
    idleTimeoutMs: 120_000,
    storageKey: 'ece-chat-history',
}

export interface SseFrame {
    event: string
    data: unknown
}

export class ChatError extends Error {
    /** 'rate' and 'busy' get their own copy; the rest share a generic message. */
    kind: 'rate' | 'busy' | 'network' | 'server'
    constructor(kind: ChatError['kind'], message: string) {
        super(message)
        this.name = 'ChatError'
        this.kind = kind
    }
}

/**
 * POST a question and yield SSE frames as they arrive.
 *
 * EventSource is not usable: it is GET-only and cannot carry a JSON body.
 * Reading the ReadableStream directly costs about twenty lines and avoids
 * reshaping the endpoint around a transport limitation.
 */
export async function* streamChat(
    body: unknown,
    signal: AbortSignal,
    onFirstByte?: () => void,
): AsyncGenerator<SseFrame> {
    const res = await fetch(`${CONFIG.api}/chat/query/stream`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            Accept: 'text/event-stream',
        },
        body: JSON.stringify(body),
        signal,
    })

    if (res.status === 429) {
        throw new ChatError('rate', 'Πολλά αιτήματα σε λίγη ώρα. Περίμενε ένα λεπτό.')
    }
    if (res.status === 503) {
        // The concurrency cap, not an outage. Worth its own message: "try
        // again shortly" is true and actionable, "service unavailable" is not.
        throw new ChatError(
            'busy',
            'Ο βοηθός εξυπηρετεί αυτή τη στιγμή πολλούς φοιτητές. Δοκίμασε ξανά σε λίγο.',
        )
    }
    if (!res.ok || !res.body) {
        throw new ChatError('server', 'Η υπηρεσία δεν είναι διαθέσιμη.')
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let first = true

    try {
        for (;;) {
            const { done, value } = await reader.read()
            if (done) break
            if (first) {
                first = false
                onFirstByte?.()
            }

            // stream: true is required, not tidiness. A Greek character is two
            // bytes and can be split across chunk boundaries; decoding each
            // chunk independently corrupts roughly one character in a hundred.
            buffer += decoder.decode(value, { stream: true })

            let split: number
            while ((split = buffer.indexOf('\n\n')) !== -1) {
                const raw = buffer.slice(0, split)
                buffer = buffer.slice(split + 2)

                let event = 'message'
                const data: string[] = []
                for (const line of raw.split('\n')) {
                    if (line.startsWith('event:')) event = line.slice(6).trim()
                    else if (line.startsWith('data:')) data.push(line.slice(5).trim())
                }
                if (!data.length) continue

                try {
                    yield { event, data: JSON.parse(data.join('\n')) }
                } catch {
                    // An unparseable frame is worth skipping, not worth
                    // discarding the answer already on screen.
                }
            }
        }
    } finally {
        reader.cancel().catch(() => {})
    }
}

/**
 * Non-streaming fallback.
 *
 * Some corporate proxies buffer text/event-stream into a single delivery,
 * which makes the streaming endpoint look broken rather than slow. Retrying
 * without it is the difference between a working widget and a dead one on
 * those networks.
 */
export async function postChat(
    body: unknown,
    signal: AbortSignal,
): Promise<{ answer: string; sources: unknown[] }> {
    const res = await fetch(`${CONFIG.api}/chat/query`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal,
    })
    if (res.status === 429) throw new ChatError('rate', 'Πολλά αιτήματα σε λίγη ώρα.')
    if (res.status === 503) throw new ChatError('busy', 'Ο βοηθός είναι απασχολημένος.')
    if (!res.ok) throw new ChatError('server', 'Η υπηρεσία δεν είναι διαθέσιμη.')
    return res.json()
}
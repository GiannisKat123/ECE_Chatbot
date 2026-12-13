/**
 * @file mount.tsx
 * @description Entry point of the widget bundle (ece_chat_widget.js).
 *
 * When the page's DOM is ready it appends a host `<div id="ece-chat-widget">` to
 * `document.body`, attaches an open Shadow DOM to it, injects the compiled Tailwind CSS
 * into the shadow root as a `<style>` element, and renders {@link ChatWidget} inside it.
 * The Shadow DOM keeps the host page's CSS from styling the widget and the widget's
 * CSS from leaking onto the page. The one exception is Tailwind's `@property`
 * rules, which only work at document level (see {@link registerCustomProperties}).
 *
 * Embedding, on the host page:
 * ```html
 * <script>window.ECE_CHAT_API = '/chatbot-api/api'</script>
 * <script src="/path/to/ece_chat_widget.js" defer></script>
 * ```
 * The API variable must be set before the bundle runs.
 */
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import ChatWidget from './ChatWidget'
import { API_CONFIGURED } from './api'

// ?inline hands us the compiled Tailwind output as a string instead of having
// Vite emit a .css file and inject a <link> into document.head. That matters:
// a stylesheet in the document cannot cross into a shadow root, so the widget
// would render completely unstyled. This is the one line that makes Tailwind
// and Shadow DOM work together.
import css from './index.css?inline'

/**
 * Matches one `@property` rule of the compiled CSS. Their bodies never contain
 * braces (`syntax`, `inherits`, `initial-value` only), so `[^}]*` is enough.
 */
const PROPERTY_RULE = /@property\s+[^{]+\{[^}]*\}/g

/**
 * Copies the `@property` rules of the widget's CSS into a `<style>` in the page's
 * `<head>`.
 *
 * Tailwind v4 declares its internal variables (`--tw-shadow`, `--tw-ring-shadow`,
 * `--tw-translate-y`, …) with `@property` to give them initial values. Browsers
 * ignore `@property` inside a shadow root, and Tailwind's fallback for that only
 * targets browsers without `@property` support, so in current browsers the variables
 * stay unset: every `shadow-*` utility computed to `none`, and `ring-*` and
 * `translate` utilities break the same way. Registered at document level they apply
 * everywhere, shadow trees included.
 *
 * Only `@property` rules leave the shadow root, no selectors, so the page's own
 * styling is not touched. Runs once even if the widget is mounted again.
 *
 * @param cssText - The compiled widget CSS.
 */
function registerCustomProperties(cssText: string): void {
    const id = 'ece-chat-widget-properties'
    if (document.getElementById(id)) return
    const rules = cssText.match(PROPERTY_RULE)
    if (!rules) return
    const style = document.createElement('style')
    style.id = id
    style.textContent = rules.join('\n')
    document.head.appendChild(style)
}

/**
 * Creates the shadow host and renders the widget into it.
 *
 * Does nothing (beyond logging an error) when `window.ECE_CHAT_API` is not set, and
 * does nothing when the host element already exists, so a page that includes the
 * script twice still gets one widget.
 */
function mount(): void {
    // API_CONFIGURED, not CONFIG.api: '/' (API at the site root) is a valid
    // setting but leaves CONFIG.api empty.
    if (!API_CONFIGURED) {
        console.error('[ECEChat] window.ECE_CHAT_API is not set; widget not mounted.')
        return
    }
    if (document.getElementById('ece-chat-widget')) return

    const host = document.createElement('div')
    host.id = 'ece-chat-widget'
    document.body.appendChild(host)

    // `open` so the page (and browser dev tools / tests) can reach the widget's DOM
    // through host.shadowRoot; isolation of styles is the same in either mode.
    const shadow = host.attachShadow({ mode: 'open' })

    const style = document.createElement('style')
    style.textContent = css
    shadow.appendChild(style)
    registerCustomProperties(css)

    // React renders into a child of the shadow root rather than the root itself,
    // so the <style> element above is not replaced on render.
    const mountPoint = document.createElement('div')
    shadow.appendChild(mountPoint)

    createRoot(mountPoint).render(
        <StrictMode>
            <ChatWidget />
        </StrictMode>,
    )
}

// The bundle may load in <head> (body not parsed yet) or with defer/async or at the
// end of <body> (DOM already there): wait only in the first case.
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount)
} else {
    mount()
}

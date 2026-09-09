import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import ChatWidget from './ChatWidget'
import { CONFIG } from './api'

// ?inline hands us the compiled Tailwind output as a string instead of having
// Vite emit a .css file and inject a <link> into document.head. That matters:
// a stylesheet in the document cannot cross into a shadow root, so the widget
// would render completely unstyled. This is the one line that makes Tailwind
// and Shadow DOM work together.
import css from './index.css?inline'

function mount(): void {
    if (!CONFIG.api) {
        console.error('[ECEChat] window.ECE_CHAT_API is not set; widget not mounted.')
        return
    }
    if (document.getElementById('ece-chat-widget')) return

    const host = document.createElement('div')
    host.id = 'ece-chat-widget'
    document.body.appendChild(host)

    const shadow = host.attachShadow({ mode: 'open' })

    const style = document.createElement('style')
    style.textContent = css
    shadow.appendChild(style)

    const mountPoint = document.createElement('div')
    shadow.appendChild(mountPoint)

    createRoot(mountPoint).render(
        <StrictMode>
            <ChatWidget />
        </StrictMode>,
    )
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount)
} else {
    mount()
}

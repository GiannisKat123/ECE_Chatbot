# Chat widget

`chat_frontend/` builds one self-contained JavaScript file,
`ece-chat-widget.js`, that adds a chat button and panel to any page. It is
meant for the department's WordPress site.

## Embedding

Add two scripts to the host page, in this order:

```html
<script>window.ECE_CHAT_API = '/chatbot-api/api'</script>
<script src="/path/to/ece-chat-widget.js" defer></script>
```

`window.ECE_CHAT_API` is read **once, when the bundle loads**, so it must be
set first. If it is missing, the widget does not mount.

!!! tip "Use a relative API path"
    The site is served over HTTPS. An `http://` API is blocked as mixed
    content before CORS is even checked, and a cross-origin HTTPS API needs
    CORS preflights. Best is to proxy the API through the website's own
    server under a path such as `/chatbot-api/`, so the widget calls a
    same-origin, relative URL. Otherwise, list the site's origin in the
    backend's `CORS_ORIGIN`.

In the Docker deployment the bundle is served by nginx at
`/ece-chat-widget.js`.

## How it works

- **Isolation.** `mount.tsx` attaches a Shadow DOM to a
  `<div id="ece-chat-widget">` and injects the compiled Tailwind CSS inside
  it, so the WordPress theme cannot restyle the widget and the widget cannot
  leak styles onto the page. Tailwind's `@property` rules only work at
  document level, so just those are copied into the page's `<head>`.
- **Format.** An IIFE bundle with React included, not an ES module: it drops
  into `wp_enqueue_script` unchanged and works on plain HTTP test pages.
- **Requests.** `api.ts` calls `POST /chat/query/stream` and reads the
  Server-Sent Events as they arrive, with `POST /chat/query` as a fallback.
  Errors are classified (rate limited, busy, offline, ...) so the UI can show
  a specific Greek message.
- **History.** The last `maxHistory` (8) messages are sent with each
  question; the backend rejects more than 10.

## Configuration

Text and limits are in the `CONFIG` object in `chat_frontend/src/api.ts`:
title, subtitle, greeting, placeholder, history size, how many sources to
show under an answer, timeouts and the local-storage key. Change them there
and rebuild.

## Building and testing

```bash
npm install
npm run build     # -> dist/ece-chat-widget.js
npm run dev       # serves index.html, a test host page
```

`index.html` imitates a hostile WordPress theme (large fonts, global colour
and `box-sizing` overrides). If the widget looks right there, it will survive
a real theme. It loads `./dist/ece-chat-widget.js`, so rebuild after each
change, and set `window.ECE_CHAT_API` in it to your backend.

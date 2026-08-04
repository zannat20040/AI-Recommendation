# Embedding the Student Widget

Plain-language guide for adding the ShabujGlobal student widget to a host page. Based on the
real current code (`frontend/widget/src/main.tsx`, `api.ts`, `vite.config.ts`) and a real build —
not assumption. See `docs/design-tokens.md` for the widget's visual identity and
`docs/folder-structure.md` for where its source lives.

## ⚠️ Before embedding on any real (non-localhost) site

Two things must be set up first, or the widget will render but every API call will fail silently:

1. **Point the widget at the real backend.** There is no build-time environment variable for
   this — the widget ships as one static script with no knowledge of where it'll be hosted. It
   reads the backend URL at *runtime* from a `data-api-url` attribute on its mount element (see
   below). If omitted, it silently defaults to `http://localhost:8000` — which will simply fail
   for every real visitor, with no obvious error pointing at the cause.
2. **Add the embedding site's origin to the backend's CORS allowlist.** `backend/app/main.py`
   wires `CORSMiddleware` from a setting called `admin_cors_origins` (`backend/app/core/config.py`,
   env var `ADMIN_CORS_ORIGINS`), which defaults to `http://localhost:3000` — the admin panel's own
   dev origin. This applies to every route, including the ones the widget calls
   (`/widget/*`, `/matching/*`). **A host page's real origin (e.g. `https://partner-university.com`)
   must be added to this comma-separated setting on the backend before that site can embed the
   widget** — otherwise the browser blocks every request with a CORS error regardless of
   `data-api-url` being correct. This is a backend config change per embedding site, not something
   the host page can fix on its own — worth deciding on a real allowlist strategy (a fixed list vs.
   something more dynamic) before onboarding multiple real partner sites.

## ⚠️ This is a full-viewport takeover, not a small corner widget

`App.tsx`'s root element is `h-dvh` (the real, current visible viewport height,
tracking mobile browser chrome showing/hiding) with a full dark backdrop — a
deliberate redesign, not a small chat bubble that floats in a page's corner.
Wherever `#shabujglobal-widget` mounts, it visually fills the entire viewport
height at that point in the page, similar to a full-page modal/step flow
(landing choice → chat or document upload → review). Plan the embed location
accordingly — typically a dedicated route/section the visitor navigates to
(e.g. a `/apply` page), not an element dropped inline among other page content
that visitors would still expect to scroll past.

## The real embed snippet

```html
<div id="shabujglobal-widget" data-api-url="https://api.yourrealdomain.com"></div>
<script src="https://your-cdn-or-host/widget.js"></script>
```

- The `<div id="shabujglobal-widget">` is **optional**. If you omit it, the widget creates one
  itself at the end of `<body>` — a bare `<script src="widget.js"></script>` with no other markup
  works too. Include the div only when you need to set `data-api-url` (i.e. always, for a real
  deployment) or want to control where in the page the widget mounts.
- `data-api-url` is the **only** configuration option the widget reads. Set it to the real
  production backend's base URL (no trailing slash), e.g. `https://api.shabujglobal.com`.
- The script tag has no required attributes and works as a plain synchronous `<script src="...">`
  — no `type="module"`, `async`, or `defer` needed (though `defer`/end-of-`<body>` placement is
  fine if preferred; the widget already waits for `DOMContentLoaded` internally if it loads early).
- Embedding the widget twice on the same page, or alongside another copy that already loaded
  fonts, is safe — both the mount and the font-loading are guarded against double-execution.

## Producing `widget.js`

```bash
cd frontend/widget
npm install
npm run build
```

This runs `tsc --noEmit && vite build` and produces a single file, `dist/widget.js`
(~208 KB unminified size, ~54 KB gzipped, confirmed via a real build) — no separate CSS file, no
chunked/code-split output. `vite.config.ts` builds it as an IIFE specifically so a host page only
ever needs one `<script>` tag. This repo does not yet have a real static-hosting/CDN destination
wired up for this file — that's a real decision still needed before going live (upload `dist/widget.js`
somewhere public and point the embed snippet's `src` at it).

## Does the host page need any CSS?

**No.** The widget is fully self-contained:
- All of its styles are scoped under `#shabujglobal-widget` (Tailwind's Preflight/base reset is
  deliberately omitted so the widget never resets the host page's own elements — see
  `frontend/widget/src/tailwind.css`'s own comments).
- Its CSS is compiled and inlined directly into `widget.js` at build time (`vite-plugin-css-injected-by-js`)
  — there is no separate stylesheet to link.
- Its fonts (Outfit, Plus Jakarta Sans) are loaded dynamically from Google Fonts the moment the
  widget mounts (`main.tsx`'s `loadFonts`), not from a static `<link>` the host page needs to add.

A host page needs zero CSS changes to embed this widget — but see the
full-viewport-takeover note above: "no CSS changes needed" means the widget
won't leak into or need help from the host's stylesheet, not that it renders
small. It fills the viewport height wherever it mounts regardless of the
host page's own CSS.

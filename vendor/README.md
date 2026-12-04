# Locally served frontend assets

`server.py` is the only code allowed to populate this directory. The HTML references local `/vendor/...` URLs exclusively; it does not load scripts or stylesheets from cdnjs.

Each asset is downloaded once from its exact pinned HTTPS URL and cached beside this file. Subsequent starts use the cached bytes, including offline starts. Do not put unrelated files in this directory or use it as a generic static-file root.

| Local file | Upstream version | Fixed source |
|---|---|---|
| `marked.min.js` | Marked 12.0.2 | https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js |
| `purify.min.js` | DOMPurify 3.1.6 | https://cdnjs.cloudflare.com/ajax/libs/dompurify/3.1.6/purify.min.js |
| `highlight.min.js` | Highlight.js 11.9.0 | https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js |
| `github-dark.min.css` | Highlight.js 11.9.0 | https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github-dark.min.css |
| `github.min.css` | Highlight.js 11.9.0 | https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github.min.css |
| `xterm.js` | xterm.js 5.3.0 | https://cdn.jsdelivr.net/npm/xterm@5.3.0/lib/xterm.js |
| `xterm.css` | xterm.js 5.3.0 | https://cdn.jsdelivr.net/npm/xterm@5.3.0/css/xterm.css |
| `xterm-addon-fit.js` | xterm-addon-fit 0.8.0 | https://cdn.jsdelivr.net/npm/xterm-addon-fit@0.8.0/lib/xterm-addon-fit.js |
| `rubik-arabic-400-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-arabic-400-normal.woff2 |
| `rubik-latin-ext-400-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-ext-400-normal.woff2 |
| `rubik-latin-400-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-400-normal.woff2 |
| `rubik-arabic-500-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-arabic-500-normal.woff2 |
| `rubik-latin-ext-500-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-ext-500-normal.woff2 |
| `rubik-latin-500-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-500-normal.woff2 |
| `rubik-arabic-600-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-arabic-600-normal.woff2 |
| `rubik-latin-ext-600-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-ext-600-normal.woff2 |
| `rubik-latin-600-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-600-normal.woff2 |
| `rubik-arabic-700-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-arabic-700-normal.woff2 |
| `rubik-latin-ext-700-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-ext-700-normal.woff2 |
| `rubik-latin-700-normal.woff2` | Rubik (Fontsource 5.3.0) | https://cdn.jsdelivr.net/npm/@fontsource/rubik@5.3.0/files/rubik-latin-700-normal.woff2 |

Upstream projects and licenses:

- Marked: https://github.com/markedjs/marked — MIT
- DOMPurify: https://github.com/cure53/DOMPurify — Apache-2.0 OR MPL-2.0
- Highlight.js: https://github.com/highlightjs/highlight.js — BSD-3-Clause
- xterm.js (cdnjs has no 5.x build, so it comes from jsDelivr's npm mirror): https://github.com/xtermjs/xterm.js — MIT
- Rubik, the app's font (Arabic, Latin and Latin Extended, weights 400, 500, 600 and 700, from Fontsource's npm package): https://fonts.google.com/specimen/Rubik — SIL Open Font License 1.1

The first successful download still requires internet access and trust in the pinned upstream asset. For a redistributable, offline-from-first-launch package, download these exact files during packaging, verify their hashes, add their license notices, and ship the populated directory.

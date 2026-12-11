# Open AY Desktop: landing page

The landing page lives in `site/`: a static site (no build step): `index.html`, `styles.css`, `main.js` and `assets/`. The hero's 3D scene uses
three.js 0.170.0, loaded from jsDelivr; fonts come from Google Fonts. The Download buttons ask GitHub for the latest
release and download its installer (`OpenAYDesktop-Setup-<version>.exe`) directly, showing its version and size. If
GitHub can't be reached, they download the installer written into the page (update that address in `index.html` from
time to time). The page has no links to the repository itself.

## Try it locally

```powershell
python -m http.server 8790 --directory site
```

Then open http://localhost:8790.

## Publish it

Any static host works: upload the contents of `site/`.

- **Your own server:** copy the contents of `site/` to the folder your domain serves. No server-side code is needed.
- **Netlify or Cloudflare Pages:** create a site and drag the `site` folder in, or connect the repository with `site` as the
  publish directory and no build command.

## Screenshots

`assets/shots/` are real screenshots of the app (1440 × 900 at 1.5× scale, WebP), taken from a scripted demo chat.
Replace them with new ones of the same size when the app's look changes.

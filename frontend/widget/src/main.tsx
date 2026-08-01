import { render } from "preact";
import { App } from "./App";
import { configureApiUrl } from "./api";
import "./tailwind.css";

const MOUNT_ID = "shabujglobal-widget";
const FONT_LINK_ID = "shabujglobal-widget-fonts";

// The widget ships as a single embeddable <script> (vite.config.ts) with no
// static HTML <head> of its own to put a Google Fonts <link> in -- it's
// injected at mount time instead. Guarded by id so a page embedding the
// widget twice (or alongside the admin panel's own Outfit/Jakarta load)
// never double-fetches.
function loadFonts(): void {
  if (document.getElementById(FONT_LINK_ID)) return;

  // Warm up both font hosts before requesting anything -- the stylesheet
  // itself comes from fonts.googleapis.com, but the @font-face rules inside
  // it point to fonts.gstatic.com for the actual .woff2 files, a different
  // origin with its own DNS/TLS handshake. Doing this first (not just the
  // stylesheet link below) saves a full round-trip on a page that has never
  // talked to either host, which matters here since this widget is a single
  // <script> embed on arbitrary third-party pages, not a same-origin asset.
  const preconnectGoogleapis = document.createElement("link");
  preconnectGoogleapis.rel = "preconnect";
  preconnectGoogleapis.href = "https://fonts.googleapis.com";
  document.head.appendChild(preconnectGoogleapis);

  const preconnectGstatic = document.createElement("link");
  preconnectGstatic.rel = "preconnect";
  preconnectGstatic.href = "https://fonts.gstatic.com";
  preconnectGstatic.crossOrigin = "anonymous";
  document.head.appendChild(preconnectGstatic);

  const link = document.createElement("link");
  link.id = FONT_LINK_ID;
  link.rel = "stylesheet";
  link.href =
    "https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700;800&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap";
  document.head.appendChild(link);
}

function mount(): void {
  let target = document.getElementById(MOUNT_ID);
  if (!target) {
    // no explicit mount point -- create one at the end of the body so a
    // bare <script src="widget.js"></script> embed still works
    target = document.createElement("div");
    target.id = MOUNT_ID;
    document.body.appendChild(target);
  }
  if (target.dataset.sgwMounted === "true") return; // guard against double-load
  target.dataset.sgwMounted = "true";

  const apiUrl = target.dataset.apiUrl;
  if (apiUrl) configureApiUrl(apiUrl);

  loadFonts();

  render(<App />, target);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", mount);
} else {
  mount();
}

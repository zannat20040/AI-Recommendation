import { render } from "preact";
import { App } from "./App";
import { configureApiUrl } from "./api";
import { WIDGET_STYLES } from "./styles";
// Infra only -- no component references a `tw:` class yet, so this compiles
// to just the @theme custom properties (invisible, no visual effect).
import "./tailwind.css";

const MOUNT_ID = "shabujglobal-widget";
const STYLE_ID = "shabujglobal-widget-styles";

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

  if (!document.getElementById(STYLE_ID)) {
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = WIDGET_STYLES;
    document.head.appendChild(style);
  }

  render(<App />, target);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", mount);
} else {
  mount();
}

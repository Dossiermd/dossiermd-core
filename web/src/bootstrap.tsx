import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { checkClientPolicy } from "./lib/clientUpgrade";
// Self-hosted brand fonts. Separate from index.css on purpose — the archive viewer imports
// that file whole and must not inherit these (see fonts.css).
import "./fonts.css";
import "./index.css";

// The minimum-version floor (ADR-0062), read once in the background; rendering never waits for it.
void checkClientPolicy();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

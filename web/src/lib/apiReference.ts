import { API_BASE } from "./api";

/** Shared by the Developer page and curated Help; never used for API requests. */
export const API_REFERENCE_CONFIG = {
  backendBase: API_BASE,
  developmentDocs: import.meta.env.DEV && import.meta.env.VITE_DEVELOPMENT_DOCS === "true",
};

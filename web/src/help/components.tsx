// Re-export shim — canonical help article building blocks now live in shared/
// (@dossiermd/shared). HelpLink/HelpAction there read auth-awareness + the app deep-link
// base from a HelpChromeProvider (web supplies it in pages/HelpCenter.tsx).
export * from "@dossiermd/shared/help/components";

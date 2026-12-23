import { themes as prismThemes } from "prism-react-renderer";
import type { Config } from "@docusaurus/types";
import type * as Preset from "@docusaurus/preset-classic";
import type * as OpenApiPlugin from "docusaurus-plugin-openapi-docs";
import { findCite } from "./scripts/source-symbols.mjs";
import { EXITS, OPERATOR, citeKey } from "./src/components/playground/tiers/matrix";
import sourceLinks from "./src/remark/sourceLinks.mjs";
import verifiedStamp from "./src/remark/verifiedStamp.mjs";
import { adrSidebarItems } from "./src/sidebar/adrSidebarItems";
import { apiSidebarItems } from "./src/sidebar/apiSidebarItems";
import webLibAlias from "./src/plugins/webLibAlias";

// Code blocks are dark in both colour modes, as on the marketing site's API pages.
const codeTheme = {
  ...prismThemes.vsDark,
  plain: { ...prismThemes.vsDark.plain, color: "#EDE9E0", backgroundColor: "#221F1A" },
};

const config: Config = {
  title: "DossierMD Docs",
  tagline: "Run it yourself, check how it protects your data, and help build it.",
  favicon: "img/favicon.ico",

  // Published on GitHub Pages under this custom domain (.github/workflows/docs-pages.yml).
  url: "https://docs.dossiermd.com",
  baseUrl: "/",

  onBrokenLinks: "throw",
  onBrokenAnchors: "throw",
  markdown: {
    mermaid: true,
    // .md files are CommonMark (a stray < or { cannot break the build); .mdx files are MDX.
    format: "detect",
    hooks: { onBrokenMarkdownLinks: "throw" },
  },
  themes: [
    "@docusaurus/theme-mermaid",
    // Renders the generated HTTP API reference (./docs/reference/api/).
    "docusaurus-theme-openapi-docs",
    [
      // Search runs in the reader's browser over an index built with the site. No query
      // leaves the page, so the docs make no third-party requests (ADR-0035).
      "@easyops-cn/docusaurus-search-local",
      {
        docsRouteBasePath: "/",
        indexBlog: false,
        indexPages: false,
        hashed: true,
        highlightSearchTermsOnTargetPage: true,
        explicitSearchResultPath: true,
        ignoreFiles: [/^adr\/_template/],
      },
    ],
  ],

  customFields: {
    // The line each Tier lab citation points at, looked up in the code at build time.
    citeLines: Object.fromEntries(
      [...EXITS, OPERATOR].flatMap(({ cites }) => cites.map((cite) => [citeKey(cite), findCite(cite)])),
    ),
  },

  plugins: [
    // Reads the decision records for the map on docs/adr/index.md.
    "./scripts/adr-map-plugin.mjs",
    // Builds the C4 model from c4/model.mjs, docker-compose.yml and the source tree, and stops
    // the build when they disagree (scripts/c4-model.mjs lists the rules).
    "./scripts/c4-model-plugin.mjs",
    // Writes build/THIRD-PARTY-LICENSES.txt from the client bundle's module graph.
    "./scripts/third-party-licences-plugin.mjs",
    // The playground imports web/src/lib by source (`@/lib/...`).
    webLibAlias,
    [
      // Generates the HTTP API reference from static/api/dossiermd-api-v1.json, which
      // scripts/build-api-spec.mjs derives from the root openapi.json (`npm run gen:api`).
      "docusaurus-plugin-openapi-docs",
      {
        id: "api",
        docsPluginId: "classic",
        config: {
          v1: {
            specPath: "static/api/dossiermd-api-v1.json",
            outputDir: "docs/reference/api",
            downloadUrl: "/api/dossiermd-api-v1.json",
            // Requests go to the reader's own server; there is nothing to send them to here.
            hideSendButton: true,
            sidebarOptions: { groupPathsBy: "tag", categoryLinkSource: "tag" },
          } satisfies OpenApiPlugin.Options,
        },
      },
    ],
    [
      // Short, stable addresses for the pages other sites link to. The targets can move
      // without breaking those links.
      "@docusaurus/plugin-client-redirects",
      {
        redirects: [
          { from: "/self-hosting", to: "/how-to/self-hosting" },
          { from: "/quick-start", to: "/how-to/self-hosting/generate-configuration" },
          { from: "/security", to: "/explanation/security" },
          { from: "/contributing", to: "/how-to/contributing" },
          { from: "/api", to: "/reference/api/dossiermd-api" },
          { from: "/decisions", to: "/adr" },
        ],
      },
    ],
    [
      // llms.txt (an index) and llms-full.txt (every page as plain text), for AI agents.
      "docusaurus-plugin-llms",
      {
        title: "DossierMD Docs",
        description:
          "Technical documentation for DossierMD, a self-hostable, encrypted medical and family-history tracker: self-hosting, the security and privacy design, contributing, and the architecture decision records.",
        // The API pages are generated components; agents get the OpenAPI document instead.
        ignoreFiles: ["reference/api/**", "adr/_template.md"],
        rootContent:
          "The HTTP API is described by the OpenAPI document at /api/dossiermd-api-v1.json. Source links point into https://github.com/Dossiermd/dossiermd-core.",
        excludeImports: true,
        removeDuplicateHeadings: true,
      },
    ],
  ],

  i18n: { defaultLocale: "en", locales: ["en"] },

  future: { v4: true },

  presets: [
    [
      "classic",
      {
        docs: {
          // Docs-only mode: the docs are the site, there is no separate landing page.
          routeBasePath: "/",
          sidebarPath: "./sidebars.ts",
          // Keep "0001-" in ADR ids and URLs: the number is the record's identity.
          // Order comes from each page's sidebar_position instead.
          numberPrefixParser: false,
          // The API reference pages need the OpenAPI theme's page component; other pages
          // render as normal through it.
          docItemComponent: "@theme/ApiItem",
          // Replaces the generated folder listing of ./docs/reference/api/ with the API
          // plugin's sidebar, grouped by tag, and groups the ADRs by area.
          sidebarItemsGenerator: async ({ defaultSidebarItemsGenerator, ...args }) =>
            adrSidebarItems(await apiSidebarItems(await defaultSidebarItemsGenerator(args)), args.docs),
          // Generated API pages opt out themselves (custom_edit_url: null).
          editUrl: "https://github.com/Dossiermd/dossiermd-core/edit/main/devdocs/",
          showLastUpdateTime: true,
          // No author: it would put contributors' names on every page (STYLE.md).
          // `gh:path#definition` links point into the repository (src/remark/sourceLinks.mjs).
          remarkPlugins: [sourceLinks, verifiedStamp],
        },
        blog: false,
        theme: { customCss: "./src/css/custom.css" },
      } satisfies Preset.Options,
    ],
  ],

  themeConfig: {
    colorMode: { respectPrefersColorScheme: true },
    navbar: {
      title: "DossierMD Docs",
      logo: { alt: "DossierMD", src: "img/logo.svg" },
      items: [
        { to: "/tutorials", label: "Tutorials", position: "left" },
        { to: "/how-to", label: "How-to guides", position: "left" },
        { to: "/reference", label: "Reference", position: "left" },
        { to: "/explanation", label: "Explanation", position: "left" },
        { to: "/adr", label: "Decisions", position: "left" },
        { to: "/reference/api/dossiermd-api", label: "API", position: "left" },
        { to: "/playground", label: "Playground", position: "left" },
        {
          to: "/how-to/self-hosting/generate-configuration",
          label: "Quick start",
          position: "right",
          className: "navbar-pill",
        },
        {
          href: "https://github.com/Dossiermd/dossiermd-core",
          label: "GitHub",
          position: "right",
          className: "navbar-pill navbar-github",
        },
      ],
    },
    footer: {
      style: "dark",
      links: [
        {
          title: "Self-host",
          items: [
            { label: "Quick-start builder", to: "/how-to/self-hosting/generate-configuration" },
            { label: "Run DossierMD locally", to: "/tutorials/run-locally" },
            { label: "Install on a server", to: "/how-to/self-hosting/install-on-a-server" },
            { label: "Back up and restore", to: "/how-to/self-hosting/back-up-and-restore" },
            { label: "Configuration reference", to: "/reference/configuration" },
          ],
        },
        {
          title: "Security and privacy",
          items: [
            { label: "Encryption model", to: "/explanation/security/encryption-model" },
            { label: "Data tiers", to: "/explanation/security/data-tiers" },
            { label: "Threat model and limits", to: "/explanation/security/threat-model" },
          ],
        },
        {
          title: "Contribute",
          items: [
            { label: "Your first contribution", to: "/tutorials/first-contribution" },
            { label: "Architecture overview", to: "/explanation/architecture/overview" },
            { label: "Architecture decisions", to: "/adr" },
            { label: "Source on GitHub", href: "https://github.com/Dossiermd/dossiermd-core" },
          ],
        },
        {
          title: "Licence",
          items: [
            {
              label: "PolyForm Shield 1.0.0",
              href: "https://github.com/Dossiermd/dossiermd-core/blob/main/LICENSE",
            },
            {
              label: "Notices",
              href: "https://github.com/Dossiermd/dossiermd-core/blob/main/NOTICE",
            },
            { label: "Third-party licences", href: "pathname:///THIRD-PARTY-LICENSES.txt" },
          ],
        },
      ],
      copyright: `© ${new Date().getFullYear()} DossierMD`,
    },
    // Diagrams are drawn in the brand palette by src/theme/Mermaid, which also replaces these
    // stock themes; they remain as the fallback the theme-mermaid plugin expects.
    mermaid: {
      theme: { light: "neutral", dark: "dark" },
      options: { fontFamily: "\"Hanken Grotesk\", system-ui, sans-serif" },
    },
    // Code samples on the API reference pages, in this order (curl first).
    languageTabs: [
      { language: "curl" },
      { language: "python", variant: "Requests" },
      { language: "javascript", variant: "Fetch" },
    ],
    prism: {
      theme: codeTheme,
      darkTheme: codeTheme,
      additionalLanguages: ["bash", "python", "kotlin", "swift", "toml", "docker", "ini", "diff"],
    },
  } satisfies Preset.ThemeConfig,
};

export default config;

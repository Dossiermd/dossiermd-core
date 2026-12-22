import { describe, expect, it } from "vitest";
import {
  AI_ASSISTANTS_TITLE,
  SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE,
  AI_ASSISTANTS_UNAVAILABLE,
  BRIDGE_PATH,
  claudeCodeCommand,
  claudeDesktopConfig,
  CONSENT_EXPIRED,
  consentDestinationLine,
  consentExistingLine,
  consentWarning,
  CREATE_TOKEN_FAMILY_UNAVAILABLE,
  disconnectDescription,
  disconnectLabel,
  isAllowedRedirect,
  grantHostLine,
  grantLabel,
  scopeLabel,
  signedInLabel,
} from "./aiAssistants";
import type { Schemas } from "./schema";

function grant(over: Partial<Schemas["McpGrantOut"]>): Schemas["McpGrantOut"] {
  return {
    id: "g1", family_id: "f1", family_name: "Rivera family", name: "Laptop", client_name: null,
    redirect_host: null, scope: "read", kind: "connector", created_at: "2026-11-01T10:00:00Z",
    last_used_at: null, expires_at: "2027-01-30T10:00:00Z", ...over,
  };
}

// Copy vectors: Android and iOS pin the same literals.
describe("AI assistants copy", () => {
  it("names the page", () => {
    expect(AI_ASSISTANTS_TITLE).toBe("AI assistants");
  });

  it("says sign out everywhere leaves assistants connected", () => {
    expect(SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE).toBe(
      "AI assistants stay connected. Disconnect them on the AI assistants page.",
    );
  });

  it("warns what a read grant shares and where it goes", () => {
    expect(consentWarning("Claude", "Rivera family", "claude.ai", false)).toBe(
      "Claude will be able to read the health records of the people in Rivera family. Your data will be sent to claude.ai.",
    );
  });

  it("warns that a write grant can also add entries", () => {
    expect(consentWarning("ChatGPT", "Rivera family", "chatgpt.com", true)).toBe(
      "ChatGPT will be able to read and add entries to the health records of the people in Rivera family. Your data will be sent to chatgpt.com.",
    );
  });

  it("says plainly that an expired sign-in request starts again from the assistant", () => {
    expect(CONSENT_EXPIRED).toBe("This sign-in request has expired. Start again from your assistant.");
  });

  // The consent page leads with where the data goes.
  it("states the destination on its own line", () => {
    expect(consentDestinationLine("evil.example")).toBe("Your data will go to evil.example");
  });

  // several Disconnect buttons can be told apart.
  it("names each Disconnect button after its grant", () => {
    expect(disconnectLabel("Laptop", null)).toBe("Disconnect Laptop");
    expect(disconnectLabel("Claude (claude.ai)", "3 Nov 2026, 9:00")).toBe(
      "Disconnect Claude (claude.ai), signed in 3 Nov 2026, 9:00",
    );
  });

  // two sign-ins of one assistant have the same name; the sign-in time tells them apart.
  it("says when a hosted connection signed in", () => {
    expect(signedInLabel("3 Nov 2026, 9:00")).toBe("Signed in 3 Nov 2026, 9:00");
    expect(disconnectDescription("3 Nov 2026, 9:00")).toBe(
      "Signed in 3 Nov 2026, 9:00. It stops working at once. To use it again, connect it again.",
    );
    expect(disconnectDescription(null)).toBe("It stops working at once. To use it again, connect it again.");
  });

  it("says that allowing adds to the connections already made", () => {
    expect(consentExistingLine("claude.ai", "Rivera family", 1)).toBe(
      "You already have 1 connection to claude.ai for Rivera family. Allowing this adds another, with its own access. You can disconnect an earlier one on the AI assistants page.",
    );
    expect(consentExistingLine("claude.ai", "Rivera family", 2)).toContain("2 connections to claude.ai");
  });

  // the server's `available` covers ANY family; a mint 404 is about the active one.
  it("says which families the availability copy is about", () => {
    expect(AI_ASSISTANTS_UNAVAILABLE).toBe("AI assistants aren't available for any of your families.");
    expect(CREATE_TOKEN_FAMILY_UNAVAILABLE).toBe("AI assistants aren't available for this family.");
  });

  it("labels the two scopes", () => {
    expect(scopeLabel("read")).toBe("Read only");
    expect(scopeLabel("write")).toBe("Read and add entries");
  });
});

describe("grantLabel / grantHostLine", () => {
  it("a token shows its name and no host", () => {
    const g = grant({ name: "Claude Code on my laptop" });
    expect(grantLabel(g)).toBe("Claude Code on my laptop");
    expect(grantHostLine(g)).toBeNull();
  });

  it("a hosted grant whose name already carries its host does not repeat it", () => {
    const g = grant({ kind: "oauth", name: "Claude (claude.ai)", client_name: "Claude", redirect_host: "claude.ai" });
    expect(grantLabel(g)).toBe("Claude (claude.ai)");
    expect(grantHostLine(g)).toBeNull();
  });

  it("an older hosted grant with the bare client name says where data goes", () => {
    const g = grant({ kind: "oauth", name: "Claude", client_name: "Claude", redirect_host: "claude.ai" });
    expect(grantLabel(g)).toBe("Claude");
    expect(grantHostLine(g)).toBe("Data goes to claude.ai");
  });

  it("a different host in the name still says where data goes", () => {
    const g = grant({ kind: "oauth", name: "Claude (evil.example)", redirect_host: "claude.ai" });
    expect(grantHostLine(g)).toBe("Data goes to claude.ai");
  });
});

// a consent answer may only leave for https, or http on loopback.
describe("isAllowedRedirect", () => {
  it.each([
    "https://claude.ai/api/mcp/auth_callback?code=c&state=s",
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "http://127.0.0.1:33418/callback",
    "http://[::1]:8080/cb",
    "http://localhost:6274/oauth/callback",
  ])("allows %s", (url) => {
    expect(isAllowedRedirect(url)).toBe(true);
  });

  it.each([
    "javascript:alert(document.cookie)",
    "data:text/html,<script>alert(1)</script>",
    "http://evil.example/cb",
    "http://127.0.0.1.evil.example/cb",
    "ftp://claude.ai/cb",
    "/settings",
    "//evil.example/cb",
    "",
    "not a url",
  ])("refuses %s", (url) => {
    expect(isAllowedRedirect(url)).toBe(false);
  });
});

describe("local client setup", () => {
  const url = "https://health.example.org/api/v1/mcp";
  const token = "dmc_abc123";

  it("builds the Claude Code command with both values single-quoted", () => {
    expect(claudeCodeCommand(url, token)).toBe(
      "claude mcp add --transport http dossiermd 'https://health.example.org/api/v1/mcp' --header 'Authorization: Bearer dmc_abc123'",
    );
  });

  it("keeps shell syntax in the endpoint inert inside the quotes", () => {
    expect(claudeCodeCommand("https://health.example.org/$(id)", token)).toBe(
      "claude mcp add --transport http dossiermd 'https://health.example.org/$(id)' --header 'Authorization: Bearer dmc_abc123'",
    );
  });

  it("quotes a ' in the endpoint so the shell reads it as text", () => {
    expect(claudeCodeCommand("https://h.example.org/a'b", token)).toBe(
      "claude mcp add --transport http dossiermd 'https://h.example.org/a'\\''b' --header 'Authorization: Bearer dmc_abc123'",
    );
  });

  // The same refusals in Android AiAssistantsTest.kt and iOS AiAssistantsTests.swift.
  it.each([
    ["http://health.example.org/api/v1/mcp", token],
    ["https://health.example.org/api v1", token],
    ["https://health.example.org/`id`", token],
    ["javascript:alert(1)", token],
    [url, "dmc_$(id)"],
    [url, 'dmc_a"b'],
    [url, "dmc a"],
    [url, ""],
  ])("shows no command for %s with token %s", (endpoint, tok) => {
    expect(claudeCodeCommand(endpoint, tok)).toBeNull();
  });

  it("builds the Claude Desktop bridge config", () => {
    const text = claudeDesktopConfig(url, token);
    expect(text).toBe(
      '{"mcpServers":{"dossiermd":{"command":"python3","args":["/path/to/dossiermd_mcp_bridge.py"],"env":{"DOSSIERMD_MCP_URL":"https://health.example.org/api/v1/mcp","DOSSIERMD_MCP_TOKEN":"dmc_abc123"}}}}',
    );
    expect(JSON.parse(text).mcpServers.dossiermd.args).toEqual([BRIDGE_PATH]);
  });
});

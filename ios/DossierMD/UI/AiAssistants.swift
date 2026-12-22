import Foundation

// AI assistants (patient MCP connector).
// TWIN: web/src/lib/aiAssistants.ts ↔ Android ui/AiAssistants.kt. Copy byte-identical on all three;
// vectors pinned by web aiAssistants.test.ts ↔ AiAssistantsTest.kt ↔ AiAssistantsTests.swift.
// The consent-page copy (CONSENT_*, consentTitle, consentDestinationLine, isAllowedRedirect) is
// web-only: consent always runs in a browser, so the natives have no consent screen.
// Foundation-only on purpose, so the vectors can run outside Xcode.

let AI_ASSISTANTS_TITLE = "AI assistants"
// "Sign out everywhere" ends sessions only; assistant connections survive it.
let SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE =
    "AI assistants stay connected. Disconnect them on the AI assistants page."
let AI_ASSISTANTS_INTRO =
    "Let an AI assistant such as Claude or ChatGPT read your family's health records. If you allow it, it can also add readings, doses and calendar entries. It shows you each entry first and adds nothing until you confirm."
let AI_ASSISTANTS_LIMITS =
    "Private items are never shared. Cycle, journal, genetics and insurance aren't included in this version."
// The server's `available` is true when ANY of the login's families may connect.
let AI_ASSISTANTS_UNAVAILABLE = "AI assistants aren't available for any of your families."
// A mint targets the active family; its 404 means that family can't connect right now.
let CREATE_TOKEN_FAMILY_UNAVAILABLE = "AI assistants aren't available for this family."
let AI_ASSISTANTS_LOAD_ERROR = "Couldn't load your AI assistants."

let OPEN_AI_ASSISTANTS = "Open AI assistants"
let HOW_TO_CONNECT_HEADING = "How to connect"
let HELP_LINK_LABEL = "Help: connecting an AI assistant"
let ENDPOINT_LABEL = "Connection address"
let CONNECT_HOSTED_HEADING = "Claude or ChatGPT"
let CONNECT_HOSTED_STEPS =
    "Add a custom connector in Claude or ChatGPT and paste the connection address. You'll sign in to DossierMD and choose what the assistant may do."
let CONNECT_LOCAL_HEADING = "Claude Code or Claude Desktop"
let CONNECT_LOCAL_STEPS = "Create a token below, then copy the setup it shows."

let CONNECTIONS_HEADING = "Connected assistants"
let NO_CONNECTIONS = "No AI assistants are connected."
let NEVER_USED = "Never used"
/// `formatted` is the instant already rendered in the account's date/time format.
func lastUsedLabel(_ formatted: String?) -> String {
    guard let formatted, !formatted.isEmpty else { return NEVER_USED }
    return "Last used \(formatted)"
}
func expiresLabel(_ formatted: String) -> String { "Expires \(formatted)" }
let TOKEN_KIND_LABEL = "Token"
/// A hosted connection is one sign-in; its time tells several of one assistant apart.
func signedInLabel(_ formatted: String) -> String { "Signed in \(formatted)" }

let CREATE_TOKEN = "Create a token"
let CREATE_TOKEN_DESCRIPTION =
    "A token lets Claude Code or Claude Desktop on your computer connect to this family's records."
let TOKEN_NAME_LABEL = "Name"
let TOKEN_NAME_HINT = "What will use this token, for example “Claude Code on my laptop”."
let ACCESS_LABEL = "Access"
let ACCESS_READ_HINT = "Can read health records. Recommended."
let ACCESS_WRITE_HINT = "Can also add readings, doses and calendar entries, after you confirm each one."
let VIEWER_READ_ONLY_NOTE = "You can only view this family's records, so the assistant can only read."
let EXPIRY_LABEL = "Expires"
/// (wire value, label); the default is "90d".
let EXPIRY_OPTIONS: [(String, String)] = [
    ("30d", "After 30 days"),
    ("90d", "After 90 days (recommended)"),
    ("365d", "After a year"),
]
let CREATE_TOKEN_SUBMIT = "Create token"
let CREATE_TOKEN_FAILED = "Couldn't create the token. Try again."

let TOKEN_ONCE_TITLE = "Your new token"
let TOKEN_ONCE_NOTE = "Copy it now. It is shown only once. Treat it like a password."
let TOKEN_LABEL = "Token"
let CLAUDE_CODE_LABEL = "Claude Code command"
let CLAUDE_DESKTOP_LABEL = "Claude Desktop config"
let BRIDGE_PATH = "/path/to/dossiermd_mcp_bridge.py"
let BRIDGE_PATH_NOTE = "Replace \(BRIDGE_PATH) with where you saved the bridge script."
let TOKEN_DONE = "Done, I've saved it"

let DISCONNECT = "Disconnect"
let DISCONNECT_DESCRIPTION = "It stops working at once. To use it again, connect it again."
let DISCONNECTED = "Disconnected"
let DISCONNECT_FAILED = "Couldn't disconnect. Try again."
/// The accessible name of a row's Disconnect button, so several rows can be told apart.
/// `signedIn` is a hosted connection's formatted sign-in time, nil for a token.
func disconnectLabel(_ name: String, _ signedIn: String?) -> String {
    guard let signedIn else { return "\(DISCONNECT) \(name)" }
    return "\(DISCONNECT) \(name), signed in \(signedIn)"
}
func disconnectDescription(_ signedIn: String?) -> String {
    guard let signedIn else { return DISCONNECT_DESCRIPTION }
    return "\(signedInLabel(signedIn)). \(DISCONNECT_DESCRIPTION)"
}
func disconnectTitle(_ name: String) -> String { "Disconnect “\(name)”?" }

func scopeLabel(_ scope: String) -> String { scope == "write" ? "Read and add entries" : "Read only" }

/// Binding copy (plan Global Constraints): byte-identical on every client.
func consentWarning(_ client: String, _ family: String, _ host: String, _ write: Bool) -> String {
    let writeClause = write ? " and add entries to" : ""
    return "\(client) will be able to read\(writeClause) the health records of the people in \(family). Your data will be sent to \(host)."
}

/// A grant's title: the name frozen at consent (hosted) or chosen at mint (token).
func grantLabel(_ grant: McpGrantOut) -> String { grant.name }

/// Where a hosted grant's data goes. nil for a token, or when the name already ends with the
/// host (new grants are named "Claude (claude.ai)"); older grants carry the bare client name.
func grantHostLine(_ grant: McpGrantOut) -> String? {
    guard grant.kind == "oauth", let host = grant.redirect_host, !host.isEmpty,
          !grant.name.hasSuffix("(\(host))") else { return nil }
    return "Data goes to \(host)"
}

private let unreservedChars = Set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-".unicodeScalars)
/// An endpoint the command will name: `https://` and only RFC 3986 URL characters.
private let endpointChars = unreservedChars.union(":/?#[]@!$&'()*+,;=%".unicodeScalars)

/// POSIX shell single quoting: nothing inside is expanded.
private func shellQuote(_ s: String) -> String {
    "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'"
}

/// Claude Code connects to the endpoint directly with a static header. The person pastes this
/// into a shell, so both values come from the server only after a check, and are single-quoted:
/// nil (no command shown) when the endpoint is not a plain https URL or the token has any
/// character outside its alphabet (the server mints URL-safe base64 after a prefix).
/// TWIN: web lib/aiAssistants.ts, Android ui/AiAssistants.kt.
func claudeCodeCommand(_ endpointUrl: String, _ token: String) -> String? {
    guard endpointUrl.hasPrefix("https://"), endpointUrl.unicodeScalars.count > "https://".count,
          endpointUrl.unicodeScalars.allSatisfy(endpointChars.contains),
          !token.isEmpty, token.unicodeScalars.allSatisfy(unreservedChars.contains) else { return nil }
    return "claude mcp add --transport http dossiermd \(shellQuote(endpointUrl)) --header \(shellQuote("Authorization: Bearer \(token)"))"
}

/// Claude Desktop runs stdio servers only, so it starts the bridge (integrations/mcp). Compact
/// JSON in the web's key order, string-escaped as JavaScript's JSON.stringify does
/// (JSONSerialization would escape "/" and reorder keys).
func claudeDesktopConfig(_ endpointUrl: String, _ token: String) -> String {
    "{\"mcpServers\":{\"dossiermd\":{\"command\":\"python3\",\"args\":[\(mcpJSONString(BRIDGE_PATH))]," +
        "\"env\":{\"DOSSIERMD_MCP_URL\":\(mcpJSONString(endpointUrl)),\"DOSSIERMD_MCP_TOKEN\":\(mcpJSONString(token))}}}}"
}

private func mcpJSONString(_ value: String) -> String {
    var out = "\""
    for scalar in value.unicodeScalars {
        switch scalar {
        case "\"": out += "\\\""
        case "\\": out += "\\\\"
        case "\u{08}": out += "\\b"
        case "\u{0C}": out += "\\f"
        case "\n": out += "\\n"
        case "\r": out += "\\r"
        case "\t": out += "\\t"
        default:
            if scalar.value < 0x20 { out += String(format: "\\u%04x", scalar.value) }
            else { out.unicodeScalars.append(scalar) }
        }
    }
    return out + "\""
}

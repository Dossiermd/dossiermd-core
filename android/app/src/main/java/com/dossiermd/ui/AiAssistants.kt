package com.dossiermd.ui

import com.dossiermd.data.McpGrantOut

// AI assistants (patient MCP connector).
// TWIN: web/src/lib/aiAssistants.ts ↔ iOS UI/AiAssistants.swift. Copy byte-identical on all three;
// vectors pinned by web aiAssistants.test.ts ↔ AiAssistantsTest.kt ↔ AiAssistantsTests.swift.
// The consent-page copy (CONSENT_*, consentTitle, consentDestinationLine, isAllowedRedirect) is
// web-only: consent always runs in a browser, so the natives have no consent screen.

const val AI_ASSISTANTS_TITLE = "AI assistants"
// "Sign out everywhere" ends sessions only; assistant connections survive it.
const val SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE =
    "AI assistants stay connected. Disconnect them on the AI assistants page."
const val AI_ASSISTANTS_INTRO =
    "Let an AI assistant such as Claude or ChatGPT read your family's health records. If you allow it, it can also add readings, doses and calendar entries. It shows you each entry first and adds nothing until you confirm."
const val AI_ASSISTANTS_LIMITS =
    "Private items are never shared. Cycle, journal, genetics and insurance aren't included in this version."
// The server's `available` is true when ANY of the login's families may connect.
const val AI_ASSISTANTS_UNAVAILABLE = "AI assistants aren't available for any of your families."
// A mint targets the active family; its 404 means that family can't connect right now.
const val CREATE_TOKEN_FAMILY_UNAVAILABLE = "AI assistants aren't available for this family."
const val AI_ASSISTANTS_LOAD_ERROR = "Couldn't load your AI assistants."

const val OPEN_AI_ASSISTANTS = "Open AI assistants"
const val HOW_TO_CONNECT_HEADING = "How to connect"
const val HELP_LINK_LABEL = "Help: connecting an AI assistant"
const val ENDPOINT_LABEL = "Connection address"
const val CONNECT_HOSTED_HEADING = "Claude or ChatGPT"
const val CONNECT_HOSTED_STEPS =
    "Add a custom connector in Claude or ChatGPT and paste the connection address. You'll sign in to DossierMD and choose what the assistant may do."
const val CONNECT_LOCAL_HEADING = "Claude Code or Claude Desktop"
const val CONNECT_LOCAL_STEPS = "Create a token below, then copy the setup it shows."

const val CONNECTIONS_HEADING = "Connected assistants"
const val NO_CONNECTIONS = "No AI assistants are connected."
const val NEVER_USED = "Never used"
/** [formatted] is the instant already rendered in the account's date/time format. */
fun lastUsedLabel(formatted: String?): String = if (!formatted.isNullOrEmpty()) "Last used $formatted" else NEVER_USED
fun expiresLabel(formatted: String): String = "Expires $formatted"
const val TOKEN_KIND_LABEL = "Token"
/** A hosted connection is one sign-in; its time tells several of one assistant apart. */
fun signedInLabel(formatted: String): String = "Signed in $formatted"

const val CREATE_TOKEN = "Create a token"
const val CREATE_TOKEN_DESCRIPTION =
    "A token lets Claude Code or Claude Desktop on your computer connect to this family's records."
const val TOKEN_NAME_LABEL = "Name"
const val TOKEN_NAME_HINT = "What will use this token, for example “Claude Code on my laptop”."
const val ACCESS_LABEL = "Access"
const val ACCESS_READ_HINT = "Can read health records. Recommended."
const val ACCESS_WRITE_HINT = "Can also add readings, doses and calendar entries, after you confirm each one."
const val VIEWER_READ_ONLY_NOTE = "You can only view this family's records, so the assistant can only read."
const val EXPIRY_LABEL = "Expires"
/** (wire value, label); the default is "90d". */
val EXPIRY_OPTIONS: List<Pair<String, String>> = listOf(
    "30d" to "After 30 days",
    "90d" to "After 90 days (recommended)",
    "365d" to "After a year",
)
const val CREATE_TOKEN_SUBMIT = "Create token"
const val CREATE_TOKEN_FAILED = "Couldn't create the token. Try again."

const val TOKEN_ONCE_TITLE = "Your new token"
const val TOKEN_ONCE_NOTE = "Copy it now. It is shown only once. Treat it like a password."
const val TOKEN_LABEL = "Token"
const val CLAUDE_CODE_LABEL = "Claude Code command"
const val CLAUDE_DESKTOP_LABEL = "Claude Desktop config"
const val BRIDGE_PATH = "/path/to/dossiermd_mcp_bridge.py"
const val BRIDGE_PATH_NOTE = "Replace $BRIDGE_PATH with where you saved the bridge script."
const val TOKEN_DONE = "Done, I've saved it"

const val DISCONNECT = "Disconnect"
const val DISCONNECT_DESCRIPTION = "It stops working at once. To use it again, connect it again."
const val DISCONNECTED = "Disconnected"
const val DISCONNECT_FAILED = "Couldn't disconnect. Try again."
/** The accessible name of a row's Disconnect button, so several rows can be told apart.
 *  [signedIn] is a hosted connection's formatted sign-in time, null for a token. */
fun disconnectLabel(name: String, signedIn: String?): String =
    if (signedIn != null) "$DISCONNECT $name, signed in $signedIn" else "$DISCONNECT $name"
fun disconnectDescription(signedIn: String?): String =
    if (signedIn != null) "${signedInLabel(signedIn)}. $DISCONNECT_DESCRIPTION" else DISCONNECT_DESCRIPTION
fun disconnectTitle(name: String): String = "Disconnect “$name”?"

fun scopeLabel(scope: String): String = if (scope == "write") "Read and add entries" else "Read only"

/** Binding copy (plan Global Constraints): byte-identical on every client. */
fun consentWarning(client: String, family: String, host: String, write: Boolean): String {
    val writeClause = if (write) " and add entries to" else ""
    return "$client will be able to read$writeClause the health records of the people in $family. Your data will be sent to $host."
}

/** A grant's title: the name frozen at consent (hosted) or chosen at mint (token). */
fun grantLabel(grant: McpGrantOut): String = grant.name

/** Where a hosted grant's data goes. Null for a token, or when the name already ends with the
 *  host (new grants are named "Claude (claude.ai)"); older grants carry the bare client name. */
fun grantHostLine(grant: McpGrantOut): String? {
    val host = if (grant.kind == "oauth") grant.redirect_host else null
    if (host.isNullOrEmpty() || grant.name.endsWith("($host)")) return null
    return "Data goes to $host"
}

/** An endpoint the command will name: `https://` and only RFC 3986 URL characters. */
private val SAFE_ENDPOINT = Regex("^https://[A-Za-z0-9._~:/?#\\[\\]@!$&'()*+,;=%-]+$")
/** A token the command will carry: the server mints URL-safe base64 after a prefix. */
private val SAFE_TOKEN = Regex("^[A-Za-z0-9._~-]+$")

/** POSIX shell single quoting: nothing inside is expanded. */
private fun shellQuote(s: String) = "'" + s.replace("'", "'\\''") + "'"

/**
 * Claude Code connects to the endpoint directly with a static header. The person pastes this
 * into a shell, so both values come from the server only after a check, and are single-quoted:
 * null (no command shown) when the endpoint is not a plain https URL or the token has any
 * character outside its alphabet. TWIN: web lib/aiAssistants.ts, iOS UI/AiAssistants.swift.
 */
fun claudeCodeCommand(endpointUrl: String, token: String): String? {
    if (!SAFE_ENDPOINT.matches(endpointUrl) || !SAFE_TOKEN.matches(token)) return null
    return "claude mcp add --transport http dossiermd ${shellQuote(endpointUrl)} " +
        "--header ${shellQuote("Authorization: Bearer $token")}"
}

/** Claude Desktop runs stdio servers only, so it starts the bridge (integrations/mcp). Compact
 *  JSON in the web's key order, string-escaped as JavaScript's JSON.stringify does. */
fun claudeDesktopConfig(endpointUrl: String, token: String): String =
    "{\"mcpServers\":{\"dossiermd\":{\"command\":\"python3\",\"args\":[${jsonString(BRIDGE_PATH)}]," +
        "\"env\":{\"DOSSIERMD_MCP_URL\":${jsonString(endpointUrl)},\"DOSSIERMD_MCP_TOKEN\":${jsonString(token)}}}}}"

private fun jsonString(value: String): String = buildString {
    append('"')
    for (c in value) when (c) {
        '"' -> append("\\\"")
        '\\' -> append("\\\\")
        '\b' -> append("\\b")
        '\u000C' -> append("\\f")
        '\n' -> append("\\n")
        '\r' -> append("\\r")
        '\t' -> append("\\t")
        else -> if (c.code < 0x20) append("\\u%04x".format(c.code)) else append(c)
    }
    append('"')
}

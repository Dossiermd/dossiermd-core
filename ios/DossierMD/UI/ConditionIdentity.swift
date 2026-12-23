import Foundation

// When two condition records are "the same condition" for one person. The server is the authority
// (409 `condition_exists`); this copy only lets the picker mark "Already added" before it has to
// refuse. TWIN: web lib/conditionIdentity.ts <-> Android ui/ConditionIdentity.kt <-> backend
// app/services/condition_identity.py; pinned on shared vectors by ConditionIdentityTests.swift.
//
// Identity is the catalogue code when BOTH records carry one in the same system, else the
// normalised name (lowercased, trimmed, whitespace collapsed).

struct ConditionKey: Hashable {
    let name: String
    let codeSystem: String?
    let code: String?
}

/// Shown on a picker row for a condition the person already has. Byte-identical on every client.
let ALREADY_ADDED_LABEL = "Already added"
let CONDITION_EXISTS_CODE = "condition_exists"
/// The server's own refusal sentence, so a lost-race 409 reads the same as the proactive notice.
let CONDITION_EXISTS_MESSAGE = "That condition is already on this person's record."

func normaliseConditionName(_ name: String) -> String {
    // Swift Characters compare by canonical equivalence already; NFC makes the lowercased
    // string itself match the other clients' and the server's.
    name.precomposedStringWithCanonicalMapping
        .split(whereSeparator: { $0.isWhitespace || $0 == "\u{0085}" }).joined(separator: " ").lowercased()
}

func conditionKey(_ title: String, codeSystem: String?, code: String?) -> ConditionKey {
    let coded = !(codeSystem ?? "").isEmpty && !(code ?? "").trimmed.isEmpty
    return ConditionKey(
        name: normaliseConditionName(title),
        codeSystem: coded ? codeSystem!.trimmed.lowercased() : nil,
        code: coded ? code!.trimmed.lowercased() : nil
    )
}

func sameCondition(_ a: ConditionKey, _ b: ConditionKey) -> Bool {
    if let ac = a.code, let bc = b.code, a.codeSystem == b.codeSystem { return ac == bc }
    return !a.name.isEmpty && a.name == b.name
}

/// Groups ONE person's condition records: for each key, the index of the first key that is the same
/// condition. Records with the same code are placed together first, then uncoded ones, so a title
/// never pulls one code apart whatever the order, and two different codes in one system never share a group.
/// TWIN: web lib/conditionIdentity.ts <-> Android ui/ConditionIdentity.kt, pinned on
/// `condition_groups` in tests/fixtures/family_history_v1.json.
func conditionGroups(_ keys: [ConditionKey]) -> [Int] {
    func conflicts(_ a: ConditionKey, _ b: ConditionKey) -> Bool {
        a.code != nil && b.code != nil && a.codeSystem == b.codeSystem && a.code != b.code
    }
    var parts: [[Int]] = []
    for i in keys.indices where keys[i].code != nil {
        let same = parts.firstIndex { keys[$0[0]].codeSystem == keys[i].codeSystem && keys[$0[0]].code == keys[i].code }
        if let same { parts[same].append(i) } else { parts.append([i]) }
    }
    parts += keys.indices.filter { keys[$0].code == nil }.map { [$0] }
    var groups: [[Int]] = []
    for part in parts {
        let home = groups.firstIndex { group in
            part.contains { i in group.contains { sameCondition(keys[i], keys[$0]) } }
                && !part.contains { i in group.contains { conflicts(keys[i], keys[$0]) } }
        }
        if let home { groups[home] += part } else { groups.append(part) }
    }
    var first = Array(keys.indices)
    for group in groups { for i in group { first[i] = group.min() ?? i } }
    return first
}

/// The local calendar day as ISO, for the "ending in the future is still active" rule.
func localIsoDay(_ now: Date = Date()) -> String {
    let c = Calendar.current.dateComponents([.year, .month, .day], from: now)
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}

/// Active = no end date, or an end date still in the future. Mirrors the server's `is_active_condition`.
func isActiveCondition(_ endedOn: String?, today: String = localIsoDay()) -> Bool {
    (endedOn ?? "").isEmpty || endedOn! > today
}

/// The person's ACTIVE condition with this identity that a NEW record would duplicate. A new record
/// that is itself resolved (`newEndedOn` in the past) duplicates nothing, exactly as on the server.
/// When several match, the oldest by diagnosis date wins (undated last, ties to the later row of the
/// newest-first list): the closest the client gets to the server's oldest-created copy, which is the
/// one the hub list keeps. TWIN: web `activeConditionMatch`.
func activeConditionMatch(
    _ records: [RecordOut], title: String, codeSystem: String?, code: String?,
    newEndedOn: String? = nil, today: String = localIsoDay()
) -> RecordOut? {
    guard isActiveCondition(newEndedOn, today: today) else { return nil }
    let key = conditionKey(title, codeSystem: codeSystem, code: code)
    var oldest: RecordOut?
    for r in records {
        guard r.record_type == "condition", isActiveCondition(r.ended_on, today: today),
              sameCondition(key, conditionKey(r.title, codeSystem: r.code_system, code: r.code)) else { continue }
        if oldest == nil || (r.occurred_on ?? "9999") <= (oldest!.occurred_on ?? "9999") { oldest = r }
    }
    return oldest
}

/// Byte-identical on every client.
func conditionExistsCopy(_ personName: String) -> String {
    "\(personName) already has this condition on their record."
}

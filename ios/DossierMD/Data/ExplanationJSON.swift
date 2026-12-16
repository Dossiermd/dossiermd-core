import Foundation

// Explanation-only JSON boundary. Foundation keyed decoding collapses canonically equivalent
// keys and accepts trailing commas/coerced integer tokens. Keep original scalar keys and numbers.
struct ExplanationKey: Hashable, Comparable {
    let scalars: [UInt32]
    init(_ text: String) { scalars = text.unicodeScalars.map(\.value) }
    var text: String { String(String.UnicodeScalarView(scalars.compactMap(UnicodeScalar.init))) }
    static func < (a: Self, b: Self) -> Bool { a.scalars.lexicographicallyPrecedes(b.scalars) }
}
func explanationExact(_ a: String, _ b: String) -> Bool { a.unicodeScalars.elementsEqual(b.unicodeScalars) }

indirect enum ExplanationJSON: Hashable {
    case null, bool(Bool), number(String), string(String), array([ExplanationJSON]), object(ExplanationObject)
    var stringValue: String? { if case .string(let v) = self { return v }; return nil }
    var boolValue: Bool? { if case .bool(let v) = self { return v }; return nil }
    var numberValue: Double? { if case .number(let v) = self { return Double(v) }; return nil }
    var arrayValue: [ExplanationJSON]? { if case .array(let v) = self { return v }; return nil }
    var objectValue: ExplanationObject? { if case .object(let v) = self { return v }; return nil }
    var isNull: Bool { if case .null = self { return true }; return false }
    static func == (a: Self, b: Self) -> Bool {
        switch (a,b) {
        case (.null,.null): return true
        case (.bool(let x),.bool(let y)): return x == y
        case (.number(let x),.number(let y)), (.string(let x),.string(let y)): return explanationExact(x,y)
        case (.array(let x),.array(let y)): return x == y
        case (.object(let x),.object(let y)): return x == y
        default: return false
        }
    }
    func hash(into h: inout Hasher) {
        switch self {
        case .null: h.combine(0)
        case .bool(let v): h.combine(1); h.combine(v)
        case .number(let v): h.combine(2); h.combine(ExplanationKey(v))
        case .string(let v): h.combine(3); h.combine(ExplanationKey(v))
        case .array(let v): h.combine(4); h.combine(v)
        case .object(let v): h.combine(5); h.combine(v)
        }
    }
    func serialized() throws -> String {
        switch self {
        case .null: return "null"
        case .bool(let v): return v ? "true" : "false"
        case .number(let v): return v
        case .string(let v): return String(decoding: try JSONEncoder().encode(v), as: UTF8.self)
        case .array(let v): return "[" + (try v.map { try $0.serialized() }).joined(separator: ",") + "]"
        case .object(let v): return "{" + (try v.keys.map { key in try ExplanationJSON.string(key).serialized() + ":" + v[key]!.serialized() }).joined(separator: ",") + "}"
        }
    }
    func at(_ path: [CodingKey]) -> ExplanationJSON? {
        guard let key = path.first else { return self }
        let next: ExplanationJSON?
        if case .array(let values) = self, let i = key.intValue, values.indices.contains(i) { next = values[i] }
        else { next = objectValue?[key.stringValue] }
        return next?.at(Array(path.dropFirst()))
    }
    mutating func replace(_ path: [CodingKey], with value: ExplanationJSON) throws {
        guard let key = path.first else { self = value; return }
        if case .array(var rows) = self, let i = key.intValue, rows.indices.contains(i) {
            try rows[i].replace(Array(path.dropFirst()), with: value); self = .array(rows)
        } else if case .object(var object) = self, var child = object[key.stringValue] {
            try child.replace(Array(path.dropFirst()), with: value); object[key.stringValue] = child; self = .object(object)
        } else { throw ExplanationJSONError.invalid }
    }
}
struct ExplanationObject: Hashable, ExpressibleByDictionaryLiteral, Codable {
    private var values: [ExplanationKey: ExplanationJSON] = [:]
    init(dictionaryLiteral elements: (String, ExplanationJSON)...) { for (key,value) in elements { self[key] = value } }
    init() {}
    subscript(_ key: String) -> ExplanationJSON? {
        get { values[ExplanationKey(key)] }
        set { values[ExplanationKey(key)] = newValue }
    }
    var count: Int { values.count }
    var keys: [String] { values.keys.sorted().map(\.text) }
    init(from decoder: Decoder) throws {
        guard let root = decoder.userInfo[.explanationJSON] as? ExplanationJSON, let object = root.at(decoder.codingPath)?.objectValue else { throw ExplanationJSONError.boundaryRequired }
        self = object
    }
    func encode(to encoder: Encoder) throws {
        guard let collector = encoder.userInfo[.explanationJSON] as? ExplanationJSONReplacements else { throw ExplanationJSONError.boundaryRequired }
        collector.values.append((encoder.codingPath, .object(self)))
        var c = encoder.singleValueContainer(); try c.encodeNil()
    }
}
private extension CodingUserInfoKey { static let explanationJSON = CodingUserInfoKey(rawValue: "dossiermd.explanation.json")! }
private final class ExplanationJSONReplacements { var values: [([CodingKey], ExplanationJSON)] = [] }
enum ExplanationJSONError: Error { case invalid, boundaryRequired }

/// Strict complete JSON, with scalar-exact keys and last duplicate-key semantics (JSON.parse/Python).
func strictExplanationJSON(_ text: String) throws -> ExplanationJSON {
    var parser = ExplanationJSONParser(bytes: Array(text.utf8))
    let value = try parser.value(depth: 0); parser.space()
    guard parser.index == parser.bytes.count else { throw ExplanationJSONError.invalid }
    return value
}
private struct ExplanationJSONParser {
    let bytes: [UInt8]; var index = 0
    mutating func space() { while index < bytes.count && [9,10,13,32].contains(bytes[index]) { index += 1 } }
    mutating func consume(_ byte: UInt8) -> Bool { space(); if index < bytes.count && bytes[index] == byte { index += 1; return true }; return false }
    mutating func string() throws -> String {
        space(); let start = index
        guard index < bytes.count, bytes[index] == 34 else { throw ExplanationJSONError.invalid }; index += 1
        var escaped = false
        while index < bytes.count {
            let c = bytes[index]; index += 1
            if c == 34 && !escaped { return try JSONDecoder().decode(String.self, from: Data(bytes[start..<index])) }
            if c == 92 && !escaped { escaped = true } else { escaped = false }
        }
        throw ExplanationJSONError.invalid
    }
    mutating func value(depth: Int) throws -> ExplanationJSON {
        space()
        guard index < bytes.count else { throw ExplanationJSONError.invalid }
        if bytes[index] == 34 { return .string(try string()) }
        if consume(123) {
            var object = ExplanationObject(); if consume(125) { return .object(object) }
            while true {
                let key = try string(); guard consume(58) else { throw ExplanationJSONError.invalid }
                object[key] = try value(depth: depth + 1)
                if consume(125) { return .object(object) }; guard consume(44) else { throw ExplanationJSONError.invalid }
            }
        }
        if consume(91) {
            var values: [ExplanationJSON] = []; if consume(93) { return .array(values) }
            while true {
                values.append(try value(depth: depth + 1))
                if consume(93) { return .array(values) }; guard consume(44) else { throw ExplanationJSONError.invalid }
            }
        }
        for (token,value): (String,ExplanationJSON) in [("null",.null),("true",.bool(true)),("false",.bool(false))] {
            let raw = Array(token.utf8)
            if bytes[index...].starts(with: raw) { index += raw.count; return value }
        }
        let start = index
        while index < bytes.count && ![9,10,13,32,44,93,125].contains(bytes[index]) { index += 1 }
        let token = String(decoding: bytes[start..<index], as: UTF8.self)
        guard token.range(of: #"^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?$"#, options: .regularExpression) != nil,
              let number = Double(token), number.isFinite else { throw ExplanationJSONError.invalid }
        return .number(token)
    }
}

// Regular DTO decoding handles fixed schema fields. Only arbitrary canonical JSON is taken
// from the lossless parse via codingPath; encode restores it before writing the encrypted wire JSON.
enum ExplanationJSONCodec {
    static func decode<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        guard let text = String(data: data, encoding: .utf8) else { throw ExplanationJSONError.invalid }
        let root = try strictExplanationJSON(text)
        let decoder = JSONDecoder(); decoder.userInfo[.explanationJSON] = root
        return try decoder.decode(type, from: Data(root.serialized().utf8))
    }
    static func encode<T: Encodable>(_ value: T) throws -> Data {
        let collector = ExplanationJSONReplacements(); let encoder = JSONEncoder(); encoder.userInfo[.explanationJSON] = collector
        let skeleton = try encoder.encode(value)
        var root = try strictExplanationJSON(String(decoding: skeleton, as: UTF8.self))
        for (path,value) in collector.values {
            do { try root.replace(path, with: value) }
            catch {
                // Fail closed with a coding path, never source content, if a platform encoder
                // produces a skeleton that does not match its collected canonical path.
                throw EncodingError.invalidValue("canonical JSON placeholder", .init(
                    codingPath: path, debugDescription: "Canonical JSON placeholder is absent from the encoded skeleton", underlyingError: error))
            }
        }
        return Data(try root.serialized().utf8)
    }
    static func indices(_ decoder: Decoder) throws -> [Int] {
        guard let root = decoder.userInfo[.explanationJSON] as? ExplanationJSON,
              let object = root.at(decoder.codingPath)?.objectValue else { throw ExplanationJSONError.boundaryRequired }
        guard let raw = object["saved_question_indices"] else { return [] }
        guard case .array(let values) = raw else { throw ExplanationJSONError.invalid }
        return try values.map { value in
            guard case .number(let token) = value, token.range(of: #"^(0|[1-9][0-9]*)$"#, options: .regularExpression) != nil, let index = Int(token) else { throw ExplanationJSONError.invalid }
            return index
        }
    }
}

@propertyWrapper struct ExplanationDefaultFalse: Codable, Hashable {
    var wrappedValue = false
    init(wrappedValue: Bool = false) { self.wrappedValue = wrappedValue }
    init(from decoder: Decoder) throws { wrappedValue = try decoder.singleValueContainer().decode(Bool.self) }
    func encode(to encoder: Encoder) throws { var c = encoder.singleValueContainer(); try c.encode(wrappedValue) }
}
extension KeyedDecodingContainer {
    func decode(_ type: ExplanationDefaultFalse.Type, forKey key: Key) throws -> ExplanationDefaultFalse {
        contains(key) ? try superDecoder(forKey: key).singleValueContainer().decode(type) : ExplanationDefaultFalse()
    }
}

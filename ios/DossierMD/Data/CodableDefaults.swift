import Foundation

// Codable helpers giving Swift the Gson semantics the Android DTOs rely on:
// a missing/null JSON field decodes to the Kotlin default instead of throwing.
// Usage (see ios/PORTING.md "DTOs"): `@DefaultFalse var read: Bool`.

protocol CodableDefaultSource {
    associatedtype Value: Codable & Hashable
    static var defaultValue: Value { get }
}

@propertyWrapper
struct CodableDefault<Source: CodableDefaultSource>: Codable, Hashable {
    var wrappedValue: Source.Value

    init(wrappedValue: Source.Value) { self.wrappedValue = wrappedValue }

    init(from decoder: Decoder) throws {
        let container = try? decoder.singleValueContainer()
        if let container, !container.decodeNil(), let value = try? container.decode(Source.Value.self) {
            wrappedValue = value
        } else {
            wrappedValue = Source.defaultValue
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(wrappedValue)
    }
}

// A keyed container decodes a MISSING key by never calling the wrapper at all —
// this extension routes absent keys through the default instead of throwing.
extension KeyedDecodingContainer {
    func decode<S>(_ type: CodableDefault<S>.Type, forKey key: Key) throws -> CodableDefault<S> {
        try decodeIfPresent(type, forKey: key) ?? CodableDefault(wrappedValue: S.defaultValue)
    }
}

enum FalseSource: CodableDefaultSource { static var defaultValue: Bool { false } }
enum TrueSource: CodableDefaultSource { static var defaultValue: Bool { true } }
enum ZeroIntSource: CodableDefaultSource { static var defaultValue: Int { 0 } }
enum ZeroDoubleSource: CodableDefaultSource { static var defaultValue: Double { 0 } }
enum EmptyStringSource: CodableDefaultSource { static var defaultValue: String { "" } }

typealias DefaultFalse = CodableDefault<FalseSource>
typealias DefaultTrue = CodableDefault<TrueSource>
typealias DefaultZeroInt = CodableDefault<ZeroIntSource>
typealias DefaultZeroDouble = CodableDefault<ZeroDoubleSource>
typealias DefaultEmptyString = CodableDefault<EmptyStringSource>

enum EmptyListSource<Element: Codable & Hashable>: CodableDefaultSource {
    static var defaultValue: [Element] { [] }
}
enum EmptyMapSource<Value: Codable & Hashable>: CodableDefaultSource {
    static var defaultValue: [String: Value] { [:] }
}

typealias DefaultEmptyList<Element: Codable & Hashable> = CodableDefault<EmptyListSource<Element>>
typealias DefaultEmptyMap<Value: Codable & Hashable> = CodableDefault<EmptyMapSource<Value>>

/// Heterogeneous JSON (Kotlin `Map<String, Any?>` / Gson trees): assessment answers,
/// workout payloads, instance settings. Decodes any JSON shape losslessly.
enum JSONValue: Codable, Hashable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case object([String: JSONValue])
    case array([JSONValue])
    case null

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let b = try? container.decode(Bool.self) {
            self = .bool(b)
        } else if let n = try? container.decode(Double.self) {
            self = .number(n)
        } else if let s = try? container.decode(String.self) {
            self = .string(s)
        } else if let a = try? container.decode([JSONValue].self) {
            self = .array(a)
        } else if let o = try? container.decode([String: JSONValue].self) {
            self = .object(o)
        } else {
            throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unsupported JSON value")
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let s): try container.encode(s)
        case .number(let n): try container.encode(n)
        case .bool(let b): try container.encode(b)
        case .object(let o): try container.encode(o)
        case .array(let a): try container.encode(a)
        case .null: try container.encodeNil()
        }
    }

    var stringValue: String? { if case .string(let s) = self { return s }; return nil }
    var doubleValue: Double? {
        switch self {
        case .number(let n): return n
        case .string(let s): return Double(s)
        default: return nil
        }
    }
    var intValue: Int? { doubleValue.map { Int($0) } }
    var boolValue: Bool? { if case .bool(let b) = self { return b }; return nil }
    var arrayValue: [JSONValue]? { if case .array(let a) = self { return a }; return nil }
    var objectValue: [String: JSONValue]? { if case .object(let o) = self { return o }; return nil }
}

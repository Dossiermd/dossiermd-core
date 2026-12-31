import XCTest
@testable import DossierMD

// TWIN: web/src/lib/optionSearch.test.ts ↔ Android OptionSearchTest.kt — same vectors.
// XCTest is unexecuted here; the pure vectors run in a Swift Linux harness. CI builds only.
final class OptionSearchTests: XCTestCase {
    func testFoldVectors() {
        let vectors: [(String, String)] = [
            ("Côte d'Ivoire", "cote d ivoire"),
            ("Åland Islands", "aland islands"),
            ("Türkiye", "turkiye"),
            ("America/Sao_Paulo", "america sao paulo"),
            ("  Réunion ", "reunion"),
            ("Guinea-Bissau", "guinea bissau"),
            ("ΟΔΟΣ", "οδοσ"),
            ("οδος", "οδοσ"),
            ("", ""),
        ]
        for (input, expected) in vectors { XCTAssertEqual(foldForSearch(input), expected) }
        XCTAssertEqual(foldForSearch("A\u{0301}B\u{0903}C\u{20dd} 你好 １２٣"), "abc 你好 １２٣")
    }

    func testCountryVectors() {
        let vectors: [(String, [String], Bool)] = [
            ("UK", ["GB", "UA"], true),
            ("us", ["US"], true),
            ("gb", ["GB"], true),
            ("germ", ["DE"], false),
            ("aland", ["AX", "NZ"], false),
            ("cote", ["CI"], false),
            ("holland", ["NL"], false),
            ("turkey", ["TR"], false),
            ("england", ["GB"], false),
            ("korea", ["KR", "KP"], false),
            ("congo", ["CG", "CD"], true),
            ("in", ["IN", "ID"], true),
            ("zz", ["CG"], false),
        ]
        for (query, expected, prefix) in vectors {
            let codes = rankOptions(COUNTRIES, query, COUNTRY_ALIASES).map { $0.0 }
            let cached = rankIndex(buildSearchIndex(COUNTRIES, COUNTRY_ALIASES), query)
            XCTAssertEqual(cached.map { $0.0 }, rankOptions(COUNTRIES, query, COUNTRY_ALIASES).map { $0.0 })
            XCTAssertEqual(cached.map { $0.1 }, rankOptions(COUNTRIES, query, COUNTRY_ALIASES).map { $0.1 })
            XCTAssertEqual(prefix ? Array(codes.prefix(expected.count)) : codes, expected, query)
        }
        let browse = rankOptions(COUNTRIES, "", COUNTRY_ALIASES)
        XCTAssertEqual(browse.map { $0.0 }, COUNTRIES.map { $0.0 })
        XCTAssertEqual(browse.map { $0.1 }, COUNTRIES.map { $0.1 })
        XCTAssertEqual(COUNTRIES.count, 249)
    }

    func testLowestTierAndStableOrder() {
        let choices = [
            ("contains", "Notalpha"),
            ("word", "The Alpha"),
            ("prefix", "Alphabet"),
            ("alias", "Other"),
            ("exact", "Alpha"),
            ("prefix2", "Alphanumeric"),
            ("aliasPrefix", "Elsewhere"),
            ("aliasContains", "Somewhere"),
        ]
        XCTAssertEqual(rankOptions(choices, "alpha", [
            "alias": ["Alpha"], "aliasPrefix": ["Alphabet"], "aliasContains": ["Notalpha"],
        ]).map { $0.0 }, [
            "alias", "exact", "prefix", "prefix2", "word", "aliasPrefix", "contains", "aliasContains",
        ])
    }

    func testExactFoldedCodeOnlyAndPunctuationBrowse() {
        let choices = [("id-123", "Other")]
        XCTAssertTrue(rankOptions(choices, "123", [:]).isEmpty)
        XCTAssertEqual(rankOptions(choices, " ID-123 ", [:]).map { $0.0 }, ["id-123"])
        XCTAssertEqual(rankOptions(choices, "id 123", [:]).map { $0.0 }, ["id-123"])
        XCTAssertEqual(rankOptions(choices, "---", [:]).map { $0.0 }, ["id-123"])
    }

    func testExactCodeUsesTheSameFoldAsTheQuery() {
        let gb = [("GB", "Britannia")]
        XCTAssertEqual(rankOptions(gb, "\u{FEFF}GB", [:]).map { $0.0 }, ["GB"])
        XCTAssertEqual(rankOptions(gb, "\u{0085}gb", [:]).map { $0.0 }, ["GB"])
    }

    func testCachedIndexBrowse() {
        let index = buildSearchIndex(COUNTRIES, COUNTRY_ALIASES)
        for query in ["", "---"] {
            XCTAssertEqual(rankIndex(index, query).map { $0.0 }, COUNTRIES.map { $0.0 })
            XCTAssertEqual(rankIndex(index, query).map { $0.1 }, COUNTRIES.map { $0.1 })
        }
    }

    func testGreekSigmaMatch() {
        XCTAssertEqual(rankOptions([("X", "ΟΔΟΣ")], "οδος", [:]).map { $0.0 }, ["X"])
    }

    func testPickerScrollReturnsToCommittedRowWhenCleared() {
        let choices = [PickerSection(title: nil, options: [("", "— Not set —"), ("DE", "Germany"), ("US", "United States")])]
        for query in ["", "---"] {
            XCTAssertEqual(pickerScrollIndex(choices, query, "DE"), 1)
            XCTAssertEqual(pickerScrollIndex(choices, query, "missing"), 0)
        }
        for query in ["United", "Freedonia"] { XCTAssertEqual(pickerScrollIndex(choices, query, "DE"), 0) }
    }

    func testAListWithHeadingsOpensAtItsTop() {
        let sections = [PickerSection(title: "Recent", options: [("b", "B")]), PickerSection(title: "All", options: [("a", "A"), ("c", "C")])]
        XCTAssertEqual(pickerScrollIndex(sections, "", "c"), 0)
    }

    func testPickerNoMatchesAnnouncement() {
        XCTAssertEqual(pickerAnnouncement("Freedonia", 0), "No matches for “Freedonia”")
        XCTAssertNil(pickerAnnouncement("Germany", 1))
        XCTAssertNil(pickerAnnouncement("", 0))
        XCTAssertNil(pickerAnnouncement("---", 0))
    }

    func testDecomposedScriptsPrefixMatch() {
        XCTAssertEqual(rankOptions([("K", "한글")], "하", [:]).map { $0.0 }, ["K"])
    }
}

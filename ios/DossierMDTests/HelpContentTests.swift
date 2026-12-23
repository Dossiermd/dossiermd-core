import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// HELP_SEARCH_VECTORS_V1_BEGIN
private let HELP_SEARCH_VECTORS_V1 = #"""
{
  "version": 1,
  "category": {"slug": "care", "title": "Care plans"},
  "articles": [
    {"slug": "report", "title": "Doctor report", "summary": "", "keywords": ["share with doctor", "doctor report"]},
    {"slug": "document", "title": "Share a document with a doctor", "summary": "", "keywords": []},
    {"slug": "z", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "a", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "b", "title": "Beta guide", "summary": "needle", "keywords": []},
    {"slug": "phrase", "title": "Needle guide", "summary": "", "keywords": []}
  ],
  "cases": [
    {"query": "", "slugs": []},
    {"query": " \n\t ", "slugs": []},
    {"query": "share with doctor", "slugs": ["report", "document"]},
    {"query": "doctor report", "slugs": ["report"]},
    {"query": "doctor nonexistent", "slugs": []},
    {"query": " NEEDLE   guide ", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "needle needle guide", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "care needle", "slugs": ["phrase", "a", "z", "b"]}
  ]
}
"""#
// HELP_SEARCH_VECTORS_V1_END

private struct HelpSearchFixture: Decodable {
    struct Category: Decodable { let slug: String; let title: String }
    struct Article: Decodable { let slug: String; let title: String; let summary: String; let keywords: [String] }
    struct Case: Decodable { let query: String; let slugs: [String] }
    let category: Category
    let articles: [Article]
    let cases: [Case]
}

/// Twin of Android HelpAdaptiveTest.apiHelpActionOpensApiKeysWithTheSharedLabel.
final class HelpContentTests: XCTestCase {
    // Twins: web helpImportCopy.test.tsx ↔ Android HelpAdaptiveTest.kt.
    private func prose(_ slug: String) throws -> String {
        try XCTUnwrap(helpArticle(slug)).body.map { block -> String in
            switch block {
            case let .Para(text), let .Callout(_, text): return text
            case let .Steps(items), let .Bullets(items): return items.joined(separator: " ")
            default: return ""
            }
        }.joined(separator: " ")
    }

    func testPrivateRegimenHelpUsesTheEditorDisclosure() throws {
        XCTAssertTrue(try prose("data-tiers").contains(REGIMEN_PRIVACY_COPY))
    }

    // Twins: web HelpCenter.test.tsx ↔ Android HelpAdaptiveTest.kt.
    func testPhysicianReportHelpNamesEntriesStepsAccessKindsAndTheNativeHold() throws {
        let article = try XCTUnwrap(helpArticle("physician-report"))
        XCTAssertEqual(
            article.summary,
            "Share chosen parts of one person's record with a doctor, from Reports, Sharing & access or the person's page."
        )
        let text = try prose("physician-report")
        XCTAssertTrue(text.contains("Start from any of three places: Reports, Sharing & access, or a person's page. Each one opens the same \"Share with a doctor\" steps."))
        let steps = article.body.flatMap { block -> [String] in
            if case let .Steps(items) = block { return items }; return []
        }
        XCTAssertEqual(steps, [
            "Person: choose who the report is about.",
            "Sections: tick what to include, and set how long the link stays valid.",
            "Review: check exactly what your doctor will see. Nothing is shared until you have reviewed it.",
            "Delivery: create a protected link, print or save a PDF, or email the link to a care-team contact.",
        ])
        XCTAssertTrue(text.contains("The email contains the link only. Send the password separately, by a text or a call."))
        XCTAssertTrue(text.contains("Use the web app to review and share this report. You can still manage existing links here."))
        let kinds = article.body.flatMap { block -> [String] in
            if case let .Bullets(items) = block { return items }; return []
        }
        XCTAssertEqual(kinds, ACCESS_KINDS.map { "\($0.label): \($0.copy)" })
        XCTAssertFalse(text.contains("Share with physician"))
    }

    func testPortabilityHelpNamesActionsAndConditionalRecovery() throws {
        let archive = try prose("portable-archive")
        XCTAssertTrue(archive.contains("Download my archive"))
        XCTAssertFalse(archive.contains("Download .zip"))
        for text in [
            "Your server's operator may enable archive upload after the required security checks. It appears only when available to your account.",
            "Archive merge is additive and is not encrypted-backup restore.",
            "An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered.",
            "The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file.",
        ] { XCTAssertTrue(archive.contains(text), text) }
        let backup = try prose("backup-restore")
        for text in [
            "Download encrypted backup",
            "An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts.",
            "Restoring an encrypted backup requires an instance operator and the matching recovery phrase.",
            "You cannot upload a backup to restore it yourself.",
            "Do not send recovery phrases, archive passphrases or medical files in a support ticket.",
        ] { XCTAssertTrue(backup.contains(text), text) }
    }

    func testAdvancedHelpSeparatesJsonAndFhirContents() throws {
        let text = try prose("export-import")
        for sentence in [
            "JSON includes people, relationships, medical records and document metadata, without original file bytes.",
            "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.",
            "not a guarantee that every domain maps to FHIR",
            "GET /families/{id}/export?fmt=json|fhir",
            "dossiermd export --family <id> --format json",
            "dossiermd export --family <id> --format fhir",
            "X-Step-Up-Token",
        ] { XCTAssertTrue(text.contains(sentence), sentence) }
    }

    func testPortabilityHelpActionsUseRealAccountRoutes() throws {
        for (slug, label, route) in [
            ("portable-archive", "Open Your data", HelpRoutes.YOUR_DATA),
            ("backup-restore", "Open Support", "support"),
            ("members-and-seats", "Plan & limits", "plan"),
        ] {
            XCTAssertTrue(try XCTUnwrap(helpArticle(slug)).body.contains { block in
                if case let .Action(action, destination, _) = block { return action == label && destination == route }
                return false
            })
        }
        XCTAssertTrue(try prose("members-and-seats").contains(
            "Plan & limits shows whether billing is available for your account. Where it is not, your server's operator sets the limits."))
        XCTAssertTrue(try prose("members-and-seats").contains("Backup and export remain available on every plan and when billing is off."))
    }

    @MainActor func testRecoveryHelpHidesOnlyTheUnavailableSupportAction() async throws {
        let host = DecimalFormHost(HelpScreen(onNavigate: { _ in }, isRouteEnabled: { $0 != "support" }))
        defer { host.close() }
        try await host.reveal("Search help")
        try await host.paste("Encrypted backup and restore", into: host.field("Search help"))
        try await host.waitFor {
            host.accessibleObjects.contains {
                ($0.accessibilityLabel ?? "").contains("Encrypted backup and restore") && $0.accessibilityTraits.contains(.button)
            }
        }
        let article = try XCTUnwrap(host.accessibleObjects.first {
            ($0.accessibilityLabel ?? "").contains("Encrypted backup and restore") && $0.accessibilityTraits.contains(.button)
        })
        XCTAssertTrue(article.accessibilityActivate())
        try await host.reveal("Open Your data")
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Open Support" })
    }

    func testLiteralSearchVectorsAndRankingRules() throws {
        let fixture = try JSONDecoder().decode(HelpSearchFixture.self, from: Data(HELP_SEARCH_VECTORS_V1.utf8))
        let category = HelpCategory(fixture.category.slug, fixture.category.title, "")
        let articles = fixture.articles.map {
            HelpArticle(slug: $0.slug, category: category.slug, title: $0.title,
                        summary: $0.summary, keywords: $0.keywords, body: [])
        }
        func rank(_ query: String, _ input: [HelpArticle], limit: Int = 20) -> [String] {
            rankHelpArticles(query, articles: input, categories: [category], limit: limit).map(\.slug)
        }
        for item in fixture.cases {
            XCTAssertEqual(rank(item.query, articles), item.slugs, item.query)
            XCTAssertEqual(rank(item.query, Array(articles.reversed())), item.slugs, item.query)
        }
        XCTAssertEqual(rank("needle guide", articles, limit: 2), ["phrase", "a"])
        XCTAssertEqual(rank("needle", articles, limit: 0), [])
        XCTAssertEqual(rank("needle", articles, limit: -1), [])
        let candidates = [
            HelpArticle(slug: "weighted", category: "care", title: "Doctor guide report", summary: "doctor report", keywords: ["doctor report"], body: []),
            HelpArticle(slug: "alias", category: "care", title: "Guide", summary: "", keywords: ["doctor report"], body: []),
            HelpArticle(slug: "literal", category: "care", title: "Doctor report", summary: "", body: []),
        ]
        XCTAssertEqual(rank("doctor report", candidates), ["literal", "weighted", "alias"])
        let fields = [HelpArticle(slug: "report", category: "care", title: "Title", summary: "Summary", keywords: ["Keyword"], body: [])]
        for query in ["title", "summary", "keyword", "care", "title summary keyword care"] {
            XCTAssertEqual(rank(query, fields), ["report"])
            XCTAssertEqual(rank("\(query) missing", fields), [])
        }
        let accents = [
            HelpArticle(slug: "o", category: "care", title: "øclair", summary: "needle", body: []),
            HelpArticle(slug: "e", category: "care", title: "éclair", summary: "needle", body: []),
        ]
        XCTAssertEqual(rank("needle", accents), ["e", "o"])
        XCTAssertEqual(rank("eclair", accents), [])
    }

    func testDoctorIntentAndUnknownRecoveryCopy() {
        for whitespace in [" \n\t ", "\u{00a0}", "\u{feff}"] {
            XCTAssertEqual(foldHelp(whitespace), "")
            XCTAssertTrue(searchHelp(whitespace).isEmpty)
        }
        XCTAssertEqual(searchHelp("share with doctor").first?.slug, "physician-report")
        XCTAssertEqual(searchHelp("doctor report").first?.slug, "physician-report")
        XCTAssertTrue(searchHelp("doctor nonexistentword").isEmpty)
        XCTAssertNil(helpArticle("no-such-article"))
        XCTAssertEqual(HELP_NO_MATCHES, "No articles match all those words. Try fewer words or browse a topic.")
        XCTAssertEqual(HELP_NOT_FOUND, "Article not found")
        XCTAssertEqual(HELP_UNAVAILABLE, "This help article is unavailable.")
        XCTAssertEqual(HELP_SEARCH, "Search help")
        XCTAssertEqual(HELP_BROWSE, "Browse help")
    }

    func testEmailHelpRequiresReviewBeforeReceivingAndExplainsEachSenderState() throws {
        let article = try XCTUnwrap(helpArticle("email-in"))
        let steps = article.body.flatMap { block -> [String] in
            if case let .Steps(items) = block { return items }; return []
        }
        XCTAssertTrue(steps.contains("Review the current email-processing policy, including where emails are processed and how long the provider keeps them."))
        XCTAssertTrue(steps.contains("Choose Agree and turn on Email-in, or Not now to leave setup without changing anything."))
        XCTAssertTrue(steps.contains("Copy your new forwarding address and update any forwarding rules to use it."))
        let prose = article.body.compactMap { block -> String? in
            if case let .Para(text) = block { return text }; return nil
        }
        XCTAssertTrue(prose.contains("Turn on Email-in to get your forwarding address, then add the address you will forward from."))
        XCTAssertLessThan(try XCTUnwrap(steps.firstIndex(of: "Review the current email-processing policy, including where emails are processed and how long the provider keeps them.")), try XCTUnwrap(steps.firstIndex(of: "Copy your new forwarding address and update any forwarding rules to use it.")))
        XCTAssertTrue(prose.contains(trustedSenderExplanation(origin: "own", confirmed: false, address: "your sender address")))
        XCTAssertTrue(prose.contains(trustedSenderExplanation(origin: "own", confirmed: true, address: "")))
        XCTAssertTrue(prose.contains(trustedSenderExplanation(origin: "accepted", confirmed: false, address: "")))
        XCTAssertTrue(prose.contains("If Settings shows this warning, follow it: " + attachmentsUnscannedNote))
    }

    func testInvitationHelpExplainsInboxProofBeforeAcceptanceAndGraduation() throws {
        let members = try XCTUnwrap(helpArticle("members-and-seats")).body.compactMap { block -> String? in
            if case let .Para(text) = block { return text }; return nil
        }
        XCTAssertTrue(try XCTUnwrap(helpArticle("members-and-seats")).body.contains { block in
            if case let .Callout(_, text) = block { return text == "One account belongs to one family. If your account already belongs to a family, you cannot accept an invitation to another family." }; return false
        })
        XCTAssertTrue(members.contains("They'll need a code sent to the invited email address before they can accept."))
        XCTAssertTrue(members.contains("Open the invitation in your browser, then enter the newest code sent to the invited email address. Already have an account? Sign in first; you still confirm your inbox before accepting."))
        XCTAssertTrue(members.contains("A handover invitation creates their account and moves their record after they confirm the code sent to the invited email address and finish setting up their account."))
        let email = try XCTUnwrap(helpArticle("change-email")).body.compactMap { block -> String? in
            if case let .Para(text) = block { return text }; return nil
        }
        XCTAssertTrue(email.contains("Accounts created through an invitation are verified when you confirm the invitation code."))
        XCTAssertFalse(email.contains { $0.contains("start Unverified too") })
    }

    // Twin: web HelpCenter.test.tsx and Android HelpAdaptiveTest.kt.
    func testApiHelpUsesTheStaticReferenceSentence() throws {
        let article = try XCTUnwrap(helpArticle("using-the-api"))
        let prose = article.body.compactMap { block -> String? in
            if case let .Para(text) = block { return text }
            return nil
        }.joined(separator: " ")
        XCTAssertTrue(prose.contains("The API reference is at https://docs.dossiermd.com/reference/api/dossiermd-api. Ready-to-run example scripts ship in the repository under examples/api/."))
        XCTAssertFalse(prose.contains("interactive reference lives"))
    }

    func testApiHelpActionUsesTheSharedLabelAndApiKeysRoute() throws {
        let article = try XCTUnwrap(helpArticle("using-the-api"))
        let actions = article.body.compactMap { block -> (String, String)? in
            if case let .Action(label, route, _) = block { return (label, route) }
            return nil
        }
        XCTAssertEqual(1, actions.count)
        XCTAssertEqual("Open API keys", actions.first?.0)
        XCTAssertEqual(HelpRoutes.API_KEYS, actions.first?.1)
    }
}

import SwiftUI

// Port of android ui/help/HelpScreen.kt.

/// In-app help center — the iOS mirror of web/src/pages/HelpCenter.tsx (via the Android
/// screen). ONE screen that switches between a category/article browser, a search-results
/// list, and an article-detail view, all driven by the shared HELP_CATEGORIES /
/// HELP_ARTICLES registry. Article action buttons deep-link into the app via `onNavigate`.
///
/// `isRouteEnabled` answers "is the feature this article is ABOUT shipped here?" — the caller
/// (App/RouteBuilder.swift) derives it from the nav registry, exactly as web does. Permissive by
/// default, mirroring the shared package's optional predicate.
struct HelpScreen: View {
    let onNavigate: (String) -> Void
    var onVote: (String, Bool) -> Void = { _, _ in }
    var isRouteEnabled: (String) -> Bool = { _ in true }
    /// The "Was this helpful?" row. Off when the server takes no votes (the `feedback` flag).
    /// Twins: shared HelpChrome.showArticleVotes ↔ Android ui/help/HelpScreen.kt.
    var showVotes = true

    // Local navigation state: which article is open (nil = the browse/search view).
    @State private var openSlug: String? = nil
    @State private var query = ""
    @State private var focusSearch = false
    @FocusState private var searchFocused: Bool

    init(onNavigate: @escaping (String) -> Void,
         onVote: @escaping (String, Bool) -> Void = { _, _ in },
         isRouteEnabled: @escaping (String) -> Bool = { _ in true },
         initialSlug: String? = nil,
         showVotes: Bool = true) {
        self.onNavigate = onNavigate
        self.onVote = onVote
        self.isRouteEnabled = isRouteEnabled
        self.showVotes = showVotes
        self._openSlug = State(initialValue: initialSlug)
    }

    private var forbiddenSelection: Bool {
        guard let article = helpArticle(openSlug) else { return false }
        return !helpArticleVisible(article, isRouteEnabled)
    }

    var body: some View {
        Group {
            // An article about a feature this deployment doesn't ship is hidden everywhere, including
            // when opened by slug — otherwise the reader still lands on a page that bounces them home.
            if let article = helpArticle(openSlug), helpArticleVisible(article, isRouteEnabled) {
                HelpArticleView(
                    article: article,
                    onBack: { openSlug = nil },
                    onOpenArticle: { openSlug = $0 },
                    onNavigate: onNavigate,
                    onVote: onVote,
                    isRouteEnabled: isRouteEnabled,
                    showVotes: showVotes
                )
            } else if openSlug != nil && helpArticle(openSlug) == nil {
                // Recovery clears search, matching shared/src/help/HelpCenterView.tsx and Android ui/help/HelpScreen.kt.
                ScreenColumn(HELP_NOT_FOUND) {
                    MutedText(HELP_UNAVAILABLE)
                    Button(HELP_SEARCH) { openSlug = nil; query = ""; focusSearch = true }
                        .buttonStyle(.borderedProminent)
                    Button(HELP_BROWSE) { openSlug = nil; query = "" }
                        .buttonStyle(.bordered)
                }
            } else {
                ScreenColumn("Help center") {
                    MutedText(
                        "Guides for every part of DossierMD — your private, encryption-first medical and " +
                            "family-history tracker. Search, or browse by topic below."
                    )
                    if isRouteEnabled("support") {
                        Button("Contact support") { onNavigate("support") }.buttonStyle(.bordered)
                    }
                    Field(HELP_SEARCH, text: $query)
                        .focused($searchFocused)
                        .onAppear {
                            if focusSearch { searchFocused = true; focusSearch = false }
                        }

                    if !foldHelp(query).isEmpty {
                        let hits = searchHelp(query).filter { helpArticleVisible($0, isRouteEnabled) }
                        Text("\(hits.count) result\(hits.count == 1 ? "" : "s") for \"\(query)\"")
                            .font(.headline)
                        if hits.isEmpty {
                            MutedText(HELP_NO_MATCHES)
                        } else {
                            ForEach(hits, id: \.slug) { hit in
                                ArticleResultCard(article: hit) { openSlug = hit.slug }
                            }
                        }
                    } else {
                        ForEach(HELP_CATEGORIES, id: \.slug) { cat in
                            // Filtered, so a category whose articles are all about switched-off
                            // features disappears rather than rendering empty.
                            let arts = articlesInCategory(cat.slug).filter { helpArticleVisible($0, isRouteEnabled) }
                            if !arts.isEmpty {
                                SectionCard(cat.title) {
                                    MutedText(cat.description)
                                    ForEach(arts, id: \.slug) { a in
                                        HelpRow(title: a.title, summary: a.summary) { openSlug = a.slug }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        .onAppear { if forbiddenSelection { openSlug = nil } }
        .onChange(of: forbiddenSelection) { _, forbidden in
            if forbidden { openSlug = nil }
        }
    }
}

/// A search-result card: title, summary, and the category it lives in.
private struct ArticleResultCard: View {
    let article: HelpArticle
    let onClick: () -> Void

    var body: some View {
        SectionCard(onClick: onClick) {
            VStack(alignment: .leading, spacing: 4) {
                Text(article.title)
                    .font(.body)
                    .fontWeight(.medium)
                MutedText(article.summary)
                Text(helpCategory(article.category)?.title ?? "")
                    .font(.caption2)
                    .foregroundStyle(Color.brandMutedFg)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// A tappable row inside a category card — title + one-line summary.
private struct HelpRow: View {
    let title: String
    let summary: String
    let onClick: () -> Void

    var body: some View {
        Button(action: onClick) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.body)
                    .foregroundStyle(Color.brandForeground)
                MutedText(summary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 8)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// The article-detail view: breadcrumb, title, summary, body blocks, prev/next.
private struct HelpArticleView: View {
    let article: HelpArticle
    let onBack: () -> Void
    let onOpenArticle: (String) -> Void
    let onNavigate: (String) -> Void
    var onVote: (String, Bool) -> Void = { _, _ in }
    var isRouteEnabled: (String) -> Bool = { _ in true }
    var showVotes = true

    var body: some View {
        let category = helpCategory(article.category)
        // Prev/next skip hidden articles too, or the reader can page straight into one.
        let siblings = articlesInCategory(article.category).filter { helpArticleVisible($0, isRouteEnabled) }
        let idx = siblings.firstIndex { $0.slug == article.slug } ?? -1
        let prev = idx > 0 ? siblings[idx - 1] : nil
        let next = (idx >= 0 && idx < siblings.count - 1) ? siblings[idx + 1] : nil

        ScrollView {
            ContentColumn {
                VStack(alignment: .leading, spacing: 12) {
                    HStack(spacing: 8) {
                        Button(action: onBack) {
                            Image(systemName: "arrow.left")
                        }
                        .accessibilityLabel("Back to help")
                        Text("Help\(category.map { " · \($0.title)" } ?? "")")
                            .font(.caption)
                            .foregroundStyle(Color.brandMutedFg)
                    }
                    Text(article.title)
                        .font(.system(.title2, design: .serif))
                        .fontWeight(.semibold)
                    MutedText(article.summary)

                    ForEach(Array(article.body.enumerated()), id: \.offset) { _, block in
                        // Twin: shared backup-export RecoverySupportAction ↔ Android HelpScreen.
                        if case let .Action(_, route, _) = block,
                           route == HelpRoutes.SUPPORT, !isRouteEnabled(route) {
                            EmptyView()
                        } else {
                            BlockView(block: block, onNavigate: onNavigate)
                        }
                    }

                    if showVotes {
                        HelpfulWidget(slug: article.slug, onVote: onVote)
                            .id(article.slug)
                    }

                    if prev != nil || next != nil {
                        Spacer().frame(height: 4)
                        HStack(spacing: 8) {
                            if let prev {
                                Button(action: { onOpenArticle(prev.slug) }) {
                                    Text("‹ \(prev.title)")
                                        .lineLimit(2)
                                        .frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.bordered)
                            }
                            if let next {
                                Button(action: { onOpenArticle(next.slug) }) {
                                    Text("\(next.title) ›")
                                        .lineLimit(2)
                                        .frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                    }
                }
                .padding(16)
            }
        }
        .background(Color.brandBackground)
    }
}

/// "Was this helpful?" — one vote per user per article (upserted server-side). Twin of the
/// web HelpfulWidget; the counts surface in the operator console's Feedback page.
private struct HelpfulWidget: View {
    let slug: String
    var onVote: (String, Bool) -> Void

    @State private var voted: Bool? = nil

    var body: some View {
        if voted == nil {
            HStack(spacing: 8) {
                Text("Was this helpful?")
                    .font(.subheadline)
                    .fontWeight(.medium)
                Button("👍 Yes") {
                    voted = true
                    onVote(slug, true)
                }
                .buttonStyle(.bordered)
                Button("👎 No") {
                    voted = false
                    onVote(slug, false)
                }
                .buttonStyle(.bordered)
            }
        } else {
            MutedText("Thanks for your feedback.")
        }
    }
}

/// Render one body block. Mirrors the web's HTML + callout/steps/matrix building blocks.
private struct BlockView: View {
    let block: Block
    let onNavigate: (String) -> Void

    var body: some View {
        switch block {
        case .Para(let text):
            MutedText(text)
        case .Heading(let text):
            Text(text)
                .font(.headline)
        case .Bullets(let items):
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .top, spacing: 8) {
                        Text("•").foregroundStyle(Color.brandMutedFg)
                        MutedText(item)
                    }
                }
            }
        case .Steps(let items):
            VStack(alignment: .leading, spacing: 10) {
                ForEach(Array(items.enumerated()), id: \.offset) { i, step in
                    HStack(alignment: .top, spacing: 10) {
                        ZStack {
                            Circle()
                                .fill(Color.brandPrimary.opacity(0.12))
                                .frame(width: 24, height: 24)
                            Text("\(i + 1)")
                                .font(.caption)
                                .fontWeight(.semibold)
                                .foregroundStyle(Color.brandPrimary)
                        }
                        MutedText(step)
                    }
                }
            }
        case .Callout(let kind, let text):
            CalloutView(kind: kind, text: text)
        case .Action(let label, let route, let outline):
            if outline {
                Button(label) { onNavigate(route) }
                    .buttonStyle(.bordered)
            } else {
                Button(label) { onNavigate(route) }
                    .buttonStyle(.borderedProminent)
            }
        case .Matrix(let rows):
            MatrixView(rows: rows)
        }
    }
}

private struct CalloutView: View {
    let kind: CalloutKind
    let text: String

    private var glyph: (icon: String, tint: Color) {
        switch kind {
        case .TIP: return ("lightbulb", successColor)
        case .NOTE: return ("info.circle", Color.brandPrimary)
        case .WARNING: return ("exclamationmark.triangle", Color.brandDestructive)
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: glyph.icon)
                .font(.system(size: 15))
                .foregroundStyle(glyph.tint)
                .accessibilityHidden(true)
            Text(text)
                .font(.subheadline)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(glyph.tint.opacity(0.10)))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(glyph.tint.opacity(0.30), lineWidth: 1))
    }
}

/// The integration support matrix as compact per-row cards (no wide table on a phone).
private struct MatrixView: View {
    let rows: [MatrixRow]

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(rows, id: \.name) { row in
                SectionCard {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(row.name)
                            .font(.body)
                            .fontWeight(.medium)
                        HStack(spacing: 16) {
                            SupportCell(label: "Web", support: row.web)
                            SupportCell(label: "Android", support: row.android)
                            SupportCell(label: "iOS", support: row.ios)
                        }
                        MutedText(row.notes)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            // Legend mirrors the web's matrix footer.
            HStack(spacing: 12) {
                LegendItem(icon: "checkmark.circle", tint: successColor, label: "Supported")
                LegendItem(icon: "clock", tint: Color.brandMutedFg, label: "Partial / planned")
                LegendItem(icon: "circle", tint: Color.brandMutedFg.opacity(0.5), label: "Not yet")
            }
        }
    }
}

private struct SupportCell: View {
    let label: String
    let support: Support

    var body: some View {
        let (icon, tint) = supportGlyph(support)
        HStack(spacing: 4) {
            Text(label)
                .font(.caption)
                .foregroundStyle(Color.brandMutedFg)
            Image(systemName: icon)
                .font(.system(size: 13))
                .foregroundStyle(tint)
                .accessibilityLabel(supportLabel(support))
        }
    }
}

private func supportGlyph(_ support: Support) -> (String, Color) {
    switch support {
    case .YES: return ("checkmark.circle", successColor)
    case .PARTIAL: return ("clock", Color.brandDestructive)
    case .PLANNED: return ("clock", Color.brandMutedFg)
    case .NO: return ("circle", Color.brandMutedFg.opacity(0.5))
    }
}

private func supportLabel(_ support: Support) -> String {
    switch support {
    case .YES: return "Supported"
    case .PARTIAL: return "Partial"
    case .PLANNED: return "Planned"
    case .NO: return "Not supported"
    }
}

private struct LegendItem: View {
    let icon: String
    let tint: Color
    let label: String

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: icon)
                .font(.system(size: 11))
                .foregroundStyle(tint)
                .accessibilityHidden(true)
            Text(label)
                .font(.caption2)
                .foregroundStyle(Color.brandMutedFg)
        }
    }
}

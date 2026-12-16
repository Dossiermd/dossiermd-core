import SwiftUI

// The catalogue typeahead shared by the food (Screens/NutritionDialogs.swift), supplement /
// medication (Screens/SupplementDialogs.swift) and exercise (Screens/WorkoutEditor.swift) pickers
// — Twin of Android `CatalogueSearch` / `rememberCatalogueSearch` /
// `CatalogueSearchNotice` (ui/SupplementsScreen.kt). The state and the run are Foundation-only,
// so they are unit-tested without a view (DossierMDTests/CatalogueTypeaheadTests.swift).

/// The pause and length floor every catalogue typeahead shares — global search's numbers
/// (`Screens/SearchScreen.swift`), so a picker asks once per pause in typing, not once per keystroke.
let CATALOGUE_DEBOUNCE_MS: UInt64 = 250
let CATALOGUE_MIN_QUERY = 2

/// The server's answer to "how much of the catalogue did this search cover?" — `suggestions`
/// (a query under three trimmed characters searches only the family's own and curated items) or
/// `full`. TWIN: Android `CATALOGUE_SCOPE_HEADER` / `CATALOGUE_SUGGESTIONS_NOTE` (ui/SupplementsScreen.kt)
/// ↔ web `useCatalogueSearch.tsx`.
let catalogueScopeHeader = "X-Catalogue-Scope"
let CATALOGUE_SUGGESTIONS_NOTE = "Type 3 or more characters to search the full catalogue."

/// One catalogue answer: its rows and the scope it covered (nil for a catalogue with no scope).
struct CatalogueAnswer<T> {
    var items: [T]
    var scope: String? = nil
}
extension CatalogueAnswer: Sendable where T: Sendable {}

/// One catalogue typeahead and what it may honestly claim about the text now typed.
///
/// The three pickers used to read `(try? await …) ?? []` once per keystroke, so a catalogue that
/// could not be reached (a proxy's 503, a dead link) looked exactly like one with nothing to offer —
/// and they ACTED on that: "add it as custom", and the supplement field's Return key, turned a coded
/// catalogue item into an uncoded free-text duplicate (no UNII code, no default dose, no ingredient
/// class for `classifySupplement`). A keystroke's cancelled request settled the same way, as
/// `URLError(.cancelled)` → `[]`, under the text still being typed. So in-flight, failed and answered
/// are kept apart, and an answer names the query it answered: a stale answer, or none yet, never
/// stands in for the text now typed. Offering the typed text as custom is honest only under
/// ``answeredNothingFor(_:)``.
struct CatalogueSearch<T> {
    private(set) var items: [T] = []
    private(set) var loading = false
    private(set) var failed = false
    /// The scope the last answer covered (``catalogueScopeHeader``).
    private(set) var scope: String? = nil
    private var answeredQuery: String? = nil
    /// Bumped by Retry: a new run for the same text.
    private(set) var attempt = 0

    mutating func retry() { attempt += 1 }

    /// The catalogue answered `query` — with matches or without.
    func answered(_ query: String) -> Bool {
        !loading && !failed && answeredQuery == query.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// The catalogue answered `query` and had nothing: the one state in which "add it as custom"
    /// does not stand in for a catalogue item the read simply could not show.
    func answeredNothingFor(_ query: String) -> Bool { answered(query) && items.isEmpty }

    /// The answer for `query` covered only the suggestions, so an empty one is not "the catalogue
    /// has nothing" — say ``CATALOGUE_SUGGESTIONS_NOTE`` under the results.
    func suggestionsOnlyFor(_ query: String) -> Bool {
        !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && answered(query) && scope == "suggestions"
    }

    /// Start a run for `query`. Returns the text to ask the catalogue, or nil when it is below the
    /// floor — then nothing is asked, and nothing is offered for it.
    mutating func begin(_ query: String) -> String? {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        failed = false
        guard q.count >= CATALOGUE_MIN_QUERY else {
            items = []
            scope = nil
            answeredQuery = nil
            loading = false
            return nil
        }
        loading = true
        return q
    }

    /// Settle the run ``begin(_:)`` started for `query`.
    mutating func settle(_ query: String, _ outcome: ReadOutcome<[T]>, scope answeredScope: String? = nil) {
        switch outcome {
        case .cancelled:
            // A newer keystroke (or the picker closing) replaced this run; the run that replaced
            // it owns the state.
            return
        case .loaded(let found):
            items = found
            scope = answeredScope
        case .failed:
            items = []
            scope = nil
            failed = true
        }
        answeredQuery = query
        loading = false
    }
}

/// The pause and the read of ONE catalogue run: `.cancelled` when a newer keystroke replaced it
/// during the pause (nothing was asked) or while it was being answered.
///
/// Bounded like every screen read (``boundedRead(_:_:)``): on a link that trickles bytes
/// URLSession's inactivity timer never fires, and the picker said "Searching…" for good.
func catalogueRead<V: Sendable>(
    _ query: String,
    deadline: TimeInterval = OfflinePolicy.readDeadline,
    _ read: @escaping @Sendable (String) async throws -> V
) async -> ReadOutcome<V> {
    do { try await Task.sleep(nanoseconds: CATALOGUE_DEBOUNCE_MS * 1_000_000) } catch { return .cancelled }
    return await boundedRead(deadline) { try await read(query) }
}

// MARK: - SwiftUI (the modifier that runs the search, and the notice every picker shows)

extension View {
    /// Keep `search` answering `query`: a run after each pause in typing, on Retry, and afresh when
    /// `scope` (the family, and the supplement kind) changes. `.task(id:)` cancels the previous run
    /// on every change, which is what makes the pause a debounce. Twin of Android
    /// `rememberCatalogueSearch`.
    func catalogueSearch<T: Sendable>(
        _ search: Binding<CatalogueSearch<T>>,
        query: String,
        scope: String,
        read: @escaping @Sendable (String) async throws -> CatalogueAnswer<T>
    ) -> some View {
        modifier(CatalogueSearchModifier(search: search, query: query, scope: scope, read: read))
    }
}

/// One run of a catalogue typeahead: new text, Retry on the same text, or another scope.
private struct CatalogueRun: Equatable {
    let query: String
    let attempt: Int
    let scope: String
}

private struct CatalogueSearchModifier<T: Sendable>: ViewModifier {
    @Binding var search: CatalogueSearch<T>
    let query: String
    let scope: String
    let read: @Sendable (String) async throws -> CatalogueAnswer<T>

    func body(content: Content) -> some View {
        content.task(id: CatalogueRun(query: query, attempt: search.attempt, scope: scope)) {
            guard let q = search.begin(query) else { return }
            let outcome = await catalogueRead(q, read)
            // A read that finished just before a newer keystroke cancelled this run resumes here
            // AFTER the newer run's begin(); settling it would drop "Searching…" (or say the
            // catalogue failed) while the newer read is still in flight.
            guard !Task.isCancelled else { return }
            switch outcome {
            case .loaded(let answer): search.settle(q, .loaded(answer.items), scope: answer.scope)
            case .failed(let error): search.settle(q, .failed(error))
            case .cancelled: return
            }
        }
    }
}

/// The in-flight and failed states, said the same way in every picker. What an ANSWERED empty
/// search says ("No matches.", "add it as custom") stays each picker's own.
struct CatalogueSearchNotice<T>: View {
    @Binding var search: CatalogueSearch<T>

    var body: some View {
        if search.loading {
            MutedText("Searching…")
        } else if search.failed {
            WriteErrorText(message: "Couldn't reach the catalogue. Your search is still here.")
            Button("Try again") { search.retry() }
                .font(.subheadline)
        }
    }
}

/// Under the results: a suggestions-only answer says how to reach the full catalogue.
/// Twin of Android `CatalogueScopeNote`.
struct CatalogueScopeNote<T>: View {
    let search: CatalogueSearch<T>
    let query: String

    var body: some View {
        if search.suggestionsOnlyFor(query) { MutedText(CATALOGUE_SUGGESTIONS_NOTE) }
    }
}

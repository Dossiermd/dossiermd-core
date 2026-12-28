import SwiftUI

// The ONE "there is older history" control. TWIN: web `components/HistoryContinuation.tsx`
// ↔ Android `ui/HistoryContinuation.kt`; the collectors are `Data/HistoryPage.swift`.
let HISTORY_LOAD_MORE = "Load more"
let HISTORY_LOADING = "Loading…"
let HISTORY_LOAD_FAILED = "Could not load more history. Try again."
/// Said instead of a total computed from a list that is not the whole history.
let HISTORY_TOTALS_INCOMPLETE = "Load the rest of this history to calculate totals."

/// Where a screen's collected history stopped: published by its read beside the rows
/// (`more = HistoryContinuationState(window)`), advanced by "Load more". Complete by default, so a
/// read that has not landed shows no control. Twin of Android `HistoryContinuationState`.
struct HistoryContinuationState: Equatable {
    var complete = true
    var nextCursor: String? = nil
    var failed = false

    init() {}
    init<T>(_ window: CollectedHistory<T>) {
        complete = window.complete
        nextCursor = window.nextCursor
    }
}

/// "Load more": fetches the next window from the unconsumed cursor and appends it INTO the screen's
/// loaded rows (deduplicated by id), so every reader of that state sees them. A refresh that replaced
/// the rows while a fetch was on the wire wins. Renders nothing for a complete history.
struct HistoryContinuation<T>: View {
    @Binding var rows: LoadState<[T]>
    @Binding var state: HistoryContinuationState
    let idOf: (T) -> String
    let fetch: (String) async throws -> CollectedHistory<T>
    @State private var busy = false

    var body: some View {
        if rows.value != nil, !state.complete {
            VStack(alignment: .leading, spacing: 4) {
                if state.failed || state.nextCursor == nil { WriteErrorText(message: HISTORY_LOAD_FAILED) }
                if let cursor = state.nextCursor {
                    Button(busy ? HISTORY_LOADING : HISTORY_LOAD_MORE) {
                        Task { await loadMore(cursor) }
                    }
                    .disabled(busy)
                }
            }
        }
    }

    @MainActor private func loadMore(_ cursor: String) async {
        guard !busy else { return }
        busy = true
        state.failed = false
        defer { busy = false }
        let rereads = PrivateOmitted.shared.rereads
        do {
            let next = try await fetch(cursor)
            guard PrivateOmitted.shared.rereads == rereads else { return }
            // Only append onto the window this continuation was started from.
            guard state.nextCursor == cursor, let current = rows.value else { return }
            rows = .loaded(dedupById(current + next.items, idOf: idOf))
            state = HistoryContinuationState(next)
        } catch is CancellationError {
            return
        } catch {
            if state.nextCursor == cursor { state.failed = true }
        }
    }
}

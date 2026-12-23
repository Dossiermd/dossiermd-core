# Architecture: record explanations

`app/services/record_explanations/` owns authorized source adapters, selected evidence, encrypted
lifecycle, bounded generation and durable worker phases. `app/api/record_explanations.py` exposes
the shared contract; the default-off `record_explanations` flag fails closed when absent.
Reads check a saved result against the AI service's identity call alone
(`lifecycle.resolve_read_context`), which touches no provider; only create, `/capability` and the
worker run the full capability probe (`resolve_operation_context`). The
feature `metrics.py` stages only closed dimensions at root-transaction outcomes; source callers
retain their transaction ownership. Demo seed writes a genuine basic saved result without flags
or model calls. Web's canonical `record-explanations/` reader/pure renderer, Android
`ui/RecordExplanation.kt`, iOS `Screens/RecordExplanation.swift`, and viewer saved section share
source kinds, limits and evidence semantics. Launch qualification remains pending.

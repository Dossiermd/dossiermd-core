import SwiftUI

/// One hub: header (title, linked condition, the hub window via the shared
/// TimeRangeChips, Customize / Share), the responsive tile grid (`hubColumns` from the content
/// width), and edit mode — Add tile, per-tile Edit / Move up / Move down / Size / Remove, one PUT on
/// Save with the layout version, and the 409 "Load theirs / Keep mine" alert. Every number is
/// resolved server-side (POST hub-data); offline, the vaulted layout + last data render read-only.
/// TWIN: android ui/HubScreen.kt, web pages/HubPage.tsx.
struct HubScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let hubId: String
    var openCheckin: Bool = false
    var onHubIdChanged: (String) -> Void = { _ in }
    var onBack: () -> Void = {}
    var nav: HubNav = HubNav()

    @ObservedObject private var refresh = HubsRefresh.shared
    @ObservedObject private var connection = OfflineState.shared

    @State private var hubState: LoadState<HubOut> = .loading
    @State private var hubError: Error? = nil
    @State private var member: LoadState<MemberDto?> = .loading
    @State private var records: LoadState<[RecordOut]> = .loading
    @State private var dataState: LoadState<HubDataOut?> = .loading
    // TWIN: Android HubScreen.dataDenial / web useHubs: pending retries retain scope denial.
    @State private var dataDenial: Error? = nil
    @State private var dataDenialScope: String? = nil
    @State private var dataEpoch: String? = nil
    @State private var scopeAccess: HubAccessState? = nil
    @State private var sel: TimeRangeSel? = nil
    // TWIN: Android HubScreen ↔ web HubPage/HubEditor — retain drafts while capability disables actions.
    @State private var draft: HubDraft? = nil
    @State private var sheet: HubTileSheetState? = nil
    @State private var templatesOpen = false
    @State private var conflict: HubOut? = nil
    @State private var retry = 0
    @State private var dataRetry = 0
    @State private var confirmDelete = false
    @State private var saving = false
    @State private var error: String? = nil

    private var fid: String { session.activeFamilyId }
    private var editable: Bool { canEdit(session) }
    private var canCustomize: Bool { hubCanBuild(editable, session.flag("hub_builder"), "resolved") } // fails closed
    private var tz: String? { hubTz(session.me.timezone, TimeZone.current.identifier) }

    private func effectiveSel(_ hub: HubOut?) -> TimeRangeSel { sel ?? rangeSelOf(hub?.default_window) }

    private func context(_ h: HubOut) -> HubTileContext {
        HubTileContext(
            repo: repo, session: session, familyId: fid, memberId: h.member_id,
            recordId: draft?.recordId ?? h.record_id,
            window: connection.offline ? (resolvedData.map(hubSnapshotRange) ?? effectiveSel(h)) : effectiveSel(h),
            tz: resolvedData?.tz ?? tz, openCheckin: openCheckin, nav: nav,
            memberName: (member.value ?? nil)?.display_name, memberIsSelf: (member.value ?? nil)?.is_self == true, resolvedWindow: resolvedData?.window
        )
    }

    @State private var shortcutProblem: ShortcutProblem? = nil
    private var dataScope: String { "\(session.me.id)|\(fid)|\(hubState.value?.member_id ?? "")" }
    private var denied: Bool {
        (dataDenial != nil && dataDenialScope == dataScope) || scopeAccess?.denied != nil || dataEpoch != scopeAccess?.epoch
    }
    // TWIN: Android HubScreen.resolvedData, web useHubs.useHubData. OfflineFallbackApi also
    // quarantines the person's vaulted windows; a cached success cannot lift this denial.
    private var resolvedData: HubDataOut? { denied ? nil : dataState.value ?? nil }

    private func dataKey(_ hub: HubOut?) -> String {
        let s = effectiveSel(hub)
        return [
            session.me.id, fid, hubId, String(dataRetry), hub?.member_id ?? "", String(hub?.version ?? -1), s.preset, s.start ?? "", s.end ?? "",
            String(refresh.data), String(connection.offline), draft.map { String(previewKey($0.tiles).hashValue) } ?? "saved",
        ].joined(separator: "|")
    }

    var body: some View {
        let hub = hubState.value
        let linked = records.value?.first { $0.id == hub?.record_id }?.title
        ScreenColumn(
            draft?.title ?? hub?.title ?? "Hub",
            // A hub is usually named after its condition: the header doesn't say the name twice.
            eyebrow: [(member.value ?? nil)?.display_name, linked == hub?.title ? nil : linked].compactMap { $0 }.joined(separator: " · "),
            trailing: hub.map { AnyView(headerActions($0)) }
        ) {
            if let h = hub {
                loaded(h)
            } else if hubState.isLoading {
                CenteredLoader()
            } else {
                let gone = (hubError as? ApiError)?.status == 404
                PollReadError(message: hubReadError(hubError), checking: false, retryLabel: "Try again",
                              onRetry: gone ? nil : { retry += 1 })
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .hubAuthorizationChanged).receive(on: DispatchQueue.main)) { _ in
            scopeAccess = repo.hubAccessState(session.me.id, fid, hub?.member_id ?? "")
        }
        .onChange(of: dataScope, initial: true) { _, _ in
            scopeAccess = repo.hubAccessState(session.me.id, fid, hub?.member_id ?? "")
        }
        .task(id: "\(session.me.id)|\(fid)|\(hubId)|\(refresh.layout)|\(connection.offline)|\(retry)") {
            hubState = .loading
            do {
                let h = try await repo.api.hub(fid, hubId)
                guard !Task.isCancelled else { return }
                hubState = .loaded(h)
                hubError = nil
            } catch is CancellationError {
            } catch {
                guard !Task.isCancelled else { return }
                hubError = error
                hubState = .failed(friendlyError(error))
            }
        }
        .loadTask(id: "\(fid)|\(hub?.member_id ?? "")|hub-member", into: $member) {
            guard let mid = hub?.member_id else { return nil }
            return try await repo.api.member(fid, mid)
        }
        .loadTask(id: "\(fid)|\(hub?.member_id ?? "")|\(hub?.record_id ?? "")|hub-record", session: session, flags: [], into: $records) {
            guard let h = hub, h.record_id != nil else { return [] }
            return try await readRecordsOrSaved(repo.api, fid, memberId: h.member_id).rows
        }
        .loadTask(id: dataKey(hub), into: $dataState) {
            guard let h = hub else { return nil }
            let scope = dataScope
            let window = hubWindowOf(effectiveSel(h))
            if let d = draft, d.tiles.isEmpty { return nil }
            var request = draft.map { HubDataRequest(tiles: $0.tiles) } ?? HubDataRequest(hub_id: hubId)
            request.window = window
            request.tz = tz
            do {
                let read = try await repo.readHubData(fid, h.member_id, request)
                try Task.checkCancellation()
                dataDenial = nil
                dataDenialScope = scope
                dataEpoch = read.epoch
                scopeAccess = repo.hubAccessState(session.me.id, fid, h.member_id)
                return read.data
            } catch {
                if Task.isCancelled || error is CancellationError { throw CancellationError() }
                if OfflinePolicy.isSessionRejected(error) {
                    dataDenial = error
                    dataDenialScope = scope
                }
                throw error
            }
        }
        .sheet(item: $sheet) { st in
            if let d = draft, let h = hubState.value {
                HubTileSheet(
                    ctx: context(h),
                    initial: st.tile,
                    existingIds: Set(d.tiles.map(\.id)),
                    onDismiss: { sheet = nil },
                    onSave: { t in
                        guard canCustomize, !saving, !connection.offline else { return }
                        if let cur = draft { draft = applyHubEdit(cur, st.tile == nil ? .Add(t) : .Replace(t)) }
                        sheet = nil
                    }
                )
            }
        }
        .sheet(isPresented: Binding(get: { templatesOpen && canCustomize && !connection.offline }, set: { templatesOpen = $0 })) {
            HubTemplateDialog(repo: repo, familyId: fid, onDismiss: { templatesOpen = false }) { tpl in
                guard canCustomize, !saving, !connection.offline else { return }
                if let h = hubState.value { draft = applyHubEdit(draft ?? draftFrom(h), .ReplaceAll(tpl.tiles)) }
                templatesOpen = false
            }
        }
        .alert(
            HubCopy.CONFLICT_TITLE,
            isPresented: Binding(get: { conflict != nil }, set: { if !$0 { conflict = nil } }),
            presenting: conflict
        ) { theirs in
            Button(HubCopy.KEEP_MINE) {
                guard canCustomize, !saving, !connection.offline else { return }
                let rebased = draft.map { keepMine($0, theirs) }
                draft = rebased
                conflict = nil
                save(rebased)
            }.disabled(!canCustomize || saving || connection.offline)
            Button(HubCopy.LOAD_THEIRS) {
                draft = nil
                conflict = nil
                HubsRefresh.shared.bump(.LAYOUT)
            }.disabled(saving)
        } message: { _ in
            Text("Your changes haven't been saved. Load the version that's there now, or keep yours and save it over theirs.")
        }
        .confirmDialog(
            "Delete \(hubState.value?.title ?? "this hub")?",
            isPresented: $confirmDelete,
            message: "The hub's layout is removed. Your records and readings are not affected.",
            confirmLabel: HubCopy.DELETE_HUB
        ) {
            act({ try await repo.api.deleteHub(fid, hubId) }, after: onBack)
        }
    }

    @ViewBuilder private func headerActions(_ h: HubOut) -> some View {
        HStack(alignment: .top, spacing: 0) {
            FavoriteHubButton(repo: repo, session: session, recordId: h.id, legacyRecordId: h.record_id, memberId: h.member_id,
                              onProblem: { shortcutProblem = $0 })
            if editable && draft == nil {
                HubOverflow(
                    hub: h,
                    enabled: !connection.offline && !saving,
                    onCustomize: canCustomize ? {
                        error = nil
                        draft = draftFrom(h)
                    } : nil,
                    onHide: { act({ _ = try await repo.api.hideHub(fid, h.id) }, after: onBack) },
                    onRevert: { act({ try await revertHub(repo.api, fid, h.id) { HubsRefresh.shared.bump(.LAYOUT) } }, after: onBack) },
                    onDelete: { confirmDelete = true }
                )
            }
        }
    }

    @ViewBuilder private func loaded(_ h: HubOut) -> some View {
        let offline = connection.offline
        let s = effectiveSel(h)
        let tiles = draft?.tiles ?? h.tiles
        let results: [String: TileResult] = Dictionary(
            (resolvedData?.tiles ?? []).map { ($0.tile_id, $0) },
            uniquingKeysWith: { first, _ in first }
        )
        let dataFailed = denied || dataState.error != nil
        if offline {
            if let saved = resolvedData {
                let shown = hubSnapshotRange(saved)
                MutedText("Saved view: \(fmtDate(shown.start))–\(fmtDate(shown.end)). Updated \(fmtInstant(hubInstantMs(saved.generated_at), in: TimeZone(identifier: saved.tz) ?? TimeZone(secondsFromGMT: 0)!)).")
            }
        } else {
            RangeMenu(value: s) { sel = $0 }
        }
        if offline && canCustomize { MutedText(HubCopy.OFFLINE) }
        if let error { Text(error).font(.footnote).foregroundStyle(Color.brandDestructive) }
        if let shortcutProblem {
            MutedText(shortcutProblem.message)
            if let again = shortcutProblem.retry { Button("Try again", action: again) }
        }
        if let d = draft {
            Field(HubCopy.HUB_NAME, text: Binding(
                get: { draft?.title ?? "" },
                set: { v in
                    guard canCustomize, !saving, !connection.offline else { return }
                    if let cur = draft { draft = applyHubEdit(cur, .Retitle(String(v.prefix(120)))) }
                }
            ))
            .disabled(!canCustomize || saving || offline)
            let window = hubWindowOf(s)
            if window != d.defaultWindow {
                Button("Open with this window next time") {
                    guard canCustomize, !saving, !connection.offline else { return }
                    draft = applyHubEdit(d, .SetWindow(window))
                }
                    .font(.subheadline)
                    .disabled(!canCustomize || saving || offline)
            }
            FlowLayout(spacing: 8) {
                Button(HubCopy.SAVE) { save(nil) }
                    .buttonStyle(.brandProminent)
                    .disabled(!canCustomize || saving || offline || d.title.trimmingCharacters(in: .whitespaces).isEmpty)
                Button(HubCopy.ADD_TILE) {
                    guard canCustomize, !saving, !connection.offline else { return }
                    sheet = HubTileSheetState(tile: nil)
                }
                    .buttonStyle(.bordered)
                    .disabled(!canCustomize || saving || offline || d.tiles.count >= HUB_MAX_TILES)
                Button(HubCopy.START_FROM_TEMPLATE) {
                    guard canCustomize, !saving, !connection.offline else { return }
                    templatesOpen = true
                }.disabled(!canCustomize || saving || offline)
                Button(HubCopy.CANCEL) {
                    draft = nil
                    error = nil
                }.disabled(saving)
            }
        }
        if !denied && dataFailed && !tiles.isEmpty {
            PollReadError(message: "Couldn't refresh this hub's numbers.", checking: false, retryLabel: "Try again",
                          onRetry: { dataRetry += 1 })
        }
        if denied {
            MutedText("You don't have access to this.")
        } else if tiles.isEmpty {
            HubEmptyState(
                canCustomize: canCustomize && !offline && !saving,
                onAddFirst: {
                    guard canCustomize, !saving, !connection.offline else { return }
                    if draft == nil { draft = draftFrom(h) }
                    sheet = HubTileSheetState(tile: nil)
                },
                onTemplate: {
                    guard canCustomize, !saving, !connection.offline else { return }
                    if draft == nil { draft = draftFrom(h) }
                    templatesOpen = true
                }
            )
        } else {
            HubGrid(
                tiles: tiles,
                results: results,
                dataFailed: dataFailed,
                dataLoading: dataState.isLoading,
                draft: !canCustomize || saving || offline ? nil : draft,
                ctx: context(h),
                onDraft: { value in
                    guard canCustomize, !saving, !connection.offline else { return }
                    draft = value
                },
                onEditTile: { value in
                    guard canCustomize, !saving, !connection.offline else { return }
                    sheet = HubTileSheetState(tile: value)
                }
            )
        }
    }

    /// One PUT with the draft's version. `override` is the rebased draft from "Keep mine" (the
    /// state write in the same action may not be visible yet).
    private func save(_ override: HubDraft?) {
        guard canCustomize, let d = override ?? draft, !saving, !connection.offline else { return }
        saving = true
        error = nil
        Task {
            let failure = await runFormWrite(key: d.hubId, failure: "Couldn't save this hub.") { _ in
                let result = try await repo.saveHub(fid, d.hubId, d.toUpdate())
                await MainActor.run {
                    switch result {
                    case .Saved(let saved):
                        draft = nil
                        HubsRefresh.shared.bump(.LAYOUT)
                        if saved.id != hubId {
                            HubShortcutFavorites.shared.rememberAliases([hubId: saved.id], session, epoch: HubLauncherShortcuts.sessionEpoch())
                            onHubIdChanged(saved.id)
                        }
                    case .Conflict(let theirs): conflict = theirs
                    case .Offline: error = HubCopy.OFFLINE
                    }
                }
            }
            if let failure { error = failure }
            saving = false
        }
    }

    private func act(_ block: @escaping @Sendable () async throws -> Void, after: @escaping () -> Void) {
        guard editable, !saving, !connection.offline else { return }
        error = nil
        saving = true
        Task {
            let failure = await runFormWrite(key: hubId, failure: "Couldn't change this hub.") { _ in try await block() }
            if let failure { error = failure }
            else {
                HubsRefresh.shared.bump(.LAYOUT)
                after()
            }
            saving = false
        }
    }
}

private struct HubGrid: View {
    let tiles: [HubTile]
    let results: [String: TileResult]
    let dataFailed: Bool
    let dataLoading: Bool
    let draft: HubDraft?
    let ctx: HubTileContext
    let onDraft: (HubDraft) -> Void
    let onEditTile: (HubTile) -> Void

    @State private var width: CGFloat = 0

    var body: some View {
        let bp = hubBreakpoint(Int(width))
        let columns = hubColumns(nil, bp).columns
        // View mode hides kinds whose feature is switched off; edit mode shows everything so it can
        // be removed.
        let shown = draft != nil ? tiles : tiles.filter { tileKindVisible($0.kind, hubFlags(ctx.session)) }
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(hubRows(shown, bp).enumerated()), id: \.offset) { _, row in
                HStack(alignment: .top, spacing: 12) {
                    ForEach(row, id: \.tile.id) { cell in
                        let w = cellWidth(cell.span, columns)
                        cellView(cell)
                            .frame(width: w)
                            .frame(maxWidth: w ?? .infinity, alignment: .leading)
                    }
                    if columns > 1 { Spacer(minLength: 0) }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            GeometryReader { g in
                Color.clear
                    .onAppear { width = g.size.width }
                    .onChange(of: g.size.width) { _, w in width = w }
            }
        )
    }

    /// A cell's width from its span (phone: nil = the column's full width).
    private func cellWidth(_ span: Int, _ columns: Int) -> CGFloat? {
        guard width > 0, columns > 1 else { return nil }
        let unit = (width - 12 * CGFloat(columns - 1)) / CGFloat(columns)
        return unit * CGFloat(span) + 12 * CGFloat(span - 1)
    }

    private func cellView(_ cell: HubCell) -> some View {
        let t = cell.tile
        let result = results[t.id]
        let title = defaultTileTitle(t, result)
        let tileCtx = HubTileContext(
            repo: ctx.repo, session: ctx.session, familyId: ctx.familyId, memberId: ctx.memberId,
            recordId: ctx.recordId, window: rangeSelOf(t.window ?? hubWindowOf(ctx.window)), tz: ctx.tz,
            openCheckin: ctx.openCheckin, nav: ctx.nav, memberName: ctx.memberName, memberIsSelf: ctx.memberIsSelf, resolvedWindow: result?.window ?? ctx.resolvedWindow
        )
        return HubTileFrame(
            title: title,
            tile: t,
            message: tileFrameMessage(t.kind, result, dataFailed, dataLoading: dataLoading),
            editing: draft != nil,
            canMoveUp: draft.map { canMoveUp($0, t.id) } ?? false,
            canMoveDown: draft.map { canMoveDown($0, t.id) } ?? false,
            onEdit: { onEditTile(t) },
            onMoveUp: { if let d = draft { onDraft(applyHubEdit(d, .MoveUp(t.id))) } },
            onMoveDown: { if let d = draft { onDraft(applyHubEdit(d, .MoveDown(t.id))) } },
            onResize: { w, h in if let d = draft { onDraft(applyHubEdit(d, .Resize(t.id, w, h))) } },
            onRemove: { if let d = draft { onDraft(applyHubEdit(d, .Remove(t.id))) } }
        ) {
            HubTileView(tile: t, result: result, title: title, ctx: tileCtx)
        }
    }
}

/// An empty hub: for editors the canonical first-run preview with both starts (A14 — PageSetup
/// itself is bound to an onboarding key and one action); for viewers the plain empty state.
private struct HubEmptyState: View {
    let canCustomize: Bool
    let onAddFirst: () -> Void
    let onTemplate: () -> Void

    var body: some View {
        if canCustomize {
            BlurredPreview(
                title: HubCopy.EMPTY_HUB_TITLE,
                description: HubCopy.EMPTY_BUILD_BODY,
                sample: .CHART,
                icon: "square.grid.2x2"
            ) {
                VStack(spacing: 8) {
                    Button(action: onAddFirst) { Text(HubCopy.ADD_FIRST_TILE).frame(maxWidth: .infinity) }
                        .buttonStyle(.brandProminent)
                    Button(action: onTemplate) { Text(HubCopy.START_FROM_TEMPLATE).frame(maxWidth: .infinity) }
                        .buttonStyle(.bordered)
                }
            }
        } else {
            EmptyState(icon: "square.grid.2x2", title: HubCopy.EMPTY_HUB_TITLE)
        }
    }
}

private struct HubOverflow: View {
    let hub: HubOut
    let enabled: Bool
    let onCustomize: (() -> Void)?
    let onHide: () -> Void
    let onRevert: () -> Void
    let onDelete: () -> Void

    var body: some View {
        let actions = hubActions(hub)
        if onCustomize != nil || !actions.isEmpty {
            Menu {
                Group {
                    if let onCustomize { Button(HubCopy.CUSTOMIZE, action: onCustomize) }
                    if actions.contains("hide") { Button(HubCopy.HIDE_HUB, action: onHide) }
                    if actions.contains("revert") { Button(HubCopy.REVERT_TO_TEMPLATE, action: onRevert) }
                    if actions.contains("delete") { Button(HubCopy.DELETE_HUB, role: .destructive, action: onDelete) }
                }
                .disabled(!enabled)
            } label: {
                Image(systemName: "ellipsis")
                    .foregroundStyle(Color.brandForeground)
                    .frame(minWidth: 44, minHeight: 44)
            }
            .accessibilityLabel("More actions for \(hub.title)")
        }
    }
}

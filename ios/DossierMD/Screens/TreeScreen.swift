import SwiftUI

// Port of android ui/TreeScreen.kt.

/// Family tree — a generational **DAG graph** (like the web) and an accessible
/// degree-grouped **list**, toggleable. The graph lays nodes out by generation
/// (parents above, children below), orders each row by parent barycentre so children
/// sit under their parents, and draws parent/partner connector lines on a Canvas.
struct TreeScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let onOpenPerson: (String) -> Void

    @State private var refresh = 0
    @State private var addOpen = false
    @ObservedObject private var offline = OfflineState.shared
    // Keep the editor's roster mounted through read refreshes, including failed recovery reads.
    // TWIN: Android TreeScreen.kt addMembers; only discard/success ends this form instance.
    @State private var addMembers: [MemberDto]?
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var addAnchor = FocusAnchor()
    @StateObject private var addSheet = FocusPresentation()
    // The person was saved: the form instance ends once its sheet has gone, because removing the
    // sheet's host first would drop the onDismiss that returns focus.
    @State private var addFinished = false
    // The person and their relationship are ONE POST /members (FamilyMemberCreate.relationship),
    // so there is no pending edge for the page to finish. TWIN: Android TreeScreen.kt, web AddMemberDialog.
    @State private var tree: LoadState<TreeResponse> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading
    // The cross-unit tree (this unit merged with every unit reachable via confirmed
    // member links). Only offered as a mode when ≥2 units are present.
    @State private var connected: LoadState<ConnectedTreeResponse> = .loading
    @State private var mode: TreeMode = .Graph
    // The connected (cross-unit) tree renders as a graph by default, with a list toggle.
    @State private var connectedGraph = true

    private var repo: DossierMDRepository { vm.repo }
    private var fid: String { session.activeFamilyId }

    var body: some View {
        let connectedResp = connected.value
        let showConnected = (connectedResp?.units.count ?? 0) >= 2

        // NB: not ScreenColumn — the graph has its own 2-D scroll, which must not be nested
        // inside the standard vertical page scroll. The content sits in a bounded area that
        // fills the rest of the screen; the list/connected-list modes scroll themselves.
        VStack(alignment: .leading, spacing: 12) {
            Text("Family tree")
                .font(.system(.title2, design: .serif))
                .fontWeight(.bold)
                .routeFocusFallback()
            if canEdit(session) {
                Button {
                    openAdd(from: addAnchor)
                } label: {
                    Text("Add person").frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                // Not before the first people read lands: the form needs the roster, and a tap
                // made earlier would open only the "must finish loading" sheet. A failed read
                // leaves it enabled, and that sheet then offers Try again.
                .disabled(members.isLoading)
                .focusReturnTarget(addAnchor, enabled: !members.isLoading)
            }
            // First-run setup takes over the page for a fresh, editable account that has only
            // the signed-in person — parity with the web page, which hides the tree during
            // first-run.
            let memberCount = members.value?.count
            if let memberCount, memberCount <= 1, onboardingActive(session, "people") {
                PageSetup(
                    session: session,
                    pageKey: "people",
                    title: "Add a family member",
                    description: "Track a partner, child, parent — anyone whose health you follow. Your tree and directory fill in like the preview behind this.",
                    primaryLabel: "Add a family member",
                    onPrimary: { openAdd(from: nil) },
                    onSkip: { vm.markOnboarding("people", "skipped") },
                    icon: "person.2"
                )
                Spacer(minLength: 0)
            } else {
                HStack(spacing: 8) {
                    Chip(label: "Graph", selected: mode == .Graph) { mode = .Graph }
                    Chip(label: "List", selected: mode == .List) { mode = .List }
                    if showConnected {
                        Chip(label: "Connected", selected: mode == .Connected) { mode = .Connected }
                    }
                }
                if mode == .Connected, let resp = connectedResp {
                    HStack(spacing: 8) {
                        Chip(label: "Graph", selected: connectedGraph) { connectedGraph = true }
                        Chip(label: "List", selected: !connectedGraph) { connectedGraph = false }
                    }
                    Group {
                        if connectedGraph {
                            FamilyTreeGraph(
                                repo: repo,
                                familyId: fid,
                                data: resp.toGraph(fid),
                                onOpenPerson: onOpenPerson
                            )
                        } else {
                            ScrollView {
                                ContentColumn {
                                    ConnectedTreeList(
                                        repo: repo,
                                        familyId: fid,
                                        resp: resp,
                                        onOpenPerson: onOpenPerson
                                    )
                                }
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    switch tree {
                    case .loading:
                        MutedText("Loading…")
                        Spacer(minLength: 0)
                    case .failed:
                        MutedText("Couldn't load the tree.")
                        Spacer(minLength: 0)
                    case .loaded(let resp):
                        if resp.nodes.isEmpty {
                            MutedText("No tree yet — add relatives to build it.")
                            Spacer(minLength: 0)
                        } else {
                            Group {
                                if mode == .Graph {
                                    FamilyTreeGraph(
                                        repo: repo,
                                        familyId: fid,
                                        data: resp.toGraph(),
                                        onOpenPerson: onOpenPerson
                                    )
                                } else {
                                    ScrollView {
                                        ContentColumn {
                                            TreeList(
                                                repo: repo,
                                                familyId: fid,
                                                resp: resp,
                                                onOpenPerson: onOpenPerson
                                            )
                                        }
                                    }
                                }
                            }
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                        }
                    }
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color.brandBackground)
        // Once we know there's no connected family (≥2 units), keep the selection valid.
        .onChange(of: showConnected) { _, show in
            if !show && mode == .Connected { mode = .Graph }
        }
        .background {
            Group {
            if let roster = addMembers {
            AddMemberDialog(
                members: roster,
                // No implicit anchor (web parity): the person chooses whom they relate to.
                defaultAnchorId: nil,
                onDismiss: { addOpen = false },
                onSave: { member, memberKey in
                    // A throw here keeps the form open with its fields, for a retry under memberKey
                    // (a lost response then replays the person — and their relationship, which rides
                    // in the same body — instead of adding a second one).
                    _ = try await repo.api.createMember(fid, idempotencyKey: memberKey, bodyJson: try formWriteBody(member))
                    guard repo.tokens.formEpoch() == CaptureIdentity.ownerGeneration,
                          CaptureIdentity.familyId == fid else { throw CancellationError() }
                    addFinished = true
                    addOpen = false
                    refresh += 1
                    MembersRefresh.shared.bump() // refresh the top-bar switcher + other member lists
                    if session.onboarding["people"] == nil { vm.markOnboarding("people", "done") }
                },
                writeOwner: formWriteOwner(repo, fid, "new-member", "members", userId: session.me.id),
                isPresented: $addOpen, tokens: repo.tokens)
            .id("\(session.me.id)|\(fid)|add-person")
            .onAppear { if addMembers == nil { addMembers = roster } }
            } else {
                VStack(spacing: 16) {
                    Text("People must finish loading before you can add a person.")
                    Button("Try again") { retryRead { refresh += 1 } }
                    Button("Cancel") { addOpen = false }
                }.padding(24)
                .formPresentation($addOpen)
            }
            }
            // Both forms present themselves (formPresentation); their sheet's onDismiss is this.
            .focusPresented(addSheet)
            .environment(\.formSheetOnDismiss, {
                if addFinished { addFinished = false; addMembers = nil }
                focusHost?.dismissed(addSheet)
            })
        }
        .background {
            // Only once the people read has answered: the form needs the roster.
            if !members.isLoading {
                Color.clear.consumeQuickAdd("person") { if canEdit(session) { openAdd(from: nil) } }
            }
        }
        .onChange(of: fid) { _, _ in
            addOpen = false; addMembers = nil; addFinished = false
            focusHost?.dismissed(addSheet) // its host just went, so no onDismiss follows
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            addOpen = false; addMembers = nil; addFinished = false
        }
        .loadTask(id: "\(fid)|\(refresh)", into: $tree) { try await repo.api.tree(fid) }
        .loadTask(id: "\(fid)|\(refresh)|members", into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)|\(refresh)|connected", into: $connected) { try await repo.api.connectedTree(fid) }
    }

    /// A routed quick-add "Person" claims the shell's Add launch here (no anchor of its own).
    private func openAdd(from launcher: FocusAnchor?) {
        focusHost?.open(addSheet, from: launcher?.target, route: focusRoute)
        if addMembers == nil { addMembers = members.value }
        addOpen = true
    }

}

private enum TreeMode { case Graph, List, Connected }

// --- DAG graph -------------------------------------------------------------

private let NODE_W: CGFloat = 128
private let NODE_H: CGFloat = 60
private let H_GAP: CGFloat = 20
private let V_GAP: CGFloat = 72

/// Normalised graph input so the SAME layout + rendering serves both the single-unit
/// tree and the cross-unit connected tree (mirrors web `lib/treeGraph.ts`).
/// `avatarMemberId` is the person's member id in the *viewing* unit (drives the photo
/// avatar + tap-to-open); a relative who lives only in another unit has none → generated
/// avatar, not tappable, tinted, with a badge naming their family.
private struct GraphPerson {
    let id: String
    let displayName: String
    let generation: Int?
    let isSelf: Bool
    let birthYear: Int?
    let hasPhoto: Bool
    let avatarMemberId: String?
    let badge: String?
}

private struct GraphEdgeN {
    let from: String
    let to: String
    let relationType: String
}

private struct GraphData {
    let nodes: [GraphPerson]
    let edges: [GraphEdgeN]
}

private extension TreeResponse {
    func toGraph() -> GraphData {
        GraphData(
            nodes: nodes.map {
                GraphPerson(
                    id: $0.id,
                    displayName: $0.display_name,
                    generation: $0.generation,
                    isSelf: $0.is_self,
                    birthYear: $0.birth_year,
                    hasPhoto: $0.has_photo,
                    avatarMemberId: $0.id,
                    badge: nil
                )
            },
            edges: edges.map { GraphEdgeN(from: $0.from_member_id, to: $0.to_member_id, relationType: $0.relation_type) }
        )
    }
}

private extension ConnectedTreeResponse {
    func toGraph(_ familyId: String) -> GraphData {
        let unitName = { (id: String) -> String in
            units.first { $0.family_id == id }?.name ?? "another family"
        }
        return GraphData(
            nodes: nodes.map { n in
                let mine = n.representations.first { $0.family_id == familyId }
                let other = n.representations.first { $0.family_id != familyId }.map { unitName($0.family_id) }
                return GraphPerson(
                    id: n.logical_id,
                    displayName: relativeName(n.display_name, other),
                    generation: n.generation,
                    isSelf: n.logical_id == root_logical_id,
                    birthYear: n.birth_year,
                    hasPhoto: mine?.has_photo ?? false,
                    avatarMemberId: mine?.member_id,
                    // The stand-in for a name already says the family.
                    badge: mine == nil && n.display_name?.isEmpty == false ? other : nil
                )
            },
            edges: edges.map { GraphEdgeN(from: $0.from_logical_id, to: $0.to_logical_id, relationType: $0.relation_type) }
        )
    }
}

private struct FamilyTreeGraph: View {
    let repo: DossierMDRepository
    let familyId: String
    let data: GraphData
    let onOpenPerson: (String) -> Void

    var body: some View {
        let placed = data.nodes.filter { $0.generation != nil }
        if placed.isEmpty {
            MutedText("No connected tree yet — switch to List, or add relationships.")
        } else {
            let byGen = Dictionary(grouping: placed) { $0.generation! }
            let ordered = orderGenerations(byGen, data.edges)
            let maxCount = ordered.map { $0.1.count }.max() ?? 1
            let totalW = CGFloat(maxCount) * NODE_W + CGFloat(maxCount - 1) * H_GAP
            // pt coordinates (top-left of each node)
            let pos: [String: CGPoint] = {
                var out: [String: CGPoint] = [:]
                for (gi, entry) in ordered.enumerated() {
                    let list = entry.1
                    let rowW = CGFloat(list.count) * NODE_W + CGFloat(list.count - 1) * H_GAP
                    let startX = (totalW - rowW) / 2
                    for (i, n) in list.enumerated() {
                        out[n.id] = CGPoint(x: startX + CGFloat(i) * (NODE_W + H_GAP), y: CGFloat(gi) * (NODE_H + V_GAP))
                    }
                }
                return out
            }()
            let contentW = totalW
            let contentH = CGFloat(ordered.count) * (NODE_H + V_GAP)

            // The GeometryReader sits outside the scroll so it sees the real viewport width.
            // The scroll content is widened to at least that, and the fixed-width tree is
            // centred inside it — so a tree narrower than the screen is centred, while a wider
            // one collapses the slack to 0 and stays left-aligned + horizontally scrollable.
            GeometryReader { g in
                ScrollView([.horizontal, .vertical]) {
                    ZStack(alignment: .topLeading) {
                        Canvas { context, _ in
                            drawEdges(&context, pos: pos)
                        }
                        .frame(width: contentW, height: contentH)
                        .accessibilityLabel("Family tree diagram; people listed below")
                        ForEach(placed, id: \.id) { n in
                            if let p = pos[n.id] {
                                NodeBox(repo: repo, familyId: familyId, n: n, onOpenPerson: onOpenPerson)
                                    .offset(x: p.x, y: p.y)
                            }
                        }
                    }
                    .frame(width: contentW, height: contentH, alignment: .topLeading)
                    .frame(width: max(contentW, g.size.width), alignment: .top)
                }
            }
        }
    }

    private func drawEdges(_ context: inout GraphicsContext, pos: [String: CGPoint]) {
        let lineColor = Color.brandBorder
        let partnerColor = Color.brandPrimary
        let w: CGFloat = 2
        for e in data.edges {
            guard let a = pos[e.from], let b = pos[e.to] else { continue }
            switch e.relationType {
            case "parent":
                // Orthogonal elbow: down from parent, across, down to child.
                let sx = a.x + NODE_W / 2
                let sy = a.y + NODE_H
                let ex = b.x + NODE_W / 2
                let ey = b.y
                let midY = (sy + ey) / 2
                var path = Path()
                path.move(to: CGPoint(x: sx, y: sy))
                path.addLine(to: CGPoint(x: sx, y: midY))
                path.addLine(to: CGPoint(x: ex, y: midY))
                path.addLine(to: CGPoint(x: ex, y: ey))
                context.stroke(path, with: .color(lineColor), lineWidth: w)
            case "partner":
                var path = Path()
                path.move(to: CGPoint(x: a.x + NODE_W / 2, y: a.y + NODE_H / 2))
                path.addLine(to: CGPoint(x: b.x + NODE_W / 2, y: b.y + NODE_H / 2))
                context.stroke(path, with: .color(partnerColor), lineWidth: w)
            default:
                // sibling links are implied by shared parents; not drawn
                break
            }
        }
    }
}

private struct NodeBox: View {
    let repo: DossierMDRepository
    let familyId: String
    let n: GraphPerson
    let onOpenPerson: (String) -> Void

    var body: some View {
        // A relative who lives only in another unit has no member record here: not tappable,
        // tinted + outlined (mirrors the connected list's dashed cross-unit rows).
        let tappable = n.avatarMemberId != nil
        if tappable {
            Button {
                onOpenPerson(n.avatarMemberId!)
            } label: {
                core(tappable: true)
            }
            .buttonStyle(.plain)
        } else {
            core(tappable: false)
        }
    }

    @ViewBuilder private func core(tappable: Bool) -> some View {
        let tint = Color.brandPrimary
        let borderColor: Color = n.isSelf ? tint : (!tappable ? tint.opacity(0.5) : Color.brandBorder)
        HStack(spacing: 8) {
            MemberAvatar(
                repo: repo,
                familyId: familyId,
                memberId: n.avatarMemberId ?? n.id,
                name: n.displayName,
                hasPhoto: n.hasPhoto,
                size: 34
            )
            VStack(alignment: .leading, spacing: 1) {
                Text(n.displayName + (n.isSelf ? " (you)" : ""))
                    .font(.caption)
                    .fontWeight(.semibold)
                    .lineLimit(1)
                    .truncationMode(.tail)
                let sub = [n.birthYear.map { "b. \($0)" }, n.badge].compactMap { $0 }.joined(separator: " · ")
                if !sub.isEmpty {
                    Text(sub)
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 8)
        .frame(width: NODE_W, height: NODE_H)
        // Opaque so connector lines stay behind; cross-unit people get a faint tint.
        .background(
            RoundedRectangle(cornerRadius: 10)
                .fill(tappable ? Color.brandCard : tint.opacity(0.06))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(borderColor, lineWidth: n.isSelf ? 2 : 1)
        )
        .shadow(color: .black.opacity(0.08), radius: 2, y: 1)
    }
}

/// Order each generation to minimise crossings: iterative barycentre (children align
/// under parents going down; parents align over children going up), partners kept
/// adjacent, and a sibling/partner fallback so a node with no parent edges (e.g. a
/// sibling that was never given shared-parent edges) still sits next to its family.
private func orderGenerations(
    _ byGen: [Int: [GraphPerson]],
    _ edges: [GraphEdgeN]
) -> [(Int, [GraphPerson])] {
    let gens = byGen.keys.sorted()
    var parents: [String: [String]] = [:]
    var children: [String: [String]] = [:]
    var partners: [String: [String]] = [:]
    var siblings: [String: [String]] = [:]
    for e in edges {
        switch e.relationType {
        case "parent":
            children[e.from, default: []].append(e.to)
            parents[e.to, default: []].append(e.from)
        case "partner":
            partners[e.from, default: []].append(e.to)
            partners[e.to, default: []].append(e.from)
        case "sibling":
            siblings[e.from, default: []].append(e.to)
            siblings[e.to, default: []].append(e.from)
        default:
            break
        }
    }
    var order: [Int: [GraphPerson]] = byGen
    func idx(_ g: Int, _ id: String) -> Int {
        order[g]?.firstIndex { $0.id == id } ?? -1
    }

    for iter in 0..<8 {
        let down = iter % 2 == 0
        let seq = down ? gens : gens.reversed()
        for g in seq {
            let list = order[g]!
            let nbrGen = down ? g - 1 : g + 1
            let nbrMap = down ? parents : children
            var base: [String: Double] = [:]
            for (i, n) in list.enumerated() {
                let nbrs: [Int] = order[nbrGen] != nil
                    ? (nbrMap[n.id] ?? []).map { idx(nbrGen, $0) }.filter { $0 >= 0 }
                    : []
                if !nbrs.isEmpty {
                    base[n.id] = Double(nbrs.reduce(0, +)) / Double(nbrs.count)
                } else {
                    let same = ((siblings[n.id] ?? []) + (partners[n.id] ?? []))
                        .map { idx(g, $0) }
                        .filter { $0 >= 0 && $0 != i }
                    base[n.id] = same.isEmpty
                        ? Double(i)
                        : Double(same.reduce(0, +)) / Double(same.count)
                }
            }
            var key: [String: Double] = [:]
            for n in list {
                let mate = (partners[n.id] ?? []).first { m in list.contains { $0.id == m } }
                key[n.id] = mate.map { (base[n.id]! + base[$0]!) / 2.0 } ?? base[n.id]!
            }
            let sorted = list.sorted { a, b in
                let ka = key[a.id]!
                let kb = key[b.id]!
                if ka != kb { return ka < kb }
                return idx(g, a.id) < idx(g, b.id)
            }
            order[g] = pullPartnersAdjacent(sorted, partners)
        }
    }
    return gens.map { ($0, order[$0]!) }
}

private func pullPartnersAdjacent(_ list: [GraphPerson], _ partners: [String: [String]]) -> [GraphPerson] {
    var result: [GraphPerson] = []
    result.reserveCapacity(list.count)
    var placed: Set<String> = []
    for n in list {
        if placed.contains(n.id) { continue }
        result.append(n)
        placed.insert(n.id)
        for pid in partners[n.id] ?? [] {
            if let mate = list.first(where: { $0.id == pid && !placed.contains($0.id) }) {
                result.append(mate)
                placed.insert(mate.id)
            }
        }
    }
    return result
}

// --- degree-grouped list ---------------------------------------------------

/// Internal so Family history lists the subject's relatives with the same rows.
struct TreeList: View {
    let repo: DossierMDRepository
    let familyId: String
    let resp: TreeResponse
    let onOpenPerson: (String) -> Void

    var body: some View {
        let groups = Dictionary(grouping: resp.nodes) { $0.degree }
        VStack(alignment: .leading, spacing: 12) {
            ForEach(groups.keys.compactMap { $0 }.sorted(), id: \.self) { degree in
                DegreeGroup(
                    title: degreeLabel(degree),
                    nodes: groups[degree]!,
                    repo: repo,
                    familyId: familyId,
                    onOpenPerson: onOpenPerson
                )
            }
            // Degree-less people (partners / in-laws like a connected relative's spouse) aren't
            // blood relatives, but most carry a derived `relation` label ("Sister-in-law").
            // Show them in their own group (each row labelled by `relation`) rather than
            // dropping them; only those with no derivable relation at all fall into the
            // generic bucket.
            if let others = groups[Int?.none] {
                let related = others.filter { $0.relation != nil }
                let unrelated = others.filter { $0.relation == nil }
                if !related.isEmpty {
                    DegreeGroup(
                        title: "Partners & in-laws",
                        nodes: related,
                        repo: repo,
                        familyId: familyId,
                        onOpenPerson: onOpenPerson
                    )
                }
                if !unrelated.isEmpty {
                    DegreeGroup(
                        title: "Not blood-related (in this family)",
                        nodes: unrelated,
                        repo: repo,
                        familyId: familyId,
                        onOpenPerson: onOpenPerson
                    )
                }
            }
        }
    }
}

private struct DegreeGroup: View {
    let title: String
    let nodes: [TreeNode]
    let repo: DossierMDRepository
    let familyId: String
    let onOpenPerson: (String) -> Void

    var body: some View {
        SectionCard(title) {
            ForEach(nodes.sorted { ($0.generation ?? 0) < ($1.generation ?? 0) }) { n in
                RowItem(
                    title: n.display_name + (n.is_self ? " (you)" : ""),
                    subtitle: nodeSubtitle(n),
                    onClick: { onOpenPerson(n.id) },
                    leading: {
                        MemberAvatar(
                            repo: repo,
                            familyId: familyId,
                            memberId: n.id,
                            name: n.display_name,
                            hasPhoto: n.has_photo,
                            photoScanStatus: n.photo_scan_status
                        )
                    }
                )
            }
        }
    }
}

// --- connected (cross-unit) family list ------------------------------------

/// The combined cross-family tree (this unit merged with every unit reachable via
/// confirmed member links), shown as a degree-grouped list — parity with the web
/// `ConnectedFamilyCard`. Mirrors its logic exactly: exclude the root, sort by
/// `degree ?? 99`, group by a heading = `relation` ?: (degree → degreeLabel else
/// "In-laws & partners"). A person represented in the current family is clickable
/// (navigates to that member); people who only live in another unit are read-only.
private struct ConnectedTreeList: View {
    let repo: DossierMDRepository
    let familyId: String
    let resp: ConnectedTreeResponse
    let onOpenPerson: (String) -> Void

    var body: some View {
        let unitName = { (id: String) -> String in
            resp.units.first { $0.family_id == id }?.name ?? "another family"
        }
        // A node's heading: its kinship label when known (so partners/in-laws — whose
        // blood `degree` is null — still appear with a meaningful label), else its degree
        // of relatedness, else a catch-all for non-blood people with no derivable label.
        let headingOf = { (n: ConnectedTreeNode) -> String in
            n.relation ?? (n.degree.map { degreeLabel($0) } ?? "In-laws & partners")
        }
        // Relatives beyond yourself, blood relatives first (closest first), then non-blood
        // (degree null: partners/in-laws). Stable within each group (first-seen order).
        let relatives = resp.nodes
            .filter { $0.logical_id != resp.root_logical_id }
            .sorted { ($0.degree ?? 99) < ($1.degree ?? 99) }
        let groups: [(String, [ConnectedTreeNode])] = {
            var out: [(String, [ConnectedTreeNode])] = []
            for n in relatives {
                let h = headingOf(n)
                if let i = out.firstIndex(where: { $0.0 == h }) {
                    out[i].1.append(n)
                } else {
                    out.append((h, [n]))
                }
            }
            return out
        }()

        VStack(alignment: .leading, spacing: 12) {
            MutedText("Relatives across \(resp.units.count) linked families. Add member links on a connection to grow this.")
            if relatives.isEmpty {
                MutedText("No linked relatives yet — confirm member links on a connection.")
            } else {
                ForEach(groups, id: \.0) { heading, people in
                    SectionCard(heading) {
                        ForEach(people) { n in
                            // The representation in the CURRENT family makes the node navigable;
                            // a person who only lives in another unit (e.g. a connected account's
                            // spouse) is shown read-only.
                            let mine = n.representations.first { $0.family_id == familyId }
                            // Which OTHER unit this person comes from (if any), to badge their origin.
                            let otherUnit = n.representations.first { $0.family_id != familyId }.map { unitName($0.family_id) }
                            let name = relativeName(n.display_name, otherUnit)
                            // A person who exists only in another account is outlined (dashed border
                            // + tint) to show they belong to a different family unit.
                            let fromOther = mine == nil
                            let row = RowItem(
                                title: name,
                                subtitle: connectedSubtitle(n, otherUnit),
                                onClick: mine.map { m in { onOpenPerson(m.member_id) } },
                                leading: {
                                    MemberAvatar(
                                        repo: repo,
                                        familyId: familyId,
                                        memberId: mine?.member_id ?? n.logical_id,
                                        name: name,
                                        hasPhoto: false
                                    )
                                }
                            )
                            if fromOther {
                                row
                                    .padding(.horizontal, 8)
                                    .background(
                                        RoundedRectangle(cornerRadius: 8)
                                            .fill(Color.brandPrimary.opacity(0.05))
                                    )
                                    .dashedBorder(Color.brandPrimary.opacity(0.5))
                            } else {
                                row
                            }
                        }
                    }
                }
            }
        }
    }
}

private func connectedSubtitle(_ n: ConnectedTreeNode, _ otherUnitName: String?) -> String {
    let parts = [
        n.birth_year.map { "b. \($0)" },
        n.is_deceased ? "deceased" : nil,
        // The stand-in for a name already says the family.
        n.display_name?.isEmpty == false ? otherUnitName : nil,
    ].compactMap { $0 }
    let joined = parts.joined(separator: " · ")
    return joined.isEmpty ? "Relative" : joined
}

func degreeLabel(_ degree: Int) -> String {
    switch degree {
    case 0: return "You"
    case 1: return "1st-degree relatives"
    case 2: return "2nd-degree relatives"
    case 3: return "3rd-degree relatives"
    default: return "\(degree)th-degree relatives"
    }
}

func nodeSubtitle(_ n: TreeNode) -> String {
    let parts = [
        // Derived kinship relative to the root wins ("Father"), else the stored hint.
        n.relation ?? n.relationship_label,
        n.sex.map { $0.prefix(1).uppercased() + $0.dropFirst() },
        n.birth_year.map { "b. \($0)" },
        n.is_deceased ? "deceased" : nil,
    ].compactMap { $0 }
    let joined = parts.joined(separator: " · ")
    return joined.isEmpty ? "Relative" : joined
}

/// A rounded dashed border — marks connected people who belong to another account.
private extension View {
    func dashedBorder(_ color: Color, radius: CGFloat = 8) -> some View {
        overlay(
            RoundedRectangle(cornerRadius: radius)
                .stroke(color, style: StrokeStyle(lineWidth: 2, dash: [8, 6]))
        )
    }
}

import Foundation

/// Server-Sent Events client for live updates — the "push" half of notifications while
/// the app is open. Subscribes to GET /events and forwards each change's `resource` string.
/// No polling, no Google/FCM/APNs. Tie [connect]/[close] to the foreground lifecycle.
///
/// SSE can't set an Authorization header, so the stream credential rides the query string
/// (which a proxy may log). We never put the access token there: every connection mints a
/// one-use opaque ticket (POST /events/ticket, authed by the bearer machinery) and opens
/// `?ticket=` with it. The server keeps only its hash and admits it once within 60 s;
/// a refused admission is a stream failure that mints again, never a sign-out. A redirect is
/// never followed (`RefuseRedirects`), so a spent ticket cannot reach a second request.
///
/// Port of data/RealtimeClient.kt. OkHttp's `EventSources` becomes a
/// `URLSession.bytes(for:)` line reader, and the reconnect is this loop: on any stream error or
/// EOF a fresh ticket is minted (which is also where an expired access token gets refreshed, via
/// ApiService's 401 handling) and the stream reopens.
///
/// The stream heals itself. A server restart, a proxy 502 or TLS reset, or a half-open socket
/// used to leave the app with no live updates: the socket had a day-long timeout so a dead
/// connection was never noticed, a ticket DossierMD refused was re-asked for every 5 s for ever,
/// and every other failure re-dialled on a fixed pause however often it failed. Now the stream
/// times out after three missed heartbeats, every drop and every mint that could not reach
/// DossierMD waits out a capped, jittered backoff, and a refusal ends the loop. [close] cancels
/// the loop, and a cancelled loop never reconnects. It never bumps `recoveryVersion` — that
/// value must keep meaning a genuine offline→online transition. Twins: Android
/// `data/RealtimeClient.kt`, web `components/RealtimeBridge.tsx` (its `onerror` backoff).
final class RealtimeClient: @unchecked Sendable {
    /// The stream's read timeout: three server heartbeats (`app/api/events.py`
    /// `_HEARTBEAT_SECONDS = 20`). Long enough that one ping delayed by a proxy is not a drop;
    /// short enough that a half-open connection surfaces as a failure — and reconnects — within a
    /// minute rather than never. Twin of Android `STREAM_READ_TIMEOUT_MS`.
    static let streamReadTimeout: TimeInterval = 60

    /// Every resource MainShell's realtime handler reacts to, re-announced through `onResource`
    /// on the first open after a drop — the server keeps no event ids (app/realtime.py), so
    /// nothing replays what was published while the stream was down. Twins: Android
    /// `data/RealtimeClient.kt` `RESYNC_RESOURCES` (which also lists "devices": Android refreshes
    /// its devices list), web `components/RealtimeBridge.tsx` (`missed` → invalidate everything
    /// on reopen). Memberships refreshes only login access; profile reloads /me. Neither refreshes people.
    static let RESYNC_RESOURCES = [
        "notifications", "supplements", "support", "exports", "import-runs", "profile", "measurements", "inbox", "memberships", "shares",
    ]

    /// Capped exponential backoff with equal jitter, on the recovery loop's 2 s → 30 s ladder.
    /// Never below half the step, so a stream that fails instantly cannot spin; spread across the
    /// other half, so every open app does not reconnect in the same instant after a server
    /// restart drops them all at once. `random` is a fraction in 0...1. Twin of Android
    /// `reconnectDelayMs`.
    static func reconnectDelay(
        failures: Int,
        random: () -> Double = { Double.random(in: 0 ... 1) }
    ) -> TimeInterval {
        let step = min(
            OfflinePolicy.recoveryRetryInitial * Double(1 << min(max(failures, 0), 16)),
            OfflinePolicy.recoveryRetryMax
        )
        return step / 2 + random() * step / 2
    }

    /// Long-lived but never silent: the server sends a `ping` event every 20 s. The day-long timeout
    /// this used to have disabled the only detector of a dead half-open connection.
    static func streamSession() -> URLSession {
        let config = URLSessionConfiguration.ephemeral // no on-disk cache or cookie jar
        config.timeoutIntervalForRequest = streamReadTimeout
        config.timeoutIntervalForResource = .greatestFiniteMagnitude
        config.waitsForConnectivity = true
        return URLSession(configuration: config)
    }

    private let api: ApiService
    let client: URLSession
    private let sleep: @Sendable (TimeInterval) async throws -> Void

    /// The running connect loop; nil once closed.
    private(set) var task: Task<Void, Never>?

    init(
        api: ApiService,
        session: URLSession = RealtimeClient.streamSession(),
        sleep: @escaping @Sendable (TimeInterval) async throws -> Void = { seconds in
            try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
        }
    ) {
        self.api = api
        self.client = session
        self.sleep = sleep
    }

    /// The next stream to open re-announces every resource, as after a drop. Cleared only once one
    /// has, so an attempt replaced before it opened leaves it set. Guarded by [resyncLock].
    private var resyncNext = false
    private let resyncLock = NSLock()

    /// A cancelled attempt clears nothing: the pause that cancelled it asked for the next resync.
    private func resynced() {
        resyncLock.lock()
        defer { resyncLock.unlock() }
        if !Task.isCancelled { resyncNext = false }
    }

    /// The shell left the screen: close the stream. A full-screen cover makes the shell disappear and
    /// reappear with no scene-phase change, so whichever connect comes next resyncs — what is
    /// published until then is gone.
    func pause() {
        close()
        resyncLock.lock()
        resyncNext = true
        resyncLock.unlock()
    }

    /// The shell is on screen again: reopen the stream unless it is already running.
    func resume(active: Bool, onResource: @escaping (String) -> Void) {
        guard active, task == nil else { return }
        connect(onResource: onResource)
    }

    func connect(onResource: @escaping (String) -> Void) {
        close()
        resyncLock.lock()
        let resync = resyncNext
        resyncLock.unlock()
        task = Task { [weak self, api, client, sleep] in
            // Consecutive failed attempts in this connection — the backoff step.
            var failures = 0
            // The stream was down (a drop, or an attempt that failed) since it was last up.
            var missed = resync
            while !Task.isCancelled {
                // The server's restore/replay floor for the next reconnect, in seconds.
                var floorSeconds = 0
                let ticket: String?
                do {
                    // Bounded: DNS is outside the socket timeouts, and a mint that never answers
                    // must become a failed attempt that reaches the retry below, not a loop parked
                    // for ever. nil = the deadline won.
                    ticket = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline) {
                        try await api.eventTicket().ticket
                    }
                } catch {
                    if Task.isCancelled { return }
                    // Give up only when DossierMD itself refused in a way asking again cannot
                    // change — the read-only demo account's JSON 403, a server without this
                    // endpoint. Everything else is transient: offline, the proxy's 502 while the
                    // server restarts, a 408 or 429 (they mean "ask again later" whoever sends
                    // them, and a rate-limiting CDN answers a whole fleet reconnecting after a
                    // restart with one), and a 401. A refresh that could not reach DossierMD now
                    // surfaces as URLError(.notConnectedToInternet), but a bare 401 still
                    // surfaces when the session was replaced meanwhile, and an offline unlock mints
                    // with no access token until it re-mints one. A session that really ended
                    // closes this client with the shell. Giving up on these used to mean no stream
                    // at all.
                    //
                    // An appliance's HTML 401/403 is retried (isUnreachable); any other HTML 4xx
                    // still counts as a refusal — a proxy that does not route this path will not
                    // start to mid-session.
                    //
                    // Records being restored (exact JSON 503 restore_replay_pending) or a busy
                    // gate (exact 503 restore_gate_busy) keep the session and wait at least the
                    // server's floor — checked before the generic rules, which stop on any 409.
                    if let floor = recoveryRefusalDelaySeconds(error) {
                        floorSeconds = floor
                    } else if let refusal = error as? ApiError, ![401, 408, 429].contains(refusal.status),
                              !OfflinePolicy.isUnreachable(refusal) {
                        return
                    }
                    ticket = nil
                }
                if let ticket {
                    // close() can land just as the mint answers (while it is still in flight,
                    // withDeadline already threw): a late ticket must not reopen a backgrounded
                    // or replaced stream.
                    if Task.isCancelled { return }
                    var openedAt: ContinuousClock.Instant?
                    do {
                        var comps = URLComponents(
                            url: URL(string: "events", relativeTo: Network.baseURL)!.absoluteURL,
                            resolvingAgainstBaseURL: false
                        )!
                        comps.queryItems = [URLQueryItem(name: "ticket", value: ticket)]
                        var request = URLRequest(url: comps.url!)
                        request.timeoutInterval = RealtimeClient.streamReadTimeout
                        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                        stampClientSignal(&request)
                        // Install identity, same as every ApiService request (see DeviceIdentity).
                        request.setValue(DeviceIdentity.deviceId, forHTTPHeaderField: "X-Device-Id")
                        request.setValue(DeviceIdentity.deviceName, forHTTPHeaderField: "X-Device-Name")

                        let (bytes, response) = try await client.bytes(
                            for: request, delegate: RefuseRedirects.shared
                        )
                        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
                            throw URLError(.badServerResponse)
                        }
                        openedAt = .now
                        // The server keeps no event ids, so whatever it published between the
                        // drop and this reopen is gone: re-announce every resource instead. The
                        // first open of a connect resyncs only after a `pause`.
                        if missed {
                            missed = false
                            self?.resynced()
                            RealtimeClient.RESYNC_RESOURCES.forEach(onResource)
                        }
                        // SSE frames are `event:`/`data:` lines separated by blank lines; only the
                        // data payload carries the {resource, family_id} envelope (mirrors the
                        // Android EventSourceListener, which receives the data field).
                        // The `event:` name of the frame being read (AsyncLineSequence drops the
                        // blank separator lines, so a data line consumes it).
                        var eventType: String?
                        for try await line in bytes.lines {
                            if Task.isCancelled { return }
                            if line.hasPrefix("event:") {
                                eventType = String(line.dropFirst("event:".count))
                                    .trimmingCharacters(in: .whitespaces)
                                continue
                            }
                            guard line.hasPrefix("data:") else { continue }
                            let json = String(line.dropFirst("data:".count))
                                .trimmingCharacters(in: .whitespaces)
                            let frameType = eventType
                            eventType = nil
                            if frameType == "recovery" {
                                // One fixed frame ends the stream while records are restored:
                                //no sign-out, no resource after it, reconnect only
                                // after the floor. An unknown code is ignored.
                                if let floor = recoveryFrameDelaySeconds(json) {
                                    floorSeconds = floor
                                    break
                                }
                                continue
                            }
                            guard !json.isEmpty,
                                  let data = json.data(using: .utf8),
                                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                                  let resource = obj["resource"] as? String,
                                  !resource.isEmpty else { continue }
                            onResource(resource)
                        }
                    } catch {
                        // Dropped, refused (a 502, the 503 of a server without Redis, an expired
                        // ticket's 401) or timed out: reconnect below.
                    }
                    if Task.isCancelled { return }
                    // Only a stream that outlived a whole liveness window proved the server
                    // healthy. A server that accepts and hangs up at once must keep backing off,
                    // not reconnect every second for as long as the app is open.
                    if let openedAt,
                       ContinuousClock.now - openedAt >= .seconds(RealtimeClient.streamReadTimeout) {
                        failures = 0
                    }
                }
                missed = true
                let delay = max(
                    RealtimeClient.reconnectDelay(failures: failures),
                    TimeInterval(floorSeconds)
                )
                failures += 1
                do { try await sleep(delay) } catch { return }
            }
        }
    }

    func close() {
        task?.cancel()
        task = nil
    }
}

/// The stream's per-task delegate: never follow a redirect. The 3xx itself then fails the
/// attempt and the loop mints a fresh ticket; the one-use URL never reaches another request or
/// host. Twin of Android `RealtimeClient`'s `followRedirects(false)`.
final class RefuseRedirects: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    static let shared = RefuseRedirects()

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

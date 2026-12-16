import Foundation

/// The most a server-address check reads of the answer: a policy is a few hundred bytes, and a
/// host the person typed must not make the phone hold an unbounded body.
/// TWIN: Android data/ServerAddress.kt `MAX_PROBE_BYTES`.
let maxProbeBytes = 64 * 1024

/// Whether `baseUrl` answers like a DossierMD server: the public `GET client-policy` returns 200
/// with a JSON object holding `minimum_versions` (ADR-0062). Sends no credentials and follows no
/// redirect, so a check never lands on a host the person did not type. Reads at most
/// ``maxProbeBytes``; a longer answer is not one. False on any failure.
/// TWIN: Android data/ServerAddress.kt `probeServer`.
func probeServer(_ baseUrl: String, session: URLSession = ServerProbe.session) async -> Bool {
    guard let url = URL(string: baseUrl + String(CLIENT_POLICY_PATH.dropFirst())) else { return false }
    var request = URLRequest(url: url)
    stampClientSignal(&request)
    guard let (bytes, response) = try? await session.bytes(for: request),
          (response as? HTTPURLResponse)?.statusCode == 200 else { return false }
    var data = Data()
    do {
        for try await byte in bytes {
            data.append(byte)
            if data.count > maxProbeBytes { return false }
        }
    } catch {
        return false
    }
    guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
    return object["minimum_versions"] is [String: Any]
}

enum ServerProbe {
    /// No cookies, no cache, a 10 s bound, and every redirect refused.
    static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 10
        config.timeoutIntervalForResource = 10
        return URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
    }()

    private final class NoRedirects: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }
}

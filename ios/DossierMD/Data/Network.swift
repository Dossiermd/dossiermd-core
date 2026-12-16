import Foundation

// Port of data/Network.kt. The base URL comes from the server chosen on the sign-in screen
// (`ApiEnvironment`, Data/Environments.swift): a hosted region, the person's own server, or the
// local dev stack in a DEBUG build. Token material lives ONLY in the Keychain (see TokenStore).
//
// The OkHttp interceptor stack maps as follows:
// - `AuthInterceptor` (bearer token on every call except the auth endpoints) and
//   `TokenAuthenticator` (single-flight refresh-then-retry-once on 401; clear the
//   session when the refresh fails) live inside `ApiService.execute` — URLSession
//   has no interceptor chain, so the behaviour moved into the client itself.
// - The client signal (`X-Client: ios`, `X-Client-Version`, `X-Client-Capabilities`) is stamped
//   per-request by `stampClientSignal` in ApiService (Android sends `X-Client: android`).
// - `HttpLoggingInterceptor` has no URLSession equivalent and is not ported
//   (never log tokens/PHI).
enum Network {
    /// Resolved base URL every request (and the SSE stream) is built against.
    static var baseURL: URL {
        URL(string: ApiEnvironment.baseUrl())!
    }

    /// Build the API client — port of `Network.create(tokens)`. With [vault] the client is
    /// the offline read-fallback subclass — the iOS seam for
    /// Android's `DossierMDRepository.wrapOffline` (Swift can't wrap an existing concrete
    /// instance, so the wrapper is built here with the same session config).
    static func create(tokens: TokenStore, vault: OfflineVault? = nil) -> ApiService {
        // Ephemeral: no on-disk response cache or cookie jar, so no health data outlives the
        // session in Library/Caches (LocalPHI.clearAll sweeps what older builds left).
        let config = URLSessionConfiguration.ephemeral
        // Match Android's OkHttp connect/read timeouts (data/Network.kt) so the two clients give
        // up on a dead network at the same point — this was 30s, i.e. 3x slower to notice, and on
        // a five-request session restore that difference is the whole "the app hangs" report.
        // Uploads/downloads (documents, archives) still get generous room: this is an INACTIVITY
        // timer, while the resource timeout below bounds the whole transfer.
        config.timeoutIntervalForRequest = 10
        config.timeoutIntervalForResource = 600
        config.httpAdditionalHeaders = nil // headers are set per-request (X-Client, Authorization)
        let session = URLSession(configuration: config)
        if let vault {
            return OfflineFallbackApi(tokens: tokens, session: session, vault: vault)
        }
        return ApiService(tokens: tokens, session: session)
    }
}

import Foundation
#if canImport(Darwin)
import Darwin
#endif

/// Twin: Android widget/WidgetLockPolicy.kt. Disclosure requires both clocks to allow it.
public struct LockClock: Codable, Equatable {
    public var wallMs: Int64
    public var monotonicMs: Int64
    public var bootId: String?

    public static func now(wallMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000)) -> LockClock {
        #if canImport(Darwin)
        var info = mach_timebase_info_data_t()
        mach_timebase_info(&info)
        let elapsed = Int64(Double(mach_continuous_time()) * Double(info.numer) / Double(info.denom) / 1_000_000)
        var boot = timeval()
        var size = MemoryLayout<timeval>.size
        let readable = sysctlbyname("kern.boottime", &boot, &size, nil, 0) == 0
        return LockClock(wallMs: wallMs, monotonicMs: elapsed,
                         bootId: readable ? "\(boot.tv_sec).\(boot.tv_usec)" : nil)
        #else
        // Linux harness injects its clock; an unknown native boot identity always fails closed.
        return LockClock(wallMs: wallMs, monotonicMs: 0, bootId: nil)
        #endif
    }
}

public struct AppLockDeadline: Codable, Equatable {
    public var backgroundedAtMs: Int64
    public var wallDueAtMs: Int64
    public var monotonicDueAtMs: Int64
    public var bootId: String?
    // Optional so records written by older builds decode, then fail closed.
    public var backgroundMonotonicMs: Int64? = nil

    public func isDue(_ clock: LockClock) -> Bool {
        guard let backgroundMonotonicMs else { return true }
        return clock.monotonicMs < backgroundMonotonicMs || bootId == nil || clock.bootId == nil ||
            bootId != clock.bootId || clock.wallMs < backgroundedAtMs ||
            clock.wallMs >= wallDueAtMs || clock.monotonicMs >= monotonicDueAtMs
    }
}

public func appLockDeadline(_ background: LockClock, timeoutMinutes: Int) -> AppLockDeadline {
    let delay = Int64(max(0, timeoutMinutes)) * 60_000
    return AppLockDeadline(backgroundedAtMs: background.wallMs, wallDueAtMs: background.wallMs + delay,
                           monotonicDueAtMs: background.monotonicMs + delay, bootId: background.bootId,
                           backgroundMonotonicMs: background.monotonicMs)
}

/// Every lock retires earlier PIN/biometric attempts, including a lock while already locked.
public struct UnlockLifecycle {
    public private(set) var epoch: UInt64 = 0
    public mutating func lock() { epoch &+= 1 }
    public func isCurrent(_ attempt: UInt64) -> Bool { attempt == epoch }
}

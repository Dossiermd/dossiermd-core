import argon2
import CryptoKit
import Foundation
import Security

/// TNO Zero-Standing-Key client cryptography (`X-Wing`, `OPAQUE-P256-SHA256`, `X-Vault-Grant`).
///
/// Twin implementations (pinned byte-for-byte on `tests/fixtures/tno_crypto_vectors_v1.json`):
/// - Backend Python: `app/security/{xwing,opaque,vault_grant,envelope}.py`
/// - Web TypeScript: `web/src/lib/tnoCrypto.ts`
/// - Android Kotlin: `android/app/src/main/java/com/dossiermd/security/TnoCrypto.kt`
///
/// Uses Apple `CryptoKit` (`P256`, `Curve25519`, `AES.GCM`, `HKDF`, `HMAC`, `SHA256`) + pinned
/// `P-H-C/phc-winner-argon2` for Argon2id (`iOS 17.0+`). Retains FIPS 203 KAT-verified ML-KEM-768
/// for iOS 17–25 compatibility (`CryptoKit` ML-KEM requires iOS 26).
enum TnoCryptoError: Error {
    case invalidInput(String)
    case authenticationFailed
}

enum TnoCrypto {
    static let mlkem768PkLen = 1184
    static let mlkem768SkLen = 2400
    static let mlkem768CtLen = 1088
    static let xwingPkLen = 1216
    static let xwingCtLen = 1120
    static let argon2TimeCost = 2
    static let argon2MemoryKiB = 19_456
    static let argon2Parallelism = 1
    static let argon2HashLen = 32
    static let opaqueRecordVersion: UInt8 = 0x02
    static let opaqueRecordLen = 130
    static let opaqueKe1Len = 98
    static let opaqueKe2Len = 259
    static let opaqueKe3Len = 32
    static let recoveryWrapV4Version: UInt8 = 0x04
    static let recoveryWrapV4BlobLen = 1 + 16 + 12 + 128 + 16 // 173 B

    private static let mlN = 256
    private static let mlQ = 3329
    private static let mlK = 3
    private static let mlDu = 10
    private static let mlDv = 4
    private static let mlInv128 = 3303
    private static let xwingLabel = Data("\\.//^\\".utf8)
    private static let secretKeyChars = Array("23456789ABCDEFGHJKLMNPQRSTUVWXYZ")

    // MARK: - Encoding & Byte Helpers

    static func bytesToHex(_ data: Data) -> String {
        data.map { String(format: "%02x", $0) }.joined()
    }

    static func hexToBytes(_ hex: String) throws -> Data {
        let clean = hex.trimmingCharacters(in: .whitespacesAndNewlines)
        guard clean.count % 2 == 0 else { throw TnoCryptoError.invalidInput("invalid hex length") }
        var out = Data(capacity: clean.count / 2)
        var idx = clean.startIndex
        while idx < clean.endIndex {
            let next = clean.index(idx, offsetBy: 2)
            guard let b = UInt8(clean[idx..<next], radix: 16) else {
                throw TnoCryptoError.invalidInput("invalid hex byte")
            }
            out.append(b)
            idx = next
        }
        return out
    }

    static func b64uEncode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func b64uDecode(_ text: String) throws -> Data {
        var std = text.trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let pad = (4 - (std.count % 4)) % 4
        if pad > 0 { std += String(repeating: "=", count: pad) }
        guard let d = Data(base64Encoded: std) else {
            throw TnoCryptoError.invalidInput("invalid base64url")
        }
        return d
    }

    static func constantTimeEqual(_ a: Data, _ b: Data) -> Bool {
        guard a.count == b.count else { return false }
        var diff: UInt8 = 0
        for (x, y) in zip(a, b) { diff |= x ^ y }
        return diff == 0
    }

    private static func u16be(_ v: Int) -> Data {
        Data([UInt8((v >> 8) & 0xff), UInt8(v & 0xff)])
    }

    private static func u64be(_ v: UInt64) -> Data {
        var be = v.bigEndian
        return Data(bytes: &be, count: 8)
    }

    private static func uuidToBytes(_ id: String) throws -> Data {
        try hexToBytes(id.replacingOccurrences(of: "-", with: ""))
    }

    // MARK: - FIPS 202 Keccak-f[1600]

    private static let keccakRotc: [UInt64] = [
        1, 3, 6, 10, 15, 21, 28, 36, 45, 55, 2, 14, 27, 41, 56, 8, 25, 43, 62, 18, 39, 61, 20, 44,
    ]
    private static let keccakPiln: [Int] = [
        10, 7, 11, 17, 18, 3, 5, 16, 8, 21, 24, 4, 15, 23, 19, 13, 12, 2, 20, 14, 22, 9, 6, 1,
    ]
    private static let keccakRc: [UInt64] = {
        var rc = [UInt64](repeating: 0, count: 24)
        var r = 1
        for round in 0..<24 {
            var c: UInt64 = 0
            for j in 0..<7 {
                if (r & 1) != 0 { c |= 1 << UInt64((1 << j) - 1) }
                r = ((r << 1) ^ ((r >> 7) * 0x71)) & 0xff
            }
            rc[round] = c
        }
        return rc
    }()

    private static func rotl64(_ x: UInt64, _ s: UInt64) -> UInt64 {
        (x << s) | (x >> (64 - s))
    }

    private static func keccakF1600(_ state: inout [UInt64]) {
        var bc = [UInt64](repeating: 0, count: 5)
        for round in 0..<24 {
            for i in 0..<5 {
                bc[i] = state[i] ^ state[i + 5] ^ state[i + 10] ^ state[i + 15] ^ state[i + 20]
            }
            for i in 0..<5 {
                let t = bc[(i + 4) % 5] ^ rotl64(bc[(i + 1) % 5], 1)
                for j in stride(from: 0, to: 25, by: 5) { state[j + i] ^= t }
            }
            var t = state[1]
            for i in 0..<24 {
                let j = keccakPiln[i]
                let tmp = state[j]
                state[j] = rotl64(t, keccakRotc[i])
                t = tmp
            }
            for j in stride(from: 0, to: 25, by: 5) {
                for i in 0..<5 { bc[i] = state[j + i] }
                for i in 0..<5 { state[j + i] ^= (~bc[(i + 1) % 5]) & bc[(i + 2) % 5] }
            }
            state[0] ^= keccakRc[round]
        }
    }

    private static func keccakSponge(rate: Int, suffix: UInt8, msg: Data, outLen: Int) -> Data {
        let bytes = [UInt8](msg)
        var state = [UInt64](repeating: 0, count: 25)
        var offset = 0
        while offset + rate <= bytes.count {
            for i in stride(from: 0, to: rate, by: 8) {
                var lane: UInt64 = 0
                for b in 0..<8 { lane |= UInt64(bytes[offset + i + b]) << UInt64(8 * b) }
                state[i >> 3] ^= lane
            }
            keccakF1600(&state)
            offset += rate
        }
        var block = [UInt8](repeating: 0, count: rate)
        for idx in 0..<(bytes.count - offset) { block[idx] = bytes[offset + idx] }
        block[bytes.count - offset] = suffix
        block[rate - 1] |= 0x80
        for i in stride(from: 0, to: rate, by: 8) {
            var lane: UInt64 = 0
            for b in 0..<8 { lane |= UInt64(block[i + b]) << UInt64(8 * b) }
            state[i >> 3] ^= lane
        }
        keccakF1600(&state)

        var out = [UInt8](repeating: 0, count: outLen)
        var pos = 0
        while pos < outLen {
            let take = min(rate, outLen - pos)
            for i in 0..<take {
                out[pos + i] = UInt8((state[i >> 3] >> UInt64(8 * (i & 7))) & 0xff)
            }
            pos += take
            if pos < outLen { keccakF1600(&state) }
        }
        return Data(out)
    }

    static func sha3_256(_ msg: Data) -> Data { keccakSponge(rate: 136, suffix: 0x06, msg: msg, outLen: 32) }
    static func sha3_512(_ msg: Data) -> Data { keccakSponge(rate: 72, suffix: 0x06, msg: msg, outLen: 64) }
    static func shake128(_ msg: Data, outLen: Int) -> Data { keccakSponge(rate: 168, suffix: 0x1f, msg: msg, outLen: outLen) }
    static func shake256(_ msg: Data, outLen: Int) -> Data { keccakSponge(rate: 136, suffix: 0x1f, msg: msg, outLen: outLen) }

    // MARK: - FIPS 203 ML-KEM-768 + IETF X-Wing (CryptoKit Curve25519)

    private static func bitrev7(_ xIn: Int) -> Int {
        var res = 0, x = xIn
        for _ in 0..<7 { res = (res << 1) | (x & 1); x >>= 1 }
        return res
    }

    private static func modQ(_ x: Int) -> Int {
        let r = x % mlQ
        return r < 0 ? r + mlQ : r
    }

    private static func powModQ(_ base: Int, _ exp: Int) -> Int {
        var res = 1, b = modQ(base), e = exp
        while e > 0 {
            if (e & 1) != 0 { res = (res * b) % mlQ }
            b = (b * b) % mlQ
            e >>= 1
        }
        return res
    }

    private static let mlZetas: [Int] = (0..<128).map { powModQ(17, bitrev7($0)) }
    private static let mlGammas: [Int] = (0..<128).map { powModQ(17, 2 * bitrev7($0) + 1) }

    private static func ntt(_ f: [Int]) -> [Int] {
        var fHat = f
        var idx = 1, len = 128
        while len >= 2 {
            for start in stride(from: 0, to: mlN, by: 2 * len) {
                let zeta = mlZetas[idx]; idx += 1
                for j in start..<(start + len) {
                    let t = (zeta * fHat[j + len]) % mlQ
                    fHat[j + len] = modQ(fHat[j] - t)
                    fHat[j] = modQ(fHat[j] + t)
                }
            }
            len >>= 1
        }
        return fHat
    }

    private static func invNtt(_ fHat: [Int]) -> [Int] {
        var f = fHat
        var idx = 127, len = 2
        while len <= 128 {
            for start in stride(from: 0, to: mlN, by: 2 * len) {
                let zeta = mlZetas[idx]; idx -= 1
                for j in start..<(start + len) {
                    let t = f[j]
                    f[j] = modQ(t + f[j + len])
                    f[j + len] = modQ(zeta * modQ(f[j + len] - t))
                }
            }
            len <<= 1
        }
        return f.map { ($0 * mlInv128) % mlQ }
    }

    private static func multiplyNtts(_ a: [Int], _ b: [Int]) -> [Int] {
        var out = [Int](repeating: 0, count: mlN)
        for i in 0..<128 {
            let a0 = a[2 * i], a1 = a[2 * i + 1]
            let b0 = b[2 * i], b1 = b[2 * i + 1]
            let g = mlGammas[i]
            out[2 * i] = modQ(a0 * b0 + ((a1 * b1) % mlQ) * g)
            out[2 * i + 1] = modQ(a0 * b1 + a1 * b0)
        }
        return out
    }

    private static func polyAdd(_ a: [Int], _ b: [Int]) -> [Int] { zip(a, b).map { modQ($0 + $1) } }
    private static func polySub(_ a: [Int], _ b: [Int]) -> [Int] { zip(a, b).map { modQ($0 - $1) } }
    private static func compress(_ x: Int, _ d: Int) -> Int { (((x << d) + 1664) / mlQ) & ((1 << d) - 1) }
    private static func decompress(_ y: Int, _ d: Int) -> Int { (mlQ * y + (1 << (d - 1))) >> d }

    private static func byteEncode(_ vals: [Int], _ d: Int) -> Data {
        var out = [UInt8](repeating: 0, count: 32 * d)
        var acc: UInt64 = 0, accBits = 0, pos = 0
        let mask = (UInt64(1) << UInt64(d)) - 1
        for v in vals {
            acc |= (UInt64(v) & mask) << UInt64(accBits)
            accBits += d
            while accBits >= 8 {
                out[pos] = UInt8(acc & 0xff); pos += 1
                acc >>= 8; accBits -= 8
            }
        }
        return Data(out)
    }

    private static func byteDecode(_ data: Data, _ d: Int) -> [Int] {
        var vals = [Int]()
        vals.reserveCapacity(mlN)
        var acc: UInt64 = 0, accBits = 0
        let mask = (UInt64(1) << UInt64(d)) - 1
        for b in data {
            acc |= UInt64(b) << UInt64(accBits)
            accBits += 8
            while accBits >= d && vals.count < mlN {
                let v = Int(acc & mask)
                vals.append(d == 12 ? v % mlQ : v)
                acc >>= UInt64(d); accBits -= d
            }
        }
        return vals
    }

    private static func sampleNtt(_ seed34: Data) -> [Int] {
        var len = 840
        while true {
            let buf = [UInt8](shake128(seed34, outLen: len))
            var out = [Int]()
            out.reserveCapacity(mlN)
            var j = 0
            while out.count < mlN && j + 3 <= buf.count {
                let d1 = Int(buf[j]) | ((Int(buf[j + 1]) & 0x0f) << 8)
                let d2 = (Int(buf[j + 1]) >> 4) | (Int(buf[j + 2]) << 4)
                j += 3
                if d1 < mlQ { out.append(d1) }
                if d2 < mlQ && out.count < mlN { out.append(d2) }
            }
            if out.count == mlN { return out }
            len += 336
        }
    }

    private static func samplePolyCbd2(_ prf: Data) -> [Int] {
        let buf = [UInt8](prf)
        var f = [Int](repeating: 0, count: mlN)
        for i in 0..<128 {
            let b = Int(buf[i])
            let x0 = (b & 1) + ((b >> 1) & 1)
            let y0 = ((b >> 2) & 1) + ((b >> 3) & 1)
            let x1 = ((b >> 4) & 1) + ((b >> 5) & 1)
            let y1 = ((b >> 6) & 1) + ((b >> 7) & 1)
            f[2 * i] = modQ(x0 - y0)
            f[2 * i + 1] = modQ(x1 - y1)
        }
        return f
    }

    private static func prfEta2(_ sigma: Data, _ nonce: UInt8) -> Data {
        shake256(sigma + Data([nonce]), outLen: 128)
    }

    private static func kpkeKeygen(_ d: Data) -> (Data, Data) {
        let g = sha3_512(d + Data([UInt8(mlK)]))
        let rho = Data(g.prefix(32)), sigma = Data(g.suffix(32))
        let aHat = (0..<mlK).map { i in (0..<mlK).map { j in sampleNtt(rho + Data([UInt8(j), UInt8(i)])) } }
        var ctr: UInt8 = 0
        let sHat = (0..<mlK).map { _ -> [Int] in defer { ctr += 1 }; return ntt(samplePolyCbd2(prfEta2(sigma, ctr))) }
        let eHat = (0..<mlK).map { _ -> [Int] in defer { ctr += 1 }; return ntt(samplePolyCbd2(prfEta2(sigma, ctr))) }
        let tHat = (0..<mlK).map { i -> [Int] in
            var acc = [Int](repeating: 0, count: mlN)
            for j in 0..<mlK { acc = polyAdd(acc, multiplyNtts(aHat[i][j], sHat[j])) }
            return polyAdd(acc, eHat[i])
        }
        let ek = tHat.reduce(into: Data()) { $0.append(byteEncode($1, 12)) } + rho
        let dk = sHat.reduce(into: Data()) { $0.append(byteEncode($1, 12)) }
        return (ek, dk)
    }

    private static func kpkeEncrypt(_ ekPke: Data, _ m: Data, _ r: Data) throws -> Data {
        guard ekPke.count == mlkem768PkLen else { throw TnoCryptoError.invalidInput("invalid ek length") }
        var tHat = [[Int]]()
        for i in 0..<mlK {
            let chunk = Data(ekPke[(384 * i)..<(384 * (i + 1))])
            let dec = byteDecode(chunk, 12)
            guard constantTimeEqual(byteEncode(dec, 12), chunk) else {
                throw TnoCryptoError.invalidInput("ML-KEM modulus check failed")
            }
            tHat.append(dec)
        }
        let rho = Data(ekPke.suffix(from: 384 * mlK))
        let atHat = (0..<mlK).map { i in (0..<mlK).map { j in sampleNtt(rho + Data([UInt8(i), UInt8(j)])) } }
        var ctr: UInt8 = 0
        let yHat = (0..<mlK).map { _ -> [Int] in defer { ctr += 1 }; return ntt(samplePolyCbd2(prfEta2(r, ctr))) }
        let e1 = (0..<mlK).map { _ -> [Int] in defer { ctr += 1 }; return samplePolyCbd2(prfEta2(r, ctr)) }
        let e2 = samplePolyCbd2(prfEta2(r, ctr))

        let u = (0..<mlK).map { i -> [Int] in
            var acc = [Int](repeating: 0, count: mlN)
            for j in 0..<mlK { acc = polyAdd(acc, multiplyNtts(atHat[i][j], yHat[j])) }
            return polyAdd(invNtt(acc), e1[i])
        }
        let mu = byteDecode(m, 1).map { decompress($0, 1) }
        var vAcc = [Int](repeating: 0, count: mlN)
        for j in 0..<mlK { vAcc = polyAdd(vAcc, multiplyNtts(tHat[j], yHat[j])) }
        let v = polyAdd(polyAdd(invNtt(vAcc), e2), mu)
        let c1 = u.reduce(into: Data()) { $0.append(byteEncode($1.map { compress($0, mlDu) }, mlDu)) }
        let c2 = byteEncode(v.map { compress($0, mlDv) }, mlDv)
        return c1 + c2
    }

    private static func kpkeDecrypt(_ dkPke: Data, _ ct: Data) -> Data {
        let step = 32 * mlDu
        let c1 = Data(ct.prefix(step * mlK)), c2 = Data(ct.suffix(from: step * mlK))
        let u = (0..<mlK).map { i in
            byteDecode(Data(c1[(i * step)..<((i + 1) * step)]), mlDu).map { decompress($0, mlDu) }
        }
        let v = byteDecode(c2, mlDv).map { decompress($0, mlDv) }
        let sHat = (0..<mlK).map { i in byteDecode(Data(dkPke[(384 * i)..<(384 * (i + 1))]), 12) }
        var acc = [Int](repeating: 0, count: mlN)
        for j in 0..<mlK { acc = polyAdd(acc, multiplyNtts(sHat[j], ntt(u[j]))) }
        let w = polySub(v, invNtt(acc))
        return byteEncode(w.map { compress($0, 1) }, 1)
    }

    struct XWingKeyPair {
        let publicKey: Data
        let seed: Data
        fileprivate let dkM: Data
        fileprivate let skX: Curve25519.KeyAgreement.PrivateKey
    }

    static func xwingKeygenDerand(_ seed: Data) throws -> XWingKeyPair {
        guard seed.count == 32 else { throw TnoCryptoError.invalidInput("X-Wing seed must be 32 bytes") }
        let exp = shake256(seed, outLen: 96)
        let d = Data(exp[0..<32]), z = Data(exp[32..<64]), skXRaw = Data(exp[64..<96])
        let (ekPke, dkPke) = kpkeKeygen(d)
        let dkM = dkPke + ekPke + sha3_256(ekPke) + z
        let skX = try Curve25519.KeyAgreement.PrivateKey(rawRepresentation: skXRaw)
        return XWingKeyPair(publicKey: ekPke + skX.publicKey.rawRepresentation, seed: seed, dkM: dkM, skX: skX)
    }

    static func xwingEncapsDerand(_ pk: Data, _ eseed: Data) throws -> (ciphertext: Data, sharedSecret: Data) {
        guard pk.count == xwingPkLen, eseed.count == 64 else {
            throw TnoCryptoError.invalidInput("invalid X-Wing encaps inputs")
        }
        let pkM = Data(pk.prefix(mlkem768PkLen)), pkXRaw = Data(pk.suffix(32))
        let m = Data(eseed.prefix(32)), ekXRaw = Data(eseed.suffix(32))
        let gOut = sha3_512(m + sha3_256(pkM))
        let ssM = Data(gOut.prefix(32))
        let ctM = try kpkeEncrypt(pkM, m, Data(gOut.suffix(32)))
        let ephPriv = try Curve25519.KeyAgreement.PrivateKey(rawRepresentation: ekXRaw)
        let ctX = ephPriv.publicKey.rawRepresentation
        let peerPub = try Curve25519.KeyAgreement.PublicKey(rawRepresentation: pkXRaw)
        let ssX = try ephPriv.sharedSecretFromKeyAgreement(with: peerPub).withUnsafeBytes { Data($0) }
        let ss = sha3_256(ssM + ssX + ctX + pkXRaw + xwingLabel)
        return (ctM + ctX, ss)
    }

    static func xwingDecaps(_ ct: Data, _ kp: XWingKeyPair) throws -> Data {
        guard ct.count == xwingCtLen else { throw TnoCryptoError.invalidInput("invalid X-Wing ct length") }
        let ctM = Data(ct.prefix(mlkem768CtLen)), ctXRaw = Data(ct.suffix(32))
        let dkPke = Data(kp.dkM[0..<(384 * mlK)])
        let ekPke = Data(kp.dkM[(384 * mlK)..<(768 * mlK + 32)])
        let hEk = Data(kp.dkM[(768 * mlK + 32)..<(768 * mlK + 64)])
        let z = Data(kp.dkM[(768 * mlK + 64)..<kp.dkM.count])
        let mPrime = kpkeDecrypt(dkPke, ctM)
        let gOut = sha3_512(mPrime + hEk)
        let kPrime = Data(gOut.prefix(32))
        let kBar = shake256(z + ctM, outLen: 32)
        let ctPrime = try kpkeEncrypt(ekPke, mPrime, Data(gOut.suffix(32)))
        let ssM = constantTimeEqual(ctM, ctPrime) ? kPrime : kBar
        let peerPub = try Curve25519.KeyAgreement.PublicKey(rawRepresentation: ctXRaw)
        let ssX = try kp.skX.sharedSecretFromKeyAgreement(with: peerPub).withUnsafeBytes { Data($0) }
        let pkX = Data(kp.publicKey.suffix(32))
        return sha3_256(ssM + ssX + ctXRaw + pkX + xwingLabel)
    }

    // MARK: - CryptoKit & Argon2id Primitives

    static func sha256(_ data: Data) -> Data { Data(SHA256.hash(data: data)) }

    static func hmacSha256(key: Data, data: Data) -> Data {
        Data(HMAC<SHA256>.authenticationCode(for: data, using: SymmetricKey(data: key)))
    }

    static func hkdfExtractSha256(ikm: Data, salt: Data = Data()) -> Data {
        Data(HKDF<SHA256>.extract(inputKeyMaterial: SymmetricKey(data: ikm), salt: salt))
    }

    static func hkdfExpandSha256(prk: Data, info: Data, length: Int) -> Data {
        let derived = HKDF<SHA256>.expand(pseudoRandomKey: prk, info: info, outputByteCount: length)
        return derived.withUnsafeBytes { Data($0) }
    }

    static func hkdfSha256(ikm: Data, salt: Data?, info: Data, length: Int) -> Data {
        let derived = HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: ikm),
            salt: salt ?? Data(),
            info: info,
            outputByteCount: length
        )
        return derived.withUnsafeBytes { Data($0) }
    }

    static func argon2idHashRaw(
        password: Data,
        salt: Data,
        timeCost: Int = argon2TimeCost,
        memoryKiB: Int = argon2MemoryKiB,
        parallelism: Int = argon2Parallelism,
        hashLen: Int = argon2HashLen
    ) throws -> Data {
        guard timeCost > 0, memoryKiB >= 8 * parallelism, parallelism > 0, hashLen >= 4 else {
            throw TnoCryptoError.invalidInput("invalid Argon2id parameters")
        }
        var out = Data(count: hashLen)
        let emptyByte: UInt8 = 0
        let rc: Int32 = password.withUnsafeBytes { pwBuf in
            salt.withUnsafeBytes { saltBuf in
                out.withUnsafeMutableBytes { outBuf in
                    withUnsafePointer(to: emptyByte) { emptyPtr in
                        argon2id_hash_raw(
                            UInt32(timeCost),
                            UInt32(memoryKiB),
                            UInt32(parallelism),
                            pwBuf.baseAddress ?? UnsafeRawPointer(emptyPtr),
                            password.count,
                            saltBuf.baseAddress ?? UnsafeRawPointer(emptyPtr),
                            salt.count,
                            outBuf.baseAddress,
                            hashLen
                        )
                    }
                }
            }
        }
        guard rc == 0 else {
            throw TnoCryptoError.invalidInput("Argon2id failed with code \(rc)")
        }
        return out
    }

    static func aesGcmEncrypt(key: Data, nonce: Data, plaintext: Data, aad: Data) throws -> Data {
        let box = try AES.GCM.seal(
            plaintext,
            using: SymmetricKey(data: key),
            nonce: try AES.GCM.Nonce(data: nonce),
            authenticating: aad
        )
        return box.ciphertext + box.tag
    }

    static func aesGcmDecrypt(key: Data, nonce: Data, ciphertextAndTag: Data, aad: Data) throws -> Data {
        guard ciphertextAndTag.count >= 16 else { throw TnoCryptoError.authenticationFailed }
        let ct = ciphertextAndTag.prefix(ciphertextAndTag.count - 16)
        let tag = ciphertextAndTag.suffix(16)
        let box = try AES.GCM.SealedBox(nonce: try AES.GCM.Nonce(data: nonce), ciphertext: ct, tag: tag)
        return try AES.GCM.open(box, using: SymmetricKey(data: key), authenticating: aad)
    }

    // MARK: - Compact BigUInt (Arbitrary-Precision Modular Arithmetic for P-256 OPRF)

    struct BigUInt: Equatable, Comparable {
        var limbs: [UInt32] // little-endian base 2^32

        static let zero = BigUInt([])
        static let one = BigUInt([1])

        init(_ limbs: [UInt32]) {
            var trimmed = limbs
            while let last = trimmed.last, last == 0 { trimmed.removeLast() }
            self.limbs = trimmed
        }

        init(beBytes: Data) {
            var res = BigUInt.zero
            for b in beBytes {
                res = res.mulSmall(256).add(BigUInt([UInt32(b)]))
            }
            self = res
        }

        init(hex: String) {
            self.init(beBytes: (try? TnoCrypto.hexToBytes(hex)) ?? Data())
        }

        func toBeBytes(length: Int) -> Data {
            var out = [UInt8](repeating: 0, count: length)
            for i in 0..<length {
                let bitOffset = i * 8
                let limbIdx = bitOffset / 32
                let shift = bitOffset % 32
                if limbIdx < limbs.count {
                    out[length - 1 - i] = UInt8((limbs[limbIdx] >> shift) & 0xff)
                }
            }
            return Data(out)
        }

        func testBit(_ bit: Int) -> Bool {
            let idx = bit / 32
            guard idx < limbs.count else { return false }
            return ((limbs[idx] >> (bit % 32)) & 1) == 1
        }

        static func < (lhs: BigUInt, rhs: BigUInt) -> Bool {
            if lhs.limbs.count != rhs.limbs.count { return lhs.limbs.count < rhs.limbs.count }
            for i in stride(from: lhs.limbs.count - 1, through: 0, by: -1) {
                if lhs.limbs[i] != rhs.limbs[i] { return lhs.limbs[i] < rhs.limbs[i] }
            }
            return false
        }

        func add(_ rhs: BigUInt) -> BigUInt {
            let n = max(limbs.count, rhs.limbs.count)
            var out = [UInt32](repeating: 0, count: n + 1)
            var carry: UInt64 = 0
            for i in 0..<n {
                let a = i < limbs.count ? UInt64(limbs[i]) : 0
                let b = i < rhs.limbs.count ? UInt64(rhs.limbs[i]) : 0
                let s = a + b + carry
                out[i] = UInt32(s & 0xffffffff)
                carry = s >> 32
            }
            out[n] = UInt32(carry)
            return BigUInt(out)
        }

        func sub(_ rhs: BigUInt) -> BigUInt {
            var out = [UInt32](repeating: 0, count: limbs.count)
            var borrow: Int64 = 0
            for i in 0..<limbs.count {
                let a = Int64(limbs[i])
                let b = i < rhs.limbs.count ? Int64(rhs.limbs[i]) : 0
                var d = a - b - borrow
                if d < 0 { d += (1 << 32); borrow = 1 } else { borrow = 0 }
                out[i] = UInt32(d)
            }
            return BigUInt(out)
        }

        func mulSmall(_ m: UInt32) -> BigUInt {
            guard m != 0, !limbs.isEmpty else { return .zero }
            var out = [UInt32](repeating: 0, count: limbs.count + 1)
            var carry: UInt64 = 0
            for i in 0..<limbs.count {
                let p = UInt64(limbs[i]) * UInt64(m) + carry
                out[i] = UInt32(p & 0xffffffff)
                carry = p >> 32
            }
            out[limbs.count] = UInt32(carry)
            return BigUInt(out)
        }

        func mul(_ rhs: BigUInt) -> BigUInt {
            guard !limbs.isEmpty, !rhs.limbs.isEmpty else { return .zero }
            var out = [UInt32](repeating: 0, count: limbs.count + rhs.limbs.count)
            for i in 0..<limbs.count {
                var carry: UInt64 = 0
                let a = UInt64(limbs[i])
                for j in 0..<rhs.limbs.count {
                    let p = a * UInt64(rhs.limbs[j]) + UInt64(out[i + j]) + carry
                    out[i + j] = UInt32(p & 0xffffffff)
                    carry = p >> 32
                }
                out[i + rhs.limbs.count] = UInt32(carry)
            }
            return BigUInt(out)
        }

        /// Shifts left by fewer than 32 bits into exactly `count` limbs.
        private func shiftedLeft(_ shift: UInt64, count: Int) -> [UInt32] {
            var out = [UInt32](repeating: 0, count: count)
            var carry: UInt64 = 0
            for i in 0..<count {
                let v = (i < limbs.count ? UInt64(limbs[i]) << shift : 0) | carry
                out[i] = UInt32(truncatingIfNeeded: v)
                carry = v >> 32
            }
            return out
        }

        /// Limb-wise long division (Knuth, TAOCP vol. 2, 4.3.1, Algorithm D), keeping the remainder.
        /// A sign-in reduces about 15,000 products: one bit at a time took over a second of a release
        /// build and longer than the whole sign-in deadline in a debug one.
        func mod(_ m: BigUInt) -> BigUInt {
            if self < m { return self }
            let n = m.limbs.count
            // Normalise so the divisor's top bit is set, which keeps each quotient guess within 2.
            let shift = UInt64(m.limbs[n - 1].leadingZeroBitCount)
            let v = m.shiftedLeft(shift, count: n)
            var u = shiftedLeft(shift, count: limbs.count + 1)
            let top = UInt64(v[n - 1]), next = n > 1 ? UInt64(v[n - 2]) : 0
            let base: UInt64 = 1 << 32
            for j in stride(from: limbs.count - n, through: 0, by: -1) {
                let head = (UInt64(u[j + n]) << 32) | UInt64(u[j + n - 1])
                var q = head / top, r = head % top
                let below = n > 1 ? UInt64(u[j + n - 2]) : 0
                while q >= base || q * next > (r << 32) | below {
                    q -= 1
                    r += top
                    if r >= base { break }
                }
                // u[j...j + n] -= q * v
                var carry: UInt64 = 0, borrow: Int64 = 0
                for i in 0..<n {
                    let p = q * UInt64(v[i]) + carry
                    carry = p >> 32
                    let d = Int64(u[i + j]) - borrow - Int64(p & 0xffffffff)
                    u[i + j] = UInt32(truncatingIfNeeded: d)
                    borrow = d < 0 ? 1 : 0
                }
                let d = Int64(u[j + n]) - borrow - Int64(carry)
                u[j + n] = UInt32(truncatingIfNeeded: d)
                if d < 0 { // the guess was one too large: add the divisor back
                    carry = 0
                    for i in 0..<n {
                        let sum = UInt64(u[i + j]) + UInt64(v[i]) + carry
                        u[i + j] = UInt32(truncatingIfNeeded: sum)
                        carry = sum >> 32
                    }
                    u[j + n] = UInt32(truncatingIfNeeded: UInt64(u[j + n]) + carry)
                }
            }
            // Undo the normalising shift.
            var rem = [UInt32](repeating: 0, count: n)
            for i in 0..<n {
                let high = i + 1 < n ? UInt64(u[i + 1]) << 32 : 0
                rem[i] = UInt32(truncatingIfNeeded: (high | UInt64(u[i])) >> shift)
            }
            return BigUInt(rem)
        }

        func modPow(_ exp: BigUInt, _ m: BigUInt) -> BigUInt {
            var res = BigUInt.one
            var b = self.mod(m)
            let totalBits = exp.limbs.count * 32
            for bit in 0..<totalBits {
                if exp.testBit(bit) { res = res.mul(b).mod(m) }
                b = b.mul(b).mod(m)
            }
            return res
        }
    }

    // MARK: - P-256 + RFC 9807 OPAQUE-P256-SHA256

    private static let p256P = BigUInt(hex: "ffffffff00000001000000000000000000000000ffffffffffffffffffffffff")
    private static let p256N = BigUInt(hex: "ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551")
    private static let p256A = p256P.sub(BigUInt([3]))
    private static let p256B = BigUInt(hex: "5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b")
    private static let sswuZ = p256P.sub(BigUInt([10]))
    private static let sqrtExp = BigUInt(hex: "3fffffffc0000000400000000000000000000000400000000000000000000000")
    private static let pMinus2 = p256P.sub(BigUInt([2]))
    private static let nMinus2 = p256N.sub(BigUInt([2]))

    private static let oprfHashDst = Data("HashToGroup-OPRFV1-\u{0000}-P256-SHA256".utf8)
    private static let deriveKeyPairDst = Data("DeriveKeyPairOPRFV1-\u{0000}-P256-SHA256".utf8)
    private static let oprfFinalizeDst = Data("Finalize-OPRFV1-\u{0000}-P256-SHA256".utf8)
    private static let deriveDhKeyPairInfo = Data("OPAQUE-DeriveDiffieHellmanKeyPair".utf8)
    static let opaqueContext = Data("dossiermd-opaque-v2".utf8)
    static let opaqueServerIdentity = Data("dossiermd-server".utf8)

    private static func addModP(_ a: BigUInt, _ b: BigUInt) -> BigUInt {
        let s = a.add(b)
        return s < p256P ? s : s.sub(p256P)
    }

    private static func subModP(_ a: BigUInt, _ b: BigUInt) -> BigUInt {
        a < b ? a.add(p256P).sub(b) : a.sub(b)
    }

    private static func mulModP(_ a: BigUInt, _ b: BigUInt) -> BigUInt { a.mul(b).mod(p256P) }
    private static func invModP(_ a: BigUInt) -> BigUInt { a.modPow(pMinus2, p256P) }

    private static func sqrtModP(_ a: BigUInt) -> BigUInt? {
        let v = a.mod(p256P)
        if v == .zero { return .zero }
        let r = v.modPow(sqrtExp, p256P)
        return mulModP(r, r) == v ? r : nil
    }

    private static func jacDouble(_ x1: BigUInt, _ y1: BigUInt, _ z1: BigUInt) -> (BigUInt, BigUInt, BigUInt) {
        if y1 == .zero || z1 == .zero { return (.one, .one, .zero) }
        let z2 = mulModP(z1, z1)
        let m = mulModP(BigUInt([3]), mulModP(subModP(x1, z2), addModP(x1, z2)))
        let y2 = mulModP(y1, y1)
        let s = mulModP(BigUInt([4]), mulModP(x1, y2))
        let x3 = subModP(mulModP(m, m), addModP(s, s))
        let y4 = mulModP(y2, y2)
        let y3 = subModP(mulModP(m, subModP(s, x3)), mulModP(BigUInt([8]), y4))
        let z3 = addModP(mulModP(y1, z1), mulModP(y1, z1))
        return (x3, y3, z3)
    }

    private static func jacAdd(_ p1: (BigUInt, BigUInt, BigUInt), _ p2: (BigUInt, BigUInt, BigUInt)) -> (BigUInt, BigUInt, BigUInt) {
        let (x1, y1, z1) = p1, (x2, y2, z2) = p2
        if z1 == .zero { return p2 }
        if z2 == .zero { return p1 }
        let z1z1 = mulModP(z1, z1), z2z2 = mulModP(z2, z2)
        let u1 = mulModP(x1, z2z2), u2 = mulModP(x2, z1z1)
        let s1 = mulModP(y1, mulModP(z2, z2z2)), s2 = mulModP(y2, mulModP(z1, z1z1))
        if u1 == u2 { return s1 != s2 ? (.one, .one, .zero) : jacDouble(x1, y1, z1) }
        let h = subModP(u2, u1)
        let i = mulModP(BigUInt([4]), mulModP(h, h))
        let j = mulModP(h, i)
        let r = addModP(subModP(s2, s1), subModP(s2, s1))
        let v = mulModP(u1, i)
        let x3 = subModP(subModP(mulModP(r, r), j), addModP(v, v))
        let y3 = subModP(mulModP(r, subModP(v, x3)), addModP(mulModP(s1, j), mulModP(s1, j)))
        let zSum = addModP(z1, z2)
        let z3 = mulModP(subModP(subModP(mulModP(zSum, zSum), z1z1), z2z2), h)
        return (x3, y3, z3)
    }

    private static func fromJac(_ pt: (BigUInt, BigUInt, BigUInt)) throws -> (BigUInt, BigUInt) {
        guard pt.2 != .zero else { throw TnoCryptoError.invalidInput("infinity point") }
        let zInv = invModP(pt.2)
        let z2 = mulModP(zInv, zInv)
        return (mulModP(pt.0, z2), mulModP(pt.1, mulModP(z2, zInv)))
    }

    private static func p256Mul(_ kIn: BigUInt, _ pt: (BigUInt, BigUInt)) throws -> (BigUInt, BigUInt) {
        let k = kIn.mod(p256N)
        var acc: (BigUInt, BigUInt, BigUInt) = (.one, .one, .zero)
        let addend = (pt.0, pt.1, BigUInt.one)
        for bit in stride(from: 255, through: 0, by: -1) {
            acc = jacDouble(acc.0, acc.1, acc.2)
            if k.testBit(bit) { acc = jacAdd(acc, addend) }
        }
        return try fromJac(acc)
    }

    private static func compressP256(_ pt: (BigUInt, BigUInt)) -> Data {
        Data([pt.1.testBit(0) ? 0x03 : 0x02]) + pt.0.toBeBytes(length: 32)
    }

    private static func decompressP256(_ raw: Data) throws -> (BigUInt, BigUInt) {
        guard raw.count == 33, raw[0] == 0x02 || raw[0] == 0x03 else {
            throw TnoCryptoError.invalidInput("invalid P-256 point")
        }
        let x = BigUInt(beBytes: Data(raw.suffix(32)))
        guard x < p256P else { throw TnoCryptoError.invalidInput("P-256 x out of range") }
        let rhs = addModP(addModP(mulModP(mulModP(x, x), x), mulModP(p256A, x)), p256B)
        guard var y = sqrtModP(rhs) else { throw TnoCryptoError.invalidInput("not on P-256") }
        if (y.testBit(0) ? 1 : 0) != Int(raw[0] & 1) { y = p256P.sub(y) }
        return (x, y)
    }

    private static func expandMessageXmdSha256(_ msg: Data, _ dst: Data, _ lenInBytes: Int) -> Data {
        let ell = (lenInBytes + 31) / 32
        let dstPrime = dst + Data([UInt8(dst.count)])
        let zPad = Data(repeating: 0, count: 64)
        let b0 = sha256(zPad + msg + u16be(lenInBytes) + Data([0]) + dstPrime)
        var bVals = [sha256(b0 + Data([1]) + dstPrime)]
        if ell >= 2 {
            for i in 2...ell {
                let prev = bVals[bVals.count - 1]
                let xored = Data(zip(b0, prev).map { $0 ^ $1 })
                bVals.append(sha256(xored + Data([UInt8(i)]) + dstPrime))
            }
        }
        return Data(bVals.reduce(into: Data()) { $0.append($1) }.prefix(lenInBytes))
    }

    private static func mapToCurveSswuP256(_ uIn: BigUInt) throws -> (BigUInt, BigUInt) {
        let u = uIn.mod(p256P)
        let u2 = mulModP(u, u)
        let tv1 = mulModP(sswuZ, u2)
        let tv2 = addModP(mulModP(tv1, tv1), tv1)
        let x1: BigUInt
        if tv2 == .zero {
            x1 = mulModP(p256B, invModP(mulModP(sswuZ, p256A)))
        } else {
            let negBA = mulModP(p256P.sub(p256B), invModP(p256A))
            x1 = mulModP(negBA, addModP(.one, invModP(tv2)))
        }
        let gx1 = addModP(addModP(mulModP(mulModP(x1, x1), x1), mulModP(p256A, x1)), p256B)
        let x2 = mulModP(tv1, x1)
        let gx2 = addModP(addModP(mulModP(mulModP(x2, x2), x2), mulModP(p256A, x2)), p256B)
        var x: BigUInt, y: BigUInt
        if let y1 = sqrtModP(gx1) {
            x = x1; y = y1
        } else if let y2 = sqrtModP(gx2) {
            x = x2; y = y2
        } else {
            throw TnoCryptoError.invalidInput("SSWU failed")
        }
        if u.testBit(0) != y.testBit(0) { y = p256P.sub(y) }
        return (x, y)
    }

    private static func hashToP256Group(_ msg: Data) throws -> (BigUInt, BigUInt) {
        let uniform = expandMessageXmdSha256(msg, oprfHashDst, 96)
        let u0 = BigUInt(beBytes: Data(uniform[0..<48])).mod(p256P)
        let u1 = BigUInt(beBytes: Data(uniform[48..<96])).mod(p256P)
        let q0 = try mapToCurveSswuP256(u0), q1 = try mapToCurveSswuP256(u1)
        return try fromJac(jacAdd((q0.0, q0.1, .one), (q1.0, q1.1, .one)))
    }

    private static func deriveP256KeyPair(seed: Data, info: Data = deriveDhKeyPairInfo) throws -> BigUInt {
        let deriveInput = seed + u16be(info.count) + info
        for ctr in 0...255 {
            let u = expandMessageXmdSha256(deriveInput + Data([UInt8(ctr)]), deriveKeyPairDst, 48)
            let s = BigUInt(beBytes: u).mod(p256N)
            if s != .zero { return s }
        }
        throw TnoCryptoError.invalidInput("DeriveKeyPair failed")
    }

    private static func p256PublicKeyCompressed(privScalar: BigUInt) throws -> Data {
        let privKey = try P256.KeyAgreement.PrivateKey(rawRepresentation: privScalar.toBeBytes(length: 32))
        return privKey.publicKey.compressedRepresentation
    }

    private static func p256EcdhX(privScalar: BigUInt, peerCompressedPub: Data) throws -> Data {
        let privKey = try P256.KeyAgreement.PrivateKey(rawRepresentation: privScalar.toBeBytes(length: 32))
        let peerPub = try P256.KeyAgreement.PublicKey(compressedRepresentation: peerCompressedPub)
        let shared = try privKey.sharedSecretFromKeyAgreement(with: peerPub)
        return shared.withUnsafeBytes { Data($0) }
    }

    static func generateClientSecretKey() -> String {
        let rnd = [UInt8](randomBytes(24))
        let groups = (0..<4).map { g -> String in
            String((0..<6).map { i in secretKeyChars[Int(rnd[g * 6 + i] & 31)] })
        }
        return "DM3-" + groups.joined(separator: "-")
    }

    static func normalizeClientSecretKey(_ secretKey: String?) -> Data {
        guard let sk = secretKey, !sk.isEmpty else { return Data() }
        let bytes = sk.uppercased().utf8.filter { ($0 >= 0x30 && $0 <= 0x39) || ($0 >= 0x41 && $0 <= 0x5A) }
        return Data(bytes)
    }

    private static func passwordInput(_ password: String, _ secretKey: String?) -> Data {
        let pw = Data(password.precomposedStringWithCompatibilityMapping.utf8)
        let sk = normalizeClientSecretKey(secretKey)
        if sk.isEmpty { return pw }
        return u16be(pw.count) + pw + sk
    }

    private static func normalizeClientIdentity(_ userIdentity: String) -> Data {
        Data(
            userIdentity
                .trimmingCharacters(in: .whitespacesAndNewlines)
                .lowercased()
                .precomposedStringWithCompatibilityMapping
                .utf8
        )
    }

    enum OpaqueKsf: String, Equatable {
        case argon2id
        case identity
    }

    private static func stretchOprfOutput(_ oprfOutput: Data, ksf: OpaqueKsf) throws -> Data {
        switch ksf {
        case .identity:
            return oprfOutput
        case .argon2id:
            return try argon2idHashRaw(
                password: oprfOutput,
                salt: Data(repeating: 0, count: 16),
                timeCost: argon2TimeCost,
                memoryKiB: argon2MemoryKiB,
                parallelism: argon2Parallelism,
                hashLen: argon2HashLen
            )
        }
    }

    private static func expandLabel(secret: Data, label: Data, context: Data, length: Int) -> Data {
        let customLabel = Data("OPAQUE-".utf8) + label
        let hkdfLabel = u16be(length) + Data([UInt8(customLabel.count)]) + customLabel + Data([UInt8(context.count)]) + context
        return hkdfExpandSha256(prk: secret, info: hkdfLabel, length: length)
    }

    private static func cleartextCredentials(
        serverPublicKey: Data,
        clientPublicKey: Data,
        serverIdentity: Data,
        clientIdentity: Data
    ) -> Data {
        let sid = serverIdentity.isEmpty ? serverPublicKey : serverIdentity
        let cid = clientIdentity.isEmpty ? clientPublicKey : clientIdentity
        return serverPublicKey + u16be(sid.count) + sid + u16be(cid.count) + cid
    }

    static func randomP256Scalar() -> BigUInt {
        let nMinus1 = p256N.sub(.one)
        let raw = BigUInt(beBytes: randomBytes(48)).mod(nMinus1)
        return raw.add(.one)
    }

    static func oprfBlind(password: String, secretKey: String? = nil, detBlind: BigUInt? = nil) throws -> (blindScalar: BigUInt, blindedElement: Data) {
        let b = detBlind ?? randomP256Scalar()
        let pt = try hashToP256Group(passwordInput(password, secretKey))
        return (b, compressP256(try p256Mul(b, pt)))
    }

    static func oprfBlindRandom(password: String, secretKey: String? = nil) throws -> (blindScalar: BigUInt, blindedElement: Data) {
        try oprfBlind(password: password, secretKey: secretKey)
    }

    static func oprfFinalize(password: String, blindScalar: BigUInt, evaluatedElement: Data, secretKey: String? = nil) throws -> Data {
        let evalPt = try decompressP256(evaluatedElement)
        let invBlind = blindScalar.modPow(nMinus2, p256N)
        let unblinded = compressP256(try p256Mul(invBlind, evalPt))
        let pwIn = passwordInput(password, secretKey)
        return sha256(u16be(pwIn.count) + pwIn + u16be(unblinded.count) + unblinded + oprfFinalizeDst)
    }

    static func opaqueClientFinishRegistration(
        password: String,
        blindScalar: BigUInt,
        evaluatedElement: Data,
        serverPublicKey: Data,
        userIdentity: String,
        secretKey: String? = nil,
        ksf: OpaqueKsf = .argon2id,
        serverIdentity: Data = opaqueServerIdentity,
        detEnvNonce: Data? = nil
    ) throws -> (registrationRecord: Data, muk: Data) {
        let envN = detEnvNonce ?? randomBytes(32)
        guard envN.count == 32 else { throw TnoCryptoError.invalidInput("envelope nonce must be 32 bytes") }
        _ = try P256.KeyAgreement.PublicKey(compressedRepresentation: serverPublicKey)
        let oprfOut = try oprfFinalize(password: password, blindScalar: blindScalar, evaluatedElement: evaluatedElement, secretKey: secretKey)
        let stretched = try stretchOprfOutput(oprfOut, ksf: ksf)
        let randomizedPwd = hkdfExtractSha256(ikm: oprfOut + stretched)
        let maskingKey = hkdfExpandSha256(prk: randomizedPwd, info: Data("MaskingKey".utf8), length: 32)
        let authKey = hkdfExpandSha256(prk: randomizedPwd, info: envN + Data("AuthKey".utf8), length: 32)
        let exportKey = hkdfExpandSha256(prk: randomizedPwd, info: envN + Data("ExportKey".utf8), length: 32)
        let seed = hkdfExpandSha256(prk: randomizedPwd, info: envN + Data("PrivateKey".utf8), length: 32)
        let clientPriv = try deriveP256KeyPair(seed: seed)
        let clientPub = try p256PublicKeyCompressed(privScalar: clientPriv)
        let clientId = normalizeClientIdentity(userIdentity)
        let cleartext = cleartextCredentials(
            serverPublicKey: serverPublicKey,
            clientPublicKey: clientPub,
            serverIdentity: serverIdentity,
            clientIdentity: clientId
        )
        let authTag = hmacSha256(key: authKey, data: envN + cleartext)
        let envelope = envN + authTag
        let muk = hkdfSha256(ikm: exportKey, salt: nil, info: Data("dm-muk-from-opaque-export-v2".utf8), length: 32)
        return (Data([opaqueRecordVersion]) + clientPub + maskingKey + envelope, muk)
    }

    struct OpaqueClientLoginState {
        let password: String
        let secretKey: String?
        let userIdentity: String
        let serverIdentity: Data
        let context: Data
        let ksf: OpaqueKsf
        let blindScalar: BigUInt
        let clientNonce: Data
        let clientEphPriv: BigUInt
        let ke1: Data
    }

    static func opaqueClientStartLogin(
        password: String,
        userIdentity: String,
        secretKey: String? = nil,
        ksf: OpaqueKsf = .argon2id,
        serverIdentity: Data = opaqueServerIdentity,
        context: Data = opaqueContext,
        detBlind: BigUInt? = nil,
        detNonce: Data? = nil,
        detEphPriv: BigUInt? = nil
    ) throws -> OpaqueClientLoginState {
        let (b, blinded) = try oprfBlind(password: password, secretKey: secretKey, detBlind: detBlind)
        let n = detNonce ?? randomBytes(32)
        guard n.count == 32 else { throw TnoCryptoError.invalidInput("client nonce must be 32 bytes") }
        let eph = detEphPriv ?? randomP256Scalar()
        let cEphPub = try p256PublicKeyCompressed(privScalar: eph)
        return OpaqueClientLoginState(
            password: password,
            secretKey: secretKey,
            userIdentity: userIdentity,
            serverIdentity: serverIdentity,
            context: context,
            ksf: ksf,
            blindScalar: b,
            clientNonce: n,
            clientEphPriv: eph,
            ke1: blinded + n + cEphPub
        )
    }

    static func opaqueClientFinishLogin(_ state: OpaqueClientLoginState, ke2: Data) throws -> (ke3: Data, muk: Data, sessionKey: Data) {
        guard ke2.count == opaqueKe2Len else { throw TnoCryptoError.invalidInput("invalid KE2 length") }
        let evaluated = Data(ke2[0..<33])
        let maskingNonce = Data(ke2[33..<65])
        let maskedResponse = Data(ke2[65..<162])
        let serverEphPubBytes = Data(ke2[194..<227])
        let serverMac = Data(ke2[227..<259])
        let ke2WithoutMac = Data(ke2[0..<227])

        let oprfOut = try oprfFinalize(password: state.password, blindScalar: state.blindScalar, evaluatedElement: evaluated, secretKey: state.secretKey)
        let stretched = try stretchOprfOutput(oprfOut, ksf: state.ksf)
        let randomizedPwd = hkdfExtractSha256(ikm: oprfOut + stretched)
        let maskingKey = hkdfExpandSha256(prk: randomizedPwd, info: Data("MaskingKey".utf8), length: 32)
        let credentialPad = hkdfExpandSha256(prk: maskingKey, info: maskingNonce + Data("CredentialResponsePad".utf8), length: 97)
        let unmasked = Data(zip(maskedResponse, credentialPad).map { $0 ^ $1 })
        let serverStaticPubBytes = Data(unmasked[0..<33])
        let envelope = Data(unmasked[33..<97])
        let envNonce = Data(envelope[0..<32])
        let authTag = Data(envelope[32..<64])

        let authKey = hkdfExpandSha256(prk: randomizedPwd, info: envNonce + Data("AuthKey".utf8), length: 32)
        let exportKey = hkdfExpandSha256(prk: randomizedPwd, info: envNonce + Data("ExportKey".utf8), length: 32)
        let seed = hkdfExpandSha256(prk: randomizedPwd, info: envNonce + Data("PrivateKey".utf8), length: 32)
        let clientStaticPriv = try deriveP256KeyPair(seed: seed)
        let clientStaticPub = try p256PublicKeyCompressed(privScalar: clientStaticPriv)
        let clientId = normalizeClientIdentity(state.userIdentity)
        let cid = clientId.isEmpty ? clientStaticPub : clientId
        let sid = state.serverIdentity.isEmpty ? serverStaticPubBytes : state.serverIdentity

        let cleartext = cleartextCredentials(
            serverPublicKey: serverStaticPubBytes,
            clientPublicKey: clientStaticPub,
            serverIdentity: sid,
            clientIdentity: cid
        )
        let expectedTag = hmacSha256(key: authKey, data: envNonce + cleartext)
        guard constantTimeEqual(authTag, expectedTag) else {
            throw TnoCryptoError.authenticationFailed
        }

        let dh1 = try p256EcdhX(privScalar: state.clientEphPriv, peerCompressedPub: serverEphPubBytes)
        let dh2 = try p256EcdhX(privScalar: state.clientEphPriv, peerCompressedPub: serverStaticPubBytes)
        let dh3 = try p256EcdhX(privScalar: clientStaticPriv, peerCompressedPub: serverEphPubBytes)

        let preamble = Data("OPAQUEv1-".utf8)
            + u16be(state.context.count) + state.context
            + u16be(cid.count) + cid
            + state.ke1
            + u16be(sid.count) + sid
            + ke2WithoutMac
        let prk = hkdfExtractSha256(ikm: dh1 + dh2 + dh3)
        let preambleHash = sha256(preamble)
        let handshakeSecret = expandLabel(secret: prk, label: Data("HandshakeSecret".utf8), context: preambleHash, length: 32)
        let sessionKey = expandLabel(secret: prk, label: Data("SessionKey".utf8), context: preambleHash, length: 32)
        let km2 = expandLabel(secret: handshakeSecret, label: Data("ServerMAC".utf8), context: Data(), length: 32)
        let km3 = expandLabel(secret: handshakeSecret, label: Data("ClientMAC".utf8), context: Data(), length: 32)
        let expectedServerMac = hmacSha256(key: km2, data: preambleHash)
        guard constantTimeEqual(serverMac, expectedServerMac) else {
            throw TnoCryptoError.authenticationFailed
        }
        let ke3 = hmacSha256(key: km3, data: sha256(preamble + serverMac))
        let muk = hkdfSha256(ikm: exportKey, salt: nil, info: Data("dm-muk-from-opaque-export-v2".utf8), length: 32)
        return (ke3, muk, sessionKey)
    }

    // MARK: - Recovery Key Wrap (`0x04` Argon2id, 173 B)

    // One rule for a typed or pasted recovery phrase on every platform: server
    // `app/security/opaque.py` `normalize_recovery_key` ↔ web `tnoCrypto.ts` `normalizeRecoveryKey`
    // ↔ Android `TnoCrypto.normalizeRecoveryKey`, pinned by `recovery_phrase_normalization` in
    // tests/fixtures/tno_crypto_vectors_v1.json. NFKC, then split on this explicit separator set
    // (Unicode White_Space plus U+200B and the byte-order mark U+FEFF; never `isWhitespace`,
    // whose set differs per language) and drop empty words, then lowercase ASCII A-Z only.
    // It works on Unicode scalars: a Character can join a separator to a following combining mark.
    private static let recoveryPhraseSeparators: Set<UInt32> =
        Set<UInt32>([0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0x85, 0xA0, 0x1680, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF])
            .union(0x2000...0x200B)

    static func normalizeRecoveryKey(_ key: String) -> String {
        var out = String.UnicodeScalarView()
        var gap = false
        for scalar in key.precomposedStringWithCompatibilityMapping.unicodeScalars {
            if recoveryPhraseSeparators.contains(scalar.value) {
                gap = !out.isEmpty
                continue
            }
            if gap {
                out.append(" ")
                gap = false
            }
            let isAsciiUpper = (0x41...0x5A).contains(scalar.value)
            out.append(isAsciiUpper ? Unicode.Scalar(UInt8(scalar.value + 0x20)) : scalar)
        }
        return String(out)
    }

    static func wrapRecoveryKeyV4(
        recoveryKey: String,
        familyId: String,
        vkBundle: Data,
        detSalt: Data? = nil,
        detNonce: Data? = nil
    ) throws -> Data {
        guard vkBundle.count == 128 else {
            throw TnoCryptoError.invalidInput("v4 recovery payload must be 128 bytes")
        }
        let salt = detSalt ?? randomBytes(16)
        let nonce = detNonce ?? randomBytes(12)
        guard salt.count == 16, nonce.count == 12 else {
            throw TnoCryptoError.invalidInput("invalid recovery wrap salt/nonce length")
        }
        let normKey = normalizeRecoveryKey(recoveryKey)
        let aesKey = try argon2idHashRaw(
            password: Data(normKey.utf8),
            salt: salt,
            timeCost: argon2TimeCost,
            memoryKiB: argon2MemoryKiB,
            parallelism: argon2Parallelism,
            hashLen: argon2HashLen
        )
        let aad = Data("dm-recovery-v4:\(familyId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased())".utf8)
        let ct = try aesGcmEncrypt(key: aesKey, nonce: nonce, plaintext: vkBundle, aad: aad)
        return Data([recoveryWrapV4Version]) + salt + nonce + ct
    }

    static func unwrapRecoveryKeyV4(
        recoveryKey: String,
        familyId: String,
        blob: Data
    ) throws -> Data {
        guard blob.count == recoveryWrapV4BlobLen, blob[0] == recoveryWrapV4Version else {
            throw TnoCryptoError.invalidInput("invalid v4 recovery wrap blob")
        }
        let salt = Data(blob[1..<17])
        let nonce = Data(blob[17..<29])
        let ct = Data(blob[29..<blob.count])
        let normKey = normalizeRecoveryKey(recoveryKey)
        let aesKey = try argon2idHashRaw(
            password: Data(normKey.utf8),
            salt: salt,
            timeCost: argon2TimeCost,
            memoryKiB: argon2MemoryKiB,
            parallelism: argon2Parallelism,
            hashLen: argon2HashLen
        )
        let aad = Data("dm-recovery-v4:\(familyId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased())".utf8)
        return try aesGcmDecrypt(key: aesKey, nonce: nonce, ciphertextAndTag: ct, aad: aad)
    }

    static func wrapUserPrivateBundle(muk: Data, xwingSeed: Data, ed25519Seed: Data, userId: String, detNonce: Data? = nil) throws -> Data {
        let nonce = detNonce ?? randomBytes(12)
        let key = hkdfSha256(ikm: muk, salt: nil, info: Data("dm-user-bundle-v1|\(userId)".utf8), length: 32)
        let aad = Data("user_keys:\(userId)".utf8)
        let ct = try aesGcmEncrypt(key: key, nonce: nonce, plaintext: xwingSeed + ed25519Seed, aad: aad)
        return Data([1]) + nonce + ct
    }

    static func unwrapUserPrivateBundle(muk: Data, wrapped: Data, userId: String) throws -> (xwingSeed: Data, ed25519Seed: Data) {
        guard wrapped.count == 93, wrapped[0] == 1 else { throw TnoCryptoError.invalidInput("invalid wrapped user bundle") }
        let key = hkdfSha256(ikm: muk, salt: nil, info: Data("dm-user-bundle-v1|\(userId)".utf8), length: 32)
        let aad = Data("user_keys:\(userId)".utf8)
        let pt = try aesGcmDecrypt(key: key, nonce: Data(wrapped[1..<13]), ciphertextAndTag: Data(wrapped[13..<93]), aad: aad)
        return (Data(pt[0..<32]), Data(pt[32..<64]))
    }

    // MARK: - SignedGrantEpoch & X-Vault-Grant

    struct SignedGrantEpochWire: Codable, Hashable {
        let kid: String
        let issuedAt: UInt64
        let expiresAt: UInt64
        let publicKeyB64u: String
        let issuerPublicKeyB64u: String
        let signatureB64u: String

        enum CodingKeys: String, CodingKey {
            case kid
            case issuedAt = "issued_at"
            case expiresAt = "expires_at"
            case publicKeyB64u = "public_key"
            case issuerPublicKeyB64u = "issuer_public_key"
            case signatureB64u = "signature"
        }
    }

    struct VaultKeyBundle: Codable {
        let familyId: String
        let keyEpoch: Int
        let dkStandard: Data
        let dkPrivate: Data?
        let privVaultSeed: Data?
        let privVaultPrivateSeed: Data?
        /// The device holds no private key at all, as opposed to not sending it yet.
        var noPrivateKey: Bool? = nil
    }

    static func verifyGrantEpoch(
        _ epoch: SignedGrantEpochWire,
        pinnedIssuerPublicKey: Data? = nil,
        nowSec: UInt64 = UInt64(max(0, Date().timeIntervalSince1970))
    ) throws -> Data {
        let pk = try b64uDecode(epoch.publicKeyB64u)
        let issuer = try b64uDecode(epoch.issuerPublicKeyB64u)
        let sig = try b64uDecode(epoch.signatureB64u)
        if let pinned = pinnedIssuerPublicKey, !constantTimeEqual(issuer, pinned) {
            throw TnoCryptoError.authenticationFailed
        }
        guard 0 < epoch.issuedAt && epoch.issuedAt <= epoch.expiresAt && (epoch.expiresAt - epoch.issuedAt) <= 86_400 else {
            throw TnoCryptoError.authenticationFailed
        }
        let minValid = epoch.issuedAt >= 300 ? (epoch.issuedAt - 300) : 0
        let maxValid = epoch.expiresAt <= UInt64.max - 300 ? (epoch.expiresAt + 300) : UInt64.max
        guard nowSec >= minValid && nowSec <= maxValid else {
            throw TnoCryptoError.authenticationFailed
        }
        let msg = Data("dm-grant-epoch-v1|".utf8) + Data(epoch.kid.utf8) + u64be(epoch.issuedAt) + u64be(epoch.expiresAt) + pk
        guard ed25519Verify(issuer, msg, sig) else {
            throw TnoCryptoError.authenticationFailed
        }
        return pk
    }

    static func sealVaultGrant(
        epoch: SignedGrantEpochWire,
        bundle: VaultKeyBundle,
        bearerToken: String,
        method: String,
        path: String,
        timestamp: UInt64,
        pinnedIssuerPublicKey: Data? = nil,
        detEseed: Data? = nil,
        detNonce: Data? = nil
    ) throws -> String {
        let epochPk = try verifyGrantEpoch(epoch, pinnedIssuerPublicKey: pinnedIssuerPublicKey, nowSec: timestamp)
        let (kemCt, ss) = try xwingEncapsDerand(epochPk, detEseed ?? randomBytes(64))
        let nonce = detNonce ?? randomBytes(12)
        let tokenHash = sha256(Data(bearerToken.utf8))
        let cleanPath = path.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? path
        let aad = Data("dm-vault-grant-v1|".utf8) + Data(epoch.kid.utf8) + u64be(timestamp) + tokenHash + Data("|\(method.trimmingCharacters(in: .whitespaces).uppercased())|\(cleanPath)".utf8)
        let aeadKey = hkdfSha256(ikm: ss, salt: nil, info: Data("dm-grant-aead-v1|".utf8) + aad, length: 32)
        var flags: UInt8 = 0
        var payload = bundle.dkStandard
        if let priv = bundle.dkPrivate { flags |= 0x01; payload += priv }
        if let pv = bundle.privVaultSeed { flags |= 0x02; payload += pv }
        if let pvp = bundle.privVaultPrivateSeed { flags |= 0x04; payload += pvp }
        if bundle.noPrivateKey == true { flags |= 0x08 }
        let header = Data([1]) + (try uuidToBytes(bundle.familyId)) + u16be(bundle.keyEpoch) + Data([flags])
        let ct = try aesGcmEncrypt(key: aeadKey, nonce: nonce, plaintext: header + payload, aad: aad)
        return b64uEncode(Data([1]) + Data(epoch.kid.utf8) + u64be(timestamp) + kemCt + nonce + ct)
    }

    // MARK: - Envelope v2.1, v3 & Blind Index

    /// An encrypted field's context: `label:rowId|column` (ADR-0067). Twin of the server's
    /// `app/security/field_aad.py` `field_context_str`, web `fieldContext` in `lib/tnoCrypto.ts`
    /// and Android `TnoCrypto.fieldContext`, pinned by `field_context` in
    /// tests/fixtures/tno_crypto_vectors_v1.json. A blob moved to a sibling column fails.
    static func fieldContext(label: String, rowId: String, column: String) throws -> String {
        func matches(_ value: String, allowHyphen: Bool) -> Bool {
            guard let first = value.unicodeScalars.first, ("a"..."z").contains(first) else { return false }
            return value.unicodeScalars.allSatisfy { c in
                ("a"..."z").contains(c) || ("0"..."9").contains(c) || c == "_" || (allowHyphen && c == "-")
            }
        }
        guard matches(label, allowHyphen: true) else { throw TnoCryptoError.invalidInput("invalid AAD label") }
        guard matches(column, allowHyphen: false) else { throw TnoCryptoError.invalidInput("invalid AAD column") }
        guard !rowId.isEmpty, !rowId.contains("|") else { throw TnoCryptoError.invalidInput("invalid AAD row id") }
        return "\(label):\(rowId)|\(column)"
    }

    static func decryptEnvelopeV21(familyId: String, slotKey: Data, blob: Data, context: String) throws -> Data {
        guard blob.count >= 32, blob[0] == 0x21 else { throw TnoCryptoError.invalidInput("not v2.1") }
        let header = Data(blob[0..<4])
        let fullAad = header + Data("|\(familyId)|\(context)".utf8)
        let subkey = hkdfSha256(ikm: slotKey, salt: nil, info: Data("dossiermd/envelope/v2.1|".utf8) + fullAad, length: 32)
        return try aesGcmDecrypt(key: subkey, nonce: Data(blob[4..<16]), ciphertextAndTag: Data(blob[16..<blob.count]), aad: fullAad)
    }

    static func decapsulateBatchDek(kemCiphertext: Data, commitTag: Data, keypair: XWingKeyPair, familyId: String, batchId: String, slot: UInt8 = 1) throws -> Data {
        let ss = try xwingDecaps(kemCiphertext, keypair)
        let binding = Data("\(familyId)|".utf8) + Data([slot]) + (try uuidToBytes(batchId))
        let batchDek = hkdfSha256(ikm: ss, salt: nil, info: Data("dossiermd/envelope/v3/batch-dek|".utf8) + binding, length: 32)
        let expectedCommit = hkdfSha256(ikm: ss, salt: nil, info: Data("dossiermd/envelope/v3/batch-commit|".utf8) + binding, length: 32)
        guard constantTimeEqual(commitTag, expectedCommit) else { throw TnoCryptoError.authenticationFailed }
        return batchDek
    }

    static func decryptEnvelopeV3(familyId: String, batchDek: Data, blob: Data, context: String) throws -> Data {
        guard blob.count >= 46, blob[0] == 0x03 else { throw TnoCryptoError.invalidInput("not v3") }
        let header = Data(blob[0..<18])
        let fullAad = header + Data("|\(familyId)|\(context)".utf8)
        let subkey = hkdfSha256(ikm: batchDek, salt: nil, info: Data("dossiermd/envelope/v3/row|".utf8) + fullAad, length: 32)
        return try aesGcmDecrypt(key: subkey, nonce: Data(blob[18..<30]), ciphertextAndTag: Data(blob[30..<blob.count]), aad: fullAad)
    }

    static func computeBlindIndex(dkStandard: Data, domain: String, value: String) -> String {
        let key = hkdfSha256(ikm: dkStandard, salt: nil, info: Data("dossiermd/blind-index/v1|\(domain)".utf8), length: 32)
        let mac = hmacSha256(key: key, data: Data(value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased().utf8))
        return bytesToHex(mac)
    }

    // MARK: - Ed25519 Signing, X-Wing Key Wrapping & 72h Recovery Escrow

    static func ed25519PublicKeyFromSeed(_ seed32: Data) throws -> Data {
        let sk = try Curve25519.Signing.PrivateKey(rawRepresentation: seed32)
        return sk.publicKey.rawRepresentation
    }

    static func ed25519Sign(_ seed32: Data, _ msg: Data) throws -> Data {
        let sk = try Curve25519.Signing.PrivateKey(rawRepresentation: seed32)
        return try sk.signature(for: msg)
    }

    static func ed25519Verify(_ pub32: Data, _ msg: Data, _ sig64: Data) -> Bool {
        guard pub32.count == 32, sig64.count == 64,
              let pubKey = try? Curve25519.Signing.PublicKey(rawRepresentation: pub32) else {
            return false
        }
        return pubKey.isValidSignature(sig64, for: msg)
    }

    static func randomBytes(_ count: Int) -> Data {
        guard count > 0 else { return Data() }
        var out = Data(count: count)
        let status = out.withUnsafeMutableBytes { buf -> OSStatus in
            guard let base = buf.baseAddress else { return errSecParam }
            return SecRandomCopyBytes(kSecRandomDefault, count, base)
        }
        precondition(status == errSecSuccess, "SecRandomCopyBytes failed with status \(status)")
        return out
    }

    static func xwingEncaps(_ pk: Data) throws -> (ciphertext: Data, sharedSecret: Data) {
        try xwingEncapsDerand(pk, randomBytes(64))
    }

    static func wrapKeyToXwing(recipientPubKey: Data, secretBytes: Data, aad: Data) throws -> Data {
        guard (32...256).contains(secretBytes.count) else { throw TnoCryptoError.invalidInput("invalid secretBytes length") }
        let (ct, ss) = try xwingEncaps(recipientPubKey)
        let wrapKey = hkdfSha256(ikm: ss, salt: nil, info: Data("dm-xwing-keywrap-v3|".utf8) + aad, length: 32)
        let nonce = randomBytes(12)
        let body = try aesGcmEncrypt(key: wrapKey, nonce: nonce, plaintext: secretBytes, aad: aad)
        return ct + nonce + body
    }

    static func unwrapKeyFromXwing(recipientKeypair: XWingKeyPair, wrapped: Data, aad: Data) throws -> Data {
        guard wrapped.count >= xwingCtLen + 12 + 32 + 16 else { throw TnoCryptoError.invalidInput("invalid X-Wing wrapped bundle") }
        let ct = Data(wrapped[0..<xwingCtLen])
        let nonce = Data(wrapped[xwingCtLen..<(xwingCtLen + 12)])
        let body = Data(wrapped[(xwingCtLen + 12)..<wrapped.count])
        let ss = try xwingDecaps(ct, recipientKeypair)
        let wrapKey = hkdfSha256(ikm: ss, salt: nil, info: Data("dm-xwing-keywrap-v3|".utf8) + aad, length: 32)
        return try aesGcmDecrypt(key: wrapKey, nonce: nonce, ciphertextAndTag: body, aad: aad)
    }

    private static let base32Alphabet = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")

    /// RFC 4648 base32 (unpadded, uppercase `A-Z2-7`).
    static func base32Encode(_ data: Data) -> String {
        var out = ""
        out.reserveCapacity((data.count * 8 + 4) / 5)
        var buffer: UInt32 = 0
        var bitsLeft = 0
        for byte in data {
            buffer = (buffer << 8) | UInt32(byte)
            bitsLeft += 8
            while bitsLeft >= 5 {
                bitsLeft -= 5
                out.append(base32Alphabet[Int((buffer >> bitsLeft) & 0x1f)])
            }
        }
        if bitsLeft > 0 {
            out.append(base32Alphabet[Int((buffer << (5 - bitsLeft)) & 0x1f)])
        }
        return out
    }

    /// Server-key fingerprint:
    /// `RFC4648-base32(SHA-256("dm-server-keys-v1|" || issuer_pk(32) || pub_recovery(1216)))[:32]`,
    /// formatted as 8 groups of 4 joined by `-`.
    /// TWIN: web `tnoCrypto.ts` `serverKeyFingerprint` ↔ Android `TnoCrypto.kt` `serverKeyFingerprint`.
    static func serverKeyFingerprint(issuerPk: Data, pubRecovery: Data) throws -> String {
        guard issuerPk.count == 32, pubRecovery.count == xwingPkLen else {
            throw TnoCryptoError.invalidInput("invalid server key lengths for fingerprint")
        }
        let digest = sha256(Data("dm-server-keys-v1|".utf8) + issuerPk + pubRecovery)
        let raw = Array(base32Encode(digest).prefix(32))
        return stride(from: 0, to: 32, by: 4).map { String(raw[$0..<($0 + 4)]) }.joined(separator: "-")
    }

    /// Recovery escrow v4: 1286-byte owner-bound blob sealed to `Pub_Recovery`.
    /// Plaintext (138B) = `"DMRE"(4) || 0x04(1) || 0x00(1) || family_id(16) || owner_user_id(16)
    ///                   || contact_hash(32) || min_delay_seconds(u32be) || dk_standard(32) || priv_vault_seed(32)`.
    static let recoveryEscrowV4BlobLen = xwingCtLen + 12 + 138 + 16 // 1286 B
    static let defaultRecoveryMinDelaySeconds: UInt32 = 259_200 // 72 h

    static func recoveryContactHash(_ email: String) -> Data {
        let normalized = email
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .precomposedStringWithCompatibilityMapping
        return sha256(Data("dm-recovery-contact-v1|\(normalized)".utf8))
    }

    static func sealTier1ToRecovery(
        pubRecovery: Data,
        familyId: String,
        ownerUserId: String,
        ownerEmail: String,
        dkStandard: Data,
        privVaultSeed: Data,
        minDelaySeconds: UInt32 = defaultRecoveryMinDelaySeconds,
        detEseed: Data? = nil,
        detNonce: Data? = nil
    ) throws -> Data {
        guard pubRecovery.count == xwingPkLen, dkStandard.count == 32, privVaultSeed.count == 32 else {
            throw TnoCryptoError.invalidInput("invalid recovery escrow inputs")
        }
        let fid = familyId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let uid = ownerUserId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let fidBytes = try uuidToBytes(fid)
        let uidBytes = try uuidToBytes(uid)
        guard fidBytes.count == 16, uidBytes.count == 16 else {
            throw TnoCryptoError.invalidInput("invalid UUID for recovery escrow")
        }
        let contactHash = recoveryContactHash(ownerEmail)
        var delayBe = minDelaySeconds.bigEndian
        let delayBytes = Data(bytes: &delayBe, count: 4)
        var plaintext = Data(capacity: 138)
        plaintext.append(Data("DMRE".utf8))
        plaintext.append(0x04)
        plaintext.append(0x00)
        plaintext.append(fidBytes)
        plaintext.append(uidBytes)
        plaintext.append(contactHash)
        plaintext.append(delayBytes)
        plaintext.append(dkStandard)
        plaintext.append(privVaultSeed)
        let (ct, ss) = try xwingEncapsDerand(pubRecovery, detEseed ?? randomBytes(64))
        let key = hkdfSha256(ikm: ss, salt: nil, info: Data("dm-recovery-escrow-v4|\(fid)".utf8), length: 32)
        let nonce = detNonce ?? randomBytes(12)
        let aad = Data("recovery-hsm:v4:\(fid):\(uid)".utf8)
        let body = try aesGcmEncrypt(key: key, nonce: nonce, plaintext: plaintext, aad: aad)
        return ct + nonce + body
    }

    static func unsealTier1FromRecoveryRelease(
        clientRecKeypair: XWingKeyPair,
        familyId: String,
        holdId: String,
        sealedBundle: Data
    ) throws -> (dkStandard: Data, privVaultSeed: Data) {
        guard sealedBundle.count == xwingCtLen + 12 + 64 + 16 else {
            throw TnoCryptoError.invalidInput("invalid released recovery bundle")
        }
        let fid = familyId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        // Trimmed, NOT lowercased: web `unsealTier1FromRecoveryRelease` (`holdIdStr`).
        let hid = holdId.trimmingCharacters(in: .whitespacesAndNewlines)
        let bundle = Data(sealedBundle)
        let ct = Data(bundle[0..<xwingCtLen])
        let nonce = Data(bundle[xwingCtLen..<(xwingCtLen + 12)])
        let body = Data(bundle[(xwingCtLen + 12)..<bundle.count])
        let ss = try xwingDecaps(ct, clientRecKeypair)
        let key = hkdfSha256(ikm: ss, salt: nil, info: Data("dm-recovery-release-v4|\(fid)|\(hid)".utf8), length: 32)
        let aad = Data("recovery-release:v4:\(fid):\(hid)".utf8)
        let pt = try aesGcmDecrypt(key: key, nonce: nonce, ciphertextAndTag: body, aad: aad)
        guard pt.count == 64 else { throw TnoCryptoError.invalidInput("invalid released recovery bundle") }
        let plain = Data(pt)
        return (Data(plain[0..<32]), Data(plain[32..<64]))
    }

    /// Open the one-hour grant a released 72-hour recovery returns (server
    /// `password_reset_hold.seal_recovery_grant`): `X-Wing ct || nonce || AES-GCM`, keyed by
    /// `HKDF-SHA256(ss, info = "dm-recovery-grant-v1|" || ctx)` with AAD `ctx` =
    /// `recovery-grant:v1:<user_id>:<hold_id>` (both trimmed and lowercased). Only the device key
    /// the hold was started with opens it.
    /// TWIN: web `tnoCrypto.ts` `unsealRecoveryGrant` ↔ Android `TnoCrypto.unsealRecoveryGrant`;
    /// vector in `tests/fixtures/recovery_escrow_v1.json` `grant_unseal`.
    static func unsealRecoveryGrant(
        clientRecKeypair: XWingKeyPair,
        userId: String,
        holdId: String,
        sealedGrant: Data
    ) throws -> String {
        guard sealedGrant.count >= xwingCtLen + 12 + 16 + 1 else {
            throw TnoCryptoError.invalidInput("invalid recovery grant length")
        }
        let sealed = Data(sealedGrant)
        let ct = Data(sealed[0..<xwingCtLen])
        let nonce = Data(sealed[xwingCtLen..<(xwingCtLen + 12)])
        let body = Data(sealed[(xwingCtLen + 12)..<sealed.count])
        let uid = userId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let hid = holdId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let context = Data("recovery-grant:v1:\(uid):\(hid)".utf8)
        let ss = try xwingDecaps(ct, clientRecKeypair)
        let key = hkdfSha256(ikm: ss, salt: nil, info: Data("dm-recovery-grant-v1|".utf8) + context, length: 32)
        let pt = try aesGcmDecrypt(key: key, nonce: nonce, ciphertextAndTag: body, aad: context)
        guard let grant = String(data: pt, encoding: .ascii) else {
            throw TnoCryptoError.invalidInput("invalid recovery grant")
        }
        return grant
    }

    /// The proof a password reset presents for one family (server `_possession_tag`):
    /// `HMAC-SHA256(ss, "dm-reset-pop-v1|<family>|<user>|<epoch>|" || SHA256(pub_user_kem || wrapped_vk))`
    /// where `ss` is the secret only the family's vault private key can decapsulate from the
    /// server's challenge. Binds the new public key and the new wrap it authorizes.
    /// TWIN: web `tnoCrypto.ts` `resetPossessionProof`.
    static func resetPossessionProof(
        possessionChallenge: Data,
        privVaultSeed: Data,
        familyId: String,
        userId: String,
        keyEpoch: Int,
        pubUserKem: Data,
        wrappedVk: Data
    ) throws -> Data {
        let kp = try xwingKeygenDerand(privVaultSeed)
        let ss = try xwingDecaps(Data(possessionChallenge), kp)
        let binding = sha256(pubUserKem + wrappedVk)
        return hmacSha256(key: ss, data: Data("dm-reset-pop-v1|\(familyId)|\(userId)|\(keyEpoch)|".utf8) + binding)
    }

    // MARK: - Slot 0x04 Client-Only Personal Diary (`VK_Journal`)

    static let slotJournal: UInt8 = 0x04

    static func wrapVkJournal(muk: Data, vkJournal: Data, userId: String, detNonce: Data? = nil) throws -> Data {
        guard muk.count == 32, vkJournal.count == 32 else {
            throw TnoCryptoError.invalidInput("expected 32-byte MUK and vkJournal")
        }
        let nonce = detNonce ?? randomBytes(12)
        let key = hkdfSha256(ikm: muk, salt: nil, info: Data("dm-vk-journal-wrap-v1|\(userId)".utf8), length: 32)
        let aad = Data("vk_journal:\(userId)".utf8)
        let ct = try aesGcmEncrypt(key: key, nonce: nonce, plaintext: vkJournal, aad: aad)
        return Data([1]) + nonce + ct
    }

    static func unwrapVkJournal(muk: Data, wrapped: Data, userId: String) throws -> Data {
        guard wrapped.count == 61, wrapped[0] == 1 else {
            throw TnoCryptoError.invalidInput("invalid wrapped vk_journal")
        }
        let key = hkdfSha256(ikm: muk, salt: nil, info: Data("dm-vk-journal-wrap-v1|\(userId)".utf8), length: 32)
        let aad = Data("vk_journal:\(userId)".utf8)
        return try aesGcmDecrypt(key: key, nonce: Data(wrapped[1..<13]), ciphertextAndTag: Data(wrapped[13..<61]), aad: aad)
    }

    static func deriveFallbackVkJournal(xwingSeed: Data, userId: String) throws -> Data {
        guard xwingSeed.count == 32 else { throw TnoCryptoError.invalidInput("expected 32-byte xwingSeed") }
        let norm = userId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return hkdfSha256(ikm: xwingSeed, salt: nil, info: Data("dm-vk-journal-v1|\(norm)".utf8), length: 32)
    }

    /// Journal words with the place they were sealed for. The place is inside the seal, so the server can
    /// neither read nor change it. `familyId` is nil for an entry sealed before the place was written;
    /// `memberId` alone is nil for one that an earlier version edited, whose seal names the family only.
    struct OpenedJournal: Equatable {
        let text: String
        let familyId: String?
        let memberId: String?

        /// Whether the words were sealed for this journal. False for one that an import or a move
        /// brought, for one sealed before the place was written, and for one a server put in the wrong
        /// list. TWIN: web `journalWrittenHere` ↔ Android `OpenedJournal.writtenIn`.
        func writtenIn(_ family: String, _ member: String) -> Bool {
            familyId == TnoCrypto.journalId(family) && (memberId == nil || memberId == TnoCrypto.journalId(member))
        }
    }

    private static func journalId(_ id: String) -> String { id.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }

    /// What a journal seal is bound to: the author and the day, so the words still open after an import
    /// or a move, which give the entry a new id in another family. TWIN: web `tnoCrypto.ts` ↔ Android
    /// `TnoCrypto.kt`.
    private static func journalAad(_ version: String, _ authorUserId: String, _ entryDateIso: String) -> Data {
        let day = entryDateIso.trimmingCharacters(in: .whitespacesAndNewlines)
        return Data("dossiermd/journal/\(version)|user:\(journalId(authorUserId))|date:\(day)".utf8)
    }

    private static func journalSubkey(_ vkJournal: Data, _ version: String, _ aad: Data) -> Data {
        hkdfSha256(ikm: vkJournal, salt: nil, info: Data("dossiermd/envelope/\(version)/journal|".utf8) + aad, length: 32)
    }

    /// The family and person are written INSIDE the seal, in front of the words, so a server that
    /// swaps entries between journals can't make the app share the wrong one.
    static func encryptJournalProse(
        vkJournal: Data,
        text: String,
        authorUserId: String,
        entryDateIso: String,
        familyId: String,
        memberId: String,
        detNonce: Data? = nil
    ) throws -> String {
        guard vkJournal.count == 32 else { throw TnoCryptoError.invalidInput("vkJournal must be 32 bytes") }
        let family = journalId(familyId), member = journalId(memberId)
        guard [family, member].allSatisfy({ !$0.isEmpty && !$0.unicodeScalars.contains { $0 == "|" || $0 == "\n" } }) else {
            throw TnoCryptoError.invalidInput("journal words need the family and person they belong to")
        }
        let aad = journalAad("v5", authorUserId, entryDateIso)
        let nonce = detNonce ?? randomBytes(12)
        let ct = try aesGcmEncrypt(
            key: journalSubkey(vkJournal, "v5", aad), nonce: nonce,
            plaintext: Data("family:\(family)|member:\(member)\n\(text)".utf8), aad: aad
        )
        return b64uEncode(Data([slotJournal]) + nonce + ct)
    }

    /// Is this journal text in the one format this build writes? Another build's may be another.
    static func isJournalProse(_ encryptedTextB64: String) -> Bool {
        guard let raw = try? b64uDecode(encryptedTextB64) else { return false }
        return raw.count >= 29 && raw.first == slotJournal
    }

    /// `familyId` and `entryId` are only for an entry that an earlier version edited: it was sealed for
    /// those two instead of its day.
    static func decryptJournalProse(
        vkJournal: Data,
        encryptedTextB64: String,
        authorUserId: String,
        entryDateIso: String,
        familyId: String? = nil,
        entryId: String? = nil
    ) throws -> OpenedJournal {
        guard vkJournal.count == 32 else { throw TnoCryptoError.invalidInput("vkJournal must be 32 bytes") }
        let raw = try b64uDecode(encryptedTextB64)
        guard raw.count >= 29, raw[0] == slotJournal else {
            throw TnoCryptoError.invalidInput("invalid 0x04 journal ciphertext")
        }
        func open(_ version: String, _ aad: Data) -> Data? {
            try? aesGcmDecrypt(
                key: journalSubkey(vkJournal, version, aad), nonce: Data(raw[1..<13]), ciphertextAndTag: Data(raw[13..<raw.count]), aad: aad
            )
        }
        func words(_ plain: Data) throws -> String {
            guard let str = String(data: plain, encoding: .utf8) else { throw TnoCryptoError.invalidInput("invalid UTF-8 journal plaintext") }
            return str
        }
        if let framed = open("v5", journalAad("v5", authorUserId, entryDateIso)) {
            guard let end = framed.firstIndex(of: 0x0A) else { throw TnoCryptoError.invalidInput("journal words without their place") }
            let place = try words(Data(framed[..<end])).split(separator: "|", omittingEmptySubsequences: false)
            guard place.count == 2, place[0].hasPrefix("family:"), place[1].hasPrefix("member:") else {
                throw TnoCryptoError.invalidInput("journal words without their place")
            }
            return OpenedJournal(
                text: try words(Data(framed[framed.index(after: end)...])),
                familyId: String(place[0].dropFirst(7)), memberId: String(place[1].dropFirst(7))
            )
        }
        if let family = familyId.map(journalId), let entry = entryId.map(journalId), !family.isEmpty, !entry.isEmpty,
           let edited = open("v4", Data("dm-journal-v3:v2:\(family):\(entry)".utf8)) {
            return OpenedJournal(text: try words(edited), familyId: family, memberId: nil)
        }
        guard let old = open("v4", journalAad("v4", authorUserId, entryDateIso)) else {
            throw TnoCryptoError.invalidInput("journal words do not open")
        }
        return OpenedJournal(text: try words(old), familyId: nil, memberId: nil)
    }
}

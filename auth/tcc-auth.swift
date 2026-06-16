// tcc-auth — macOS LocalAuthentication unlock for Terminal Control Center.
// Pops the system auth sheet (.deviceOwnerAuthentication = Touch ID if available,
// else Mac password). Exit 0 on success, 1 on failure/cancel, 2 if LA unavailable.
import Foundation
import LocalAuthentication

let ctx = LAContext()
var err: NSError?
guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) else {
    FileHandle.standardError.write(Data("LA unavailable: \(err?.localizedDescription ?? "unknown")\n".utf8))
    exit(2)
}

let sem = DispatchSemaphore(value: 0)
var ok = false
ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "unlock Terminal Control Center") { success, _ in
    ok = success
    sem.signal()
}
sem.wait()
exit(ok ? 0 : 1)

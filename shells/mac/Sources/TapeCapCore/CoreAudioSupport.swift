import CoreAudio
import Foundation

enum CaptureError: Error, CustomStringConvertible {
    case message(String)
    case osStatus(String, OSStatus)

    var description: String {
        switch self {
        case .message(let text): return text
        case .osStatus(let operation, let status):
            let bytes: [UInt8] = [24, 16, 8, 0].map { UInt8(truncatingIfNeeded: status >> $0) }
            let printable = bytes.allSatisfy { $0 >= 32 && $0 < 127 }
            return printable ? "\(operation) failed ('\(String(bytes: bytes, encoding: .ascii)!)', \(status))" : "\(operation) failed (OSStatus \(status))"
        }
    }
}

func check(_ status: OSStatus, _ operation: String) throws {
    if status != noErr { throw CaptureError.osStatus(operation, status) }
}

func audioObjectValue<T>(_ object: AudioObjectID, selector: AudioObjectPropertySelector,
                         scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal,
                         element: AudioObjectPropertyElement = kAudioObjectPropertyElementMain,
                         as type: T.Type = T.self) throws -> T {
    var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: element)
    var size = UInt32(MemoryLayout<T>.size)
    let storage = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<T>.alignment)
    defer { storage.deallocate() }
    try check(AudioObjectGetPropertyData(object, &address, 0, nil, &size, storage), "read Core Audio property")
    return storage.load(as: T.self)
}

func currentProcessAudioObject() throws -> AudioObjectID {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var pid = getpid()
    var result = AudioObjectID(kAudioObjectUnknown)
    var size = UInt32(MemoryLayout<AudioObjectID>.size)
    try check(withUnsafePointer(to: &pid) { qualifier in
        AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address,
                                   UInt32(MemoryLayout<pid_t>.size), qualifier, &size, &result)
    }, "find tapecap Core Audio process")
    return result
}

func defaultInputDeviceName() -> String? {
    var deviceAddress = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDefaultInputDevice,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var device = AudioObjectID(kAudioObjectUnknown)
    var deviceSize = UInt32(MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject),
                                     &deviceAddress, 0, nil, &deviceSize, &device) == noErr,
          device != kAudioObjectUnknown else { return nil }
    var nameAddress = AudioObjectPropertyAddress(
        mSelector: kAudioObjectPropertyName,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var name: Unmanaged<CFString>?
    var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let status = AudioObjectGetPropertyData(device, &nameAddress, 0, nil, &nameSize, &name)
    guard status == noErr, let name else {
        FileHandle.standardError.write(Data("tapecap: mic name lookup failed (\(status))\n".utf8))
        return nil
    }
    return name.takeRetainedValue() as String
}

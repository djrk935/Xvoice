import Foundation

/// 16-bit PCM mono WAV, as /api/stt reads it.
enum WAV {
    static func encode(_ samples: [Int16], rate: Int = 16000) -> Data {
        var data = Data(capacity: 44 + samples.count * 2)
        func put(_ text: String) { data.append(contentsOf: Array(text.utf8)) }
        func put<T: FixedWidthInteger>(_ value: T) { withUnsafeBytes(of: value.littleEndian) { data.append(contentsOf: $0) } }
        let bytes = UInt32(samples.count * 2)
        put("RIFF"); put(36 + bytes); put("WAVE")
        put("fmt "); put(UInt32(16)); put(UInt16(1)); put(UInt16(1))
        put(UInt32(rate)); put(UInt32(rate * 2)); put(UInt16(2)); put(UInt16(16))
        put("data"); put(bytes)
        for sample in samples { put(sample) }
        return data
    }
}

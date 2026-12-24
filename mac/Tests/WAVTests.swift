import Foundation
import Testing
@testable import VoiceStudioKit

@Test func encodesHeader() {
    let bytes = [UInt8](WAV.encode([1, -2, 0x1234]))
    #expect(bytes.count == 50)
    func text(_ at: Int) -> String { String(decoding: bytes[at..<at + 4], as: UTF8.self) }
    func u16(_ at: Int) -> Int { Int(bytes[at]) | Int(bytes[at + 1]) << 8 }
    func u32(_ at: Int) -> Int { u16(at) | u16(at + 2) << 16 }
    #expect(text(0) == "RIFF")
    #expect(u32(4) == 42)
    #expect(text(8) == "WAVE")
    #expect(text(12) == "fmt ")
    #expect(u32(16) == 16)
    #expect(u16(20) == 1)  // PCM
    #expect(u16(22) == 1)  // mono
    #expect(u32(24) == 16000)
    #expect(u32(28) == 32000)
    #expect(u16(32) == 2)
    #expect(u16(34) == 16)
    #expect(text(36) == "data")
    #expect(u32(40) == 6)
    #expect(Array(bytes[44...]) == [0x01, 0x00, 0xFE, 0xFF, 0x34, 0x12])
}

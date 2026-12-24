import Foundation
import Synchronization
import Testing
@testable import VoiceStudioKit

/// Answers every request with `respond`; this suite's own subclass, as each suite that stubs URL loading has one.
private final class STTStub: URLProtocol {
    static let respond = Mutex<@Sendable (URLRequest) throws -> (Int, Data)>({ _ in (200, Data()) })
    static let seen = Mutex<[(request: URLRequest, body: Data)]>([])

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        Self.seen.withLock { $0.append((request, Self.body(of: request))) }
        do {
            let (status, body) = try Self.respond.withLock { $0 }(request)
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: body)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    private static func body(of request: URLRequest) -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while case let n = stream.read(&buffer, maxLength: buffer.count), n > 0 { data.append(buffer, count: n) }
        return data
    }

    static func session(_ respond: @escaping @Sendable (URLRequest) throws -> (Int, Data)) -> URLSession {
        Self.respond.withLock { $0 = respond }
        Self.seen.withLock { $0 = [] }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [STTStub.self]
        return URLSession(configuration: config)
    }
}

private let wav = WAV.encode([Int16](repeating: 100, count: 8000))

private func json(_ text: String) -> Data { Data(text.utf8) }

@Suite(.serialized) struct SpeechClientTests {
    @Test func sendsTheTakeAndReturnsText() async throws {
        let session = STTStub.session { _ in (200, json(#"{"text": "Hello there.", "language": "en", "duration_s": 1.2}"#)) }
        let text = try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        #expect(text == "Hello there.")
        let (request, body) = try #require(STTStub.seen.withLock { $0.first })
        #expect(request.httpMethod == "POST")
        #expect(request.url?.absoluteString == "http://127.0.0.1:8765/api/stt?language=auto")
        #expect(request.value(forHTTPHeaderField: "Origin") == "http://127.0.0.1:8765")
        #expect(request.value(forHTTPHeaderField: "Content-Type") == "audio/wav")
        #expect(request.timeoutInterval == 300)
        #expect(body == wav)
    }

    @Test func languageGoesInTheQuery() async throws {
        let session = STTStub.session { _ in (200, json(#"{"text": "Bonjour."}"#)) }
        _ = try await SpeechClient.transcribe(wav, port: 9000, language: "fr", session: session)
        let request = try #require(STTStub.seen.withLock { $0.first?.request })
        #expect(request.url?.absoluteString == "http://127.0.0.1:9000/api/stt?language=fr")
        #expect(request.value(forHTTPHeaderField: "Origin") == "http://127.0.0.1:9000")
    }

    @Test func busyIsBusy() async {
        let session = STTStub.session { _ in
            (409, json(#"{"error": {"code": "busy", "message": "A file is being transcribed or analyzed."}}"#))
        }
        await #expect(throws: DictateError.busy) {
            try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        }
    }

    @Test func missingModelSaysSo() async {
        let session = STTStub.session { _ in
            (400, json(#"{"error": {"code": "model_missing", "message": "Install Whisper in Models first."}}"#))
        }
        await #expect(throws: DictateError.modelMissing("Install Whisper in Models first.")) {
            try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        }
    }

    @Test func otherErrorsCarryTheEnginesWords() async {
        var session = STTStub.session { _ in
            (400, json(#"{"error": {"code": "bad_audio", "message": "Send 16-bit PCM mono WAV at 16 kHz."}}"#))
        }
        await #expect(throws: DictateError.engine(code: "bad_audio", message: "Send 16-bit PCM mono WAV at 16 kHz.")) {
            try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        }
        session = STTStub.session { _ in (500, json("Internal Server Error")) }
        await #expect(throws: DictateError.engine(code: "internal", message: "That recording wasn’t transcribed.")) {
            try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        }
    }

    @Test func refusedIsEngineDown() async {
        var session = STTStub.session { _ in throw URLError(.cannotConnectToHost) }
        await #expect(throws: DictateError.engineDown) {
            try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        }
        session = STTStub.session { _ in throw URLError(.networkConnectionLost) }
        await #expect(throws: DictateError.engineDown) {
            try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        }
    }

    @Test func timeoutIsTimedOut() async {
        let session = STTStub.session { _ in throw URLError(.timedOut) }
        await #expect(throws: DictateError.timedOut) {
            try await SpeechClient.transcribe(wav, port: 8765, language: "auto", session: session)
        }
    }
}

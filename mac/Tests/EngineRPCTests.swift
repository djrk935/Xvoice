import Foundation
import Synchronization
import Testing
@testable import VoiceStudioKit

/// Answers every request with `respond`; each suite that stubs URL loading has its own subclass.
private final class RPCStub: URLProtocol {
    static let respond = Mutex<@Sendable (URLRequest) throws -> (Int, Data)>({ _ in (200, Data()) })
    static let seen = Mutex<[URLRequest]>([])

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        Self.seen.withLock { $0.append(request) }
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

    static func session(_ respond: @escaping @Sendable (URLRequest) throws -> (Int, Data)) -> URLSession {
        Self.respond.withLock { $0 = respond }
        Self.seen.withLock { $0 = [] }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [RPCStub.self]
        return URLSession(configuration: config)
    }
}

private func body(of request: URLRequest) -> [String: Any]? {
    guard let stream = request.httpBodyStream else { return nil }
    stream.open()
    defer { stream.close() }
    var data = Data()
    var buffer = [UInt8](repeating: 0, count: 4096)
    while case let n = stream.read(&buffer, maxLength: buffer.count), n > 0 { data.append(buffer, count: n) }
    return try? JSONSerialization.jsonObject(with: data) as? [String: Any]
}

@Suite(.serialized) struct EngineRPCTests {
    @Test func probeParsesPing() async throws {
        let session = RPCStub.session { _ in (200, Data((#"{"result": {"version": "0.4.0"}}"# + "\n").utf8)) }
        #expect(await EngineRPC.probe(port: 8765, session: session) == .voiceStudio(version: "0.4.0"))
        let request = try #require(RPCStub.seen.withLock { $0.first })
        #expect(request.url?.absoluteString == "http://127.0.0.1:8765/api/rpc")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Origin") == "http://127.0.0.1:8765")
        #expect(request.value(forHTTPHeaderField: "Content-Type") == "application/json")
        #expect(request.timeoutInterval == 2)
        let sent = try #require(body(of: request))
        #expect(sent["method"] as? String == "ping")
        #expect((sent["params"] as? [String: Any])?.isEmpty == true)
    }

    @Test func probeRefusedIsFree() async {
        let session = RPCStub.session { _ in throw URLError(.cannotConnectToHost) }
        #expect(await EngineRPC.probe(port: 8765, session: session) == .free)
    }

    @Test func probeTimeoutIsSlow() async {
        let session = RPCStub.session { _ in throw URLError(.timedOut) }
        #expect(await EngineRPC.probe(port: 8765, session: session) == .slow)
    }

    @Test func probeOtherServerIsOther() async {
        var session = RPCStub.session { _ in (404, Data("<html>Not Found</html>".utf8)) }
        #expect(await EngineRPC.probe(port: 8765, session: session) == .other)
        session = RPCStub.session { _ in (200, Data(#"{"result": {"ok": true}}"#.utf8)) }
        #expect(await EngineRPC.probe(port: 8765, session: session) == .other)
    }

    @Test func rpcErrorLineThrows() async throws {
        let lines = #"{"progress": 0.5}"# + "\n" + #"{"error": {"code": "bad_params", "message": "malformed request"}}"# + "\n"
        let session = RPCStub.session { _ in (200, Data(lines.utf8)) }
        await #expect(throws: RPCError(code: "bad_params", message: "malformed request")) {
            try await EngineRPC.call("stt.languages", port: 9000, timeout: 30, session: session)
        }
        #expect(RPCStub.seen.withLock { $0.first?.value(forHTTPHeaderField: "Origin") } == "http://127.0.0.1:9000")
    }

    @Test func callReturnsTheLastResult() async throws {
        let lines = #"{"progress": 0.5}"# + "\n" + #"{"result": [{"code": "en", "name": "English"}]}"# + "\n"
        let session = RPCStub.session { _ in (200, Data(lines.utf8)) }
        let data = try await EngineRPC.call("stt.languages", port: 8765, timeout: 30, session: session)
        let result = try JSONSerialization.jsonObject(with: data) as? [[String: String]]
        #expect(result == [["code": "en", "name": "English"]])
    }
}

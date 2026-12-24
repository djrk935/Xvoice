import Foundation

struct RPCError: Error, Equatable {
    let code: String
    let message: String
}

enum ProbeResult: Equatable, Sendable {
    case voiceStudio(version: String), free, other, slow
}

enum EngineRPC {
    /// No cache, no proxy: the app only ever talks to 127.0.0.1.
    static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: config)
    }()

    /// Returns the last NDJSON line's `result` as JSON data; an `error` line throws `RPCError`.
    static func call(_ method: String, params: [String: any Sendable] = [:], port: Int, timeout: TimeInterval,
                     session: URLSession) async throws -> Data {
        var request = URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/rpc")!,
                                 cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("http://127.0.0.1:\(port)", forHTTPHeaderField: "Origin")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["method": method, "params": params])
        let (data, _) = try await session.data(for: request)
        guard let line = data.split(separator: UInt8(ascii: "\n")).last,
              let reply = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any] else {
            throw URLError(.cannotParseResponse)
        }
        if let error = reply["error"] as? [String: Any] {
            throw RPCError(code: error["code"] as? String ?? "", message: error["message"] as? String ?? "")
        }
        guard let result = reply["result"] else { throw URLError(.cannotParseResponse) }
        return try JSONSerialization.data(withJSONObject: result, options: .fragmentsAllowed)
    }

    static func probe(port: Int, session: URLSession) async -> ProbeResult {
        do {
            let data = try await call("ping", port: port, timeout: 2, session: session)
            let version = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["version"] as? String
            return version.map { .voiceStudio(version: $0) } ?? .other
        } catch let error as URLError where error.code == .cannotConnectToHost {
            return .free
        } catch let error as URLError where error.code == .timedOut {
            return .slow
        } catch {
            return .other
        }
    }
}

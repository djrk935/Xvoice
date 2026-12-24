import Foundation

enum DictateError: Error, Equatable {
    case busy, modelMissing(String), engine(code: String, message: String), engineDown, timedOut
}

/// One take to the engine's /api/stt, the endpoint the page's Dictate uses.
struct SpeechClient {
    static func transcribe(_ wav: Data, port: Int, language: String,
                           session: URLSession) async throws(DictateError) -> String {
        var url = URLComponents(string: "http://127.0.0.1:\(port)/api/stt")!
        url.queryItems = [URLQueryItem(name: "language", value: language)]
        // A long take may wait for Whisper to load again after a dub stage
        var request = URLRequest(url: url.url!, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 300)
        request.httpMethod = "POST"
        request.setValue("audio/wav", forHTTPHeaderField: "Content-Type")
        request.setValue("http://127.0.0.1:\(port)", forHTTPHeaderField: "Origin")
        request.httpBody = wav

        let data: Data, response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch let error as URLError where error.code == .timedOut {
            throw .timedOut
        } catch {
            throw .engineDown  // refused, connection lost, or anything else on the way: the take is kept
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        let reply = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        if (200..<300).contains(status), let text = reply?["text"] as? String { return text }
        if status == 409 { throw .busy }
        if let error = reply?["error"] as? [String: Any], let code = error["code"] as? String {
            let message = error["message"] as? String ?? ""
            throw code == "model_missing" ? .modelMissing(message) : .engine(code: code, message: message)
        }
        throw .engine(code: "internal", message: "That recording wasn’t transcribed.")
    }
}

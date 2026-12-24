import AVFAudio
import Synchronization

protocol Recording: AnyObject {
    func start() throws
    func stop() -> [Int16]
}

enum RecorderError: Error { case noMicrophone }

/// Records the default input as 16 kHz mono 16-bit samples, the format /api/stt reads.
final class Recorder: Recording {
    private var engine: AVAudioEngine?
    private let samples = Mutex<[Int16]>([])

    func start() throws {
        // A fresh engine per take: a reused one keeps a stale format after the input device changes
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        // Installing a tap on a 0 Hz format raises an exception Swift can't catch
        guard [input.inputFormat(forBus: 0), format].allSatisfy({ $0.sampleRate > 0 && $0.channelCount > 0 }),
              let target = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: format, to: target) else { throw RecorderError.noMicrophone }
        converter.downmix = true
        samples.withLock { $0 = [] }
        input.installTap(onBus: 0, bufferSize: 4096, format: format) { [self] buffer, _ in
            let capacity = AVAudioFrameCount((Double(buffer.frameLength) * 16000 / format.sampleRate).rounded(.up)) + 16
            guard let out = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: capacity) else { return }
            var fed = false
            var error: NSError?
            // noDataNow, not endOfStream: the converter keeps its state for the next buffer
            converter.convert(to: out, error: &error) { _, status in
                status.pointee = fed ? .noDataNow : .haveData
                defer { fed = true }
                return fed ? nil : buffer
            }
            guard let channel = out.floatChannelData?[0] else { return }
            let converted = UnsafeBufferPointer(start: channel, count: Int(out.frameLength))
                .map { Int16(max(-1, min(1, $0)) * 32767) }
            samples.withLock { $0 += converted }
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)
            throw error
        }
        self.engine = engine
    }

    func stop() -> [Int16] {
        engine?.inputNode.removeTap(onBus: 0)
        engine?.stop()
        engine = nil
        return samples.withLock { taken in
            defer { taken = [] }
            return taken
        }
    }
}

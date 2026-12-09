import Foundation
import Vision

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
let supported = try request.supportedRecognitionLanguages()
request.usesLanguageCorrection = false

for path in CommandLine.arguments.dropFirst() {
    let handler = VNImageRequestHandler(url: URL(fileURLWithPath: path))
    for languages in [["zh-Hans", "zh-Hant", "en-US"], ["en-US"]] {
        request.recognitionLanguages = languages.filter { supported.contains($0) }
        do {
            try handler.perform([request])
            for observation in request.results ?? [] {
                if let line = observation.topCandidates(1).first {
                    print(line.string)
                }
            }
        } catch {
            continue
        }
    }
}

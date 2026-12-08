import Foundation
import Vision

struct Line: Encodable {
    let text: String
    let bbox: [Double]
}

let data = FileHandle.standardInput.readDataToEndOfFile()
let paths = try JSONDecoder().decode([String].self, from: data)
var pages = [String: [Line]]()
for path in paths {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = false
    let handler = VNImageRequestHandler(url: URL(fileURLWithPath: path))
    do {
        try handler.perform([request])
        pages[path] = (request.results ?? []).compactMap { observation in
            guard let candidate = observation.topCandidates(1).first,
                  candidate.confidence >= 0.5 else { return nil }
            let box = observation.boundingBox
            return Line(text: candidate.string, bbox: [box.minX, 1 - box.maxY, box.maxX, 1 - box.minY])
        }
    } catch {
        FileHandle.standardError.write(Data("Vision could not read one image\n".utf8))
    }
}
FileHandle.standardOutput.write(try JSONEncoder().encode(pages))

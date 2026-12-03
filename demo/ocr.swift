import Foundation
import Vision
import AppKit

// 用法：ocr <图片路径>...
// 输出：每行一个 JSON，含文字行、归一化坐标框（左上原点）、置信度

struct Line: Codable {
    let text: String
    let bbox: [Double]   // x1,y1,x2,y2 归一化，左上原点
    let conf: Double
}

struct Page: Codable {
    let file: String
    let width: Int
    let height: Int
    let lines: [Line]
}

func ocr(path: String) -> Page? {
    guard let img = NSImage(contentsOfFile: path),
          let tiff = img.tiffRepresentation,
          let rep = NSBitmapImageRep(data: tiff),
          let cg = rep.cgImage else { return nil }

    let w = cg.width, h = cg.height
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = false
    req.recognitionLanguages = ["zh-Hans", "en-US"]

    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    do { try handler.perform([req]) } catch { return nil }

    var out: [Line] = []
    for obs in (req.results ?? []) {
        guard let top = obs.topCandidates(1).first else { continue }
        let b = obs.boundingBox   // 左下原点
        let x1 = Double(b.minX), x2 = Double(b.maxX)
        let y1 = Double(1.0 - b.maxY), y2 = Double(1.0 - b.minY)
        out.append(Line(text: top.string,
                        bbox: [x1, y1, x2, y2],
                        conf: Double(top.confidence)))
    }
    let name = (path as NSString).lastPathComponent
    return Page(file: name, width: w, height: h, lines: out)
}

let enc = JSONEncoder()
enc.outputFormatting = [.withoutEscapingSlashes]
for p in CommandLine.arguments.dropFirst() {
    if let page = ocr(path: p), let data = try? enc.encode(page),
       let s = String(data: data, encoding: .utf8) {
        print(s)
    } else {
        print("{\"file\":\"\((p as NSString).lastPathComponent)\",\"error\":\"ocr_failed\"}")
    }
}

// One page on stdin, never a filename or a document outside this process.
import Foundation
import Vision

let request = VNRecognizeTextRequest()
request.recognitionLanguages = ["zh-Hans", "en-US"]
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
let png = FileHandle.standardInput.readDataToEndOfFile()
let handler = VNImageRequestHandler(data: png, options: [:])
do {
    try handler.perform([request])
    var lines = [[String: Any]]()
    for observation in request.results ?? [] {
        guard let first = observation.topCandidates(1).first else { continue }
        let box = observation.boundingBox
        lines.append([
            "text": first.string, "confidence": first.confidence,
            "normalized_box": [box.minX, 1-box.maxY, box.maxX, 1-box.minY]
        ])
    }
    let result: [String: Any] = ["revision": request.revision, "lines": lines]
    FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: result))
} catch {
    exit(1)
}

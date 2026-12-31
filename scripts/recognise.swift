import Foundation
import Vision

// Python supplies one PNG per scanned page and reads the matching JSON file
// when it places invisible text over the visible PDF paths.
func recognise(_ file: String) throws {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.automaticallyDetectsLanguage = true
    // Vision measures text height as a fraction of the image height.
    // A threshold of 0.3% allows small labels and footnotes through.
    request.minimumTextHeight = 0.003
    let handler = VNImageRequestHandler(url: URL(fileURLWithPath: file))
    try handler.perform([request])
    var lines = [[String: Any]]()
    for observation in request.results ?? [] {
        // Keep one reading per observation to avoid duplicate search hits.
        guard let candidate = observation.topCandidates(1).first else { continue }
        // Vision and the rebuilt PDF both use a bottom-left origin. Keep
        // x, y, width, and height normalised until Python scales them to points.
        let rect = observation.boundingBox
        lines.append(["text": candidate.string,
                      "box": [rect.minX, rect.minY, rect.width, rect.height]])
    }
    let data = try JSONSerialization.data(withJSONObject: lines)
    try data.write(to: URL(fileURLWithPath: file + ".json"))
}

do {
    for file in CommandLine.arguments.dropFirst() {
        // Release temporary Vision objects between pages of long documents.
        try autoreleasepool { try recognise(file) }
    }
} catch {
    fputs("Apple Vision OCR failed: \(error)\n", stderr)
    exit(1)
}

import Foundation
import ImageIO
import Vision

func round2(_ value: Double) -> Double {
    return (value * 100.0).rounded() / 100.0
}

func topLeftPixelBox(_ rect: CGRect, width: Int, height: Int) -> [String: Double] {
    let w = Double(width)
    let h = Double(height)
    let px = Double(rect.origin.x) * w
    let py = (1.0 - Double(rect.origin.y + rect.size.height)) * h
    let pw = Double(rect.size.width) * w
    let ph = Double(rect.size.height) * h
    return [
        "x": round2(px),
        "y": round2(py),
        "w": round2(pw),
        "h": round2(ph),
    ]
}

let args = CommandLine.arguments
guard args.count >= 3 else {
    fputs("Usage: vision_ocr_faces <frames_dir> <output_json>\n", stderr)
    exit(2)
}

let framesDirURL = URL(fileURLWithPath: args[1], isDirectory: true)
let outputURL = URL(fileURLWithPath: args[2], isDirectory: false)
let fm = FileManager.default

let allowedExtensions: Set<String> = ["png", "jpg", "jpeg"]
let entries: [URL]
do {
    let raw = try fm.contentsOfDirectory(
        at: framesDirURL,
        includingPropertiesForKeys: [.isRegularFileKey],
        options: [.skipsHiddenFiles]
    )
    entries = raw
        .filter { url in
            let name = url.lastPathComponent
            guard !name.hasPrefix(".") else { return false }
            return allowedExtensions.contains(url.pathExtension.lowercased())
        }
        .sorted { $0.lastPathComponent < $1.lastPathComponent }
} catch {
    fputs("Failed to list frames directory \(framesDirURL.path): \(error)\n", stderr)
    exit(1)
}

var samples: [[String: Any]] = []

for fileURL in entries {
    let fileName = fileURL.lastPathComponent
    guard let src = CGImageSourceCreateWithURL(fileURL as CFURL, nil),
          let cgImage = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        fputs("Failed to decode image: \(fileURL.path)\n", stderr)
        exit(1)
    }

    let width = cgImage.width
    let height = cgImage.height

    let textRequest = VNRecognizeTextRequest()
    textRequest.recognitionLevel = .accurate
    textRequest.recognitionLanguages = ["zh-Hans", "en-US"]
    textRequest.usesLanguageCorrection = true

    let faceRequest = VNDetectFaceRectanglesRequest()
    let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])

    do {
        try handler.perform([textRequest])
    } catch {
        fputs("Vision text recognition failed on \(fileName): \(error)\n", stderr)
        exit(1)
    }

    var faceObservations: [VNFaceObservation] = []
    do {
        let faceHandler = VNImageRequestHandler(cgImage: cgImage, options: [:])
        try faceHandler.perform([faceRequest])
        faceObservations = faceRequest.results ?? []
    } catch {
        faceObservations = []
    }

    var textBoxes: [[String: Any]] = []
    for obs in (textRequest.results ?? []) {
        guard let top = obs.topCandidates(1).first else { continue }
        textBoxes.append([
            "text": top.string,
            "confidence": round2(Double(top.confidence)),
            "box": topLeftPixelBox(obs.boundingBox, width: width, height: height),
        ])
    }

    var faces: [[String: Any]] = []
    for face in faceObservations {
        faces.append([
            "confidence": round2(Double(face.confidence)),
            "box": topLeftPixelBox(face.boundingBox, width: width, height: height),
        ])
    }

    samples.append([
        "file": fileName,
        "width": width,
        "height": height,
        "textBoxes": textBoxes,
        "faces": faces,
    ])
}

do {
    try fm.createDirectory(at: outputURL.deletingLastPathComponent(), withIntermediateDirectories: true)
    let payload: [String: Any] = ["samples": samples]
    let jsonData = try JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted, .sortedKeys])
    try jsonData.write(to: outputURL, options: .atomic)
} catch {
    fputs("Failed to write output JSON \(outputURL.path): \(error)\n", stderr)
    exit(1)
}

// One bounded JPEG from stdin. Write OCR text or (--upright) JPEG to stdout.
import CoreGraphics
import Darwin
import Foundation
import ImageIO
import Vision

private enum Failure: Error { case invalid }
private let maxInput = 256 * 1024
private let maxOutput = 1024 * 1024

private func readImage() throws -> CGImage {
    var data = Data()
    while let chunk = try FileHandle.standardInput.read(upToCount: min(65536, maxInput + 1 - data.count)),
          !chunk.isEmpty {
        guard chunk.count <= maxInput - data.count else { throw Failure.invalid }
        data.append(chunk)
    }
    // Bound decompression before requesting any pixels from ImageIO.
    guard data.starts(with: [0xff, 0xd8, 0xff]), data.suffix(2) == Data([0xff, 0xd9]),
          let src = CGImageSourceCreateWithData(data as CFData, nil),
          CGImageSourceGetType(src) as String? == "public.jpeg",
          CGImageSourceGetCount(src) == 1, CGImageSourceGetStatus(src) == .statusComplete,
          let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any],
          let width = props[kCGImagePropertyPixelWidth] as? Int,
          let height = props[kCGImagePropertyPixelHeight] as? Int,
          (32...2048).contains(width), (32...2048).contains(height), width * height <= 2_000_000,
          let image = CGImageSourceCreateImageAtIndex(src, 0,
              [kCGImageSourceShouldCacheImmediately: true] as CFDictionary),
          image.width == width, image.height == height, CGImageSourceGetStatusAtIndex(src, 0) == .statusComplete
    else { throw Failure.invalid }
    return image
}

// ImageIO adds an EXIF block even to freshly drawn sRGB images. Keep the JFIF
// header, skip application tags and comments, and copy the encoded scan intact.
// Only process our encoder's output, never parse the uploaded JPEG here.
private func withoutMetadata(_ jpeg: Data) throws -> Data {
    guard jpeg.starts(with: [0xff, 0xd8]), jpeg.suffix(2) == Data([0xff, 0xd9])
    else { throw Failure.invalid }
    var result = Data(jpeg.prefix(2))
    var offset = 2
    while offset + 4 <= jpeg.count, jpeg[offset] == 0xff {
        let marker = jpeg[offset + 1]
        let length = Int(jpeg[offset + 2]) * 256 + Int(jpeg[offset + 3])
        let end = offset + 2 + length
        guard length >= 2, end <= jpeg.count else { throw Failure.invalid }
        if marker == 0xda {
            result.append(jpeg[offset...])
            return result
        }
        if !(0xe1...0xef).contains(marker), marker != 0xfe {
            result.append(jpeg[offset..<end])
        }
        offset = end
    }
    throw Failure.invalid
}

private func uprightJPEG(_ image: CGImage) throws -> Data {
    // Match the DVP preview's 90° counterclockwise turn in pixel space.
    // Draw a fresh sRGB bitmap so input metadata and color profiles stay behind.
    guard let rgb = CGColorSpace(name: CGColorSpace.sRGB),
          let context = CGContext(data: nil, width: image.height, height: image.width,
                                  bitsPerComponent: 8, bytesPerRow: 0, space: rgb,
                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
    else { throw Failure.invalid }
    context.interpolationQuality = .none
    context.translateBy(x: CGFloat(image.height), y: 0)
    context.rotate(by: .pi / 2)
    context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))

    let data = NSMutableData()
    guard let rotated = context.makeImage(),
          let dest = CGImageDestinationCreateWithData(data, "public.jpeg" as CFString, 1, nil)
    else { throw Failure.invalid }
    let options: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: 0.95,
                                    kCGImageDestinationEmbedThumbnail: false]
    CGImageDestinationAddImage(dest, rotated, options as CFDictionary)
    guard CGImageDestinationFinalize(dest), data.length <= maxOutput else { throw Failure.invalid }
    return try withoutMetadata(data as Data)
}

private func recognize(_ image: CGImage) throws -> String {
    guard VNRecognizeTextRequest.supportedRevisions.contains(2) else { throw Failure.invalid }
    let request = VNRecognizeTextRequest()
    request.revision = 2
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = true
    // Raw DVP is normally sideways. Try the counterclockwise correction first,
    // preferring it on a tie. Compare confidence-weighted readable characters.
    var best = ""
    var bestScore: Float = 0
    for orientation in [CGImagePropertyOrientation.left, .right, .up, .down] {
        try autoreleasepool {
            try VNImageRequestHandler(cgImage: image, orientation: orientation, options: [:]).perform([request])
            var lines = [String]()
            var score: Float = 0
            for observation in request.results ?? [] {
                guard let candidate = observation.topCandidates(1).first, candidate.confidence >= 0.35 else { continue }
                let line = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
                let count = line.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) }.count
                if count == 0 { continue }
                lines.append(line)
                score += Float(count) * candidate.confidence * candidate.confidence
            }
            if score > bestScore {
                bestScore = score
                best = lines.joined(separator: "\n")
            }
        }
    }
    let limit = 2048
    return best.unicodeScalars.count > limit
        ? String(best.unicodeScalars.prefix(limit)) + "\n文字较多，仅展示前一部分。" : best
}

let args = CommandLine.arguments.dropFirst()
guard args.isEmpty || args.elementsEqual(["--upright"]) else { exit(1) }
do {
    let image = try readImage()
    do {
        let output = try args.isEmpty ? Data(recognize(image).utf8) : uprightJPEG(image)
        try FileHandle.standardOutput.write(contentsOf: output)
    } catch { exit(2) }
} catch { exit(1) }

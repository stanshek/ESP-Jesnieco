// One sandboxed document per process. No path or URL is accepted.
import AppKit
import CoreVideo
import Darwin
import Foundation
import PDFKit
import Vision

private enum Failure: Error { case invalid }
private let maxWordInput = 16 * 1024 * 1024
private let maxPDFInput = 128 * 1024 * 1024
private let maxTextBytes = 500_000
private let maxPixels = 4_000_000

private func input(limit maxInput: Int) throws -> Data {
    var result = Data()
    while let chunk = try FileHandle.standardInput.read(upToCount: min(65536, maxInput + 1 - result.count)),
          !chunk.isEmpty {
        guard chunk.count <= maxInput - result.count else { throw Failure.invalid }
        result.append(chunk)
    }
    guard !result.isEmpty else { throw Failure.invalid }
    return result
}

private struct Page: Encodable {
    let page: Int
    let text: String
    let ocr: Bool
    let partial: Bool?  // nil for Word, which reports partial at the document level
}

private struct Document: Encodable {
    let pages: [Page]
    let partial: Bool
}

private func bounded(_ value: String) -> (text: String, partial: Bool) {
    let truncated = value.utf8.count > maxTextBytes
    let prefix: String
    if truncated {
        // Cut only on a UTF-8 scalar boundary, not halfway through a Chinese character.
        var bytes = value.utf8.prefix(maxTextBytes)
        while bytes.endIndex.samePosition(in: value.unicodeScalars) == nil {
            bytes = bytes.dropLast()
        }
        prefix = String(decoding: bytes, as: UTF8.self)
    } else {
        prefix = value
    }
    let text = prefix.replacingOccurrences(of: "\u{fffc}", with: " ")
                     .replacingOccurrences(of: "\0", with: " ")
    return (text, truncated || text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
}

private func ocrRequest() throws -> VNRecognizeTextRequest {
    // Revision 2 supports Chinese and English, including with a fresh sandbox cache.
    guard VNRecognizeTextRequest.supportedRevisions.contains(2) else { throw Failure.invalid }
    let request = VNRecognizeTextRequest()
    request.revision = 2
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = true
    return request
}

private func recognize(_ page: PDFPage, request: VNRecognizeTextRequest) throws -> String {
    guard let source = page.pageRef else { throw Failure.invalid }
    let box = source.getBoxRect(.cropBox)
    let rotated = source.rotationAngle % 180 != 0
    let w = rotated ? box.height : box.width
    let h = rotated ? box.width : box.height
    guard w.isFinite, h.isFinite, box.minX.isFinite, box.minY.isFinite,
          w >= 1, h >= 1, w <= 20_000, h <= 20_000 else { throw Failure.invalid }
    let scale = min(3, 2800 / max(w, h), sqrt(CGFloat(maxPixels) / (w * h)))
    let width = Int(w * scale), height = Int(h * scale)
    // Drawing directly into a BGRA buffer avoids Vision retaining a separate
    // full-resolution CGImage for each scanned page of a long document.
    var pixels: CVPixelBuffer?
    guard width >= 32, height >= 32, width * height <= maxPixels,
          CVPixelBufferCreate(kCFAllocatorDefault, width, height, kCVPixelFormatType_32BGRA,
                              nil, &pixels) == kCVReturnSuccess,
          let bitmap = pixels, CVPixelBufferLockBaseAddress(bitmap, []) == kCVReturnSuccess
    else { throw Failure.invalid }
    do {
        defer { CVPixelBufferUnlockBaseAddress(bitmap, []) }
        let format = CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
        guard let base = CVPixelBufferGetBaseAddress(bitmap),
              let image = CGContext(data: base, width: width, height: height, bitsPerComponent: 8,
                                    bytesPerRow: CVPixelBufferGetBytesPerRow(bitmap),
                                    space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: format)
        else { throw Failure.invalid }
        let rect = CGRect(x: 0, y: 0, width: width, height: height)
        image.setFillColor(gray: 1, alpha: 1)
        image.fill(rect)
        image.concatenate(source.getDrawingTransform(.cropBox, rect: rect, rotate: 0, preserveAspectRatio: true))
        image.drawPDFPage(source)
        image.flush()
    }
    try VNImageRequestHandler(cvPixelBuffer: bitmap, options: [:]).perform([request])
    return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        .joined(separator: "\n")
}

private func sendLine<T: Encodable>(_ record: T, encoder: JSONEncoder) throws {
    var data = try encoder.encode(record)
    data.append(0x0a)
    try FileHandle.standardOutput.write(contentsOf: data)
}

private func pdf(_ data: Data, start: Int, encoder: JSONEncoder) throws {
    guard data.starts(with: "%PDF-".utf8), let doc = PDFDocument(data: data),
          !doc.isEncrypted, !doc.isLocked, doc.allowsCopying, doc.pageCount > 0
    else { throw Failure.invalid }
    let total = doc.pageCount
    try sendLine(["total": total], encoder: encoder)
    guard start <= total else { return }
    let empty = CharacterSet.whitespacesAndNewlines.union(
        CharacterSet(charactersIn: "\u{fffc}\0\u{200b}\u{feff}"))
    var request: VNRecognizeTextRequest?
    for index in (start - 1)..<total {
        // No cross-page text or bitmap collection. Only the Vision request
        // survives a page, and a failed request is discarded before retrying.
        try autoreleasepool {
            guard let page = doc.page(at: index) else {
                try sendLine(Page(page: index + 1, text: "", ocr: false, partial: true), encoder: encoder)
                return
            }
            var text = (page.string ?? "").trimmingCharacters(in: empty)
            let needsOCR = text.isEmpty
            if needsOCR {
                do {
                    let active = try request ?? ocrRequest()
                    request = active
                    text = try recognize(page, request: active).trimmingCharacters(in: empty)
                } catch {
                    request = nil
                    text = ""
                }
            }
            let value = bounded(text)
            try sendLine(Page(page: index + 1, text: value.text, ocr: needsOCR, partial: value.partial),
                         encoder: encoder)
        }
    }
}

// Reject non-Word compound files, encryption, macros and embedded object
// storage before invoking the native binary Word importer. Read only the
// directory and the beginning of WordDocument, not arbitrary OLE payloads.
private func validateWord(_ data: Data) throws {
    func u16(_ off: Int) throws -> Int {
        guard off >= 0, off <= data.count - 2 else { throw Failure.invalid }
        return Int(data[off]) | (Int(data[off + 1]) << 8)
    }
    func u32(_ off: Int) throws -> Int {
        try u16(off) | (u16(off + 2) << 16)
    }
    let end = 0xfffffffe
    guard data.count >= 512, data.starts(with: [0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1]),
          try u16(28) == 0xfffe, try u16(32) == 6, try u32(56) == 4096
    else { throw Failure.invalid }
    let version = try u16(26), shift = try u16(30)
    guard (version == 3 && shift == 9) || (version == 4 && shift == 12) else { throw Failure.invalid }
    let size = 1 << shift
    let count = data.count / size - 1
    let fatCount = try u32(44)
    guard data.count % size == 0, count > 0, fatCount > 0, fatCount <= count,
          fatCount <= 512 else { throw Failure.invalid }
    func sector(_ index: Int) throws -> Int {
        guard index < count else { throw Failure.invalid }
        return (index + 1) * size
    }

    // Header DIFAT covers 109 FAT sectors, larger documents may need more.
    var fat: [Int] = []
    var visited = Set<Int>()
    var next = try u32(68)
    var base = 76, entries = 109
    while fat.count < fatCount {
        for i in 0..<min(entries, fatCount - fat.count) {
            let id = try u32(base + i * 4)
            guard visited.insert(id).inserted else { throw Failure.invalid }
            fat.append(try sector(id))
        }
        if fat.count == fatCount { break }
        guard visited.insert(next).inserted else { throw Failure.invalid }
        base = try sector(next)
        entries = size / 4 - 1
        next = try u32(base + size - 4)
    }
    func following(_ id: Int) throws -> Int {
        let table = id / (size / 4)
        guard table < fat.count else { throw Failure.invalid }
        return try u32(fat[table] + (id * 4) % size)
    }
    var root: Int?
    var word: (id: Int, length: Int)?
    var tables = Set<String>()
    var directory = try u32(48)
    var scanned = 0
    while directory != end {
        guard visited.insert(directory).inserted, scanned < 8192 else { throw Failure.invalid }
        let start = try sector(directory)
        for offset in stride(from: start, to: start + size, by: 128) {
            scanned += 1
            let kind = data[offset + 66]
            if kind == 0 { continue }
            let length = try u16(offset + 64)
            guard length >= 4, length <= 64, length % 2 == 0, try u16(offset + length - 2) == 0,
                  let name = String(data: data[offset..<(offset + length - 2)], encoding: .utf16LittleEndian)?.lowercased(),
                  !name.contains("\0") else { throw Failure.invalid }
            let first = try u32(offset + 116)
            if kind == 5 {
                guard root == nil, name == "root entry", scanned == 1 else { throw Failure.invalid }
                root = first
            } else {
                // Storage entries can contain embedded files, macros or ActiveX.
                guard kind == 2, !["encryptedpackage", "encryptioninfo", "vba", "macros",
                                  "_vba_project", "project", "projectwm"].contains(name)
                else { throw Failure.invalid }
                if name == "worddocument" {
                    let length = try u32(offset + 120)
                    guard word == nil, length >= 32, length <= data.count,
                          try u32(offset + 124) == 0 else { throw Failure.invalid }
                    word = (first, length)
                } else if name == "0table" || name == "1table" {
                    guard tables.insert(name).inserted else { throw Failure.invalid }
                }
            }
        }
        directory = try following(directory)
    }
    guard var mini = root, let word else { throw Failure.invalid }
    let start: Int
    if word.length >= 4096 {
        start = try sector(word.id)
    } else {
        let offset = word.id * 64
        guard offset < data.count else { throw Failure.invalid }
        for _ in 0..<(offset / size) {
            guard visited.insert(mini).inserted else { throw Failure.invalid }
            mini = try following(mini)
        }
        start = try sector(mini) + offset % size
    }
    let flags = try u16(start + 10)
    guard try u16(start) == 0xa5ec, flags & 0x8100 == 0,
          tables.contains(flags & 0x0200 == 0 ? "0table" : "1table")
    else { throw Failure.invalid }
}

private func word(_ data: Data) throws -> Document {
    try validateWord(data)
    let imported = try NSAttributedString(data: data,
        options: [.documentType: NSAttributedString.DocumentType.docFormat], documentAttributes: nil)
    let value = bounded(imported.string.trimmingCharacters(in: .whitespacesAndNewlines))
    return Document(pages: [Page(page: 1, text: value.text, ocr: false, partial: nil)],
                    partial: value.partial)
}

// Native importer diagnostics must not relay document data to callers.
let nullFD = open("/dev/null", O_WRONLY)
if nullFD >= 0 {
    _ = dup2(nullFD, STDERR_FILENO)
    if nullFD != STDERR_FILENO { close(nullFD) }
}
do {
    let args = CommandLine.arguments
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.withoutEscapingSlashes]
    if args.count == 3, args[1] == "--pdf",
       args[2].utf8.allSatisfy({ (48...57).contains($0) }), let start = Int(args[2]), start > 0 {
        try pdf(input(limit: maxPDFInput), start: start, encoder: encoder)
    } else if args.count == 2, args[1] == "--doc" {
        let result = try word(input(limit: maxWordInput))
        try FileHandle.standardOutput.write(contentsOf: encoder.encode(result))
    } else {
        throw Failure.invalid
    }
} catch {
    exit(1)
}

import CoreGraphics
import CoreImage
import Foundation
import ImageIO
import PDFKit
import UniformTypeIdentifiers
import Vision

struct OCRResult: Encodable {
    let text: String
    let recognized: Bool
    let ext: String
    let scan_corrected: Bool
    let scan_enhanced: Bool
    let thumbnail: String
    let ocr_tiled: Bool
}

enum PhotoError: Error {
    case unsupported
    case oversized
    case unreadable
    case preview
}

enum PDFRenderError: String, Error {
    case unsupported, encrypted, oversized, unreadable, render, output, limit
}

struct PDFRenderedPage: Encodable {
    let file: String
    let text: String
}

func renderPDF(at input: URL, to directory: URL, maximumPages: Int) throws -> [PDFRenderedPage] {
    guard (1...120).contains(maximumPages) else { throw PDFRenderError.limit }
    let manager = FileManager.default
    guard let attributes = try? manager.attributesOfItem(atPath: input.path),
          attributes[.type] as? FileAttributeType == .typeRegular,
          let bytes = attributes[.size] as? NSNumber else { throw PDFRenderError.unreadable }
    guard bytes.int64Value <= 64 * 1_024 * 1_024 else { throw PDFRenderError.oversized }
    guard let handle = try? FileHandle(forReadingFrom: input) else { throw PDFRenderError.unreadable }
    let header = try? handle.read(upToCount: 1_024)
    try? handle.close()
    guard let header, header.range(of: Data("%PDF-".utf8)) != nil else { throw PDFRenderError.unsupported }
    guard let document = PDFDocument(url: input) else { throw PDFRenderError.unreadable }
    guard !document.isEncrypted else { throw PDFRenderError.encrypted }
    guard document.pageCount > 0 else { throw PDFRenderError.unreadable }
    guard document.pageCount <= maximumPages else { throw PDFRenderError.oversized }
    var isDirectory: ObjCBool = false
    guard manager.fileExists(atPath: directory.path, isDirectory: &isDirectory), isDirectory.boolValue else {
        throw PDFRenderError.output
    }

    // Validate every page before creating output. Fixed raster dimensions avoid
    // allocating a bitmap from untrusted PDF point sizes or embedded image sizes.
    var sizes: [(Int, Int)] = []
    for index in 0..<document.pageCount {
        guard let page = document.page(at: index)?.pageRef else { throw PDFRenderError.unreadable }
        let bounds = page.getBoxRect(.cropBox)
        guard bounds.origin.x.isFinite, bounds.origin.y.isFinite,
              bounds.width.isFinite, bounds.height.isFinite,
              bounds.width > 0, bounds.height > 0 else { throw PDFRenderError.unreadable }
        guard max(bounds.width, bounds.height) <= 14_400,
              max(bounds.width, bounds.height) / min(bounds.width, bounds.height) <= 100 else {
            throw PDFRenderError.oversized
        }
        let rotated = abs(page.rotationAngle) % 180 == 90
        let width = rotated ? bounds.height : bounds.width
        let height = rotated ? bounds.width : bounds.height
        let scale = 2_400 / max(width, height)
        sizes.append((max(1, Int((width * scale).rounded())), max(1, Int((height * scale).rounded()))))
        if manager.fileExists(atPath: directory.appendingPathComponent("page-\(index + 1).jpg").path) {
            throw PDFRenderError.output
        }
    }

    var created: [URL] = []
    do {
        var result: [PDFRenderedPage] = []
        for index in 0..<document.pageCount {
            let rendered: (Data, String) = try autoreleasepool {
                guard let page = document.page(at: index), let reference = page.pageRef else {
                    throw PDFRenderError.unreadable
                }
                let (width, height) = sizes[index]
                guard let canvas = CGContext(data: nil, width: width, height: height,
                    bitsPerComponent: 8, bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { throw PDFRenderError.render }
                canvas.setFillColor(CGColor(gray: 1, alpha: 1))
                canvas.fill(CGRect(x: 0, y: 0, width: width, height: height))
                canvas.interpolationQuality = .high
                canvas.concatenate(reference.getDrawingTransform(.cropBox,
                    rect: CGRect(x: 0, y: 0, width: width, height: height), rotate: 0, preserveAspectRatio: true))
                canvas.drawPDFPage(reference)
                guard let image = canvas.makeImage() else { throw PDFRenderError.render }
                let data: Data
                do { data = try jpegData(image) } catch { throw PDFRenderError.render }
                let text = page.string ?? ""
                // Unusually dense native text falls back to page OCR in the caller.
                return (data, text.utf8.count <= 800_000 ? text : "")
            }
            let filename = "page-\(index + 1).jpg"
            let output = directory.appendingPathComponent(filename)
            do {
                try rendered.0.write(to: output, options: .atomic)
                created.append(output)
                try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: output.path)
            } catch { throw PDFRenderError.output }
            result.append(PDFRenderedPage(file: filename, text: rendered.1))
        }
        return result
    } catch {
        for output in created { try? manager.removeItem(at: output) }
        throw error
    }
}

let formats = [
    UTType.jpeg.identifier: "jpg",
    UTType.png.identifier: "png",
    UTType.heic.identifier: "heic",
    UTType.heif.identifier: "heif",
    UTType.webP.identifier: "webp",
]

func hasJPEGEndMarker(at url: URL) throws -> Bool {
    // ImageIO can decode an incomplete JPEG and report it as complete.
    let file = try FileHandle(forReadingFrom: url)
    defer { try? file.close() }
    let size = try file.seekToEnd()
    let tailSize = min(size, 4_096)
    try file.seek(toOffset: size - tailSize)
    let tail = try file.read(upToCount: Int(tailSize)) ?? Data()
    return tail.range(of: Data([0xFF, 0xD9])) != nil
}

func readPhoto(at url: URL, thumbnailOnly: Bool = false) throws -> (CGImage, String) {
    let noCache = [kCGImageSourceShouldCache: false] as CFDictionary
    guard let source = CGImageSourceCreateWithURL(url as CFURL, noCache),
          let type = CGImageSourceGetType(source),
          let ext = formats[type as String] else {
        throw PhotoError.unsupported
    }
    let primary = CGImageSourceGetPrimaryImageIndex(source)
    guard let properties = CGImageSourceCopyPropertiesAtIndex(source, primary, noCache) as? [CFString: Any],
          let width = properties[kCGImagePropertyPixelWidth] as? Int,
          let height = properties[kCGImagePropertyPixelHeight] as? Int,
          width > 0, height > 0 else {
        throw PhotoError.unreadable
    }
    guard width <= 60_000, height <= 60_000, width <= 75_000_000 / height else {
        throw PhotoError.oversized
    }
    if ext == "jpg", try !hasJPEGEndMarker(at: url) {
        throw PhotoError.unreadable
    }

    let longest = Double(max(width, height))
    let shortest = Double(min(width, height))
    let isLong = longest / shortest > 3.5
    let decodedScale = min(1, 1_600 / shortest, sqrt(32_000_000 / (Double(width) * Double(height))))
    let maximumDimension = thumbnailOnly ? 420 : isLong ? Int(longest * decodedScale) : 3_000
    let options = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceThumbnailMaxPixelSize: maximumDimension,
        kCGImageSourceShouldCacheImmediately: true,
    ] as CFDictionary
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, primary, options),
          CGImageSourceGetStatusAtIndex(source, primary) == .statusComplete else {
        throw PhotoError.unreadable
    }
    return (image, ext)
}

func jpegData(_ image: CGImage, quality: Double = 0.88) throws -> Data {
    let source = CIImage(cgImage: image)
    let white = CIImage(color: CIColor(red: 1, green: 1, blue: 1)).cropped(to: source.extent)
    guard let flattened = ciContext.createCGImage(source.composited(over: white), from: source.extent) else {
        throw PhotoError.preview
    }
    let data = NSMutableData()
    guard let destination = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else {
        throw PhotoError.preview
    }
    let options = [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary
    CGImageDestinationAddImage(destination, flattened, options)
    guard CGImageDestinationFinalize(destination) else { throw PhotoError.preview }
    return data as Data
}

func writePreview(_ image: CGImage, to url: URL) throws {
    try jpegData(image).write(to: url)
}

func resizedImage(_ image: CGImage, maximumDimension: CGFloat) -> CGImage? {
    let scale = min(1, maximumDimension / CGFloat(max(image.width, image.height)))
    if scale == 1 { return image }
    let resized = CIImage(cgImage: image).transformed(by: CGAffineTransform(scaleX: scale, y: scale))
    return ciContext.createCGImage(resized, from: resized.extent.integral)
}

struct TextFragment {
    let bounds: CGRect
    let text: String
    let confidence: Float
    var angle: CGFloat = 0
}

struct TextRow {
    var fragments: [TextFragment]

    func contains(_ fragment: TextFragment) -> Bool {
        let anchor = fragments[0].bounds
        let candidate = fragment.bounds
        let overlap = min(anchor.maxY, candidate.maxY) - max(anchor.minY, candidate.minY)
        let shorter = min(anchor.height, candidate.height)
        return overlap >= shorter * 0.55
            && abs(anchor.midY - candidate.midY) <= max(anchor.height, candidate.height) * 0.45
    }
}

func textFragments(in image: CGImage) throws -> [TextFragment] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    let supported = try request.supportedRecognitionLanguages()
    request.recognitionLanguages = ["zh-Hans", "en-US"].filter { supported.contains($0) }
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage: image, orientation: .up).perform([request])

    return (request.results ?? []).compactMap { observation -> TextFragment? in
        guard let candidate = observation.topCandidates(1).first else { return nil }
        let text = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        let angle = atan2((observation.topRight.y - observation.topLeft.y) * CGFloat(image.height),
                          (observation.topRight.x - observation.topLeft.x) * CGFloat(image.width))
        return TextFragment(bounds: observation.boundingBox, text: text, confidence: candidate.confidence, angle: angle)
    }.sorted { $0.bounds.midY > $1.bounds.midY }
}

func tiledTextFragments(in image: CGImage) throws -> [TextFragment] {
    // Each tile has an overlapping margin. Keep observations by their centre's
    // owning region so repeated clinical rows remain distinct without seam duplicates.
    let coreSize = 2_000
    let margin = 200
    let width = image.width
    let height = image.height
    var fragments: [TextFragment] = []
    for coreTop in stride(from: 0, to: height, by: coreSize) {
        for coreLeft in stride(from: 0, to: width, by: coreSize) {
            let coreBottom = min(height, coreTop + coreSize)
            let coreRight = min(width, coreLeft + coreSize)
            let top = max(0, coreTop - margin)
            let left = max(0, coreLeft - margin)
            let bottom = min(height, coreBottom + margin)
            let right = min(width, coreRight + margin)
            let bounds = CGRect(x: left, y: top, width: right - left, height: bottom - top)
            let tileFragments: [TextFragment] = try autoreleasepool {
                guard let tile = image.cropping(to: bounds) else { throw PhotoError.unreadable }
                return try textFragments(in: tile)
            }
            for fragment in tileFragments {
                let local = fragment.bounds
                let centreX = CGFloat(left) + local.midX * bounds.width
                let centreTop = CGFloat(top) + (1 - local.midY) * bounds.height
                guard centreX >= CGFloat(coreLeft), centreX < CGFloat(coreRight),
                      centreTop >= CGFloat(coreTop), centreTop < CGFloat(coreBottom) else { continue }
                let global = CGRect(
                    x: (CGFloat(left) + local.minX * bounds.width) / CGFloat(width),
                    y: (CGFloat(height - bottom) + local.minY * bounds.height) / CGFloat(height),
                    width: local.width * bounds.width / CGFloat(width),
                    height: local.height * bounds.height / CGFloat(height)
                )
                fragments.append(TextFragment(bounds: global, text: fragment.text,
                                              confidence: fragment.confidence, angle: fragment.angle))
            }
        }
    }
    return fragments.sorted { $0.bounds.midY > $1.bounds.midY }
}

func orderedText(_ fragments: [TextFragment]) -> String {
    var rows: [TextRow] = []
    for fragment in fragments {
        if let index = rows.lastIndex(where: { $0.contains(fragment) }) {
            rows[index].fragments.append(fragment)
        } else {
            rows.append(TextRow(fragments: [fragment]))
        }
    }
    return rows.map { row in
        row.fragments.sorted { $0.bounds.minX < $1.bounds.minX }
            .map(\.text).joined(separator: " ")
    }.joined(separator: "\n")
}

let ciContext = CIContext()

func lightenAndSharpen(_ image: CIImage) -> CGImage? {
    // A mild contrast boost keeps colored marks legible alongside dark text.
    let contrast = image.applyingFilter("CIColorControls", parameters: [
        kCIInputSaturationKey: 0.85,
        kCIInputBrightnessKey: 0.03,
        kCIInputContrastKey: 1.18,
    ])
    let sharpened = contrast.applyingFilter("CISharpenLuminance", parameters: [kCIInputSharpnessKey: 0.48])
    return ciContext.createCGImage(sharpened, from: image.extent)
}

func cross(_ start: CGPoint, _ end: CGPoint, _ point: CGPoint) -> CGFloat {
    (end.x - start.x) * (point.y - start.y) - (end.y - start.y) * (point.x - start.x)
}

func pageCorners(in image: CIImage) -> [CGPoint]? {
    let scale = min(1, 1_280 / max(image.extent.width, image.extent.height))
    let resized = image.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
    guard let sample = ciContext.createCGImage(resized, from: resized.extent.integral) else { return nil }
    let request = VNDetectDocumentSegmentationRequest()
    guard (try? VNImageRequestHandler(cgImage: sample).perform([request])) != nil,
          let detected = request.results?.first, detected.confidence >= 0.7 else { return nil }
    let corners = [detected.topLeft, detected.topRight, detected.bottomRight, detected.bottomLeft]
    let margin = detected.confidence >= 0.95 ? 0.002 : 0.015
    guard corners.allSatisfy({ (margin...1 - margin).contains($0.x) && (margin...1 - margin).contains($0.y) }) else { return nil }
    // A whole edge hugging the camera frame can be a clipped page.
    let boundary = 0.015
    guard corners.filter({ $0.x <= boundary }).count < 2,
          corners.filter({ $0.x >= 1 - boundary }).count < 2,
          corners.filter({ $0.y <= boundary }).count < 2,
          corners.filter({ $0.y >= 1 - boundary }).count < 2 else { return nil }
    let area = -(cross(corners[0], corners[1], corners[2]) + cross(corners[0], corners[2], corners[3])) / 2
    guard (0.22...0.93).contains(area) else { return nil }
    for index in corners.indices {
        let edgeEnd = corners[(index + 1) % 4]
        guard cross(corners[index], edgeEnd, corners[(index + 2) % 4]) < -0.015,
              hypot((edgeEnd.x - corners[index].x) * image.extent.width,
                    (edgeEnd.y - corners[index].y) * image.extent.height) >= 120 else { return nil }
    }
    let midpoint = CGPoint(x: corners.map(\.x).reduce(0, +) / 4, y: corners.map(\.y).reduce(0, +) / 4)
    // Allow for small edge-detection errors without pulling pixels beyond the source.
    let padded = corners.map {
        CGPoint(x: midpoint.x + ($0.x - midpoint.x) * 1.04, y: midpoint.y + ($0.y - midpoint.y) * 1.04)
    }
    return padded.allSatisfy { (0...1).contains($0.x) && (0...1).contains($0.y) } ? padded : corners
}

func enclosesText(_ corners: [CGPoint], fragments: [TextFragment]) -> Bool {
    fragments.filter { $0.confidence >= 0.5 && $0.text.count >= 2 }.allSatisfy { fragment in
        let bounds = fragment.bounds
        let points = [CGPoint(x: bounds.minX, y: bounds.midY), CGPoint(x: bounds.maxX, y: bounds.midY)]
        return corners.indices.allSatisfy { index in
            let start = corners[index]
            let end = corners[(index + 1) % 4]
            let tolerance = 0.012 * hypot(end.x - start.x, end.y - start.y)
            return points.allSatisfy { cross(start, end, $0) <= tolerance }
        }
    }
}

func nearDocument(_ corners: [CGPoint], fragments: [TextFragment]) -> [TextFragment] {
    fragments.filter { fragment in
        let bounds = fragment.bounds
        let points = [CGPoint(x: bounds.minX, y: bounds.minY), CGPoint(x: bounds.minX, y: bounds.maxY),
                      CGPoint(x: bounds.maxX, y: bounds.minY), CGPoint(x: bounds.maxX, y: bounds.maxY)]
        return corners.indices.allSatisfy { index in
            let start = corners[index]
            let end = corners[(index + 1) % 4]
            // Ignore OCR only when the entire fragment is well separated from the paper.
            let margin = 0.04 * hypot(end.x - start.x, end.y - start.y)
            return points.contains { cross(start, end, $0) <= margin }
        }
    }
}

func correctedDocument(_ image: CIImage, corners: [CGPoint]) -> CIImage? {
    let parameters = Dictionary(uniqueKeysWithValues: zip(
        ["inputTopLeft", "inputTopRight", "inputBottomRight", "inputBottomLeft"],
        corners.map { CIVector(x: $0.x * image.extent.width, y: $0.y * image.extent.height) }
    ))
    let corrected = image.applyingFilter("CIPerspectiveCorrection", parameters: parameters)
    let width = corrected.extent.width
    let height = corrected.extent.height
    guard width.isFinite, height.isFinite, min(width, height) >= 120,
          (0.12...8).contains(width / height) else { return nil }
    let scale = min(1, 3_000 / max(width, height))
    return corrected.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
}

func textSize(_ fragments: [TextFragment]) -> Int {
    fragments.reduce(0) { count, fragment in
        count + fragment.text.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) }.count
    }
}

let numberPattern = try! NSRegularExpression(pattern: #"[-−]?\d+(?:[.,]\d+)*"#)

func numericTokens(_ fragments: [TextFragment]) -> Set<String> {
    Set(fragments.flatMap { fragment in
        let normalized = fragment.text.precomposedStringWithCompatibilityMapping
        return numberPattern.matches(in: normalized, range: NSRange(normalized.startIndex..., in: normalized)).compactMap { match -> String? in
            guard let range = Range(match.range, in: normalized) else { return nil }
            return normalized[range].replacingOccurrences(of: "−", with: "-")
        }
    })
}

func preservesNumbers(_ candidate: [TextFragment], from source: [TextFragment]) -> Bool {
    numericTokens(source.filter { $0.confidence >= 0.5 }).isSubset(of: numericTokens(candidate))
}

struct Scan {
    let preview: CGImage
    let text: String
    let corrected: Bool
    let enhanced: Bool
}

func deskewedDocument(_ image: CIImage, fragments: [TextFragment]) -> CIImage? {
    let candidates = fragments.filter { $0.confidence >= 0.5 && $0.text.count >= 3 && abs($0.angle) <= .pi / 36 }
    guard candidates.count >= 6 else { return nil }
    let angles = candidates.map(\.angle).sorted()
    let angle = angles[angles.count / 2]
    guard (0.35 * .pi / 180...4.5 * .pi / 180).contains(abs(angle)),
          angles.filter({ abs($0 - angle) < .pi / 180 }).count * 10 >= angles.count * 7 else { return nil }
    // Rotate onto an expanded canvas; crop safety still depends on the OCR guard below.
    return image.transformed(by: CGAffineTransform(rotationAngle: -angle))
}

struct CameraPoint: Decodable {
    let x: Double
    let y: Double
}

func cameraCorners(_ value: String) -> [CGPoint]? {
    guard let points = try? JSONDecoder().decode([CameraPoint].self, from: Data(value.utf8)),
          points.count == 4,
          points.allSatisfy({ (0...1).contains($0.x) && (0...1).contains($0.y) }) else { return nil }
    let corners = points.map { CGPoint(x: $0.x, y: 1 - $0.y) }
    let area = -(cross(corners[0], corners[1], corners[2]) + cross(corners[0], corners[2], corners[3])) / 2
    guard (0.12...0.98).contains(area),
          corners.indices.allSatisfy({ cross(corners[$0], corners[($0 + 1) % 4], corners[($0 + 2) % 4]) < -0.005 })
    else { return nil }
    return corners
}

func prepareScan(_ original: CGImage, camera: [CGPoint]?) -> Scan {
    let image = CIImage(cgImage: original)
    let baseline = (try? textFragments(in: original)) ?? []
    let baselineSize = textSize(baseline)
    func crop(_ corners: [CGPoint]) -> Scan? {
        let pageText = nearDocument(corners, fragments: baseline)
        if enclosesText(corners, fragments: pageText),
           let corrected = correctedDocument(image, corners: corners),
           let enhanced = lightenAndSharpen(corrected),
           let improved = try? textFragments(in: enhanced),
           textSize(improved) >= max(8, textSize(pageText) * 93 / 100),
           preservesNumbers(improved, from: pageText) {
            return Scan(preview: enhanced, text: orderedText(improved), corrected: true, enhanced: true)
        }
        return nil
    }
    if let camera, let result = crop(camera) { return result }
    if let corners = pageCorners(in: image), let result = crop(corners) { return result }
    if let deskewed = deskewedDocument(image, fragments: baseline),
       let enhanced = lightenAndSharpen(deskewed),
       let improved = try? textFragments(in: enhanced),
       textSize(improved) >= max(8, baselineSize * 93 / 100),
       preservesNumbers(improved, from: baseline) {
        return Scan(preview: enhanced, text: orderedText(improved), corrected: true, enhanced: true)
    }
    if let enhanced = lightenAndSharpen(image) {
        let improved = (try? textFragments(in: enhanced)) ?? []
        let text = textSize(improved) > baselineSize && preservesNumbers(improved, from: baseline) ? improved : baseline
        return Scan(preview: enhanced, text: orderedText(text), corrected: false, enhanced: true)
    }
    return Scan(preview: original, text: orderedText(baseline), corrected: false, enhanced: false)
}

let arguments = CommandLine.arguments
if arguments.count > 1, arguments[1] == "--pdf-render" {
    do {
        guard arguments.count == 5, let maximumPages = Int(arguments[4]) else { throw PDFRenderError.limit }
        let pages = try renderPDF(at: URL(fileURLWithPath: arguments[2]),
                                  to: URL(fileURLWithPath: arguments[3]), maximumPages: maximumPages)
        FileHandle.standardOutput.write(try JSONEncoder().encode(pages))
        FileHandle.standardOutput.write(Data("\n".utf8))
        exit(0)
    } catch {
        let code = (error as? PDFRenderError)?.rawValue ?? "unreadable"
        FileHandle.standardError.write(Data("pdf_error:\(code)\n".utf8))
        exit(1)
    }
}
let thumbnailOnly = arguments.count == 4 && arguments[1] == "--thumbnail"
guard thumbnailOnly || arguments.count == 3 || arguments.count == 4 else {
    FileHandle.standardError.write(Data("usage: ocr INPUT PREVIEW_JPEG [CAMERA_CORNERS]\n       ocr --thumbnail INPUT OUTPUT_JPEG\n       ocr --pdf-render INPUT OUTPUT_DIRECTORY MAX_PAGES\n".utf8))
    exit(64)
}

do {
    if thumbnailOnly {
        let (image, _) = try readPhoto(at: URL(fileURLWithPath: arguments[2]), thumbnailOnly: true)
        try jpegData(image, quality: 0.76).write(to: URL(fileURLWithPath: arguments[3]))
        exit(0)
    }
    let (image, ext) = try readPhoto(at: URL(fileURLWithPath: arguments[1]))
    let tiled = Double(max(image.width, image.height)) / Double(min(image.width, image.height)) > 3.5
    let scan: Scan
    if tiled {
        guard let preview = resizedImage(image, maximumDimension: 3_000) else { throw PhotoError.preview }
        scan = Scan(preview: preview, text: orderedText(try tiledTextFragments(in: image)),
                    corrected: false, enhanced: false)
    } else {
        scan = prepareScan(image, camera: arguments.count == 4 ? cameraCorners(arguments[3]) : nil)
    }
    try writePreview(scan.preview, to: URL(fileURLWithPath: arguments[2]))
    guard let thumbnail = resizedImage(scan.preview, maximumDimension: 420) else { throw PhotoError.preview }
    let thumbnailData = try jpegData(thumbnail, quality: 0.76)
    let result = OCRResult(text: scan.text, recognized: !scan.text.isEmpty, ext: ext,
                           scan_corrected: scan.corrected, scan_enhanced: scan.enhanced,
                           thumbnail: thumbnailData.base64EncodedString(), ocr_tiled: tiled)
    FileHandle.standardOutput.write(try JSONEncoder().encode(result))
    FileHandle.standardOutput.write(Data("\n".utf8))
} catch {
    let code: String
    switch error {
    case PhotoError.unsupported: code = "unsupported"
    case PhotoError.oversized: code = "oversized"
    case PhotoError.preview: code = "preview"
    default: code = "unreadable"
    }
    FileHandle.standardError.write(Data("photo_error:\(code)\n".utf8))
    exit(1)
}

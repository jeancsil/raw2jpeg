// photoconv-gpu — GPU-accelerated RAW to JPEG conversion engine.
//
// Apple ships `sips` as a CLI over ImageIO, but ImageIO's RAW decode runs on
// the CPU, single-threaded. Core Image's CIRAWFilter runs the same decode on
// the Metal device instead — roughly 4x faster here — but Apple ships no
// command-line tool that exposes it. This binary exists to be that CLI.
//
// It is deliberately a pure conversion engine: discovery, naming, skip/force
// and the manifest all stay in the Python side, so there is exactly one
// implementation of that logic regardless of which backend runs.
//
// Protocol
//   stdin :  <source>\t<dest>\t<expected width>\t<expected height>\t<0|1 needs date>
//   stdout:  OK\t<dest>\t<bytes>\t<width>\t<height>\t<capture date or ->
//            FAIL\t<source>\t<message>
//
// Output is written to a temporary file and renamed into place only after it
// verifies. The Python runner skips a source whose destination already
// exists, without re-checking it, so a partial file left at the final path
// would be skipped forever and counted as a success. The rename is what makes
// existence imply validity — it must be preserved in both backends.
//
// The expected dimensions and date flag are supplied per job so that the
// whole verification happens here, before the rename. Verifying on the Python
// side instead would leave a window where an unverified file sits at the
// destination, which is precisely what the rename exists to prevent.

import Foundation
import CoreImage
import ImageIO
import Metal

// MARK: - arguments

var quality = 0.85
var args = Array(CommandLine.arguments.dropFirst())
var i = 0
while i < args.count {
    switch args[i] {
    case "--quality":
        guard i + 1 < args.count, let q = Double(args[i + 1]), q >= 1, q <= 100 else {
            FileHandle.standardError.write("--quality requires a number 1-100\n".data(using: .utf8)!)
            exit(2)
        }
        quality = q / 100.0
        i += 2
    case "--probe":
        // Used by the Python side to confirm a working Metal device before
        // choosing this backend.
        if let d = MTLCreateSystemDefaultDevice() {
            print("ok\t\(d.name)")
            exit(0)
        }
        print("no-metal-device")
        exit(1)
    default:
        FileHandle.standardError.write("unknown argument: \(args[i])\n".data(using: .utf8)!)
        exit(2)
    }
}

guard let device = MTLCreateSystemDefaultDevice() else {
    FileHandle.standardError.write("no Metal device available\n".data(using: .utf8)!)
    exit(1)
}

// One context shared across every job. Creating a CIContext is expensive and
// it is thread-safe, so this is both the fast and the correct arrangement.
let ctx = CIContext(mtlDevice: device, options: [.cacheIntermediates: false])
let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!

// MARK: - jobs

struct Job {
    let source: URL
    let dest: URL
    let expectedWidth: Int
    let expectedHeight: Int
    let needsDate: Bool
}

var jobs: [Job] = []
while let line = readLine(strippingNewline: true) {
    if line.isEmpty { continue }
    let parts = line.components(separatedBy: "\t")
    guard parts.count == 5, let w = Int(parts[2]), let h = Int(parts[3]) else {
        FileHandle.standardError.write("malformed job line: \(line)\n".data(using: .utf8)!)
        exit(2)
    }
    jobs.append(Job(
        source: URL(fileURLWithPath: parts[0]),
        dest: URL(fileURLWithPath: parts[1]),
        expectedWidth: w,
        expectedHeight: h,
        needsDate: parts[4] == "1"
    ))
}

// MARK: - conversion

/// Read back width, height and capture date so the caller can verify the
/// output against the source it already measured. Doing this in-process keeps
/// verification free; shelling out to `sips` per file would cost more than the
/// GPU decode saves.
func inspect(_ url: URL) -> (w: Int, h: Int, date: String)? {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any] else {
        return nil
    }
    guard let w = props[kCGImagePropertyPixelWidth] as? Int,
          let h = props[kCGImagePropertyPixelHeight] as? Int else { return nil }
    var date = "-"
    if let exif = props[kCGImagePropertyExifDictionary] as? [CFString: Any],
       let d = exif[kCGImagePropertyExifDateTimeOriginal] as? String {
        date = d
    }
    return (w, h, date)
}

let out = FileHandle.standardOutput
let lock = NSLock()

func emit(_ line: String) {
    lock.lock()
    out.write((line + "\n").data(using: .utf8)!)
    lock.unlock()
}

DispatchQueue.concurrentPerform(iterations: jobs.count) { idx in
    let job = jobs[idx]
    let src = job.source.path

    guard let raw = CIRAWFilter(imageURL: job.source), let image = raw.outputImage else {
        emit("FAIL\t\(src)\tRAW decode failed")
        return
    }

    // Temp file alongside the destination so the rename stays on one volume
    // and is therefore atomic.
    let dir = job.dest.deletingLastPathComponent()
    do {
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    } catch {
        emit("FAIL\t\(src)\tcould not create output directory: \(error.localizedDescription)")
        return
    }
    let tmp = dir.appendingPathComponent(".\(job.dest.deletingPathExtension().lastPathComponent).\(getpid()).\(idx).partial")

    func scrap() { try? FileManager.default.removeItem(at: tmp) }

    do {
        try ctx.writeJPEGRepresentation(
            of: image, to: tmp, colorSpace: colorSpace,
            options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: quality]
        )
    } catch {
        scrap()
        emit("FAIL\t\(src)\tJPEG encode failed: \(error.localizedDescription)")
        return
    }

    let size = (try? FileManager.default.attributesOfItem(atPath: tmp.path)[.size] as? Int) ?? nil
    guard let bytes = size, bytes > 0 else {
        scrap()
        emit("FAIL\t\(src)\tencoder produced an empty file")
        return
    }
    guard let info = inspect(tmp) else {
        scrap()
        emit("FAIL\t\(src)\toutput is not decodable")
        return
    }

    // Allow a width/height swap: EXIF orientations 5-8 carry a 90-degree
    // rotation, so a decoder honouring orientation can legitimately report
    // the dimensions transposed relative to the sensor's stored values.
    let matches = (info.w == job.expectedWidth && info.h == job.expectedHeight)
        || (info.w == job.expectedHeight && info.h == job.expectedWidth)
    guard matches else {
        scrap()
        emit("FAIL\t\(src)\tdimension mismatch: source \(job.expectedWidth)x\(job.expectedHeight), output \(info.w)x\(info.h)")
        return
    }

    // Only require a capture date when the source had one to carry through.
    if job.needsDate && info.date == "-" {
        scrap()
        emit("FAIL\t\(src)\tcapture date lost during conversion")
        return
    }

    // rename(2) rather than FileManager: it is atomic, and it creates or
    // overwrites indifferently. FileManager.replaceItemAt throws when the
    // destination does not already exist, which is the usual case here.
    // This is the same syscall Python's os.replace uses on the sips path,
    // so both backends get identical semantics.
    guard rename(tmp.path, job.dest.path) == 0 else {
        let reason = String(cString: strerror(errno))
        scrap()
        emit("FAIL\t\(src)\tcould not finalise output: \(reason)")
        return
    }

    emit("OK\t\(job.dest.path)\t\(bytes)\t\(info.w)\t\(info.h)\t\(info.date)")
}

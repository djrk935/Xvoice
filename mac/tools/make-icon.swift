// Draws the app icon (the page's tally-lamp mark) and writes App/Assets.xcassets/AppIcon.appiconset.
// Run once from anywhere: swift mac/tools/make-icon.swift
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let mac = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
let catalog = mac.appending(path: "App/Assets.xcassets")
let iconSet = catalog.appending(path: "AppIcon.appiconset")
try FileManager.default.createDirectory(at: iconSet, withIntermediateDirectories: true)

func color(_ hex: UInt32) -> CGColor {
    CGColor(srgbRed: CGFloat(hex >> 16 & 0xff) / 255, green: CGFloat(hex >> 8 & 0xff) / 255,
            blue: CGFloat(hex & 0xff) / 255, alpha: 1)
}

func draw(pixels: Int) -> CGImage {
    let ctx = CGContext(data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0,
                        space: CGColorSpace(name: CGColorSpace.sRGB)!,
                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.scaleBy(x: CGFloat(pixels) / 1024, y: CGFloat(pixels) / 1024)
    // Apple's macOS icon grid: an 824 pt rounded square centred on the 1024 pt canvas
    let square = CGRect(x: 100, y: 100, width: 824, height: 824)
    ctx.addPath(CGPath(roundedRect: square, cornerWidth: 185, cornerHeight: 185, transform: nil))
    ctx.setFillColor(color(0x121311))
    ctx.fillPath()
    ctx.setFillColor(color(0xe9a23b))
    ctx.fillEllipse(in: square.insetBy(dx: 252, dy: 252))
    return ctx.makeImage()!
}

var images: [[String: String]] = []
for points in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let name = "icon_\(points)x\(points)\(scale == 2 ? "@2x" : "").png"
        let dest = CGImageDestinationCreateWithURL(iconSet.appending(path: name) as CFURL,
                                                   UTType.png.identifier as CFString, 1, nil)!
        CGImageDestinationAddImage(dest, draw(pixels: points * scale), nil)
        guard CGImageDestinationFinalize(dest) else { fatalError("couldn't write \(name)") }
        images.append(["size": "\(points)x\(points)", "idiom": "mac", "filename": name, "scale": "\(scale)x"])
    }
}

let info = ["author": "xcode", "version": 1] as [String: Any]
let json: ([String: Any]) throws -> Data = {
    try JSONSerialization.data(withJSONObject: $0, options: [.prettyPrinted, .sortedKeys])
}
try json(["images": images, "info": info]).write(to: iconSet.appending(path: "Contents.json"))
try json(["info": info]).write(to: catalog.appending(path: "Contents.json"))
print("Wrote \(images.count) icons to \(iconSet.path)")

// Draws the tape app icon: a cassette on an amber squircle.
// usage: swift icon.swift <out.png> <size>

import AppKit

let out = CommandLine.arguments[1]
let size = CGFloat(Double(CommandLine.arguments[2])!)
let s = size / 1024.0

let image = NSImage(size: NSSize(width: size, height: size))
image.lockFocus()

func rgb(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat) -> NSColor {
    NSColor(calibratedRed: r/255, green: g/255, blue: b/255, alpha: 1)
}

// Background squircle with the standard macOS icon margin.
let inset = 100 * s
let bg = NSBezierPath(roundedRect:
    CGRect(x: inset, y: inset, width: size - 2*inset, height: size - 2*inset),
    xRadius: 185*s, yRadius: 185*s)
NSGradient(colors: [rgb(250, 173, 48), rgb(222, 110, 24)])!.draw(in: bg, angle: -90)

// Cassette shell.
let shellW = 640 * s, shellH = 400 * s
let shell = CGRect(x: (size - shellW)/2, y: (size - shellH)/2 + 20*s,
                   width: shellW, height: shellH)
let shellPath = NSBezierPath(roundedRect: shell, xRadius: 44*s, yRadius: 44*s)
rgb(38, 38, 42).setFill()
shellPath.fill()

// Label stripe across the upper shell.
let label = CGRect(x: shell.minX + 36*s, y: shell.midY - 40*s,
                   width: shellW - 72*s, height: shell.maxY - shell.midY + 4*s)
let labelPath = NSBezierPath(roundedRect: label, xRadius: 24*s, yRadius: 24*s)
rgb(238, 230, 212).setFill()
labelPath.fill()

// Recording dot on the label, top right.
rgb(216, 58, 44).setFill()
NSBezierPath(ovalIn: CGRect(x: label.maxX - 56*s, y: label.maxY - 56*s,
                            width: 34*s, height: 34*s)).fill()

// Reels: asymmetric tape packs (early in the meeting), cream hubs.
func reel(cx: CGFloat, packR: CGFloat) {
    let cy = label.midY
    rgb(58, 44, 36).setFill()   // wound tape
    NSBezierPath(ovalIn: CGRect(x: cx - packR, y: cy - packR,
                                width: 2*packR, height: 2*packR)).fill()
    rgb(238, 230, 212).setFill()  // hub ring
    NSBezierPath(ovalIn: CGRect(x: cx - 44*s, y: cy - 44*s,
                                width: 88*s, height: 88*s)).fill()
    rgb(38, 38, 42).setFill()     // hub hole
    NSBezierPath(ovalIn: CGRect(x: cx - 20*s, y: cy - 20*s,
                                width: 40*s, height: 40*s)).fill()
}
reel(cx: shell.midX - 150*s, packR: 100*s)
reel(cx: shell.midX + 150*s, packR: 68*s)

// Tape run: a clear loop hanging below the shell.
let tapeY = shell.minY - 44*s
let tape = NSBezierPath()
tape.lineWidth = 22*s
tape.lineCapStyle = .round
tape.lineJoinStyle = .round
tape.move(to: CGPoint(x: shell.minX + 96*s, y: shell.minY + 6*s))
tape.line(to: CGPoint(x: shell.minX + 168*s, y: tapeY))
tape.line(to: CGPoint(x: shell.maxX - 168*s, y: tapeY))
tape.line(to: CGPoint(x: shell.maxX - 96*s, y: shell.minY + 6*s))
rgb(58, 44, 36).setStroke()
tape.stroke()

image.unlockFocus()

let tiff = image.tiffRepresentation!
let rep = NSBitmapImageRep(data: tiff)!
rep.size = NSSize(width: size, height: size)
let png = rep.representation(using: .png, properties: [:])!
try! png.write(to: URL(fileURLWithPath: out))

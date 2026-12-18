import AppKit

/// The cassette as an 18-pt menu-bar glyph, drawn in code so it stays crisp
/// at every scale and needs no asset. Ready/transcribing are template
/// images (macOS tints them for light/dark menu bars and inverts them while
/// the menu is open); recording composites a red dot, so it's drawn in the
/// label color instead of as a template.
enum MenuBarIcon {
    enum State { case ready, recording, transcribing }

    static func image(_ state: State) -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let image = NSImage(size: size, flipped: false) { _ in
            let ink: NSColor = state == .recording ? .labelColor : .black
            let alpha: CGFloat = state == .transcribing ? 0.45 : 1
            ink.withAlphaComponent(alpha).setStroke()
            ink.withAlphaComponent(alpha).setFill()

            // Shell
            let shell = NSBezierPath(roundedRect: NSRect(x: 1.25, y: 4.25, width: 15.5, height: 10.5),
                                     xRadius: 2.2, yRadius: 2.2)
            shell.lineWidth = 1.5
            shell.stroke()

            // Reels (a fat one and a thin one, like the app icon)
            for (cx, r) in [(CGFloat(6.4), CGFloat(2.3)), (CGFloat(11.6), CGFloat(1.7))] {
                let reel = NSBezierPath(ovalIn: NSRect(x: cx - r, y: 9.5 - r, width: 2 * r, height: 2 * r))
                reel.lineWidth = 1.25
                reel.stroke()
                NSBezierPath(ovalIn: NSRect(x: cx - 0.6, y: 8.9, width: 1.2, height: 1.2)).fill()
            }

            // Tape loop hanging below
            let tape = NSBezierPath()
            tape.lineWidth = 1.25
            tape.lineCapStyle = .round
            tape.lineJoinStyle = .round
            tape.move(to: NSPoint(x: 5, y: 4.25))
            tape.line(to: NSPoint(x: 6.5, y: 2.2))
            tape.line(to: NSPoint(x: 11.5, y: 2.2))
            tape.line(to: NSPoint(x: 13, y: 4.25))
            tape.stroke()

            if state == .recording {
                // Punch a gap so the dot reads cleanly over the shell corner.
                NSGraphicsContext.saveGraphicsState()
                NSGraphicsContext.current?.compositingOperation = .clear
                NSBezierPath(ovalIn: NSRect(x: 10.5, y: 10.5, width: 8, height: 8)).fill()
                NSGraphicsContext.restoreGraphicsState()
                NSColor.systemRed.setFill()
                NSBezierPath(ovalIn: NSRect(x: 11.5, y: 11.5, width: 6, height: 6)).fill()
            }
            return true
        }
        image.isTemplate = state != .recording
        return image
    }
}

// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "tape-mac",
    platforms: [.macOS(.v15)],
    products: [
        .executable(name: "tapecap", targets: ["tapecap"]),
        .executable(name: "tapebar", targets: ["tapebar"]),
    ],
    targets: [
        .target(
            name: "TapeCapCore",
            linkerSettings: [
                .linkedFramework("AVFoundation"),
                .linkedFramework("CoreAudio"),
                .linkedFramework("AudioToolbox"),
            ]
        ),
        .executableTarget(
            name: "tapecap",
            dependencies: ["TapeCapCore"]
        ),
        .target(
            name: "TapeBarCore",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("CoreAudio"),
            ]
        ),
        .executableTarget(
            name: "tapebar",
            dependencies: ["TapeBarCore"],
            exclude: ["Info.plist"],
            linkerSettings: [
                .linkedFramework("AppKit"),
                // Embed Info.plist (bundle id, usage descriptions) into the
                // bare executable — abra's trick: TCC prompts need it when
                // the binary runs outside an .app bundle.
                .unsafeFlags([
                    "-Xlinker", "-sectcreate",
                    "-Xlinker", "__TEXT",
                    "-Xlinker", "__info_plist",
                    "-Xlinker", "Sources/tapebar/Info.plist",
                ]),
            ]
        ),
        .testTarget(
            name: "TapeMacTests",
            dependencies: ["TapeCapCore", "TapeBarCore"]
        ),
    ],
    swiftLanguageModes: [.v5]
)

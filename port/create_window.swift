// The White Wolf Launcher, the window of port/create.py: choose the Windows game, press "Create", watch the steps, play.
//
// It knows nothing about the port. `create.py --json check|make [GAME]` prints what there is to see, one JSON object on a line for each change, and
// stops when its standard input ends: at "Stop", and also if this program is gone. What it shows of the saves is in create_saves.swift.
// port/create.py compiles it and says in the app's Info.plist how it is called itself. Pictures and tests: port/tests/window.
import SwiftUI

/// What create.py prints (`Work.state` there)
struct Shown: Decodable {
    struct Game: Decodable { let folder, path, version, fault: String? }
    struct Need: Decodable, Hashable { let text, help: String; let link: URL? }
    struct Step: Decodable { let name, about, state: String; let progress, seconds: Double? }
    let game: Game
    let needs: [Need]
    let steps: [Step]
    let running: Bool
    let progress: Double?                       // of everything, from 0 to 1, while it is running
    let message, result, log, app: String?
    let lines: [String]

    /// The step to look at
    var current: Int? { steps.firstIndex { ["running", "failed"].contains($0.state) } }
    var isReady: Bool { game.version != nil && needs.isEmpty }
    var isFinished: Bool { steps.allSatisfy { $0.state == "done" } }
}

/// The lines that a program writes, each as soon as it is there (FileHandle.bytes.lines holds them back)
func lines(of pipe: Pipe) -> AsyncStream<String> {
    AsyncStream { continuation in
        Thread.detachNewThread {
            let file = fdopen(dup(pipe.fileHandleForReading.fileDescriptor), "r")
            var line: UnsafeMutablePointer<CChar>?, size = 0
            while getline(&line, &size, file) > 0 {
                continuation.yield(String(cString: line!).trimmingCharacters(in: .newlines))
            }
            free(line)
            fclose(file)
            continuation.finish()
        }
    }
}

/// create.py at work
@MainActor final class Talk {
    private let process = Process(), input = Pipe()

    /// heard: each line that it says. ended: and what it has complained about
    init(_ command: [String], heard: @escaping (Talk, String) -> Void, ended: @escaping (Talk, String) -> Void) {
        let output = Pipe(), errors = Pipe()
        process.executableURL = URL(fileURLWithPath: command[0])
        process.arguments = Array(command.dropFirst())
        (process.standardInput, process.standardOutput, process.standardError) = (input, output, errors)
        _ = fcntl(input.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)     // if it is gone, that isn't the end of this program, too
        do {
            try process.run()
        } catch {
            Task { ended(self, error.localizedDescription) }
            return
        }
        let complaints = Task { await lines(of: errors).reduce(into: [String]()) { $0.append($1) } }
        Task {
            for await line in lines(of: output) {
                heard(self, line)
            }
            ended(self, await complaints.value.suffix(6).joined(separator: "\n"))
        }
    }

    func say(_ what: some Encodable) {
        try? input.fileHandleForWriting.write(contentsOf: JSONEncoder().encode(what) + Data("\n".utf8))
    }

    /// It ends its work when its input ends
    func stop() {
        try? input.fileHandleForWriting.close()
    }

    func terminate() {
        if process.isRunning {
            process.terminate()
        }
    }
}

/// Runs create.py and keeps what it has said last
@MainActor final class Creator: ObservableObject {
    @Published private(set) var shown: Shown?
    @Published private(set) var isMaking = false
    @Published private(set) var isStopping = false
    @Published private(set) var fault: String?      // create.py itself doesn't work
    @Published var showsDetails = false
    @Published var isDropping = false               // here and not as @State, which the command line tools without Xcode can't compile
    private let program: [String]
    private var talk: Talk?
    private var hasAnswered = false             // create.py has said how it ended

    init(program: [String]) {
        self.program = program
    }

    /// Looks at a game, or at the one that was chosen or found before
    func check(_ game: String? = nil) {
        guard !isMaking else { return }
        talk?.terminate()
        run("check", game ?? shown?.game.path)
    }

    func make() {
        guard !isMaking, let game = shown?.game.path else { return }
        talk?.terminate()
        isMaking = true
        run("make", game)
    }

    func stop() {
        isStopping = isMaking
        talk?.stop()
    }

    func receive(_ line: String) {
        do {
            let new = try JSONDecoder().decode(Shown.self, from: Data(line.utf8))
            showsDetails = showsDetails || (new.result == "failed" && shown?.result != "failed" && !new.lines.isEmpty)
            (shown, hasAnswered, isMaking) = (new, !new.running, isMaking || new.running)
        } catch {
            fault = "\(line)\n\(error)"
        }
    }

    private func run(_ command: String, _ game: String?) {
        (fault, hasAnswered) = (nil, false)
        talk = Talk(program + ["--json", command] + (game.map { [$0] } ?? [])) { [weak self] talk, line in
            if talk === self?.talk { self?.receive(line) }
        } ended: { [weak self] talk, complaints in
            if talk === self?.talk { self?.finish(complaints) }     // otherwise another has begun meanwhile
        }
    }

    private func finish(_ complaints: String) {
        if isMaking, !NSApplication.shared.isActive {
            NSApplication.shared.requestUserAttention(.informationalRequest)
        }
        (talk, isMaking, isStopping) = (nil, false, false)
        if !hasAnswered {
            fault = fault ?? "port/create.py has ended early.\n" + complaints
        }
    }
}

// MARK: - What the user sees

struct Content: View {
    @ObservedObject var creator: Creator
    @ObservedObject var saves: Saves

    var body: some View {
        ScrollViewReader { scroll in
            Form {
                Section {
                    GameRow(creator: creator, game: creator.shown?.game)
                } header: {
                    VStack(alignment: .leading, spacing: 18) {
                        Heading()
                        Text("Windows game")
                    }
                }
                if let needs = creator.shown?.needs, !needs.isEmpty {
                    Section("What this Mac needs first") { ForEach(needs, id: \.self, content: NeedRow.init) }
                }
                if creator.shown?.app != nil {
                    SavesSection(saves: saves)
                }
                if let steps = creator.shown?.steps {
                    Section("Steps") { ForEach(steps.indices, id: \.self) { StepRow(step: steps[$0]).id($0) } }
                }
                if creator.showsDetails {
                    Section("Details") { Details(lines: creator.shown?.lines ?? [], log: creator.shown?.log).id(Details.place) }
                }
            }
            .formStyle(.grouped)
            .lowerBar { Footer(creator: creator, saves: saves) }
            .onChange(of: [creator.shown?.current, creator.showsDetails ? Details.place : nil]) { _, new in
                scroll.scrollTo(new[1] ?? new[0], anchor: .center)
            }
        }
        .toolbar {
            Spacer()
            Toggle("Details", isOn: $creator.showsDetails)
        }
        .frame(minWidth: 600, minHeight: creator.showsDetails ? 760 : 560)      // the window grows with the details
        .overlay { if creator.isDropping { WindowEdge().stroke(.tint, lineWidth: 6).ignoresSafeArea() } }
        .dropDestination(for: URL.self) { items, _ in take(items) } isTargeted: { creator.isDropping = $0 && !creator.isMaking }
    }

    /// What was dropped: saves, or the game
    func take(_ items: [URL]) -> Bool {
        guard let item = items.first, !creator.isMaking else { return false }
        if creator.shown?.app != nil, areSaves(items) { return saves.bring(items) }
        creator.check(item.path)
        return true
    }
}

struct Heading: View {
    var body: some View {
        HStack(spacing: 14) {
            Image(nsImage: NSApplication.shared.applicationIconImage).resizable().frame(width: 72, height: 72).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(launcher).font(.title2.bold())
                Text("Makes The Witcher 3 for this Mac from your own copy of the Windows game. The game’s folder is only read.")
                    .font(.body).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

/// A sign, a title with a text below it, and something on the right
struct Row<Trailing: View>: View {
    let sign: Sign
    let title: String
    let text: String
    @ViewBuilder let trailing: Trailing

    var body: some View {
        HStack(spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                sign.frame(width: 18)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                    let lines = text.components(separatedBy: "\n")      // each for itself: together, the last one would be cut off a little
                    ForEach(lines.indices, id: \.self) {
                        Text(lines[$0]).font(.subheadline).foregroundStyle(.secondary).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            Spacer(minLength: 8)
            trailing
        }
    }
}

struct Sign: View {
    let state: String
    var symbol = "circle"                       // for something that nobody has to do

    var body: some View {
        switch state {
        case "done": Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("Done")
        case "failed": Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).accessibilityLabel("Fault")
        case "running": ProgressView().controlSize(.small).accessibilityLabel("In progress")
        default: Image(systemName: symbol).foregroundStyle(symbol == "circle" ? .tertiary : .secondary).accessibilityLabel("Not done yet")
        }
    }
}

struct GameRow: View {
    @ObservedObject var creator: Creator
    let game: Shown.Game?

    var body: some View {
        Row(sign: sign, title: title, text: text) {
            Button("Choose…", action: choose).disabled(creator.isMaking)
        }
    }

    private var sign: Sign {
        guard let game else { return Sign(state: creator.fault == nil ? "running" : "failed") }
        return Sign(state: game.fault != nil ? "failed" : game.version != nil ? "done" : "to do")
    }

    private var title: String {
        guard let game else { return creator.fault == nil ? "Looking for the game…" : "port/create.py doesn’t work" }
        return game.path.map { URL(fileURLWithPath: $0).lastPathComponent } ?? "No game yet"
    }

    private var text: String {
        guard let game else { return creator.fault ?? "" }
        let known = [game.fault ?? game.version, game.folder].compactMap { $0 }
        return known.isEmpty ? "Choose the folder of the installed game, or drop it here." : known.joined(separator: "\n")
    }

    private func choose() {
        let panel = NSOpenPanel()
        (panel.canChooseDirectories, panel.canChooseFiles) = (true, true)
        panel.message = "Choose the folder of the installed Windows game."
        panel.prompt = "Choose"
        if let path = game?.path {
            panel.directoryURL = URL(fileURLWithPath: path).deletingLastPathComponent()
        }
        if panel.runModal() == .OK, let url = panel.url {
            creator.check(url.path)
        }
    }
}

struct NeedRow: View {
    let need: Shown.Need

    var body: some View {
        Row(sign: Sign(state: "failed"), title: need.text, text: need.help) {
            if let link = need.link {
                Button("Open") { NSWorkspace.shared.open(link) }
            }
        }
    }
}

struct StepRow: View {
    let step: Shown.Step

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Sign(state: step.state).frame(width: 18)
                Text(step.name).frame(width: 128, alignment: .leading)
                Text(step.about).font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                Spacer(minLength: 0)
                if let seconds = step.seconds {
                    Text(Duration.seconds(seconds), format: .time(pattern: .minuteSecond)).monospacedDigit().foregroundStyle(.secondary)
                }
            }
            if step.state == "running" {
                Group {
                    if let progress = step.progress { ProgressView(value: min(progress, 1)) } else { ProgressView() }
                }
                .progressViewStyle(.linear).padding(.leading, 28)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

struct Details: View {
    static let place = -1                       // in the list, where the steps have their numbers
    let lines: [String]
    let log: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScrollView([.horizontal, .vertical]) {
                Text(lines.isEmpty ? "Here is what the programs say while they work." : lines.joined(separator: "\n"))
                    .font(.system(size: 10.5, design: .monospaced)).foregroundStyle(lines.isEmpty ? .secondary : .primary)
                    .textSelection(.enabled).fixedSize()
            }
            .frame(maxWidth: .infinity, alignment: .leading).frame(height: 116)
            if let log {
                Button("Open the Whole Log") { NSWorkspace.shared.open(URL(fileURLWithPath: log)) }.controlSize(.small)
            }
        }
    }
}

/// What floats above the list: how far everything is, or how it has ended, and what can be done now
struct Footer: View {
    @ObservedObject var creator: Creator
    @ObservedObject var saves: Saves

    var body: some View {
        HStack(spacing: 10) {
            if creator.isMaking {
                Everything(title: title, progress: creator.shown?.progress).glassPanel()
            } else if saves.isBusy {
                Everything(title: saves.isStopping ? "Stopping…" : saves.said?.message ?? "", progress: saves.said?.progress).glassPanel()
            } else if !message.isEmpty {
                HStack(spacing: 8) {
                    if saves.isHeld || creator.shown?.result == "failed" { Sign(state: "failed") }
                    Text(message).lineLimit(3).textSelection(.enabled)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .glassPanel()
            } else {
                Spacer(minLength: 0)
            }
            buttons.controlSize(.large)
        }
    }

    @ViewBuilder private var buttons: some View {
        if creator.isMaking {
            Button("Stop", systemImage: "stop.fill", action: creator.stop).glassButton().disabled(creator.isStopping)
        } else if saves.isBusy {
            Button("Stop", systemImage: "stop.fill", action: saves.stop).glassButton().disabled(saves.isStopping)
            if saves.game != nil {
                Button("Play Now", systemImage: "play.fill", action: saves.playNow).glassButton()
            } else if let app = creator.shown?.app {
                Button("Play", systemImage: "play.fill") { saves.play(app) }.glassButton()
            }
        } else {
            if let app = creator.shown?.app {
                Button("Show in Finder", systemImage: "folder") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: app)]) }
                    .glassButton()
                Button(saves.isHeld ? "Play Anyway" : "Play", systemImage: "play.fill") { saves.play(app) }.glassButton(isMain: !canCreate)
            }
            if canCreate || creator.shown?.app == nil {
                Button(hasBegun ? "Continue" : "Create", systemImage: "hammer.fill", action: creator.make).glassButton(isMain: true).disabled(!canCreate)
            }
        }
    }

    private var canCreate: Bool {
        creator.shown.map { $0.isReady && !$0.isFinished } ?? false
    }

    private var hasBegun: Bool {
        ["stopped", "failed"].contains(creator.shown?.result)
    }

    private var message: String {
        if saves.isHeld { return saves.cloud?.message ?? "" }
        return creator.shown == nil ? "" : creator.fault ?? creator.shown?.message ?? ""
    }

    private var title: String {
        guard !creator.isStopping else { return "Stopping…" }
        guard let shown = creator.shown, let current = shown.current, shown.message == nil else { return creator.shown?.message ?? "" }
        return "Step \(current + 1) of \(shown.steps.count)"
    }
}

/// How far the whole work is
struct Everything: View {
    let title: String
    let progress: Double?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(title)
                Spacer(minLength: 8)
                if let progress {
                    Text(progress, format: .percent.precision(.fractionLength(0)).rounded(rule: .down)).monospacedDigit().fontWeight(.semibold)
                }
            }
            Group {                             // two different ones: a bar that gets its number later goes on drawing the wrong piece
                if let progress { ProgressView(value: min(progress, 1)) } else { ProgressView() }
            }
            .progressViewStyle(.linear).accessibilityHidden(true)
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Liquid Glass, and what stands in for it before macOS 26

/// false: the look before macOS 26, for the pictures in port/tests/window
@MainActor var hasGlass = true

extension View {
    /// Something that floats above the lower end of a list
    @ViewBuilder func lowerBar(@ViewBuilder _ content: () -> some View) -> some View {
        if #available(macOS 26, *), hasGlass {
            safeAreaBar(edge: .bottom) { GlassEffectContainer { content().padding(16) } }.scrollEdgeEffectStyle(.soft, for: .all)
        } else {
            safeAreaInset(edge: .bottom, spacing: 0) { content().padding(16).background(.bar) }
        }
    }

    @ViewBuilder func glassPanel() -> some View {
        if #available(macOS 26, *), hasGlass {
            padding(.horizontal, 16).padding(.vertical, 10).glassEffect(in: .rect(cornerRadius: 20))
        } else {
            self
        }
    }

    /// isMain: the one that Return presses
    @ViewBuilder func glassButton(isMain: Bool = false) -> some View {
        let button = keyboardShortcut(isMain ? .defaultAction : nil)
        if #available(macOS 26, *), hasGlass {
            if isMain { button.buttonStyle(.glassProminent) } else { button.buttonStyle(.glass) }
        } else {
            button
        }
    }
}

/// Along the edge of the window, with its corners
struct WindowEdge: Shape {
    func path(in rect: CGRect) -> Path {
        if #available(macOS 26, *) { ConcentricRectangle().path(in: rect) } else { RoundedRectangle(cornerRadius: 10).path(in: rect) }
    }
}

// MARK: - The program

let launcher = "The White Wolf Launcher"

@MainActor func makeWindow(_ content: some View) -> NSWindow {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 640, height: 728),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
    let view = NSHostingView(rootView: content)
    view.sceneBridgingOptions = .toolbars
    window.title = launcher
    window.titleVisibility = .hidden            // the heading says it
    window.isReleasedWhenClosed = false
    window.contentView = view
    return window
}

@MainActor final class Delegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let creator: Creator
    private let saves: Saves
    private let window: NSWindow

    init(program: [String], outside: Outside) {
        creator = Creator(program: program)
        saves = Saves(program: program, outside: outside)
        window = makeWindow(Content(creator: creator, saves: saves))
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.delegate = self
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate()
        creator.check()
        saves.begin()
        // macOS knows the game by the name of this app without its end (port/app.py)
        whenever((Bundle.main.bundleIdentifier ?? "").replacing(".launcher", with: ""), ends: saves.gameHasEnded)
    }

    /// The user may come back from getting Xcode or making room on the disk
    func applicationDidBecomeActive(_ notification: Notification) {
        if let shown = creator.shown, !shown.isReady {
            creator.check()
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        NSApplication.shared.terminate(nil)
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard creator.isMaking || saves.isBusy else { return .terminateNow }
        let alert = NSAlert()
        alert.messageText = "Stop and quit?"
        alert.informativeText = "What is finished stays, and the next time it goes on from here."
        alert.addButton(withTitle: "Stop and Quit")
        alert.addButton(withTitle: "Go On")
        return alert.runModal() == .alertFirstButtonReturn ? .terminateNow : .terminateCancel
    }
}

@MainActor func menus() -> NSMenu {
    let all = NSMenu()
    func add(_ title: String, _ items: [(String, Selector, String)]) {
        let menu = NSMenu(title: title)
        items.forEach { menu.addItem(withTitle: $0, action: $1, keyEquivalent: $2) }
        all.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = menu
    }
    add(launcher, [("Hide", #selector(NSApplication.hide), "h"), ("Quit", #selector(NSApplication.terminate), "q")])
    add("Edit", [("Cut", #selector(NSText.cut), "x"), ("Copy", #selector(NSText.copy(_:)), "c"), ("Paste", #selector(NSText.paste), "v"),
                 ("Select All", #selector(NSText.selectAll), "a")])
    add("Window", [("Close", #selector(NSWindow.performClose), "w"), ("Minimize", #selector(NSWindow.performMiniaturize), "m")])
    return all
}

#if !WINDOW_TEST
@main struct Main {
    @MainActor static func main() {
        guard let program = Bundle.main.object(forInfoDictionaryKey: "CreateProgram") as? [String] else {
            fatalError("Start port/create.py: it makes this program's app")
        }
        let app = NSApplication.shared, delegate = Delegate(program: program, outside: Outside())
        app.setActivationPolicy(.regular)
        app.mainMenu = menus()
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }
}
#endif

// The saves in The White Wolf Launcher: GOG's cloud, and saves from Steam or another computer.
//
// port/saves.py compares and copies them. Here is what the user sees of that, GOG's page for signing in, and the Mac's keychain, where the
// sign-in is kept. `create.py --json saves` takes what to do as a line of JSON on its standard input, and then talks as it always does.
import Security
import SwiftUI
import WebKit

/// What saves.py prints (`Work.state` there)
struct Said: Decodable {
    struct Question: Decodable, Hashable { let name, text: String }
    struct Old: Decodable { let names: [String], text: String }
    var running = false
    var progress: Double?
    var message, result: String?
    var token: Token?
    var ask = [Question]()                      // saves that have changed on both sides
    var full = false, attention = false
    var old: Old?                               // automatic saves that the game has replaced here, but GOG still has
    var room: String?                           // how much of GOG's cloud is in use
    var synced: Double?
}

/// What saves.py has made of the sign-in. It is as good as a password: only the keychain has it, and never a file, a message or a log
struct Token: Codable, Equatable {
    let refresh_token, user_id: String
    let renewed: Double
}

/// Where the token is kept between two starts
@MainActor struct Vault {
    var read: () -> (token: Token?, isThere: Bool)      // without a token although it is there: macOS keeps it back
    var write: (Token?) -> Bool                         // nil: there is none any more. Returns whether that worked
}

/// What the saves need of the rest of the Mac. The tests put something else in its place
@MainActor struct Outside {
    var vault = Vault.keychain()
    var signIn: (@escaping (String) -> Void) -> Void = SignIn.begin
    var play: (String) -> Void = {
        NSWorkspace.shared.openApplication(at: URL(fileURLWithPath: $0), configuration: NSWorkspace.OpenConfiguration())
    }
    var call: () -> Void = {                    // the icon in the Dock jumps once
        if !NSApplication.shared.isActive { NSApplication.shared.requestUserAttention(.informationalRequest) }
    }
    var agree: (String) -> Bool = { question(about: $0).runModal() == .alertFirstButtonReturn }     // to moving these old saves to the Trash
    var rest = Duration.seconds(2)              // after the game has ended, so that it is really gone
}

/// Runs saves.py and keeps what it has said last
@MainActor final class Saves: ObservableObject {
    enum Job: String, Encodable { case signIn = "sign in", look, sync, signOut = "sign out", bring = "import" }

    @Published private(set) var job: Job?           // what is being done
    @Published private(set) var isStopping = false
    @Published private(set) var cloud: Said?        // about GOG's cloud
    @Published private(set) var imported: Said?     // about saves from elsewhere
    @Published private(set) var isSignedIn = false
    @Published private(set) var isKept = true       // the keychain takes the sign-in
    @Published private(set) var synced: Date?       // nil: never, and then nothing is compared without being asked
    @Published private(set) var old: Said.Old?      // this and the next two: as GOG has answered the last time. nil: there are none
    @Published private(set) var room: String?       // nil: it hasn't answered yet
    @Published private(set) var isFull = false
    @Published private(set) var game: String?       // the app that starts as soon as the saves have been compared
    @Published private(set) var isHeld = false      // it hasn't started, because the user should see something first
    private let program: [String], outside: Outside
    private var token: Token?
    private var talk: Talk?
    private var hasAnswered = false

    init(program: [String], outside: Outside) {
        (self.program, self.outside) = (program, outside)
    }

    /// Something that takes a while, or that the game is waiting for
    var isBusy: Bool { job == .sync || job == .bring || (job != nil && game != nil) }
    var said: Said? { job == .bring ? imported : cloud }

    /// If somebody has signed in: what is new?
    func begin() {
        let kept = outside.vault.read()
        (token, isSignedIn) = (kept.token, kept.token != nil)
        if isSignedIn {
            run(.look)
        } else if kept.isThere {
            cloud = Said(message: "This launcher has changed since you signed in, so macOS keeps the sign-in back. Please sign in again.", result: "signed out")
        }
    }

    func signIn() {
        outside.signIn { [weak self] in self?.run(.signIn, code: $0) }
    }

    func signOut() { run(.signOut) }

    /// keep: "here" or "there", for those that have changed on both sides
    func sync(keep: String? = nil) { run(.sync, keep: keep) }

    /// Moves the old automatic saves at GOG to the Trash, if the user agrees. Then the saves are compared as always
    func clear() {
        if let old, outside.agree(old.text) { run(.sync, trash: old.names) }
    }

    func bring(_ files: [URL]) -> Bool {
        guard job == nil else { return false }
        run(.bring, files: files.map(\.path))
        return true
    }

    func stop() {
        game = nil
        isStopping = true
        talk?.stop()
    }

    /// Starts the game. If its saves are kept the same as GOG's, they are compared first
    func play(_ app: String) {
        guard isSignedIn, !isHeld, synced != nil || job != nil else {
            isHeld = false
            return outside.play(app)
        }
        game = app
        run(.sync)                              // if something else is being done, finish() goes on
    }

    func playNow() {
        guard let app = game else { return }
        stop()
        outside.play(app)
    }

    func gameHasEnded() {
        Task {
            try? await Task.sleep(for: outside.rest)
            if isSignedIn, synced != nil { run(.sync) }
        }
    }

    private func run(_ job: Job, code: String? = nil, keep: String? = nil, trash: [String]? = nil, files: [String]? = nil) {
        struct Asked: Encodable { let `do`: Job, token: Token?, code, keep: String?, trash, files: [String]? }
        guard self.job == nil else { return }
        (self.job, isStopping, isHeld, hasAnswered) = (job, false, false, false)
        talk = Talk(program + ["--json", "saves"]) { [weak self] _, line in
            self?.receive(line)
        } ended: { [weak self] _, complaints in
            self?.finish(complaints)
        }
        talk?.say(Asked(do: job, token: [.signIn, .bring].contains(job) ? nil : token, code: code, keep: keep, trash: trash, files: files))
    }

    private func receive(_ line: String) {
        guard let new = try? JSONDecoder().decode(Said.self, from: Data(line.utf8)) else { return }     // finish() says that there was no answer
        show(new)
        hasAnswered = !new.running
        if let token = new.token, token != self.token { keep(token) }
    }

    private func show(_ new: Said) {
        if job == .bring { imported = new } else { cloud = new }
        synced = new.synced.map(Date.init(timeIntervalSince1970:)) ?? synced
        if let found = new.old { (old, room, isFull) = (found.names.isEmpty ? nil : found, new.room, new.full) }
    }

    private func keep(_ new: Token?) {
        (token, isSignedIn, isKept) = (new, new != nil, outside.vault.write(new))
    }

    private func finish(_ complaints: String) {
        if !hasAnswered { show(Said(message: "port/saves.py has ended early.\n" + complaints, result: "failed")) }
        let done = job
        (job, talk) = (nil, nil)
        if done == .signOut || cloud?.result == "signed out" {
            keep(nil)
            (synced, old, room, isFull, cloud) = (nil, nil, nil, false, done == .signOut ? nil : cloud)
        }
        if done == .signIn, isSignedIn { return run(.look) }       // nothing is copied before the user has seen what there is
        let isFine = cloud.map { $0.result == "done" && $0.ask.isEmpty } ?? true
        if let app = game {
            if isSignedIn, synced != nil, done == .bring || done == .look && isFine { return run(.sync) }
            (game, isHeld) = (nil, !isFine)
            if isFine { return outside.play(app) }
        }
        if done == .sync, !isFine, cloud?.result != "stopped" { outside.call() }
    }
}

@MainActor func question(about old: String) -> NSAlert {
    let alert = NSAlert()
    alert.messageText = "Move old automatic saves from GOG’s cloud to the Trash?"
    alert.informativeText = """
        \(old). The game has already replaced them here with newer ones.

        Your own saves and the newest automatic ones stay at GOG. To get an old one back, take it out of the Trash and use “Import Saves…”.
        """
    alert.addButton(withTitle: "Move to Trash")
    alert.addButton(withTitle: "Cancel")
    return alert
}

extension Said {
    init(message: String, result: String) {
        (self.message, self.result) = (message, result)
    }
}

/// Whether these are saves, or folders with some. Anything else that is dropped into the window is the game, but not from the Trash: macOS may not
/// let this program look into a folder there, and saves.py says so
func areSaves(_ items: [URL]) -> Bool {
    items.contains { item in
        let inside = (try? FileManager.default.contentsOfDirectory(atPath: item.path)) ?? []
        return ([item.lastPathComponent] + inside).contains { $0.lowercased().hasSuffix(".sav") || $0.lowercased() == "gamesaves" }
            || item.pathComponents.contains(".Trash")
    }
}

/// Does something whenever this app has ended. It may have been started from anywhere
@MainActor func whenever(_ app: String, ends act: @escaping @MainActor () -> Void) {
    let center = NSWorkspace.shared.notificationCenter
    center.addObserver(forName: NSWorkspace.didTerminateApplicationNotification, object: nil, queue: .main) { notification in
        let ended = notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
        if ended?.bundleIdentifier == app {
            MainActor.assumeIsolated(act)
        }
    }
}

// MARK: - What the user sees

struct SavesSection: View {
    @ObservedObject var saves: Saves

    var body: some View {
        Section("Saves") {
            Row(sign: cloudSign, title: "GOG’s cloud", text: cloudText) {
                Group {
                    if saves.isSignedIn {
                        Button("Sign Out", action: saves.signOut)
                        Button("Sync Now") { saves.sync() }
                    } else {
                        Button("Sign In…", action: saves.signIn)
                    }
                }
                .disabled(saves.job != nil)
            }
            if saves.job == nil, let cloud = saves.cloud {
                if !cloud.ask.isEmpty {
                    Row(sign: Sign(state: "failed"), title: "Which one do you want to keep?", text: question(cloud.ask)) {
                        Button("GOG’s") { saves.sync(keep: "there") }
                        Button("This Mac’s") { saves.sync(keep: "here") }
                    }
                }
            }
            if saves.synced != nil, let room = saves.room {
                Row(sign: saves.isFull ? Sign(state: "failed") : Sign(state: "to do", symbol: "trash"),
                    title: saves.isFull ? "Make room in GOG’s cloud" : "Old automatic saves", text: "\(oldText)\n\(room) are in use at GOG.") {
                    if saves.isFull, saves.old == nil {
                        Button("Open GOG’s Page") { NSWorkspace.shared.open(GOG.storage) }
                    } else {
                        Button("Move to Trash…", action: saves.clear).disabled(saves.old == nil || saves.job != nil)
                    }
                }
            }
            Row(sign: importSign, title: "From Steam or another computer", text: importText) {
                Button("Steam’s Page") { NSWorkspace.shared.open(steam) }
                Button("Import Saves…", action: choose).disabled(saves.job != nil)
            }
        }
    }

    private var cloudSign: Sign {
        if let job = saves.job, job != .bring { return Sign(state: "running") }
        if let cloud = saves.cloud, cloud.attention || ["failed", "signed out"].contains(cloud.result) { return Sign(state: "failed") }
        return saves.synced == nil ? Sign(state: "to do", symbol: "cloud") : Sign(state: "done")
    }

    private var cloudText: String {
        var lines = [saves.cloud?.message ?? "Sign in to keep your saves the same here and on your other computers."]
        if saves.isSignedIn, saves.job == nil || saves.job == .bring {
            if let synced = saves.synced {
                let time = DateFormatter()
                (time.locale, time.dateStyle, time.timeStyle, time.doesRelativeDateFormatting) = (Locale(identifier: "en_GB"), .medium, .short, true)
                lines.append("Last compared: \(time.string(from: synced)). While this launcher is open, it compares them before you play and after you quit.")
            } else {
                lines.append("“Sync Now” copies to each side what it lacks, and deletes nothing. From then on it happens before you play and after you quit.")
            }
        }
        if !saves.isKept, saves.isSignedIn {
            lines.append("The Mac’s keychain hasn’t taken the sign-in, so the next time you’ll have to sign in again.")
        }
        return lines.joined(separator: "\n")
    }

    private var oldText: String {
        if let old = saves.old { return "The game has replaced these here, but GOG still has them: \(old.text)." }
        return saves.isFull ? "There are no old automatic saves. On GOG’s page you can delete others." : "GOG has none that the game has replaced here."
    }

    private func question(_ saves: [Said.Question]) -> String {
        let named = saves.prefix(3).map(\.text) + (saves.count > 3 ? ["and \(saves.count - 3) more"] : [])
        return named.joined(separator: "\n") + "\nA copy of the other one is kept on this Mac."
    }

    private var importSign: Sign {
        if saves.job == .bring { return Sign(state: "running") }
        return saves.imported?.result.map { Sign(state: $0) } ?? Sign(state: "to do", symbol: "square.and.arrow.down")
    }

    private var importText: String {
        saves.imported?.message ?? "Download them from Steam’s page, then drop them here or choose them. None of those here is replaced."
    }

    private func choose() {
        let panel = NSOpenPanel()
        (panel.canChooseDirectories, panel.canChooseFiles, panel.allowsMultipleSelection) = (true, true, true)
        panel.message = "Choose saves of The Witcher 3 (.sav), or a folder with some."
        panel.prompt = "Import"
        if panel.runModal() == .OK {
            _ = saves.bring(panel.urls)
        }
    }
}

let steam = URL(string: "https://store.steampowered.com/account/remotestorage")!

// MARK: - GOG's page for signing in

enum GOG {
    /// As GOG's own program opens it, with what saves.py signs in as
    static let page = URL(string: "https://auth.gog.com/auth?client_id=46899977096215655&response_type=code&layout=galaxy"
                                  + "&redirect_uri=https%3A%2F%2Fembed.gog.com%2Fon_login_success%3Forigin%3Dclient")!
    static let storage = URL(string: "https://www.gog.com/account/cloud-saves")!

    /// The page ends at an address that has the code for saves.py in it
    static func code(in address: URL?) -> String? {
        guard let address, address.scheme == "https", ["embed.gog.com", "www.gog.com"].contains(address.host()), address.path() == "/on_login_success"
        else { return nil }
        return URLComponents(url: address, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "code" }?.value
    }
}

/// GOG's own page in a window. This program doesn't read what is typed there. It waits for the address at which the page ends
@MainActor final class SignIn: NSObject, WKNavigationDelegate, WKUIDelegate, NSWindowDelegate {
    private static var shown: SignIn?
    let web: WKWebView
    let window: NSWindow
    private let done: (String) -> Void

    static func begin(_ done: @escaping (String) -> Void) {
        shown = shown ?? SignIn(GOG.page, done)
        shown?.window.makeKeyAndOrderFront(nil)
    }

    init(_ page: URL, _ done: @escaping (String) -> Void) {
        self.done = done
        let settings = WKWebViewConfiguration()
        settings.websiteDataStore = .nonPersistent()                // nothing of it stays behind
        settings.applicationNameForUserAgent = "Safari/605.1.15"    // what it is, a part of macOS. Some pages turn away what they don't know
        web = WKWebView(frame: .zero, configuration: settings)
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 760), styleMask: [.titled, .closable, .resizable],
                          backing: .buffered, defer: false)
        super.init()
        (web.navigationDelegate, web.uiDelegate) = (self, self)
        window.title = "Sign In to GOG"
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = NSHostingView(rootView: SignInPage(web: web, useBrowser: { [weak self] in self?.useBrowser() }))
        window.center()
        web.load(URLRequest(url: page))
    }

    private func finish(_ code: String) {
        window.close()
        done(code)
    }

    func windowWillClose(_ notification: Notification) {
        web.stopLoading()
        Self.shown = nil
    }

    func webView(_ web: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let code = GOG.code(in: action.request.url) else { return .allow }
        finish(code)
        return .cancel
    }

    func webView(_ web: WKWebView, didCommit navigation: WKNavigation?) {
        window.subtitle = web.url?.host() ?? ""                     // so that everybody can see whose page it is
    }

    /// A page that wants a window of its own gets this one
    func webView(_ web: WKWebView, createWebViewWith settings: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        web.load(action.request)
        return nil
    }

    func webView(_ web: WKWebView, didFailProvisionalNavigation navigation: WKNavigation?, withError error: any Error) {
        guard window.isVisible, (error as NSError).domain == NSURLErrorDomain, (error as NSError).code != NSURLErrorCancelled else { return }
        let alert = NSAlert()
        alert.messageText = "GOG’s page can’t be opened"
        alert.informativeText = error.localizedDescription
        alert.beginSheetModal(for: window) { [window] _ in window.close() }
    }

    /// Google, for example, lets nobody sign in inside another program
    private func useBrowser() {
        NSWorkspace.shared.open(GOG.page)
        let alert = NSAlert(), field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        alert.messageText = "Sign in to GOG in your browser"
        alert.informativeText = "At the end GOG shows an empty page or a fault. That is as it should be: copy the whole address of that page, and paste it here."
        field.placeholderString = "https://embed.gog.com/on_login_success?…code=…"
        alert.accessoryView = field
        alert.addButton(withTitle: "Sign In")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        while alert.runModal() == .alertFirstButtonReturn {
            if let code = GOG.code(in: URL(string: field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines))) { return finish(code) }
            alert.informativeText = "That isn’t it. The address has “gog.com/on_login_success” at its beginning, and a code further on."
        }
    }
}

struct SignInPage: View {
    struct Page: NSViewRepresentable {
        let web: WKWebView
        func makeNSView(context: Context) -> WKWebView { web }
        func updateNSView(_ view: WKWebView, context: Context) {}
    }
    let web: WKWebView
    let useBrowser: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            Page(web: web)
            Divider()
            HStack {
                Text("This is GOG’s own page. The launcher doesn’t read what you type here.").font(.subheadline).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 12)
                Button("Use My Browser…", action: useBrowser)
            }
            .padding(12)
        }
    }
}

// MARK: - The keychain

extension Vault {
    /// The user's own keychain. The two others are for port/tests/window/outside.py
    static func keychain(adding: [CFString: Any] = [:], finding: [CFString: Any] = [:]) -> Vault {
        /// Functions for which there is nothing newer, unless a program is signed by a developer whom Apple knows. The compiler warns of them
        func old<Function>(_ name: String, _ type: Function.Type) -> Function? { dlsym(dlopen(nil, RTLD_NOW), name).map { unsafeBitCast($0, to: type) } }
        // After each change of its program this app is another one for the keychain. macOS would ask for the keychain's password then, in the launcher's
        // name. Signing in to GOG again is better than getting used to that
        _ = old("SecKeychainSetUserInteractionAllowed", (@convention(c) (DarwinBoolean) -> OSStatus).self)?(false)

        let item: [CFString: Any] = [kSecClass: kSecClassGenericPassword, kSecAttrService: Bundle.main.bundleIdentifier ?? launcher, kSecAttrAccount: "GOG"]
        func find(_ what: CFString) -> CFTypeRef? {
            var found: CFTypeRef?
            return SecItemCopyMatching(item.merging(finding) { $1 }.merging([what: true]) { $1 } as CFDictionary, &found) == errSecSuccess ? found : nil
        }
        return Vault {
            ((find(kSecReturnData) as? Data).flatMap { try? JSONDecoder().decode(Token.self, from: $0) }, find(kSecReturnRef) != nil)
        } write: { new in
            // SecItemDelete doesn't remove what the launcher has put there before its last change, and then there is no room for a new one
            if let before = find(kSecReturnRef) { _ = old("SecKeychainItemDelete", (@convention(c) (CFTypeRef) -> OSStatus).self)?(before) }
            guard let new, let data = try? JSONEncoder().encode(new) else { return find(kSecReturnRef) == nil }
            let more: [CFString: Any] = [kSecValueData: data, kSecAttrLabel: launcher + ": GOG"]
            return SecItemAdd(item.merging(adding) { $1 }.merging(more) { $1 } as CFDictionary, nil) == errSecSuccess
        }
    }
}

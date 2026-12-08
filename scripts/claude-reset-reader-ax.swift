// Read only the two pages belonging to this check. Apple Events JavaScript access is unnecessary.
import AppKit
import ApplicationServices
import Foundation

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

guard CommandLine.arguments.count == 4,
      let expected = URL(string: CommandLine.arguments[1]),
      let marker = URLComponents(url: expected, resolvingAgainstBaseURL: false)?.queryItems?
        .first(where: { $0.name == "quota_check" })?.value ?? expected.fragment,
      marker.hasPrefix("ai-quotas-") else {
    fail("Invalid reset-check URL.")
}
let page = CommandLine.arguments[2]
let profilePage = ["profile", "windows"].contains(page) && expected.scheme == "chrome" && expected.host == "version"
let claudePage = ["usage", "grants"].contains(page) && expected.scheme == "https" && expected.host == "claude.ai"
guard profilePage || claudePage else { fail("Invalid check mode or host.") }
let chromeRoot = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/Google/Chrome").path + "/"
guard AXIsProcessTrusted() else {
    fail("The Chrome reset reader needs macOS Accessibility access on this Mac.")
}
let chromePidEnv = ProcessInfo.processInfo.environment["CLAUDE_RESET_CHROME_PID"].flatMap(pid_t.init)
let preferredChrome = chromePidEnv.flatMap { NSRunningApplication(processIdentifier: $0) }
guard let chrome = preferredChrome ?? NSRunningApplication.runningApplications(withBundleIdentifier: "com.google.Chrome").first else {
    fail("Chrome is unavailable. Open the configured Chrome profile and sign in to Claude.")
}
let app = AXUIElementCreateApplication(chrome.processIdentifier)
AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
func attr(_ element: AXUIElement, _ key: String) -> AnyObject? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, key as CFString, &value) == .success else { return nil }
    return value
}
func children(_ element: AXUIElement) -> [AXUIElement] {
    attr(element, "AXChildren") as? [AXUIElement] ?? []
}
func findPage(_ element: AXUIElement, url: String, depth: Int = 0) -> AXUIElement? {
    if attr(element, "AXRole") as? String == "AXWebArea" {
        return (attr(element, "AXURL") as? URL)?.absoluteString == url ? element : nil
    }
    if depth < 30 {
        for child in children(element) {
            if let match = findPage(child, url: url, depth: depth + 1) { return match }
        }
    }
    return nil
}
func send(_ object: Any) -> Never {
    guard let data = try? JSONSerialization.data(withJSONObject: object) else { fail("Invalid observation.") }
    FileHandle.standardOutput.write(data)
    exit(0)
}
if page == "windows" {
    var titles: [String: [String]] = [:]
    for window in attr(app, "AXWindows") as? [AXUIElement] ?? [] {
        guard let title = attr(window, "AXTitle") as? String,
              let suffix = title.range(of: " - Google Chrome - ", options: .backwards) else { continue }
        titles[String(title[suffix.upperBound...]), default: []].append(String(title[..<suffix.lowerBound]))
    }
    send(titles)
}
func ownedUsagePageSelected() -> Bool {
    guard let tabId = Int(CommandLine.arguments[3]) else { return false }
    if let pid = chromePidEnv {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        proc.arguments = [
            "-l", "JavaScript", "-e",
            "const app = Application(\(pid)); app.running() && app.windows().some(w => String(w.activeTab.id()) === '\(tabId)' && String(w.activeTab.url() || '') === 'https://claude.ai/new#settings/usage');",
        ]
        let pipe = Pipe()
        proc.standardOutput = pipe
        try? proc.run()
        proc.waitUntilExit()
        let out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        return out.trimmingCharacters(in: .whitespacesAndNewlines) == "true"
    }
    let query = """
    tell application id "com.google.Chrome"
        if not running then return false
        repeat with w in windows
            set t to active tab of w
            if (id of t as text) is "\(tabId)" then return (URL of t is "https://claude.ai/new#settings/usage")
        end repeat
    end tell
    return false
    """
    var error: NSDictionary?
    return NSAppleScript(source: query)?.executeAndReturnError(&error).booleanValue == true
}
let email = try! NSRegularExpression(pattern: #"^[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}$"#,
                                     options: .caseInsensitive)
var openedMenu = false
var identitySeen: Date?
let deadline = Date().addingTimeInterval(25)
repeat {
    let windows = attr(app, "AXWindows") as? [AXUIElement] ?? []
    var areas = windows.compactMap { findPage($0, url: expected.absoluteString) }
    if areas.isEmpty && page == "usage" {
        // The web app can normalize the settings route and remove the query.
        // A single matching page and the account email must both be verified.
        areas = windows.compactMap { findPage($0, url: "https://claude.ai/new#settings/usage") }
        if !areas.isEmpty && (areas.count != 1 || !ownedUsagePageSelected()) {
            fail("Could not identify the reset check’s Usage tab after Claude redirected it.")
        }
    }
    for area in areas {
        var stack = [area], accountMenu: AXUIElement?, emails = Set<String>(), totals = Set<Int>()
        var hasLimitHeading = false
        while let node = stack.popLast() {
            let role = attr(node, "AXRole") as? String
            if role == "AXPopUpButton" && attr(node, "AXDescription") as? String == "Account menu" {
                accountMenu = node
            }
            if role == "AXStaticText", let text = attr(node, "AXValue") as? String {
                if profilePage, text.hasPrefix(chromeRoot) {
                    let directory = String(text.dropFirst(chromeRoot.count))
                    if directory == "Default" || directory.range(of: #"^Profile [1-9][0-9]*$"#, options: .regularExpression) != nil {
                        send(["directory": directory])
                    }
                }
                if page == "grants", text.hasPrefix("{"),
                   let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] {
                    guard let detail = object["cedar_ember"] as? [String: Any],
                          let eligible = detail["eligible"] as? Bool,
                          let grants = detail["grants"] as? [[String: Any]] else {
                        fail("Claude did not return a reset inventory for the configured organization.")
                    }
                    // Return only reset inventory fields. Allow the caller to validate every row.
                    let fields: Set<String> = ["id", "ends_at", "clears", "resets_left", "type", "label", "paused", "usable_now"]
                    send(["eligible": eligible, "grants": grants.map { $0.filter { fields.contains($0.key) } }])
                }
                if page == "usage" {
                    if text == "Limit resets" { hasLimitHeading = true }
                    if email.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) != nil {
                        emails.insert(text.lowercased())
                    }
                    let parts = text.split(separator: " ")
                    if parts.count == 2 && parts[1] == "available", let n = Int(parts[0]) { totals.insert(n) }
                }
            }
            stack.append(contentsOf: children(node))
        }
        if page == "usage" && openedMenu && !emails.isEmpty {
            guard emails.count == 1 else { fail("Claude showed multiple account identities.") }
            guard totals.count <= 1 else { fail("Claude showed ambiguous reset totals.") }
            identitySeen = identitySeen ?? Date()
            // The account menu can mount before the asynchronous usage request returns.
            // Allow an omitted section only with a second, complete empty vendor listing.
            if (hasLimitHeading && totals.count == 1) || Date().timeIntervalSince(identitySeen!) >= 4 {
                send(["account": emails.first!, "section": hasLimitHeading, "total": totals.first as Any? ?? NSNull()])
            }
        }
        if page == "usage", !openedMenu, let menu = accountMenu {
            guard AXUIElementPerformAction(menu, "AXPress" as CFString) == .success else {
                fail("Unable to open the Claude account menu.")
            }
            openedMenu = true
        }
    }
    Thread.sleep(forTimeInterval: 0.25)
} while Date() < deadline
if profilePage { fail("The Chrome profile directory could not be verified in chrome://version.") }
fail(page == "usage" ? "Claude account could not be verified. Check sign-in in the configured Chrome profile." :
     "Claude did not load the reset inventory. Check the Chrome session and organization.")

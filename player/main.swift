// 曲の一覧 (/songs) から呼ばれ、開いている Mac の Music.app で曲を流す。
//
//   recent-albums://play?name=…&artist=…&album=…&duration=…&disc=…&no=…
//
// Web ページから Music.app を直接操作する手段は無いので、専用の URL を受け取るだけのアプリにしている。
// 曲の persistentID は Mac ごとに違うため、曲名などで探す。流したらすぐに終わり、常駐しない。
//
// どの Web ページからでも呼べる URL なので、できるのは「ライブラリにある曲を流す」ことだけにする。
// 値はスクリプトの文字列に埋め込まず、引数として渡す。
//
//   RecentAlbumsPlayer --find <URL>   流さずに、見つけた曲を表示する (確認用)
import AppKit

let source = """
on findSong(n, ar, al, d, disc, no)
    tell application "Music"
        set found to (every track of library playlist 1 whose name is n and album is al)
        set best to missing value
        set bestScore to -1
        repeat with t in found
            set diff to (duration of t) - d
            if diff > -3 and diff < 3 then
                set score to 0
                if artist of t is ar then set score to score + 2
                if track number of t is no and (disc number of t is disc or disc is 0) then set score to score + 1
                if score > bestScore then
                    set best to contents of t
                    set bestScore to score
                end if
            end if
        end repeat
        return best
    end tell
end findSong

on describe(n, ar, al, d, disc, no)
    set t to findSong(n, ar, al, d, disc, no)
    if t is missing value then return ""
    tell application "Music" to return (name of t) & " / " & (artist of t) & " / " & (album of t) & " #" & (track number of t)
end describe

on playSong(n, ar, al, d, disc, no)
    set t to findSong(n, ar, al, d, disc, no)
    if t is missing value then return ""
    tell application "Music" to play t with once
    return "ok"
end playSong
"""

struct Song {
    let name, artist, album: String
    let duration: Double
    let disc, no: Int32

    init?(_ url: URL) {
        guard url.scheme == "recent-albums", url.host == "play",
              let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems else { return nil }
        let q = Dictionary(items.map { ($0.name, $0.value ?? "") }, uniquingKeysWith: { a, _ in a })
        guard let name = q["name"], !name.isEmpty, let duration = Double(q["duration"] ?? ""), duration.isFinite else { return nil }
        self.name = name
        artist = q["artist"] ?? ""
        album = q["album"] ?? ""
        self.duration = duration
        disc = Int32(q["disc"] ?? "") ?? 0
        no = Int32(q["no"] ?? "") ?? 0
    }
}

struct Failure: Error { let message: String }

/// スクリプトのハンドラを、値を引数として渡して呼ぶ。見つからなければ空文字列が返る。
func call(_ handler: String, _ s: Song) throws -> String {
    let args = NSAppleEventDescriptor.list()
    for (i, d) in [NSAppleEventDescriptor(string: s.name), .init(string: s.artist), .init(string: s.album),
                   .init(double: s.duration), .init(int32: s.disc), .init(int32: s.no)].enumerated() {
        args.insert(d, at: i + 1)
    }
    // 'ascr' / 'psbr' (サブルーチンの呼び出し)、'snam' (名前)、'----' (引数)
    let event = NSAppleEventDescriptor(eventClass: 0x61736372, eventID: 0x70736272, targetDescriptor: nil,
                                       returnID: AEReturnID(kAutoGenerateReturnID), transactionID: AETransactionID(kAnyTransactionID))
    event.setDescriptor(NSAppleEventDescriptor(string: handler.lowercased()), forKeyword: 0x736e616d)
    event.setDescriptor(args, forKeyword: keyDirectObject)
    var error: NSDictionary?
    guard let script = NSAppleScript(source: source) else { throw Failure(message: "スクリプトを読めませんでした") }
    let result = script.executeAppleEvent(event, error: &error)
    if let error {
        if error[NSAppleScript.errorNumber] as? Int == -1743 {
            throw Failure(message: "Music.app を操作する許可がありません。\nシステム設定の「プライバシーとセキュリティ」→「オートメーション」で許可してください。")
        }
        throw Failure(message: error[NSAppleScript.errorMessage] as? String ?? "\(error)")
    }
    return result.stringValue ?? ""
}

final class Delegate: NSObject, NSApplicationDelegate {
    var handled = false

    func application(_ app: NSApplication, open urls: [URL]) {
        handled = true
        guard let url = urls.first, let song = Song(url) else { return fail("曲の指定を読み取れませんでした", "") }
        do {
            if try call("playSong", song).isEmpty {
                return fail("この Mac の Music.app に曲が見つかりません", "\(song.name)\n\(song.artist) — \(song.album)")
            }
            app.terminate(nil)
        } catch {
            fail("曲を流せませんでした", (error as? Failure)?.message ?? error.localizedDescription)
        }
    }

    func applicationDidFinishLaunching(_ n: Notification) {
        // URL を渡されずに開かれたときは、することが無いので終わる
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { if !self.handled { NSApp.terminate(nil) } }
    }

    func fail(_ title: String, _ text: String) {
        NSApp.activate()
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        a.runModal()
        NSApp.terminate(nil)
    }
}

let argv = CommandLine.arguments
if argv.count == 3, argv[1] == "--find" {
    guard let url = URL(string: argv[2]), let song = Song(url) else { print("URL を読み取れない"); exit(2) }
    do {
        let r = try call("describe", song)
        print(r.isEmpty ? "見つからない" : r)
        exit(r.isEmpty ? 1 : 0)
    } catch { print((error as? Failure)?.message ?? "\(error)"); exit(2) }
}
let app = NSApplication.shared
let delegate = Delegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()

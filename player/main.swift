// 曲の一覧 (/songs) や、アルバム・プレイリストの中から呼ばれ、開いている Mac の Music.app で曲を続けて流す。
//
//   recent-albums://play?q=<曲の並び>
//
// q は [[曲名, アーティスト, アルバム, 長さ, ディスク番号, トラック番号], ...] の JSON を deflate で縮め、base64url にしたもの。
//
// Web ページから Music.app を直接操作する手段は無いので、専用の URL を受け取るだけのアプリにしている。
// 流し始めたらすぐに終わり、常駐しない。曲の persistentID は Mac ごとに違うため、曲名などで探す。
// ライブラリ全体を読むのに数秒掛かるので、曲名と persistentID の対応を ~/Library/Caches に置いて使い回す。
//
// 続けて流すために、専用のプレイリスト 1 つに曲を並べ替えて入れる。流し始めた後に足した曲へは進まないので、
// 全部並べてから流す。
//
// どの Web ページからでも呼べる URL なので、できるのは「専用のプレイリストを入れ替えて流す」ことだけにする。
// 値はスクリプトの文字列に埋め込まず、引数として渡す。
//
//   RecentAlbumsPlayer --find <URL>   流さずに、見つけた曲を表示する (確認用)
//   RecentAlbumsPlayer --play <URL>   URL を開いたときと同じように流す (確認用)
import AppKit

let playlistName = "recent-albums で再生中"
let maxSongs = 200

let source = """
on readLibrary()
    set text item delimiters to character id 30
    tell application "Music"
        tell library playlist 1 to set r to {persistent ID, name, artist, album, duration, disc number, track number} of every track
    end tell
    set out to {}
    repeat with x in r
        set end of out to (contents of x) as text
    end repeat
    return out
end readLibrary

on playSongs(playlistName, ids)
    tell application "Music"
        if exists user playlist playlistName then
            -- プレイリストから外すだけで、ライブラリの曲は消えない
            delete every track of user playlist playlistName
        else
            make new user playlist with properties {name:playlistName, description:"曲の一覧から流すたびに、中身を入れ替える"}
        end if
        set pl to user playlist playlistName
        repeat with i from 1 to count of ids
            try
                duplicate (first track of library playlist 1 whose persistent ID is (item i of ids)) to pl
            on error
                if i is 1 then return "missing"
            end try
        end repeat
        -- "play track 1 of pl" では 1 曲で終わってしまう。プレイリストを流すと、シャッフルがオンのときは途中の曲から始まる
        set shuffle enabled to false
        play pl
        return "ok"
    end tell
end playSongs
"""

struct Failure: Error { let message: String }

struct Song {
    let name, artist, album: String
    let duration: Double
    let disc, no: Int
}

func parse(_ url: URL) -> [Song]? {
    guard url.scheme == "recent-albums", url.host == "play",
          let q = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first(where: { $0.name == "q" })?.value,
          q.utf8.count < 100_000 else { return nil }
    var b64 = q.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
    b64 += String(repeating: "=", count: (4 - b64.count % 4) % 4)
    guard let packed = Data(base64Encoded: b64),
          let json = try? (packed as NSData).decompressed(using: .zlib) as Data, json.count < 1_000_000,
          let rows = try? JSONSerialization.jsonObject(with: json) as? [[Any]] else { return nil }
    let songs = rows.prefix(maxSongs).compactMap { r -> Song? in
        guard r.count == 6, let name = r[0] as? String, !name.isEmpty, let duration = r[3] as? Double else { return nil }
        return Song(name: name, artist: r[1] as? String ?? "", album: r[2] as? String ?? "", duration: duration,
                    disc: r[4] as? Int ?? 0, no: r[5] as? Int ?? 0)
    }
    return songs.isEmpty ? nil : songs
}

func list(_ items: [String]) -> NSAppleEventDescriptor {
    let l = NSAppleEventDescriptor.list()
    for (i, s) in items.enumerated() { l.insert(NSAppleEventDescriptor(string: s), at: i + 1) }
    return l
}

let script = NSAppleScript(source: source)

/// スクリプトのハンドラを、値を引数として渡して呼ぶ。
func call(_ handler: String, _ args: [NSAppleEventDescriptor]) throws -> NSAppleEventDescriptor {
    let params = NSAppleEventDescriptor.list()
    for (i, a) in args.enumerated() { params.insert(a, at: i + 1) }
    // 'ascr' / 'psbr' (サブルーチンの呼び出し)、'snam' (名前)
    let event = NSAppleEventDescriptor(eventClass: 0x61736372, eventID: 0x70736272, targetDescriptor: nil,
                                       returnID: AEReturnID(kAutoGenerateReturnID), transactionID: AETransactionID(kAnyTransactionID))
    event.setDescriptor(NSAppleEventDescriptor(string: handler.lowercased()), forKeyword: 0x736e616d)
    event.setDescriptor(params, forKeyword: keyDirectObject)
    var error: NSDictionary?
    guard let script else { throw Failure(message: "スクリプトを読めませんでした") }
    let result = script.executeAppleEvent(event, error: &error)
    if let error {
        if error[NSAppleScript.errorNumber] as? Int == -1743 {
            throw Failure(message: "Music.app を操作する許可がありません。\nシステム設定の「プライバシーとセキュリティ」→「オートメーション」で許可してください。")
        }
        throw Failure(message: error[NSAppleScript.errorMessage] as? String ?? "\(error)")
    }
    return result
}

struct Track { let pid: String; let song: Song }

let cacheFile = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
    .appending(path: "dev.delphinus.recent-albums-player/library.txt")
let columnSeparator: Character = "\u{1d}", rowSeparator: Character = "\u{1e}"

/// Music.app からライブラリ全体を読み、対応を置き直す。
@discardableResult func readLibrary() throws -> String {
    let r = try call("readLibrary", [])
    var text = (1...7).map { r.atIndex($0)?.stringValue ?? "" }.joined(separator: String(columnSeparator))
    text.makeContiguousUTF8()
    try? FileManager.default.createDirectory(at: cacheFile.deletingLastPathComponent(), withIntermediateDirectories: true)
    try? Data(text.utf8).write(to: cacheFile, options: .atomic)
    return text
}

func cacheAge() -> TimeInterval? {
    ((try? FileManager.default.attributesOfItem(atPath: cacheFile.path))?[.modificationDate] as? Date).map { -$0.timeIntervalSinceNow }
}

/// この Mac のライブラリから曲を探す。見つからない曲は nil。
func find(_ songs: [Song], in text: String) throws -> [Track?] {
    let cols = text.split(separator: columnSeparator, omittingEmptySubsequences: false)
        .map { $0.split(separator: rowSeparator, omittingEmptySubsequences: false) }
    guard cols.count == 7, let n = cols.first?.count, n > 1, cols.allSatisfy({ $0.count == n }) else {
        throw Failure(message: "ライブラリを読めませんでした")
    }
    func key(_ name: some StringProtocol, _ album: some StringProtocol) -> String { name.lowercased() + "\u{1e}" + album.lowercased() }
    let wanted = Set(songs.map { key($0.name, $0.album) }), names = Set(songs.map { $0.name.lowercased() })
    var index: [String: [Track]] = [:]
    for i in 0..<n where names.contains(cols[1][i].lowercased()) {
        let k = key(cols[1][i], cols[3][i])
        guard wanted.contains(k) else { continue }
        index[k, default: []].append(Track(pid: String(cols[0][i]), song: Song(
            name: String(cols[1][i]), artist: String(cols[2][i]), album: String(cols[3][i]),
            duration: Double(cols[4][i].replacing(",", with: ".")) ?? 0, disc: Int(cols[5][i]) ?? 0, no: Int(cols[6][i]) ?? 0)))
    }
    return songs.map { s in
        func score(_ t: Song) -> Int { (t.artist == s.artist ? 2 : 0) + (t.no == s.no && (t.disc == s.disc || s.disc == 0) ? 1 : 0) }
        return index[key(s.name, s.album)]?.filter { abs($0.song.duration - s.duration) < 3 }.max { score($0.song) < score($1.song) }
    }
}

/// 置いてある対応から探す。無い・読めない・先頭の曲が見つからないときは、ライブラリを読み直す。
func find(_ songs: [Song]) throws -> [Track?] {
    if let text = try? String(contentsOf: cacheFile, encoding: .utf8), let found = try? find(songs, in: text), found[0] != nil {
        return found
    }
    return try find(songs, in: readLibrary())
}

func play(_ songs: [Song]) throws {
    func start(_ found: [Track?]) throws -> Bool {
        // 選んだ曲が無いのに、次の曲から流し始めないようにする
        guard found[0] != nil else {
            throw Failure(message: "この Mac の Music.app に曲が見つかりません。\n\n\(songs[0].name)\n\(songs[0].artist) — \(songs[0].album)")
        }
        return try call("playSongs", [NSAppleEventDescriptor(string: playlistName), list(found.compactMap { $0?.pid })]).stringValue == "ok"
    }
    var found = try find(songs)
    // 置いてある対応が古く、先頭の曲がもう無いとき
    if try !start(found) {
        found = try find(songs, in: readLibrary())
        guard try start(found) else { throw Failure(message: "プレイリストに曲を入れられませんでした") }
    }
    // 鳴り始めてから、次に備えて対応を新しくする
    let age = cacheAge() ?? .infinity
    if age > 86400 || (age > 600 && found.contains { $0 == nil }) { _ = try? readLibrary() }
}

final class Delegate: NSObject, NSApplicationDelegate {
    var handled = false

    func application(_ app: NSApplication, open urls: [URL]) {
        handled = true
        guard let url = urls.last, let songs = parse(url) else { return fail("曲の指定を読み取れませんでした", "") }
        do {
            try play(songs)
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
if argv.count == 3, argv[1] == "--find" || argv[1] == "--play" {
    guard let url = URL(string: argv[2]), let songs = parse(url) else { print("URL を読み取れない"); exit(2) }
    do {
        if argv[1] == "--play" { try play(songs); exit(0) }
        for (s, t) in zip(songs, try find(songs)) {
            print(t.map { "\($0.pid) \($0.song.name) / \($0.song.artist) / \($0.song.album) #\($0.song.disc)-\($0.song.no)" } ?? "見つからない: \(s.name)")
        }
        exit(0)
    } catch { print((error as? Failure)?.message ?? "\(error)"); exit(2) }
}
let app = NSApplication.shared
let delegate = Delegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()

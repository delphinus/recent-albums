// 消して入れ直す曲の再生の記録を、古い曲から新しい曲へ写す。monthly_top.py replace から呼ぶ。
//   osascript -l JavaScript replace.js <pairs.json>
// pairs.json は [[古い persistentID, 新しい persistentID], ...]。古い曲がまだライブラリに居るうちに呼ぶ。
// 写すのは再生回数・最後に再生した日・スキップの回数と日・ラブ・低評価・レート (自分で付けたものだけ)。
// 追加日は写せない (Music.app が書き換えを許さない)。
ObjC.import("Foundation");

function run(argv) {
  var pairs = JSON.parse($.NSString.stringWithContentsOfFileEncodingError(argv[0], $.NSUTF8StringEncoding, null).js);
  var lib = Application("Music").libraryPlaylists[0];
  function find(pid) {
    var x = lib.tracks.whose({ persistentID: pid })();
    if (x.length !== 1) throw new Error(pid + " が " + x.length + " 曲");
    return x[0];
  }
  return JSON.stringify(pairs.map(function (p) {
    try {
      var o = find(p[0]), n = find(p[1]);
      n.playedCount = o.playedCount();
      if (o.playedDate()) n.playedDate = o.playedDate();
      n.skippedCount = o.skippedCount();
      if (o.skippedDate()) n.skippedDate = o.skippedDate();
      // ラブと低評価は 1 つの状態で、片方に false を書くともう片方も消える。付いているほうだけ書く
      if (o.favorited()) n.favorited = true;
      else if (o.disliked()) n.disliked = true;
      if (o.ratingKind() === "user") n.rating = o.rating();
      return { old: p[0], new: p[1], ok: true, playedCount: n.playedCount(), name: n.name() };
    } catch (e) {
      return { old: p[0], new: p[1], ok: false, error: String(e) };
    }
  }));
}

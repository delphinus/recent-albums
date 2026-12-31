// 曲を流すための共通部分。songs.html と index.html から読む。
//
// Mac では専用のアプリ (player/) が、その Mac の Music.app で曲を流す。iPad の Safari も Macintosh と名乗るので、
// タッチの有無も見る。iPhone と iPad には曲を選んで流す手段が無い。
const isMac = /Macintosh/.test(navigator.userAgent) && !navigator.maxTouchPoints;
const urlParams = o => Object.entries(o).map(([k, v]) => `${k}=${encodeURIComponent(v ?? "")}`).join("&");


/**
 * rows の i 番目から後ろを、並んでいる順に limit 曲まで流す URL。rows は曲の一覧と同じ形の行。
 * 並べ終わるまで音が鳴らない (50 曲で 1〜2 秒) ので、多すぎない数にする。
 */
async function queueUrl(rows, i, limit) {
  // 配信が終わった曲は流せないので、選んだ曲のほかは飛ばす
  const songs = [rows[i], ...rows.slice(i + 1).filter(r => r.cloudStatus !== "no longer available")].slice(0, limit)
    .map(r => [r.name, r.artist, r.album, r.duration, r.discNumber || 0, r.trackNumber || 0]);
  const packed = new Blob([JSON.stringify(songs)]).stream().pipeThrough(new CompressionStream("deflate-raw"));
  const bytes = new Uint8Array(await new Response(packed).arrayBuffer());
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return "recent-albums://play?q=" + btoa(s).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}
const playFrom = async (rows, i, limit = 50) => { location.href = await queueUrl(rows, i, limit); };

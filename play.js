// 曲を 1 つ流すための共通部分。songs.html と index.html から読む。
//
// Mac では専用のアプリ (player/) が、その Mac の Music.app で曲を流す。iPad の Safari も Macintosh と名乗るので、
// タッチの有無も見る。iPhone と iPad には曲を 1 つ流す手段が無い。
const isMac = /Macintosh/.test(navigator.userAgent) && !navigator.maxTouchPoints;
const urlParams = o => Object.entries(o).map(([k, v]) => `${k}=${encodeURIComponent(v ?? "")}`).join("&");
const songUrl = (name, artist, album, duration, disc, no) =>
  "recent-albums://play?" + urlParams({ name, artist, album, duration, disc, no });

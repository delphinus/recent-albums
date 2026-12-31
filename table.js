// 曲の表の共通部分。songs.html と、index.html のアルバム・プレイリストの中で使う。
//
// 列の選択・順番・幅はブラウザに保存し、どちらの画面でも同じものを使う。
const SongTable = (() => {
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const fmtTime = s => s >= 3600
    ? `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`
    : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  const pad = n => String(n).padStart(2, "0");
  const fmtDate = s => { if (!s) return ""; const d = new Date(s); return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())}`; };
  // 言葉は Music.app の「クラウド上の状況」の列に合わせる。unknown は Music.app の列での表記が分からないので「不明」とする
  const CLOUD = { uploaded: "アップロード済み", subscription: "Apple Music", matched: "一致", purchased: "購入した項目",
                  "no longer available": "利用できなくなりました", removed: "削除済み", duplicate: "重複", unknown: "不明" };
  const fixedAdded = r => r.added !== r.rawAdded, fixedPlays = r => r.plays !== r.rawPlays;

  // 既定の列は、Music.app の「曲」の画面の並びに、追加日とクラウド上の状況を足したもの。off の列は選ぶと出る。
  // width は px。flex を付けた列は、余った幅を分け合う
  const COLS = {
    name: { label: "タイトル", width: 220, flex: 3, text: true,
            html: r => esc(r.name) + (r.badge ? `<span class="badge">${r.groupSize} 曲</span>` : "") },
    duration: { label: "時間", width: 66, num: true, html: r => fmtTime(r.duration) },
    artist: { label: "アーティスト", width: 150, flex: 2, text: true },
    album: { label: "アルバム", width: 180, flex: 2, text: true },
    genre: { label: "ジャンル", width: 110, text: true },
    favorited: { label: "お気に入り", width: 90, desc: true, html: r => r.favorited ? "★" : "" },
    plays: { label: "再生回数", width: 84, num: true, desc: true, cls: r => fixedPlays(r) ? "fix" : "", title: r => fixedPlays(r) ? `Music.app では ${r.rawPlays} 回` : "", html: r => r.plays || "" },
    added: { label: "追加日", width: 100, num: true, desc: true, cls: r => fixedAdded(r) ? "fix" : "", title: r => fixedAdded(r) ? `Music.app では ${fmtDate(r.rawAdded)}` : "", html: r => fmtDate(r.added) },
    cloudStatus: { label: "クラウド上の状況", width: 160, text: true, cls: r => r.cloudStatus === "no longer available" ? "dim" : "", html: r => esc(CLOUD[r.cloudStatus] ?? r.cloudStatus) },
    groupPlays: { label: "合算", width: 70, num: true, off: true, desc: true, html: r => r.groupPlays || "" },
    played: { label: "最後に再生", width: 100, num: true, off: true, desc: true, html: r => fmtDate(r.played) },
    albumArtist: { label: "アルバムアーティスト", width: 150, flex: 2, text: true, off: true },
    trackNumber: { label: "トラック番号", width: 100, num: true, off: true, html: r => r.trackNumber || "" },
    year: { label: "年", width: 60, num: true, off: true, html: r => r.year || "" },
    kind: { label: "種類", width: 190, text: true, off: true },
  };

  // order は隠している列も含めた全列の順番。widths は手で変えた列の幅 (px)
  const defaults = () => ({ sortKey: "added", desc: true, merged: false, order: Object.keys(COLS), widths: {},
                            visible: Object.keys(COLS).filter(k => !COLS[k].off) });
  const prefs = {};
  function load() {
    let saved = {};
    try { saved = JSON.parse(localStorage.songs) || {}; } catch {}
    // 既定の列を変える前に保存した設定は、列の選択だけ捨てて新しい既定に合わせる
    if (!saved.v) delete saved.visible;
    Object.assign(prefs, defaults(), saved);
    if (!(prefs.sortKey in COLS)) prefs.sortKey = "added";
    // 列が後から増えたり減ったりしても、保存した順番を使えるようにする
    prefs.order = [...new Set([...prefs.order.filter(k => k in COLS), ...Object.keys(COLS)])];
  }
  load();
  // もう一方の画面で列を変えてから戻ってきたとき、古い設定で上書きしないようにする
  addEventListener("pageshow", e => { if (e.persisted) load(); });
  const save = () => { try { localStorage.songs = JSON.stringify({ ...prefs, v: 1 }); } catch {} };
  const reset = () => { Object.assign(prefs, defaults()); save(); };

  const columns = () => prefs.order.filter(k => prefs.visible.includes(k));

  /** 列の幅を CSS の変数に入れる。lead は、先頭に足す固定の列の幅 (px)。 */
  function grid(style, keys, lead = 0) {
    const w = keys.map(k => prefs.widths[k] || COLS[k].width);
    style.setProperty("--grid", (lead ? `${lead}px ` : "")
      + keys.map((k, i) => COLS[k].flex && !prefs.widths[k] ? `minmax(${w[i]}px, ${COLS[k].flex}fr)` : `${w[i]}px`).join(" "));
    const min = w.reduce((a, b) => a + b, lead);
    style.setProperty("--min", min + "px");
    return min;
  }

  const head = (keys, sortable) => keys.map(k => {
    const on = sortable && k === prefs.sortKey;
    return `<button data-key="${k}" class="${COLS[k].num ? "num" : ""}${on ? " on" : ""}">${
      COLS[k].label}${on ? (prefs.desc ? " ▼" : " ▲") : ""}<span class="grip"></span></button>`;
  }).join("");

  const cell = (r, k) => COLS[k].html ? COLS[k].html(r) : esc(r[k]);
  const cells = (r, keys) => keys.map(k => {
    const c = COLS[k], title = c.title?.(r);
    return `<span class="${c.num ? "num " : ""}${c.cls ? c.cls(r) : ""}"${title ? ` title="${esc(title)}"` : ""}>${cell(r, k)}</span>`;
  }).join("");

  /** 「表示する列」のメニュー。el は <details class="cols"><summary>…</summary><div></div></details>。 */
  function menu(el, onChange) {
    // 開くたびに作り直し、リセットや列の移動の結果に合わせる
    el.ontoggle = () => {
      if (!el.open) return;
      const box = el.lastElementChild;
      box.innerHTML = prefs.order.map(k =>
        `<label><input type="checkbox" value="${k}"${prefs.visible.includes(k) ? " checked" : ""}${k === "name" ? " disabled" : ""}> ${COLS[k].label}</label>`).join("");
      // 上下の広いほうに出し、入りきらなければ中を動かせるようにする。右にはみ出すときは左へ戻す
      const b = el.firstElementChild.getBoundingClientRect(), gap = 8, below = innerHeight - b.bottom - gap, above = b.top - gap;
      const down = box.scrollHeight <= below || below >= above;
      box.style.left = Math.max(gap, Math.min(b.left, innerWidth - box.offsetWidth - gap)) + "px";
      box.style.top = down ? b.bottom + 4 + "px" : "auto";
      box.style.bottom = down ? "auto" : innerHeight - b.top + 4 + "px";
      box.style.maxHeight = (down ? below : above) - 4 + "px";
    };
    el.onchange = () => {
      prefs.visible = [...el.querySelectorAll("input:checked")].map(i => i.value);
      save();
      onChange();
    };
  }
  document.addEventListener("click", e => {
    for (const el of document.querySelectorAll("details.cols[open]")) if (!el.contains(e.target)) el.open = false;
  });

  for (const b of document.querySelectorAll(".search button")) {
    // 押しても入力欄の状態を変えない (キーボードが出ていれば出たまま、閉じていれば閉じたまま)
    b.onmousedown = e => e.preventDefault();
    b.onclick = () => {
      const q = b.previousElementSibling;
      q.value = "";
      q.dispatchEvent(new Event("input", { bubbles: true }));
    };
  }

  /** 見出しの右端を引くと幅を変え、見出しを引くと列を動かす。onSort があれば、見出しを押したときに呼ぶ。 */
  function bindHead(el, onChange, onSort) {
    let drag = null, dragged = false;
    const heads = () => [...el.querySelectorAll("[data-key]")];
    const capture = e => { try { el.setPointerCapture(e.pointerId); } catch {} };
    el.onpointerdown = e => {
      const target = e.target.closest("[data-key]");
      dragged = false;
      if (!target || e.button) return;
      const key = target.dataset.key;
      if (e.target.closest(".grip")) {
        // 余った幅を分け合う列が残っていると、引いた列以外の幅も動いてしまう。今の幅で全部の列を固定する
        for (const h of heads()) prefs.widths[h.dataset.key] = Math.round(h.getBoundingClientRect().width);
        drag = { key, x: e.clientX, width: prefs.widths[key] };
        capture(e);
        onChange();
      } else if (e.pointerType !== "touch") {
        drag = { key, x: e.clientX, move: true };
      }
    };
    el.onpointermove = e => {
      if (!drag) return;
      const dx = e.clientX - drag.x;
      if (!drag.move) {
        dragged = true;
        prefs.widths[drag.key] = Math.max(40, Math.round(drag.width + dx));
        onChange();
        return;
      }
      // 少し動いただけなら、並べ替えのためのクリックとして扱う
      if (!dragged && Math.abs(dx) < 6) return;
      if (!dragged) { dragged = true; capture(e); }
      drag.to = null;
      const from = heads().findIndex(h => h.dataset.key === drag.key);
      heads().forEach((h, i) => {
        const b = h.getBoundingClientRect(), over = e.clientX >= b.left && e.clientX < b.right;
        h.classList.toggle("moving", i === from);
        h.classList.toggle("before", over && i < from);
        h.classList.toggle("after", over && i > from);
        if (over && i !== from) drag.to = h.dataset.key;
      });
    };
    el.onpointerup = el.onpointercancel = e => {
      if (!drag) return;
      if (drag.move && drag.to && e.type === "pointerup") {
        // 隠している列の位置を保つため、全列の順番の中で動かす
        const after = prefs.order.indexOf(drag.key) < prefs.order.indexOf(drag.to);
        prefs.order = prefs.order.filter(k => k !== drag.key);
        prefs.order.splice(prefs.order.indexOf(drag.to) + (after ? 1 : 0), 0, drag.key);
      }
      if (dragged || !drag.move) { save(); onChange(); }
      drag = null;
    };
    el.onclick = e => {
      // 列を動かしたり幅を変えたりした後のクリックでは、並べ替えない
      if (dragged || e.target.closest(".grip")) { dragged = false; return; }
      const k = e.target.closest("[data-key]")?.dataset.key;
      if (k) onSort?.(k);
    };
  }

  return { COLS, CLOUD, prefs, esc, fmtTime, fmtDate, fixedAdded, fixedPlays, save, reset, columns, grid, head, cell, cells, menu, bindHead };
})();

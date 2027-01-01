// 下へ引っ張って更新する。ホーム画面から開いたとき (ツールバーが無く、読み込み直す手段が無い) だけ使う。
// ブラウザで開いているときは、ブラウザ自身の「引っ張って更新」に任せる。
//
// 画面はすぐに読み込み直すので、ページ自体も最新になる。Music.app からの取り直しは数十秒掛かることがあるので裏で進め、
// 終わったら onFresh を呼んで中身だけを差し替える。各画面は onFresh に、取り直した中身を出す関数を入れておく。
let onFresh = async () => {};

/** 取り直しを頼み、画面を読み込み直す。続きは読み込み直した後の watchRefresh が見る。 */
async function reloadPage() {
  // 頼めなくても (つながらないなど)、読み込み直しはする
  try { await fetch("/api/refresh"); sessionStorage.refreshing = "1"; } catch {}
  location.reload();
}

/** 取り直しが終わるまで上端に細い線を出し、終わったら中身を差し替える。 */
async function watchRefresh() {
  const bar = document.createElement("div");
  bar.style.cssText = "position: fixed; z-index: 20; top: 0; left: 0; width: 30%; height: 3px; background: var(--accent, #fa2d48); pointer-events: none;";
  document.body.append(bar);
  bar.animate([{ transform: "translateX(-100%)" }, { transform: "translateX(334%)" }], { duration: 1400, iterations: Infinity });
  let error = "";
  try {
    for (let s = { refreshing: true }; s.refreshing;) {
      await new Promise(r => setTimeout(r, 1000));
      const res = await fetch("/api/status");
      if (!res.ok) throw new Error(res.status);
      s = await res.json();
      error = s.error;
    }
    if (!error) await onFresh();
  } catch {
    error = "更新できたか確かめられませんでした";
  }
  bar.remove();
  if (error) toast(error + "。前に取ったものを表示しています");
}

function toast(text) {
  const el = document.createElement("div");
  el.style.cssText = `position: fixed; z-index: 20; left: 50%; bottom: calc(env(safe-area-inset-bottom) + 20px); transform: translateX(-50%);
    width: max-content; max-width: calc(100vw - 32px); box-sizing: border-box; padding: 10px 16px; border-radius: 12px; background: #333; color: #fff; font-size: 14px;`;
  el.textContent = text;
  document.body.append(el);
  setTimeout(() => el.remove(), 5000);
}

function enablePull() {
  const LIMIT = 70; // ここまで引っ張ってから放すと更新する (px)
  const mark = document.createElement("div");
  mark.style.cssText = `position: fixed; z-index: 20; left: 50%; top: env(safe-area-inset-top); width: 36px; height: 36px; margin-left: -18px;
    border-radius: 50%; display: flex; align-items: center; justify-content: center; background: Canvas; color: var(--accent, #fa2d48);
    box-shadow: 0 2px 10px rgba(0,0,0,.35); opacity: 0; pointer-events: none;`;
  mark.innerHTML = `<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round">
    <path d="M20 12a8 8 0 1 1-2.5-5.8M20 3v5h-5"/></svg>`;
  document.body.append(mark);
  const show = (y, turn, opacity) => {
    mark.style.transform = `translateY(${y}px) rotate(${turn}deg)`;
    mark.style.opacity = opacity;
  };
  show(-40, 0, 0);

  let start = null, pulled = 0, busy = false;
  const reset = () => {
    start = null;
    pulled = 0;
    mark.style.transition = "transform .2s, opacity .2s";
    show(-40, 0, 0);
  };
  // 指を置いたところから外へ順に見て、どれか 1 つでも上端まで戻っていなければ、普通のスクロールにする
  const atTop = el => {
    for (; el && el !== document.body && el !== document.documentElement; el = el.parentElement) if (el.scrollTop > 0) return false;
    return window.scrollY <= 0;
  };

  document.addEventListener("touchstart", e => {
    // 開いているメニューや、画面の下に出ている情報の欄の中では使わない
    const skip = busy || e.touches.length !== 1 || e.target.closest?.("aside, details[open], select, input");
    start = !skip && atTop(e.target) ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
    pulled = 0;
  }, { passive: true });
  document.addEventListener("touchmove", e => {
    if (!start) return;
    const dx = e.touches[0].clientX - start.x, dy = e.touches[0].clientY - start.y;
    // 動き始めの向きで、引っ張っているのか、横や上へ動かしているのかを決める
    if (!pulled && (dy <= 0 || Math.abs(dx) > dy || e.touches.length !== 1)) { start = null; return; }
    if (e.cancelable) e.preventDefault();
    // 引くほど重くする
    pulled = Math.max(1, dy * .5);
    mark.style.transition = "none";
    show(Math.min(pulled, LIMIT + 20) - 30, pulled * 3, Math.min(1, pulled / LIMIT));
  }, { passive: false });
  document.addEventListener("touchend", async () => {
    if (!start || pulled < LIMIT) return start && reset();
    start = null;
    busy = true;
    mark.style.transition = "transform .2s";
    show(LIMIT - 30, 0, 1);
    mark.firstElementChild.animate([{ transform: "rotate(0)" }, { transform: "rotate(360deg)" }], { duration: 800, iterations: Infinity });
    await reloadPage();
  });
  document.addEventListener("touchcancel", () => { if (start) reset(); });
}
if (navigator.standalone || matchMedia("(display-mode: standalone)").matches) enablePull();
// 各画面が onFresh を入れ終わってから始める
addEventListener("load", () => {
  let on = false;
  try { on = !!sessionStorage.refreshing; delete sessionStorage.refreshing; } catch {}
  if (on) watchRefresh();
});

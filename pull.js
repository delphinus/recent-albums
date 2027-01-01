// 下へ引っ張って更新する。ホーム画面から開いたとき (ツールバーが無く、読み込み直す手段が無い) だけ使う。
// ブラウザで開いているときは、ブラウザ自身の「引っ張って更新」に任せる。
//
// 各画面は onPull に、更新し終わったら解決する関数を入れておく。入れていなければページを読み込み直す。
let onPull = async () => location.reload();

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
    const spin = mark.firstElementChild.animate([{ transform: "rotate(0)" }, { transform: "rotate(360deg)" }], { duration: 800, iterations: Infinity });
    try {
      await onPull();
      spin.cancel();
    } catch (err) {
      spin.cancel();
      // 失敗したことが分かるよう、少しの間 ! を出す
      const icon = mark.innerHTML;
      mark.textContent = "!";
      mark.title = err.message;
      await new Promise(r => setTimeout(r, 1500));
      mark.innerHTML = icon;
    }
    busy = false;
    reset();
  });
  document.addEventListener("touchcancel", () => { if (start) reset(); });
}
if (navigator.standalone || matchMedia("(display-mode: standalone)").matches) enablePull();

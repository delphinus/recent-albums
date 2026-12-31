// 同じ曲かどうかの判断を保存する。op は same / different / clear、a と b は persistentID の配列
async function judge(op, a, b) {
  const res = await fetch("/api/same", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ op, a, b }) });
  if (!res.ok) throw new Error(await res.text());
}

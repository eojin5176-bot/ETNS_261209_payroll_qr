// 공통 차트 도우미 (Chart.js 로컬 파일 사용, 인터넷 연결 불필요)
const COLORS = { cur: "#257de0", prev: "#a9b1bc", up: "#d63b3b", down: "#2468c9",
  cat: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"] };
const won = v => (v == null ? "-" : Math.round(v).toLocaleString("ko-KR") + "원");
const short = v => {
  const a = Math.abs(v);
  if (a >= 1e8) return (v / 1e8).toFixed(1) + "억";
  if (a >= 1e4) return Math.round(v / 1e4).toLocaleString("ko-KR") + "만";
  return v.toLocaleString("ko-KR");
};
if (window.Chart) {
  Chart.defaults.font.family = '"Malgun Gothic","Apple SD Gothic Neo",sans-serif';
  Chart.defaults.font.size = 13.5;
  Chart.defaults.color = "#4a3628";
  Chart.defaults.plugins.legend.display = false; // 범례는 HTML로 직접 표시
}
const baseOpts = (unit = "원") => ({
  responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
  plugins: { tooltip: { callbacks: { label: c => `${c.dataset.label}: ${unit === "원" ? won(c.parsed.y ?? c.parsed.x) : (c.parsed.y ?? c.parsed.x) + unit}` } } },
  scales: {
    x: { grid: { display: false } },
    y: { grid: { color: "#f3e4d6" }, border: { display: false }, ticks: { callback: v => short(v) } },
  },
});

function barCompare(id, labels, prev, cur, prevLabel, curLabel) {
  const el = document.getElementById(id); if (!el) return;
  new Chart(el, { type: "bar", data: { labels, datasets: [
    { label: prevLabel, data: prev, backgroundColor: COLORS.prev, borderRadius: 4, maxBarThickness: 28 },
    { label: curLabel, data: cur, backgroundColor: COLORS.cur, borderRadius: 4, maxBarThickness: 28 },
  ] }, options: baseOpts() });
}

function barDiverging(id, labels, values, horizontal = true) {
  const el = document.getElementById(id); if (!el) return;
  const o = baseOpts();
  if (horizontal) { o.indexAxis = "y"; o.scales = { x: { grid: { color: "#f3e4d6" }, ticks: { callback: v => short(v) } }, y: { grid: { display: false } } }; }
  o.plugins.tooltip.callbacks.label = c => `증감: ${(c.raw > 0 ? "+" : "") + won(c.raw)}`;
  new Chart(el, { type: "bar", data: { labels, datasets: [{ label: "증감", data: values,
    backgroundColor: values.map(v => (v >= 0 ? COLORS.up : COLORS.down)), borderRadius: 4, maxBarThickness: 22 }] }, options: o });
}

function barCount(id, labels, values, colors) {
  const el = document.getElementById(id); if (!el) return;
  const o = baseOpts("건");
  o.scales.y.ticks = { precision: 0 };
  new Chart(el, { type: "bar", data: { labels, datasets: [{ label: "건수", data: values,
    backgroundColor: colors || COLORS.cat[0], borderRadius: 4, maxBarThickness: 34 }] }, options: o });
}

function lineTrend(id, labels, values, label) {
  const el = document.getElementById(id); if (!el) return;
  const o = baseOpts();
  o.scales.y.beginAtZero = false;
  new Chart(el, { type: "line", data: { labels, datasets: [{ label, data: values, borderColor: COLORS.cur, borderWidth: 2,
    pointRadius: 4, pointBackgroundColor: COLORS.cur, pointBorderColor: "#fff", pointBorderWidth: 2, tension: 0.25 }] }, options: o });
}

function copyText(id, btn) {
  const t = document.getElementById(id).innerText;
  const done = () => { const o = btn.innerText; btn.innerText = "복사됨 ✓"; setTimeout(() => (btn.innerText = o), 1500); };
  if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(t).then(done); return; }
  const ta = document.createElement("textarea"); ta.value = t; document.body.appendChild(ta); ta.select();
  document.execCommand("copy"); ta.remove(); done(); // 사내 IP(http) 접속 시 대체 방식
}

// ===== 폴더형 대시보드 (2026-11-23) =====
// 데이터는 기존과 같은 암호문 하나를 한 번만 푼다. 폴더를 열 때 그 폴더 화면만 그린다 (지연 그리기).
// 사용자 설정(폴더 고정·숨기기·순서, 위젯 접기)은 이 기기의 localStorage 에만 저장한다 (데이터·비밀번호와 무관).
const FolderApp = (() => {
  const PREF_KEY = "aisec_folders_v1";
  const DEPT_SUB = ["earnings-ai", "chart-ai", "swing-lab"];
  const FOLDERS = [
    {id: "hq", ic: "🏢", name: "본사 개요", kind: "섀도"},
    {id: "floor", ic: "🖥️", name: "트레이딩 플로어", kind: "섀도"},
    {id: "depts", ic: "🗂️", name: "부서", kind: "섀도", sub: DEPT_SUB.map(x => ({id: "depts/" + x, ic: "·", name: x, kind: "섀도"}))},
    {id: "league", ic: "🏆", name: "애널리스트 리그", kind: "섀도"},
    {id: "court", ic: "⚖️", name: "봇 법정", kind: null},
    {id: "risk", ic: "🛡️", name: "리스크", kind: "섀도"},
    {id: "research", ic: "🔬", name: "연구", kind: "섀도"},
    {id: "ops", ic: "💵", name: "비용·실행", kind: "운영"},
    {id: "dev", ic: "🛠️", name: "개발 로그", kind: "운영"},
    {id: "actlog", ic: "📜", name: "행동 로그", kind: "섀도"},
  ];
  const ALL = FOLDERS.flatMap(f => [f, ...(f.sub || [])]);
  const byId = id => ALL.find(f => f.id === id);
  const DEFAULT = {order: FOLDERS.map(f => f.id), hidden: [], pinned: ["hq", "floor", "court", "risk"], collapsed: {}};
  let D = null, editing = false, menuOpen = false;
  const ui = {floorDay: null, floorSel: null, floorTicker: null, courtCut: null, courtSel: null, logDept: "", logTag: ""};

  // ---------- 설정 저장 (try/catch: 사생활 모드 등에서 저장이 막혀도 화면은 동작) ----------
  function loadPrefs(){
    let p = {};
    try { p = JSON.parse(localStorage.getItem(PREF_KEY) || "{}") || {}; } catch(_) { p = {}; }
    const ids = FOLDERS.map(f => f.id);
    const order = (Array.isArray(p.order) ? p.order : []).filter(x => ids.includes(x));
    ids.forEach(x => { if (!order.includes(x)) order.push(x); });   // 새 폴더는 뒤에 자동 추가
    return {order, hidden: (p.hidden || []).filter(x => ALL.some(f => f.id === x)),
            pinned: Array.isArray(p.pinned) ? p.pinned.filter(x => ALL.some(f => f.id === x)) : DEFAULT.pinned.slice(),
            collapsed: p.collapsed && typeof p.collapsed === "object" ? p.collapsed : {}};
  }
  let prefs = loadPrefs();
  function savePrefs(){ try { localStorage.setItem(PREF_KEY, JSON.stringify(prefs)); } catch(_){} }

  // ---------- 도우미 ----------
  const KIND_CLS = {"섀도": "k-shadow", "백테스트": "k-bt", "페이퍼": "k-paper", "실계좌": "k-live", "운영": "k-ops"};
  const KIND_TIP = {"섀도": "가상 장부·채점 (실제 주문 없음)", "백테스트": "과거 데이터로 다시 계산", "페이퍼": "증권사 모의 계좌", "실계좌": "실제 돈", "운영": "실행·비용·개발 기록 (매매 성적 아님)"};
  const kind = k => k ? `<span class="kind ${KIND_CLS[k] || ""}" title="${esc(KIND_TIP[k] || "")}">${esc(k === "운영" ? "운영 기록" : k)}</span>` : "";
  const tz = (iso, zone) => { try { return new Intl.DateTimeFormat("ko-KR", {timeZone: zone, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false}).format(new Date(iso)).replace(/\.\s?/g, "-").replace(/-\s?(\d\d:)/, " $1").replace(/^(\d\d-\d\d)-?\s*/, "$1 "); } catch(_) { return "–"; } };
  const both = iso => iso ? `${tz(iso, "America/New_York")} ET / ${tz(iso, "Asia/Seoul")} KST` : "–";
  const utcIso = s => s ? String(s).replace(" ", "T") + (String(s).length <= 16 ? ":00Z" : "") : null;  // "2026-11-21 04:08" (UTC) → ISO
  const money = v => isNum(v) ? `${v < 0 ? "−" : ""}$${Math.round(Math.abs(v)).toLocaleString("ko-KR")}` : "–";
  const sm = v => isNum(v) ? `${v > 0 ? "+" : v < 0 ? "−" : ""}$${Math.round(Math.abs(v)).toLocaleString("ko-KR")}` : "–";
  const md = s => esc(String(s || "").slice(5));
  const bdays = (a, b) => { let n = 0; const d = new Date(a + "T00:00:00Z"), e = new Date(b + "T00:00:00Z"); while (d < e) { d.setUTCDate(d.getUTCDate() + 1); const w = d.getUTCDay(); if (w && w < 6) n++; } return n; };
  const fail = s => s && s.error ? `<p class="empty">이 구역을 불러오지 못했습니다 (${esc(s.error)}).</p>` : "";

  // ---------- 가벼운 차트 하나 (SVG, 외부 라이브러리 없음) ----------
  const Chart = {
    scale(d0, d1, r0, r1){ const k = (r1 - r0) / ((d1 - d0) || 1); return v => r0 + (v - d0) * k; },
    bars(vals, labels, {h = 140, color = "var(--accent)", fmt = v => v} = {}){
      if (!vals.length) return '<p class="empty">기록 없음</p>';
      const W = 640, mx = Math.max(...vals, 1e-9), bw = W / vals.length;
      const y = Chart.scale(0, mx, h - 18, 8);
      return `<svg class="chart" viewBox="0 0 ${W} ${h}" role="img" aria-label="막대 그래프">${vals.map((v, i) =>
        `<rect x="${(i * bw + 1).toFixed(1)}" y="${y(v).toFixed(1)}" width="${Math.max(1, bw - 2).toFixed(1)}" height="${(h - 18 - y(v)).toFixed(1)}" fill="${color}" opacity=".85"><title>${esc(labels[i])}: ${esc(fmt(v))}</title></rect>`).join("")}
        <text x="2" y="${h - 4}">${esc(labels[0] || "")}</text><text x="${W - 2}" y="${h - 4}" text-anchor="end">${esc(labels[labels.length - 1] || "")}</text>
        <text x="${W - 2}" y="12" text-anchor="end">최대 ${esc(fmt(mx))}</text></svg>`;
    },
    scatter(pts, {xl, yl, h = 240} = {}){
      if (!pts.length) return '<p class="empty">기록 없음</p>';
      const W = 640, xs = pts.map(p => p.x), ys = pts.map(p => p.y);
      const x = Chart.scale(Math.min(...xs, -1.2), Math.max(...xs, 0), 40, W - 10), y = Chart.scale(Math.min(...ys, 0), Math.max(...ys, 2.2), h - 26, 10);
      return `<svg class="chart" viewBox="0 0 ${W} ${h}" role="img" aria-label="${esc(xl)} 대 ${esc(yl)}">
        <line x1="${x(0)}" x2="${x(0)}" y1="8" y2="${h - 24}" stroke="var(--line)"/><line x1="40" x2="${W - 10}" y1="${y(0)}" y2="${y(0)}" stroke="var(--line)"/>
        ${pts.map(p => `<circle cx="${x(p.x).toFixed(1)}" cy="${y(p.y).toFixed(1)}" r="4.5" fill="${p.c}" opacity=".85"><title>${esc(p.t)}</title></circle>`).join("")}
        <text x="${W / 2}" y="${h - 6}" text-anchor="middle">${esc(xl)}</text><text x="4" y="14">${esc(yl)}</text></svg>`;
    },
    radar(axes, vals, cap){
      const W = 320, c = W / 2, R = 118, n = axes.length, mx = Math.max(cap, ...vals) || 1;
      const pt = (i, v) => { const a = -Math.PI / 2 + i * 2 * Math.PI / n, r = v / mx * R; return [c + r * Math.cos(a), c + r * Math.sin(a)]; };
      const ring = f => axes.map((_, i) => pt(i, mx * f).map(v => v.toFixed(1)).join(",")).join(" ");
      return `<svg class="chart" viewBox="0 0 ${W} ${W}" style="max-width:360px;margin:0 auto" role="img" aria-label="섹터 노출 레이더">
        ${[.25, .5, .75, 1].map(f => `<polygon points="${ring(f)}" fill="none" stroke="var(--line)"/>`).join("")}
        ${axes.map((a, i) => { const [x, y] = pt(i, mx * 1.13); return `<line x1="${c}" y1="${c}" x2="${pt(i, mx)[0]}" y2="${pt(i, mx)[1]}" stroke="var(--line)"/><text x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle" dominant-baseline="middle">${esc(a)}</text>`; }).join("")}
        <polygon points="${vals.map((v, i) => pt(i, v).map(x => x.toFixed(1)).join(",")).join(" ")}" fill="rgba(136,170,255,.25)" stroke="var(--accent)" stroke-width="2"/>
        <text x="${c + 4}" y="${c - R - 2}">${mx.toFixed(0)}%</text></svg>`;
    },
  };

  // ---------- 이상 징후 (텔레그램 아침 요약과 같은 기준 + 문서에 고정한 2가지) ----------
  // 기준 문서: docs/대시보드_폴더형_2026-11-23.md 3절. 손실 연속 3건 이상, 하루 AI 비용이 직전 7일 중앙값의 3배 이상이고 $0.05 초과
  function anomalies(){
    const out = {}, add = (f, msg, info) => (out[f] = out[f] || []).push({msg, info});
    const G = D.gate || {}, P = D.performance || {}, R = D.runs || {}, O = D.ops || {}, F = D.floor || {};
    if (G.halted) { add("hq", `킬스위치 발동 — ${(G.reasons || []).join(", ")}`); add("risk", "킬스위치 발동, 신규 진입 중단"); }
    if (stale(D.generated_utc)) add("hq", "하루 넘게 갱신되지 않음 — 일일 업무 실패 여부 확인");
    if (G.desk_lag) add("floor", G.desk_lag.used ? `오늘 애널리스트 추천 없음 → ${G.desk_lag.used.slice(5)} 추천으로 판정` : `애널리스트 추천 없음 → ${G.desk_lag.only || "다른 부서"} 후보만으로 판정`);
    if ((G.px_missing || []).length) add("risk", `시세 못 받은 보유 종목 ${G.px_missing.length}개`);
    if (G.regime && G.regime.state && G.regime.state !== "normal") add("risk", `시장 국면: ${G.regime.label}`, true);
    const st = (P.depts || []).filter(r => r.is_stale);
    if (st.length) add("depts", `신호 멈춤: ${st.map(r => `${r.label} ${r.stale_days}거래일`).join(", ")}`);
    let streak = 0;
    for (const c of (G.closed || [])) { if (isNum(c.pnl_usd) && c.pnl_usd < 0) streak++; else break; }
    if (streak >= 3) add("risk", `최근 청산 ${streak}건 연속 손실`);
    const fails = (R.repos || []).reduce((a, r) => a + (r.fail || 0), 0);
    if (fails) add("ops", `이번 달 실행 실패 ${fails}회`);
    const cd = (O.cost_daily || []).map(x => x.total).filter(isNum);
    if (cd.length >= 4) {
      const last = cd[cd.length - 1], prev = cd.slice(-8, -1).sort((a, b) => a - b), med = prev[Math.floor(prev.length / 2)];
      if (last > 0.05 && med > 0 && last >= med * 3) add("ops", `AI 비용 급증: 최근 하루 $${last.toFixed(2)} (직전 중앙값 $${med.toFixed(2)}의 ${(last / med).toFixed(1)}배)`);
    }
    const err = floorDesks(F, (F.days || []).length - 1).filter(x => x.st === "err");
    if (err.length) add("floor", `오류 상태 책상: ${err.map(x => x.name).join(", ")}`);
    const rb = ((D.research || {}).books || []).filter(b => b.v0_ok === false);
    if (rb.length) add("research", "V0 대조 실패 — 대안 장부 결과 무효 표시 필요");
    const pend = ((D.devlog || {}).approval || [])[0];
    if (pend && pend.rows.length) add("dev", `승인 대기 표 ${pend.rows.length}건`, true);
    return out;
  }
  const badgeCount = (A, id) => (A[id] || []).filter(x => !x.info).length + (id === "depts" ? DEPT_SUB.reduce((a, s) => a + (A["depts/" + s] || []).length, 0) : 0);

  // ---------- 틀 (왼쪽 폴더 트리 / 휴대폰: 햄버거 메뉴 + 하단 탭) ----------
  function route(){
    const h = (location.hash || "").replace(/^#\/?/, ""), [path, q] = h.split("?");
    const params = {}; (q || "").split("&").filter(Boolean).forEach(kv => { const [k, v] = kv.split("="); params[decodeURIComponent(k)] = decodeURIComponent(v || ""); });
    return {id: byId(path) ? path : "hq", params};
  }
  function navTree(cur, A){
    const row = (f, isSub) => {
      const hid = prefs.hidden.includes(f.id), pin = prefs.pinned.includes(f.id), n = badgeCount(A, f.id);
      if (hid && !editing) return "";
      return `<li class="${hid ? "hid" : ""}"><a href="#/${f.id}" class="${cur === f.id ? "on" : ""}" ${cur === f.id ? 'aria-current="page"' : ""}>
        <span class="ic" aria-hidden="true">${f.ic}</span><span class="nm">${esc(f.name)}</span>${n ? `<span class="nb" title="이상 징후 ${n}건">${n}</span>` : ""}
        <span class="ed">${isSub ? "" : `<button data-mv="${f.id}" data-d="-1" aria-label="${esc(f.name)} 위로">▲</button><button data-mv="${f.id}" data-d="1" aria-label="${esc(f.name)} 아래로">▼</button>`}
        <button data-pin="${f.id}" class="${pin ? "on" : ""}" aria-label="${esc(f.name)} 하단 탭 고정">📌</button><button data-hide="${f.id}" class="${hid ? "on" : ""}" aria-label="${esc(f.name)} 숨기기">👁</button></span></a>
        ${f.sub ? `<ul>${f.sub.map(s => row(s, true)).join("")}</ul>` : ""}</li>`;
    };
    return `<ul class="tree">${prefs.order.map(id => FOLDERS.find(f => f.id === id)).map(f => row(f, false)).join("")}</ul>`;
  }
  function tabs(cur, A){
    const pins = prefs.pinned.filter(id => !prefs.hidden.includes(id)).slice(0, 4);
    return pins.map(id => { const f = byId(id), n = badgeCount(A, id);
      return `<a href="#/${id}" class="${cur === id || (cur.startsWith(id + "/")) ? "on" : ""}"><span class="ic" aria-hidden="true">${f.ic}</span>${esc(f.name.replace("트레이딩 ", "").replace("애널리스트 ", ""))}${n ? `<span class="nb">${n}</span>` : ""}</a>`; }).join("")
      + `<a href="#" data-menu="1"><span class="ic" aria-hidden="true">☰</span>전체</a>`;
  }

  function shell(){
    const {id, params} = route(), f = byId(id), A = anomalies();
    const al = (A[id] || []).map(x => `<div class="${x.info ? "info" : ""}">${x.info ? "ℹ️" : "⚠️"} ${esc(x.msg)}</div>`).join("");
    app.innerHTML = `<div class="fx ${menuOpen ? "menu" : ""} ${editing ? "editing" : ""}" id="fx">
      <nav class="fx-side" aria-label="폴더"><div class="brand">AI 증권사 <small>${esc(D.generated_kst || "")}</small></div>
        ${navTree(id, A)}
        <div class="side-help">▲▼ 순서 · 📌 휴대폰 하단 탭 고정(앞의 4개) · 👁 숨기기. 숨긴 폴더도 주소(#/…)로는 열립니다.</div>
        <div class="side-tools"><button id="edit">${editing ? "편집 끝" : "폴더 편집"}</button>${editing ? '<button id="reset">설정 초기화</button>' : ""}
          ${D.trigger ? '<button id="refresh" class="refresh">지금 갱신</button>' : ""}<button id="lock">잠그기</button></div></nav>
      <div class="fx-scrim" id="scrim"></div>
      <div class="fx-main">
        <div class="fx-top"><button class="ham" id="ham" aria-label="폴더 메뉴 열기" aria-expanded="${menuOpen}">☰</button><span class="tt">${f.ic} ${esc(f.name)}</span>
          <span class="muted" style="font-size:12px">${esc(ageText(D.generated_utc))}</span></div>
        <div class="wrap">
          <div class="fhead"><h1><span aria-hidden="true">${f.ic}</span>${esc(f.name)} ${kind(f.kind)}</h1>
            <div class="upd">업데이트: <b>${esc(both(D.generated_utc))}</b> (${esc(ageText(D.generated_utc))})<br>
              <span class="faint">실시간 체결이 아니라 마지막 실행 시점의 데이터입니다</span></div></div>
          <div class="status" id="status" role="status" aria-live="polite">${stale(D.generated_utc) ? "하루 넘게 갱신되지 않았습니다. 일일 업무가 실패했는지 확인해 주세요." : ""}</div>
          ${al ? `<div class="alerts">${al}</div>` : ""}
          <div id="content">${page(id, params)}</div>
          <footer>폴더를 열 때 그 화면만 그립니다. 성적은 가상 장부·채점 기준이며 실제 매매 결과가 아닙니다 (각 화면의 데이터 종류 라벨 참고).</footer>
        </div></div>
      <nav class="fx-tabs" aria-label="즐겨찾기 폴더">${tabs(id, A)}</nav></div>`;
    decorate(id);
    wire(id);
  }

  // 각 위젯 제목을 접기 버튼으로 바꾸고, 접힘 상태를 기기에 기억
  function decorate(id){
    document.querySelectorAll("#content section.panel, #content section.hero").forEach((s, i) => {
      const h = s.querySelector(":scope > h2");
      const key = `${id}:${s.dataset.w || (h ? h.childNodes[0].textContent.trim() : "w" + i)}`;
      if (!h) return;
      const label = h.innerHTML;
      h.innerHTML = `<button class="wtog" aria-expanded="${!prefs.collapsed[key]}"><span class="car" aria-hidden="true">▾</span><span>${label}</span></button>`;
      if (prefs.collapsed[key]) s.classList.add("wcol");
      h.querySelector(".wtog").onclick = () => {
        const c = s.classList.toggle("wcol");
        if (c) prefs.collapsed[key] = 1; else delete prefs.collapsed[key];
        h.querySelector(".wtog").setAttribute("aria-expanded", String(!c)); savePrefs();
      };
    });
  }

  function wire(id){
    const $ = s => document.getElementById(s);
    $("lock").onclick = () => { currentPw = null; try { localStorage.removeItem(KEY); } catch(_){} gate("잠갔습니다."); };
    if ($("refresh")) $("refresh").onclick = () => refreshNow(D.trigger);
    $("edit").onclick = () => { editing = !editing; shell(); };
    if ($("reset")) $("reset").onclick = () => { prefs = JSON.parse(JSON.stringify(DEFAULT)); savePrefs(); shell(); };
    const setMenu = v => { menuOpen = v; $("fx").classList.toggle("menu", v); $("ham").setAttribute("aria-expanded", String(v)); };
    $("ham").onclick = () => setMenu(!menuOpen);
    $("scrim").onclick = () => setMenu(false);
    document.querySelectorAll("[data-menu]").forEach(a => a.onclick = e => { e.preventDefault(); setMenu(true); });
    document.querySelector(".fx-side").onclick = e => {
      const b = e.target.closest("button[data-mv],button[data-pin],button[data-hide]");
      if (!b) { if (e.target.closest("a")) menuOpen = false; return; }
      e.preventDefault(); e.stopPropagation();
      if (b.dataset.mv) { const o = prefs.order, i = o.indexOf(b.dataset.mv), j = i + +b.dataset.d; if (j >= 0 && j < o.length) [o[i], o[j]] = [o[j], o[i]]; }
      const tog = (arr, v) => arr.includes(v) ? arr.filter(x => x !== v) : [...arr, v];
      if (b.dataset.pin) prefs.pinned = tog(prefs.pinned, b.dataset.pin);
      if (b.dataset.hide) prefs.hidden = tog(prefs.hidden, b.dataset.hide);
      savePrefs(); shell();
    };
    (PAGE_WIRE[id.split("/")[0]] || (() => {}))();
  }

  // ---------- 폴더별 화면 ----------
  function page(id, params){
    const d = D, P = d.performance || {}, G = d.gate || {};
    switch (id.split("/")[0]) {
      case "hq": return healthPanel(d.health) + kpis() + hero(P, d.costs || {}, d.runs || {}, G) + shadowBuysPanel(d.shadow_buys) + `<div class="grid3">${memos(d.memos, P)}${costs(d.costs || {})}${events(d.events)}</div>`;
      case "floor": return floorPage();
      case "depts": return id === "depts" ? attribPanel(d.attrib) + depts(P) + picks(d.picks) + field(d.field, P) : attribPanel(d.attrib, id.split("/")[1]) + deptPage(id.split("/")[1]);
      case "league": return leaguePage();
      case "court": return courtPage(params);
      case "risk": return gatePanel(G) + riskPage();
      case "research": return researchPage() + rehearsalPanel(d.rehearsal);
      case "ops": return opsPage() + costs(d.costs || {}) + runs(d.runs || {});
      case "dev": return devPage() + autoloopPanel(d.autoloop);
      case "actlog": return actlogPage();
    }
    return "";
  }
  const PAGE_WIRE = {floor: wireFloor, court: wireCourt, actlog: wireActlog};

  function kpis(){
    const G = D.gate || {}, C = D.costs || {}, R = D.runs || {};
    if (!G.ready) return "";
    const dayUsd = isNum(G.day_pct) && isNum(G.equity) ? G.equity - G.equity / (1 + G.day_pct / 100) : null;
    const tot = (R.repos || []).reduce((a, r) => a + (r.total || 0), 0), ok = (R.repos || []).reduce((a, r) => a + (r.ok || 0), 0);
    return `<section class="panel" data-w="kpi"><h2>오늘 한눈에 ${kind("섀도")}</h2><div class="kpis">
      <div class="inner"><span class="lbl">총자산 (가상)</span><b class="num">${money(G.equity)}</b><span class="sub2 num ${sign(G.account_ret_pct)}">시작 이후 ${spct(G.account_ret_pct)}</span></div>
      <div class="inner"><span class="lbl">오늘 손익</span><b class="num ${sign(G.day_pct)}">${sm(dayUsd)}</b><span class="sub2 num ${sign(G.day_pct)}">${spct(G.day_pct)}</span></div>
      <div class="inner"><span class="lbl">게이트 상태</span><b class="${G.halted ? "nobadge" : "okbadge"}">${G.halted ? "킬스위치 발동" : "정상"}</b><span class="sub2 muted">${esc((G.regime || {}).label || "")}</span></div>
      <div class="inner"><span class="lbl">이번 달 실행</span><b class="num">${R.error || !(R.repos || []).some(r => !r.error) ? "–" : int(tot) + "회"}</b><span class="sub2 muted">${tot ? `성공 ${Math.round(ok / tot * 100)}%` : ""}</span></div>
      <div class="inner"><span class="lbl">이번 달 AI 비용</span><b class="num">${C.error ? "–" : usd(C.month_total)}</b><span class="sub2 muted">${esc(C.month || "")}</span></div></div></section>`;
  }

  function deptPage(dept){
    const P = D.performance || {}, K = D.picks || {}, r = (P.depts || []).find(x => x.dept === dept), k = (K.depts || []).find(x => x.dept === dept);
    const row = r ? `<div class="kpis" style="grid-template-columns:repeat(4,minmax(0,1fr))">
      <div class="inner"><span class="lbl">추천 누적</span><b class="num">${int(r.n_cand)}건</b><span class="sub2 ${r.is_stale ? "warn" : "muted"}">최근 ${r.last_date ? md(r.last_date) : "–"}${r.is_stale ? ` (${r.stale_days}일 멈춤)` : ""}</span></div>
      <div class="inner"><span class="lbl">10일 SPY 대비</span><b class="num ${sign(r.ex10)}">${pp(r.ex10)}</b><span class="sub2 muted">n=${int(r.n10)}</span></div>
      <div class="inner"><span class="lbl">10일 승률</span><b class="num">${pct(r.hit10)}</b></div>
      <div class="inner"><span class="lbl">본사 가중치</span><b class="num">${isNum(r.weight) ? r.weight.toFixed(2) : "–"}</b></div></div>` : '<p class="empty">채점 장부에 이 부서 기록이 없습니다.</p>';
    const list = k && (k.rows || []).length ? k.rows.slice(0, 15).map(x => `<li>${esc(x.ticker)} <span class="muted num">${isNum(x.score) ? x.score : ""}</span></li>`).join("") : "";
    const tpl = document.createElement("template"); tpl.innerHTML = field(D.field || {}, P);
    const part = tpl.content.querySelectorAll(".grid-field > .inner")[DEPT_SUB.indexOf(dept)];
    return `<section class="panel"><h2>${esc((r && r.label) || LABEL[dept] || dept)} <small>${esc((r && r.desc) || DESC[dept] || "")}</small></h2>${row}</section>
      <section class="panel"><h2>최근 매수 후보 <small>${k && k.date ? md(k.date) : ""}</small></h2>${list ? `<ul class="chips">${list}</ul>` : '<p class="empty">최근 매수 후보 없음</p>'}</section>
      <section class="panel"><h2>부서 자체 성적표 <small>부서 저장소 기록</small></h2>${part ? part.outerHTML : '<p class="empty">성적표를 찾지 못했습니다.</p>'}</section>`;
  }

  // ---------- 트레이딩 플로어 ----------
  const FAM_C = {value: "#52c7a3", momentum: "#88aaff", news: "#e58bd0", fundamental: "#f0b35a"};
  const ST = {work: ["작업 중", "st-work"], idle: ["대기", "st-idle"], veto: ["거부권", "st-veto"], err: ["오류", "st-err"]};
  function floorDesks(F, di){
    if (!F || F.error || !(F.days || []).length) return [];
    const day = F.days[Math.max(0, di)], last = F.days[F.days.length - 1].date, isNow = day.date === last, gen = (D.generated_utc || "").slice(0, 10);
    const out = [];
    (F.agents || []).forEach(a => {
      const p = (day.picks || {})[a.id] || [], run = (a.last_run_utc || "").slice(0, 10);
      let st = p.length ? "work" : "idle", note = p.length ? `추천 ${p.length}건` : "추천 0건";
      if (isNow && (!run || bdays(run, gen) > 3)) { st = "err"; note = run ? `마지막 실행 ${run.slice(5)} (3거래일 넘게 없음)` : "실행 기록 없음"; }
      const fam = a.id.split("-")[0];
      out.push({id: a.id, name: a.name, sub: a.style + (a.status === "shadow" ? " · 섀도" : ""), st, note, color: FAM_C[fam] || "#b6c0d8", picks: p, agent: a,
                conf: p.length ? p.reduce((s, x) => s + (x.conf || 0), 0) / p.length : null, task: `${md(day.date)} 종목 추천`});
    });
    const R = F.rules || {}, rej = (day.tickets || []).filter(t => t.decision !== "통과");
    const ruleSt = (date, extra) => !date ? "err" : (date >= day.date ? "work" : (bdays(date, day.date) > 3 ? "err" : "idle"));
    const q = R.quant || {}, rk = R.risk || {}, cp = R.compliance || {}, tr = R.trader || {};
    const vet = (cp.vetoes || []).filter(v => v.date === day.date);
    const tape = (F.tape || []).filter(x => x.date === day.date);
    out.push({id: "quant", name: q.name || "퀀트", sub: q.style, st: (day.features && Object.keys(day.features).length) ? "work" : ruleSt(q.last_date), note: q.note || "", color: "#7fd1e8", rule: q, task: "특징표 계산", conf: null});
    out.push({id: "risk", name: rk.name || "리스크", sub: rk.style, st: (isNow && rk.halted) || rej.length ? "veto" : (day.tickets || []).length ? "work" : "idle",
              note: isNow && rk.halted ? "킬스위치 발동" : `티켓 ${(day.tickets || []).length}건, 거절 ${rej.length}`, color: "#ff9f7a", rule: rk, task: "게이트 판정",
              conf: (day.tickets || []).length ? (day.tickets.reduce((s, t) => s + (t.composite || 0), 0) / day.tickets.length) : null});
    out.push({id: "compliance", name: cp.name || "컴플라이언스", sub: cp.style, st: vet.length || rej.some(t => /실적/.test(t.fails || "")) ? "veto" : "idle",
              note: vet.length ? `거부권 ${vet.length}건` : "거부권 없음", color: "#c9a26b", rule: cp, task: "실적일·악재 거부권", conf: null, vet});
    out.push({id: "trader", name: tr.name || "트레이더", sub: tr.style, st: tape.length ? "work" : "idle", note: tape.length ? `체결 ${tape.length}건` : "체결 없음", color: "#9be07a", rule: tr, task: "가상 체결", conf: null, tape});
    return out;
  }
  function pixel(color, st){
    const scr = {work: "#4fd18b", idle: "#2a3450", veto: "#f3c04f", err: "#ff6b6b"}[st];
    return `<svg viewBox="0 0 32 22" aria-hidden="true"><rect x="0" y="18" width="32" height="4" fill="#1b2336"/>
      <rect x="11" y="2" width="12" height="8" fill="#0c111d"/><rect x="12" y="3" width="10" height="6" fill="${scr}" class="${st === "work" ? "scr-work" : ""}"/>
      <rect x="16" y="10" width="2" height="2" fill="#3a4566"/><rect x="4" y="12" width="26" height="2" fill="#7a5a3a"/><rect x="5" y="14" width="2" height="5" fill="#5a4129"/><rect x="27" y="14" width="2" height="5" fill="#5a4129"/>
      <rect x="2" y="5" width="5" height="5" fill="#f1c9a5"/><rect x="2" y="4" width="5" height="2" fill="#3b2a1e"/><rect x="1" y="10" width="7" height="6" fill="${color}"/><rect x="2" y="16" width="2" height="3" fill="#2a3450"/><rect x="5" y="16" width="2" height="3" fill="#2a3450"/></svg>`;
  }
  function floorPage(){
    const F = D.floor;
    if (!F || F.error) return `<section class="panel"><h2>트레이딩 플로어</h2>${fail(F) || '<p class="empty">플로어 데이터가 없습니다.</p>'}</section>`;
    const days = F.days || [];
    if (!days.length) return `<section class="panel"><h2>트레이딩 플로어</h2><p class="empty">아직 애널리스트 기록이 없습니다.</p></section>`;
    if (ui.floorDay === null || ui.floorDay >= days.length) ui.floorDay = days.length - 1;
    const di = ui.floorDay, day = days[di], desks = floorDesks(F, di), past = di !== days.length - 1;
    const sel = desks.find(x => x.id === ui.floorSel) || desks[0];
    const office = desks.map(x => `<button class="desk ${sel && sel.id === x.id ? "sel" : ""}" data-desk="${esc(x.id)}" aria-label="${esc(x.name)} ${ST[x.st][0]}">
      <span class="st ${ST[x.st][1]}">${ST[x.st][0]}</span>${pixel(x.color, x.st)}<div class="who">${esc(x.name)}</div><div class="what">${esc(x.note)}</div></button>`).join("");
    const mon = desks.map(x => `<tr><td><span class="name">${esc(x.name)}</span><span class="desc">${esc(x.sub || "")}</span></td><td style="text-align:left">${esc(x.task)}</td>
      <td>${isNum(x.conf) ? `<span class="confbar" aria-hidden="true"><i style="width:${(x.conf * 100).toFixed(0)}%"></i></span>${x.conf.toFixed(2)}` : '<span class="faint">해당 없음</span>'}</td>
      <td><span class="st ${ST[x.st][1]}" style="position:static;padding:1px 8px;border-radius:4px">${ST[x.st][0]}</span></td></tr>`).join("");
    const tape = (F.tape || []).filter(x => x.date <= day.date).slice(0, 16).map(t => `<span><b class="${/손절/.test(t.kind) ? "down" : t.kind === "진입" ? "" : (t.pnl > 0 ? "up" : "down")}">${esc(t.kind)}</b> ${esc(t.ticker)} $${isNum(t.px) ? t.px.toFixed(2) : "–"}${isNum(t.pnl) ? ` <span class="${sign(t.pnl)}">${sm(t.pnl)}</span>` : ""} <span class="faint">${md(t.date)}</span></span>`);
    const news = (F.news || []).map(n => `<span>📰 <b>${esc(n.ticker)}</b> ${esc(n.title)}</span>`);
    const items = [...tape, ...news].join("");
    return `<div class="slider"><span>날짜</span><input type="range" id="fday" min="0" max="${days.length - 1}" value="${di}" aria-label="플로어 날짜">
        <b>${esc(day.date)}</b>${past ? '<span class="warn">과거 상태 보기 (비용·마지막 실행은 현재 값)</span>' : ""}</div>
      <section class="panel" data-w="office"><h2>사무실 <small>책상을 누르면 상세. 상태는 마지막 실행 시각·그날 기록 기준</small> ${kind("섀도")}</h2>
        <div class="office">${office}</div>
        <div class="legend2"><span><span class="st st-work" style="position:static;padding:0 6px">작업 중</span> 그날 판단·체결을 냄</span><span><span class="st st-idle" style="position:static;padding:0 6px">대기</span> 그날 낸 것 없음</span>
          <span><span class="st st-veto" style="position:static;padding:0 6px">거부권</span> 규칙이 막음 (거절·킬스위치·실적 거부권)</span><span><span class="st st-err" style="position:static;padding:0 6px">오류</span> 3거래일 넘게 실행 없음</span></div>
        <div class="tape" aria-label="최근 주문 티켓과 뉴스"><div class="run">${items}${items}</div></div>
        <p class="faint" style="font-size:12px;margin:6px 0 0">티커 띠: 가상 장부의 진입·청산·손절 (실제 주문 아님) + ${esc(F.news_date || "")} 뉴스 제목</p></section>
      <div id="deskDetail">${deskDetail(sel, day)}</div>
      <section class="panel" data-w="monitor"><h2>데스크 모니터 <small>확신도 = 애널리스트 점수÷100, 리스크는 종합 점수 평균</small></h2>
        <div class="scroll"><table><thead><tr><th>에이전트</th><th style="text-align:left">작업</th><th>확신도</th><th>상태</th></tr></thead><tbody>${mon}</tbody></table></div></section>`;
  }
  function deskDetail(x, day){
    if (!x) return "";
    const F = D.floor, a = x.agent;
    let body = "";
    if (a) {
      const p = x.picks || [];
      body = `<p class="muted" style="font-size:13px;margin:0 0 8px">마지막 실행 <b style="color:var(--text)">${esc(both(utcIso(a.last_run_utc)))}</b> · 그 실행 비용 ${usd(a.cost_last, 4)} · 이번 달 ${usd(a.cost_month, 3)} (${int(a.calls_month)}회)</p>
        ${p.length ? p.map(r => `<div class="pickrow"><button data-tk="${esc(r.ticker)}" aria-label="${esc(r.ticker)} 입력값 보기">${esc(r.ticker)}</button>
          <span><span class="confbar"><i style="width:${((r.conf || 0) * 100).toFixed(0)}%"></i></span>${isNum(r.conf) ? r.conf.toFixed(2) : "–"}</span><span class="rs muted">${esc(r.reason || "")}</span></div>`).join("")
          : `<p class="empty">${esc(day.date)}에 낸 추천이 없습니다.</p>`}`;
    } else if (x.id === "risk") {
      const t = day.tickets || [];
      body = `${x.rule.halted && day.date === F.days[F.days.length - 1].date ? `<div class="veto">킬스위치: ${esc((x.rule.reasons || []).join(", "))}</div>` : ""}${x.rule.regime ? `<p class="muted" style="font-size:13px">${esc(x.rule.regime)}</p>` : ""}
        ${t.length ? `<div class="scroll"><table><thead><tr><th>종목</th><th>종합</th><th>판정</th><th style="text-align:left">이유</th></tr></thead><tbody>${t.map(r => `<tr><td><button class="linkbtn" data-tk="${esc(r.ticker)}">${esc(r.ticker)}</button></td><td>${isNum(r.composite) ? r.composite.toFixed(2) : "–"}</td>
          <td class="${r.decision === "통과" ? "up" : "down"}">${esc(r.decision)}</td><td class="why">${esc(r.fails || r.warns || "모든 규칙 통과")}</td></tr>`).join("")}</tbody></table></div>` : '<p class="empty">이날 티켓이 없습니다.</p>'}
        <p class="faint" style="font-size:12px">비용 $0 (규칙 코드, AI 없음)</p>`;
    } else if (x.id === "compliance") {
      body = (x.vet || []).length ? `<ul class="chips">${x.vet.map(v => `<li>${esc(v.ticker)} <span class="muted">${esc(v.dept)}</span></li>`).join("")}</ul>` : `<p class="empty">이날 거부권 기록이 없습니다.</p>`;
      body += `<p class="faint" style="font-size:12px">최근 거부권: ${(x.rule.vetoes || []).slice(0, 8).map(v => `${esc(v.ticker)}(${md(v.date)})`).join(", ") || "없음"} · 비용 $0</p>`;
    } else if (x.id === "trader") {
      body = (x.tape || []).length ? `<ul class="memo">${x.tape.map(t => `<li>${esc(t.kind)} ${esc(t.ticker)} $${isNum(t.px) ? t.px.toFixed(2) : "–"} ${isNum(t.pnl) ? `<span class="${sign(t.pnl)}">${sm(t.pnl)}</span>` : ""}</li>`).join("")}</ul>` : '<p class="empty">이날 가상 체결이 없습니다.</p>';
      body += '<p class="faint" style="font-size:12px">섀도 모드: 실제 주문 없음 · 비용 $0</p>';
    } else {
      body = `<p class="muted">${esc(x.rule.note || "")} · 최신 ${esc(x.rule.last_date || "–")} · 비용 $0</p>`;
    }
    return `<section class="panel" data-w="desk"><h2>${esc(x.name)} <small>${esc(x.sub || "")}</small> <span class="st ${ST[x.st][1]}" style="position:static;padding:1px 8px;border-radius:4px">${ST[x.st][0]}</span></h2>${body}</section>${inputsPanel(x, day)}`;
  }
  const FEAT_NM = {close: "종가", ret_5: "5일 수익률%", ret_20: "20일 수익률%", rsi14: "RSI(14)", dist_ma50: "50일선 거리%", dist_ma200: "200일선 거리%",
                   off_52w_high: "52주 고점 대비%", rvol: "거래량 배수", atr_pct: "ATR%", fwd_pe: "예상 PER", pb: "PBR", rev_yoy: "매출 증가%", fcf_margin: "FCF 마진%", net_debt_ebitda: "순부채/EBITDA"};
  function inputsPanel(x, day){
    const F = D.floor, tickers = [...(x.picks || []).map(p => p.ticker), ...(day.tickets || []).map(t => t.ticker)];
    const tk = tickers.includes(ui.floorTicker) ? ui.floorTicker : tickers[0];
    if (!tk) return "";
    const f = (day.features || {})[tk] || {}, t = (day.tickets || []).find(r => r.ticker === tk);
    const feats = Object.keys(FEAT_NM).filter(k => k in f).map(k => `<div>${esc(FEAT_NM[k])}<b>${isNum(f[k]) ? f[k] : "–"}</b></div>`).join("");
    const W = F.weights || {}, wt = Object.values(W).reduce((a, v) => a + (v || 0), 0) || 1;
    const wbar = Object.entries(W).map(([k, v]) => `<div class="row2"><span>${esc(LABEL[k] || k)}</span><span class="meter"><i style="width:${((v || 0) / wt * 100).toFixed(0)}%;background:${col(k)}"></i></span><span class="num">${isNum(v) ? v.toFixed(2) : "–"}</span></div>`).join("");
    const veto = t && t.decision !== "통과" ? `<div class="veto"><b>규칙 코드 거부</b> (AI 판단과 별개, firm/gate_rules.yaml): ${esc(t.fails || "")}</div>`
      : t ? `<div class="veto" style="border-color:var(--up);background:rgba(79,209,139,.06)"><b>규칙 통과</b>${t.warns ? ` · 경고: ${esc(t.warns)}` : ""}</div>` : '<p class="faint" style="font-size:12.5px">이 종목은 이날 게이트 티켓이 아니었습니다 (종합 점수 기준 미달 또는 상위 밖).</p>';
    return `<section class="panel" data-w="inputs"><h2>모델 입력값 <small>${esc(tk)} · ${esc(day.date)} 특징표</small></h2>
      <div class="tabsel" style="margin-bottom:8px">${[...new Set(tickers)].slice(0, 12).map(k => `<button class="btn2 ${k === tk ? "pri" : ""}" data-tk="${esc(k)}" style="margin:0 4px 4px 0;padding:3px 9px">${esc(k)}</button>`).join("")}</div>
      ${feats ? `<div class="feat">${feats}</div>` : '<p class="empty">이 종목의 특징값을 찾지 못했습니다.</p>'}
      <h3 style="font-size:14px;margin:14px 0 6px">가중치 <span class="faint" style="font-weight:400">특징값별 가중치는 없음 — AI가 특징표를 읽고 글로 판단. 실제로 쓰이는 숫자는 부서 가중치·기준점뿐</span></h3>
      <div class="bars">${wbar}</div><p class="muted" style="font-size:12.5px">종합 점수 기준 ${isNum(F.min_composite) ? F.min_composite : "–"} 이상, 하루 상위 ${esc(F.top_n ?? "–")}개만 티켓</p>
      <h3 style="font-size:14px;margin:14px 0 6px">규칙 코드 거부권 (따로 표시)</h3>${veto}</section>`;
  }
  function wireFloor(){
    const fd = document.getElementById("fday");
    if (fd) fd.oninput = () => { ui.floorDay = +fd.value; rerender(); };
    const c = document.getElementById("content");
    c.onclick = e => {
      const b = e.target.closest("[data-desk]"), t = e.target.closest("[data-tk]");
      if (b) { ui.floorSel = b.dataset.desk; ui.floorTicker = null; rerender(); document.getElementById("deskDetail").scrollIntoView({behavior: "smooth", block: "start"}); }
      else if (t) { ui.floorTicker = t.dataset.tk; rerender(); }
    };
  }
  function rerender(){ const {id, params} = route(); document.getElementById("content").innerHTML = page(id, params); decorate(id); (PAGE_WIRE[id.split("/")[0]] || (() => {}))(); }

  // ---------- 애널리스트 리그 ----------
  function leaguePage(){
    const A = D.analysts || {}, L = D.league || {};
    const ranked = (A.agents || []).filter(a => a.status !== "retired" && a.n > 0 && isNum(a.mean)).sort((x, y) => y.mean - x.mean);
    const btn = ranked.length >= 2 ? `<a class="btn2 pri" href="#/court?a=${encodeURIComponent("agent:" + ranked[0].id)}&b=${encodeURIComponent("agent:" + ranked[1].id)}">⚖️ 1위 ${esc(ranked[0].style)} vs 2위 ${esc(ranked[1].style)} 법정으로</a>`
      : '<span class="muted">채점된 애널리스트가 2명 이상이어야 비교할 수 있습니다.</span>';
    const rank = ranked.map((a, i) => `<tr><td><b>${i + 1}</b> <span class="name">${esc(a.style)}</span><span class="desc">${esc(a.id)}</span></td><td class="${sign(a.mean)}">${pp(a.mean)}</td><td>${pct(a.hit)}</td><td>${int(a.n)}</td>
      <td><a href="#/court?a=${encodeURIComponent("agent:" + a.id)}&b=live">현행과 비교</a></td></tr>`).join("");
    const nodes = L.nodes || [], kids = p => nodes.filter(n => (n.parent || null) === p);
    const tree = p => { const k = kids(p); return k.length ? `<ul>${k.map(n => { const [t, c] = STATUS[n.status] || [n.status, ""];
      return `<li><b>${esc(n.style || n.id)}</b><span class="chip ${c}">${t}</span> <span class="faint">${esc(n.id)} · ${md(n.created)}${n.retired ? ` → ${md(n.retired)} 퇴출` : ""}</span>${n.why ? `<br><span class="muted" style="font-size:12.5px">${esc(n.why)}</span>` : ""}${tree(n.id)}</li>`; }).join("")}</ul>` : ""; };
    const fl = (L.fission || []).map(f => `<li><span class="faint num">${md(f.date)}</span> ${esc(f.family || "분열 없음")}${f.rejected ? ` <span class="warn">(거부: ${esc(f.rejected)})</span>` : ""} ${esc(f.rationale || "")}</li>`).join("");
    return `<section class="panel" data-w="rank"><h2>순위 <small>${esc(A.horizon || "")}일 보유, SPY 대비 · 표본 30건 미만은 우연 영향 큼</small> ${kind("섀도")}</h2>
        <div style="margin-bottom:12px">${btn}</div>
        ${rank ? `<div class="scroll"><table><thead><tr><th>순위</th><th>성적</th><th>승률</th><th>표본</th><th>법정</th></tr></thead><tbody>${rank}</tbody></table></div>` : '<p class="empty">아직 채점된 애널리스트가 없습니다.</p>'}</section>
      ${analysts(A)}
      <section class="panel" data-w="tree"><h2>도태·변이 계보 <small>registry.json 의 부모 관계</small></h2><div class="ltree">${tree(null) || '<p class="empty">계보 기록 없음</p>'}</div>
        ${fl ? `<h3 style="font-size:14px;margin:12px 0 4px">분열 기록</h3><ul class="memo">${fl}</ul>` : '<p class="faint" style="font-size:12.5px">아직 분열·변이 기록이 없습니다.</p>'}</section>`;
  }

  // ---------- 봇 법정 ----------
  function metricsAt(b, cut){
    const curve = b.curve.filter(c => !cut || c.date <= cut), eq = curve.map(c => c.equity);
    const tr = b.trades.filter(t => t.status !== "open" && isNum(t.pnl) && (!cut || (t.exit_date || t.entry_date) <= cut));
    const rs = tr.map(t => t.r).filter(isNum), rets = eq.slice(1).map((v, i) => v / eq[i] - 1);
    const mean = rets.reduce((a, v) => a + v, 0) / (rets.length || 1), sd = Math.sqrt(rets.reduce((a, v) => a + (v - mean) ** 2, 0) / ((rets.length - 1) || 1));
    let peak = -Infinity, mdd = 0; eq.forEach(v => { peak = Math.max(peak, v); mdd = Math.min(mdd, v / peak - 1); });
    return {curve, trades: tr, ret: eq.length > 1 ? (eq[eq.length - 1] / eq[0] - 1) * 100 : null, mdd: eq.length > 1 ? mdd * 100 : null,
            win: tr.length ? tr.filter(t => t.pnl > 0).length / tr.length * 100 : null, avgR: rs.length ? rs.reduce((a, v) => a + v, 0) / rs.length : null,
            n: tr.length, sharpe: rets.length >= 10 && sd > 0 ? mean / sd * Math.sqrt(252) : null, last: eq[eq.length - 1]};
  }
  function courtPage(params){
    const C = D.court;
    if (!C || C.error) return `<section class="panel"><h2>봇 법정</h2>${fail(C) || '<p class="empty">비교할 장부가 없습니다.</p>'}</section>`;
    const books = C.books || [], get = id => books.find(b => b.id === id);
    if (books.length < 2) return `<section class="panel"><h2>봇 법정</h2><p class="empty">비교하려면 장부가 2개 이상 필요합니다.</p></section>`;
    const A = get(params.a) || get((C.default || [])[0]) || books[0], B = get(params.b) || get((C.default || [])[1]) || books.find(b => b !== A);
    const dates = [...new Set([...A.curve, ...B.curve].map(c => c.date))].sort();
    if (ui.courtCut === null || ui.courtCut >= dates.length || ui.courtKey !== A.id + "|" + B.id) { ui.courtCut = dates.length - 1; ui.courtKey = A.id + "|" + B.id; ui.courtSel = null; }
    const cut = dates[ui.courtCut], ma = metricsAt(A, cut), mb = metricsAt(B, cut);
    const opts = sel => { const g = {}; books.forEach(b => (g[b.group] = g[b.group] || []).push(b));
      return Object.entries(g).map(([k, v]) => `<optgroup label="${esc(k)}">${v.map(b => `<option value="${esc(b.id)}" ${b.id === sel ? "selected" : ""}>${esc(b.label)} [${esc(b.kind)}]</option>`).join("")}</optgroup>`).join(""); };
    // 리더·마지막 거래 배너
    const lead = !isNum(ma.ret) || !isNum(mb.ret) ? "–" : ma.ret === mb.ret ? "동률" : (ma.ret > mb.ret ? `<b class="side-a">A ${esc(A.label)}</b>` : `<b class="side-b">B ${esc(B.label)}</b>`) + ` <span class="muted">${Math.abs(ma.ret - mb.ret).toFixed(2)}%p 앞섬</span>`;
    const ev = [...A.trades.map(t => ({...t, side: "A"})), ...B.trades.map(t => ({...t, side: "B"}))]
      .map(t => ({...t, d: t.status !== "open" && t.exit_date ? t.exit_date : t.entry_date})).filter(t => t.d && t.d <= cut).sort((x, y) => x.d < y.d ? 1 : -1)[0];
    const lastTr = ev ? `<span class="side-${ev.side.toLowerCase()}">${ev.side}</span> ${esc(ev.ticker)} ${ev.status !== "open" && ev.exit_date ? `${esc(ev.reason || "청산")} <span class="${sign(ev.pnl)}">${sm(ev.pnl)}</span>` : "진입"} <span class="faint">${md(ev.d)}</span>` : "없음";
    // 정직성 장치
    const bad = [];
    const nmin = Math.min(ma.n, mb.n), nmax = Math.max(ma.n, mb.n);
    if (nmin === 0 ? nmax >= 4 : nmax / nmin >= 4) bad.push(`<span class="badge w" title="한쪽 거래 수가 4배 이상 많음">⚠️ 과최적화 주의 (거래 수 ${ma.n} : ${mb.n})</span>`);
    [[A, ma, "A"], [B, mb, "B"]].forEach(([b, m, s]) => { if (m.n < 30) bad.push(`<span class="badge w">표본 부족 ${s}: ${m.n}건 (&lt;30)</span>`); if (b.warn) bad.push(`<span class="badge d">${s}: ${esc(b.warn)}</span>`); });
    if (A.kind !== B.kind) bad.push(`<span class="badge w">서로 다른 데이터 종류 비교 (${esc(A.kind)} vs ${esc(B.kind)})</span>`);
    const row = (nm, fa, fb) => `<tr><td>${nm}</td><td class="a">${fa}</td><td class="b">${fb}</td></tr>`;
    const R2 = v => isNum(v) ? (v > 0 ? "+" : "") + v.toFixed(2) + "R" : "–";
    const mt = `<div class="scroll"><table class="mtab"><thead><tr><th></th><th class="side-a">A</th><th class="side-b">B</th></tr></thead><tbody>
      ${row("장부", esc(A.label), esc(B.label))}${row("데이터 종류", kind(A.kind), kind(B.kind))}
      ${row("총 수익률", spct(ma.ret), spct(mb.ret))}${row("MDD", spct(ma.mdd), spct(mb.mdd))}${row("승률", pct(ma.win), pct(mb.win))}
      ${row("평균 R", R2(ma.avgR), R2(mb.avgR))}${row("청산 거래 수", int(ma.n), int(mb.n))}
      ${row("Sharpe (연환산)", isNum(ma.sharpe) ? ma.sharpe.toFixed(2) : "– (10일 미만)", isNum(mb.sharpe) ? mb.sharpe.toFixed(2) : "– (10일 미만)")}
      ${row("수수료·슬리피지", esc(A.costs), esc(B.costs))}${row("설명", `<span class="why">${esc(A.note)}</span>`, `<span class="why">${esc(B.note)}</span>`)}</tbody></table></div>`;
    const list = side => { const [b, m] = side === "A" ? [A, ma] : [B, mb]; return m.trades.slice().reverse().slice(0, 40).map((t, i) => `<tr data-tr="${side}:${b.trades.indexOf(t)}" style="cursor:pointer"><td><span class="name side-${side.toLowerCase()}">${esc(t.ticker)}</span></td><td class="muted">${md(t.exit_date)}</td><td>${esc(t.reason || "")}</td><td class="${sign(t.pnl)}">${sm(t.pnl)}</td></tr>`).join(""); };
    return `<section class="panel" data-w="court"><h2>봇 법정 <small>두 장부를 같은 시작 자금 $${int(C.start_usd)}로 맞춰 비교</small></h2>
      <div class="court-pick"><label><span class="side-a">● A쪽</span><select id="ca">${opts(A.id)}</select></label>
        <button class="btn2 swap" id="cswap" aria-label="A와 B 바꾸기">⇄</button><label><span class="side-b">● B쪽</span><select id="cb">${opts(B.id)}</select></label></div>
      <div class="slider"><span>날짜까지</span><input type="range" id="ccut" min="1" max="${dates.length - 1}" value="${ui.courtCut}" aria-label="비교 기준 날짜"><b>${esc(cut)}</b></div>
      <div class="banner"><span>현재 앞선 쪽: ${lead}</span><span class="muted">|</span><span>마지막 거래: ${lastTr}</span></div>
      <div class="badges">${kind(A.kind)} <span class="muted" style="font-size:12.5px">vs</span> ${kind(B.kind)} ${bad.join("")}</div>
      ${courtChart(A, B, ma, mb, dates.slice(0, ui.courtCut + 1), C.oos_start)}
      <div class="tdetail" id="tdetail">${tradeDetail()}</div>
      <p class="faint" style="font-size:12px;margin:6px 0 10px">점 하나 = 청산된 거래 하나 (초록 이익, 빨강 손실). 점이나 아래 목록을 누르면 상세가 나옵니다.</p>
      ${mt}
      <details style="margin-top:10px"><summary>거래 목록 (최근 40건씩)</summary><div class="grid-field" style="grid-template-columns:1fr 1fr;margin-top:8px">
        <div class="scroll"><table><tbody>${list("A") || '<tr><td class="muted">없음</td></tr>'}</tbody></table></div><div class="scroll"><table><tbody>${list("B") || '<tr><td class="muted">없음</td></tr>'}</tbody></table></div></div></details></section>`;
  }
  function courtChart(A, B, ma, mb, dates, oos){
    const W = 760, H = 300, L = 54, Rr = 12, T = 14, Bt = 26, xi = {}; dates.forEach((d, i) => xi[d] = i);
    const all = [...ma.curve, ...mb.curve].map(c => c.equity), lo = Math.min(...all), hi = Math.max(...all), pad = (hi - lo) * .08 || 500;
    const x = Chart.scale(0, Math.max(1, dates.length - 1), L, W - Rr), y = Chart.scale(lo - pad, hi + pad, H - Bt, T);
    const line = (m, c) => `<polyline fill="none" stroke="${c}" stroke-width="2.2" points="${m.curve.filter(p => p.date in xi).map(p => `${x(xi[p.date]).toFixed(1)},${y(p.equity).toFixed(1)}`).join(" ")}"/>`;
    const eqAt = (m, d) => { let v = null; for (const p of m.curve) { if (p.date <= d) v = p.equity; } return v; };
    const near = d => { let k = null; for (const dd of dates) if (dd <= d) k = dd; return k; };
    // 같은 날 청산이 여러 건이면 점을 위(A)·아래(B)로 쌓아 하나씩 누를 수 있게 한다
    const dots = (b, m, side) => { const seen = {}; return m.trades.map(t => { const d = near(t.exit_date || t.entry_date), v = d && eqAt(m, d); if (!d || !isNum(v)) return "";
      const k = seen[d] = (seen[d] || 0) + 1, cy = y(v) + (side === "A" ? -1 : 1) * (k - 1) * 11;
      return `<circle data-tr="${side}:${b.trades.indexOf(t)}" class="${ui.courtSel === side + ":" + b.trades.indexOf(t) ? "on" : ""}" cx="${x(xi[d]).toFixed(1)}" cy="${cy.toFixed(1)}" r="5" fill="${t.pnl > 0 ? "#4fd18b" : "#ff6b6b"}" stroke="${side === "A" ? "#88aaff" : "#f0b35a"}" stroke-width="1.5"><title>${esc(t.ticker)} ${esc(t.reason || "")} ${sm(t.pnl)}</title></circle>`; }).join(""); };
    const ticks = [lo, (lo + hi) / 2, hi].map(v => `<text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">$${(v / 1000).toFixed(1)}k</text><line x1="${L}" x2="${W - Rr}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)" stroke-dasharray="2 4"/>`).join("");
    const base = `<line x1="${L}" x2="${W - Rr}" y1="${y(D.court.start_usd)}" y2="${y(D.court.start_usd)}" stroke="var(--faint)" stroke-dasharray="6 4"/><text x="${W - Rr}" y="${y(D.court.start_usd) - 4}" text-anchor="end">시작 자금</text>`;
    // 학습/검증(아웃오브샘플) 경계: 백테스트 장부에만 그린다
    let bnd = "";
    const bt = [A, B].find(b => b.kind === "백테스트" && b.boundary);
    if (bt) {
      if (bt.boundary > dates[0] && bt.boundary <= dates[dates.length - 1]) { const i = dates.findIndex(d => d >= bt.boundary);
        bnd = `<line x1="${x(i)}" x2="${x(i)}" y1="${T}" y2="${H - Bt}" stroke="#f3c04f" stroke-dasharray="5 3"/><text x="${x(i) + 4}" y="${T + 10}" fill="#f3c04f" style="fill:#f3c04f">← 학습 | 검증(OOS) →</text>`; }
      else bnd = `<text x="${L + 4}" y="${T + 10}" style="fill:#f3c04f">${bt.boundary <= dates[0] ? `전 구간 검증(OOS): AI 학습 마감 이후 (${esc(bt.boundary)}부터) 데이터` : `전 구간이 학습 기간 (${esc(bt.boundary)} 이전) — 공식 성적 아님`}</text>`;
    }
    return `<svg class="chart" id="cchart" viewBox="0 0 ${W} ${H}" role="img" aria-label="A ${esc(A.label)}와 B ${esc(B.label)} 자산 곡선">${ticks}${base}${bnd}
      ${line(ma, "#88aaff")}${line(mb, "#f0b35a")}${dots(A, ma, "A")}${dots(B, mb, "B")}
      <text x="${L}" y="${H - 6}">${esc(dates[0])}</text><text x="${W - Rr}" y="${H - 6}" text-anchor="end">${esc(dates[dates.length - 1])}</text></svg>`;
  }
  function tradeDetail(){
    if (!ui.courtSel) return "";
    const [side, i] = ui.courtSel.split(":"), {params} = route(), C = D.court;
    const id = side === "A" ? (document.getElementById("ca") || {}).value || params.a : (document.getElementById("cb") || {}).value || params.b;
    const b = (C.books || []).find(x => x.id === id), t = b && b.trades[+i];
    if (!t) return "";
    const f = (k, v) => v === null || v === undefined || v === "" ? "" : `<div><span class="muted">${k}</span> ${v}</div>`;
    return `<b class="side-${side.toLowerCase()}">${side} · ${esc(b.label)}</b> — <b>${esc(t.ticker)}</b> ${esc(t.sector || "")}
      <div class="feat" style="margin-top:6px">${f("신호일", esc(t.signal))}${f("진입", `${esc(t.entry_date)} ${isNum(t.entry) ? "$" + t.entry.toFixed(2) : ""}`)}${f("청산", `${esc(t.exit_date || "보유 중")} ${isNum(t.exit) ? "$" + t.exit.toFixed(2) : ""}`)}
      ${f("사유", esc(t.reason))}${f("주식 수", isNum(t.shares) ? int(t.shares) : null)}${f("손익", `<span class="${sign(t.pnl)}">${sm(t.pnl)}</span>`)}${f("R", isNum(t.r) ? t.r.toFixed(2) : null)}
      ${f("MAE", isNum(t.mae_r) ? t.mae_r.toFixed(2) + "R" : null)}${f("MFE", isNum(t.mfe_r) ? t.mfe_r.toFixed(2) + "R" : null)}${f("추천 부서", esc(t.depts))}</div>${t.note ? `<p class="faint" style="font-size:12.5px;margin:6px 0 0">${esc(t.note)}</p>` : ""}`;
  }
  function wireCourt(){
    const $ = s => document.getElementById(s), go = (a, b) => { location.hash = `#/court?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`; };
    if (!$("ca")) return;
    $("ca").onchange = () => go($("ca").value, $("cb").value);
    $("cb").onchange = () => go($("ca").value, $("cb").value);
    $("cswap").onclick = () => go($("cb").value, $("ca").value);
    $("ccut").oninput = () => { ui.courtCut = +$("ccut").value; rerender(); };
    $("content").onclick = e => { const t = e.target.closest("[data-tr]"); if (!t) return; ui.courtSel = t.dataset.tr; $("tdetail").innerHTML = tradeDetail();
      document.querySelectorAll("#cchart circle").forEach(c => c.classList.toggle("on", c.dataset.tr === ui.courtSel)); $("tdetail").scrollIntoView({behavior: "smooth", block: "nearest"}); };
  }

  // ---------- 리스크 ----------
  const SECT = ["Technology", "Healthcare", "Financial Services", "Energy", "Industrials", "Consumer Cyclical", "Consumer Defensive", "Communication Services", "Utilities", "Real Estate", "Basic Materials"];
  const SECT_KO = {"Technology": "기술", "Healthcare": "헬스케어", "Financial Services": "금융", "Energy": "에너지", "Industrials": "산업재", "Consumer Cyclical": "경기소비재",
                   "Consumer Defensive": "필수소비재", "Communication Services": "통신", "Utilities": "유틸리티", "Real Estate": "부동산", "Basic Materials": "소재"};
  function riskPage(){
    const K = D.risk;
    if (!K || K.error) return `<section class="panel"><h2>노출·상관 분석</h2>${fail(K)}</section>`;
    const sv = {}; (K.sectors || []).forEach(s => sv[s.sector] = s.pct || 0);
    const axes = [...new Set([...SECT, ...Object.keys(sv)])];
    const lim = (K.limits || []).map(l => { const r = isNum(l.used) && l.cap ? l.used / l.cap : 0;
      return `<div class="row2"><span>${esc(l.name)}</span><span class="meter"><i class="${r > 1 ? "over" : r >= .8 ? "hi" : ""}" style="width:${Math.min(100, r * 100).toFixed(0)}%"></i></span><span class="num">${isNum(l.used) ? l.used : "–"} / ${esc(l.cap)}${esc(l.unit)}</span></div>`; }).join("");
    const cl = (K.clusters || []).map(c => `<tr><td><span class="name">${esc(c.ticker)}</span><span class="desc">${esc(c.sector || "")}</span></td><td class="muted">${md(c.date)}</td><td class="${sign(c.pnl)}">${sm(c.pnl)}</td><td class="${sign(c.ret)}">${spct(c.ret)}</td><td class="${sign(c.spy)}">${spct(c.spy)}</td><td class="why">${esc(c.verdict || "")}</td></tr>`).join("");
    const cr = K.corr, mx = cr && cr.matrix ? Object.keys(cr.matrix) : [];
    const heat = mx.length ? `<div class="scroll"><table style="font-size:12.5px"><thead><tr><th></th>${mx.map(k => `<th>${esc(k)}</th>`).join("")}</tr></thead><tbody>${mx.map(a => `<tr><td><b>${esc(a)}</b></td>${mx.map(b => { const v = cr.matrix[a][b];
      return `<td style="background:${isNum(v) && a !== b ? `rgba(${v > 0 ? "255,107,107" : "136,170,255"},${Math.min(.6, Math.abs(v) * .7).toFixed(2)})` : "transparent"}">${isNum(v) ? v.toFixed(2) : "–"}</td>`; }).join("")}</tr>`).join("")}</tbody></table></div>` : '<p class="empty">상관 기록 없음</p>';
    const mm = (K.mae_mfe || []).filter(t => isNum(t.mae_r) && isNum(t.mfe_r));
    return `<section class="panel" data-w="radar"><h2>노출 레이더 <small>보유 평가 금액 ÷ 계좌 ${money(K.equity)}, 섹터별</small> ${kind("섀도")}</h2>
        <div class="grid-field" style="grid-template-columns:1fr 1fr"><div>${Chart.radar(axes.map(a => SECT_KO[a] || a), axes.map(a => sv[a] || 0), 15)}</div>
        <div><h3 style="font-size:14px;margin:0 0 8px">한도 사용률 <span class="faint" style="font-weight:400">firm/gate_rules.yaml (읽기만)</span></h3><div class="bars">${lim}</div></div></div></section>
      <section class="panel" data-w="cluster"><h2>동시 손절·상관 <small>연구 도구 결과 (data/research)</small> ${kind("섀도")}</h2>
        ${cl ? `<div class="scroll hold"><table><thead><tr><th>종목</th><th>손절일</th><th>손익</th><th>수익률</th><th>SPY</th><th style="text-align:left">섹터 한도로 막았나</th></tr></thead><tbody>${cl}</tbody></table></div>` : '<p class="empty">동시 손절 기록 없음</p>'}
        <h3 style="font-size:14px;margin:14px 0 6px">보유 종목 상관 ${cr ? `<span class="faint" style="font-weight:400">${esc(cr.date)} · ${esc(cr.window || "")}</span>` : ""}</h3>${heat}</section>
      <section class="panel" data-w="maemfe"><h2>MAE/MFE 분포 <small>V0(현행 재계산) 거래별 최대 역행·최대 순행 (R 단위)</small> ${kind("섀도")}</h2>
        ${Chart.scatter(mm.map(t => ({x: t.mae_r, y: t.mfe_r, c: (t.exit_r || 0) > 0 ? "#4fd18b" : "#ff6b6b", t: `${t.ticker} MAE ${t.mae_r}R, MFE ${t.mfe_r}R, 결과 ${t.exit_r ?? "보유 중"}R`})), {xl: "MAE (R, 왼쪽일수록 깊게 역행)", yl: "MFE (R)"})}
        <p class="faint" style="font-size:12.5px">초록 = 이익으로 끝남, 빨강 = 손실 또는 보유 중. MFE 가 2R 근처인데 빨강이면 '목표 직전에 되돌림'입니다. ${mm.length}건, 기록용·판정과 무관.</p></section>`;
  }

  // ---------- 연구 ----------
  function researchPage(){
    const S = D.research;
    if (!S || S.error) return `<section class="panel"><h2>연구</h2>${fail(S)}</section>`;
    const rj = (S.rejected || []).map(r => `<tr><td><span class="name">${esc(r.ticker)}</span><span class="desc">${esc(r.sector || "")}</span></td><td class="muted">${md(r.date)}</td><td class="why">${esc(r.fails || r.cats || "")}</td>
      <td>${esc(r.status === "open" ? "가상 보유 중" : r.status === "closed" ? "가상 청산" : r.status || "–")}</td><td class="${sign(r.pnl)}">${sm(r.pnl)}</td><td class="${sign(r.r)}">${isNum(r.r) ? r.r.toFixed(2) + "R" : "–"}</td></tr>`).join("");
    const sum = (S.rejected || []).filter(r => isNum(r.pnl)).reduce((a, r) => a + r.pnl, 0);
    const bk = (S.books || []).map(b => `<tr><td><a href="#/court?a=live&b=${encodeURIComponent("alt:" + b.book)}">${esc(b.book)}</a></td><td class="${sign(b.ret)}">${spct(b.ret)}</td><td class="down">${spct(b.mdd)}</td><td class="${b.cash_min < 0 ? "down" : ""}">${money(b.cash_min)}</td>
      <td class="${b.v0_ok === false ? "down" : "up"}">${b.v0_ok === false ? "실패" : b.v0_ok ? "통과" : "–"}</td><td class="muted">${md(b.date)}</td></tr>`).join("");
    const tm = S.timemachine, tg = tm && tm.groups ? Object.entries(tm.groups).map(([k, g]) => `<tr><td>${esc(k)}</td><td>${int(g.n_pred)}</td><td>${int(g.n_scored)}</td><td>${isNum(g.avg_p_target) ? (g.avg_p_target * 100).toFixed(0) + "%" : "–"}</td><td>${isNum(g.avg_p_stop) ? (g.avg_p_stop * 100).toFixed(0) + "%" : "–"}</td><td class="${sign(g.avg_R_actual)}">${isNum(g.avg_R_actual) ? g.avg_R_actual.toFixed(2) + "R" : "–"}</td></tr>`).join("") : "";
    return `<section class="panel" data-w="rejected"><h2>거절 종목 추적 <small>게이트가 거절한 종목을 샀다면 (가상, ${int(S.n_rejected)}건)</small> ${kind("섀도")}</h2>
        <p class="muted" style="font-size:13px;margin:0 0 8px">거절 종목 가상 손익 합계 <b class="${sign(sum)}">${sm(sum)}</b> — 음수면 거절이 손실을 막은 것. 표본이 작아 판정용 아님.</p>
        ${rj ? `<div class="scroll hold"><table><thead><tr><th>종목</th><th>신호</th><th style="text-align:left">거절 이유</th><th>상태</th><th>가상 손익</th><th>R</th></tr></thead><tbody>${rj}</tbody></table></div>` : '<p class="empty">거절 기록 없음</p>'}</section>
      <section class="panel" data-w="books"><h2>그림자 장부 V0~V3 <small>이름을 누르면 법정에서 현행과 비교</small> ${kind("섀도")}</h2>
        ${bk ? `<div class="scroll"><table><thead><tr><th>장부</th><th>수익률</th><th>MDD</th><th>최저 현금</th><th>V0 대조</th><th>기준일</th></tr></thead><tbody>${bk}</tbody></table></div>` : '<p class="empty">그림자 장부 기록 없음</p>'}</section>
      ${tg ? `<section class="panel" data-w="tm"><h2>Time Machine <small>${esc(tm.asof || "")} · 그룹별 예측 vs 실제 (채점 50건 미만은 판단 보류)</small> ${kind("섀도")}</h2>
        <div class="scroll"><table><thead><tr><th>그룹</th><th>예측</th><th>채점</th><th>목표 먼저 확률</th><th>손절 먼저 확률</th><th>실제 평균</th></tr></thead><tbody>${tg}</tbody></table></div></section>` : ""}`;
  }

  // ---------- 부서별 손익 귀속 (scripts/attribution.py 와 같은 계산, 비용 반영 후) ----------
  function attribPanel(A, only){
    if (!A || A.error) return `<section class="panel" data-w="attrib"><h2>부서별 손익 귀속</h2>${fail(A) || '<p class="empty">기록 없음</p>'}</section>`;
    const rows = (A.depts || []).filter(r => !only || r.key === only);
    if (only && !rows.length) return "";
    const tr = (r, name) => { const tot = (r.realized || 0) + (r.unrealized || 0);
      return `<tr><td style="text-align:left">${name}</td><td class="num">${int(r.n)}${r.small ? ' <span class="chip sh">표본 적음</span>' : ""}</td><td class="num">${pct(r.win_pct)}</td>
        <td class="num ${sign(r.realized)}">${sm(r.realized)}</td><td class="num">${isNum(r.pf) ? r.pf.toFixed(2) : "–"}</td><td class="num">${int(r.n_open)}</td>
        <td class="num ${sign(r.unrealized)}">${sm(r.unrealized)}${r.no_price ? " ⚠️" : ""}</td><td class="num ${sign(tot)}"><b>${sm(tot)}</b></td></tr>`; };
    const body = rows.map(r => tr(r, esc(r.label || LABEL[r.key] || r.key))).join("") + (!only && A.total ? tr(A.total, "<b>합계 (중복 없이)</b>") : "");
    return `<section class="panel" data-w="attrib"><h2>부서별 손익 귀속 <small>비용 반영 후 · 같이 추천한 거래는 각 부서에 모두 셈 · 기록 전용</small> ${kind("섀도")}</h2>
      <div class="scroll"><table><thead><tr><th style="text-align:left">부서</th><th>청산</th><th>승률</th><th>실현 손익</th><th>PF</th><th>보유</th><th>평가손익</th><th>합계</th></tr></thead><tbody>${body}</tbody></table></div>
      ${A.n_flagged ? `<p class="muted" style="font-size:12.5px;margin:6px 0 0">오류로 표시된 거래 ${int(A.n_flagged)}건은 표에서 뺌. 청산 ${int(A.small_n)}건 미만은 우연 영향이 큼.</p>` : ""}</section>`;
  }

  // ---------- 행동 로그 ----------
  const TAG_CLS = {PASS: "inc", BUY: "inc", TP: "inc", VETO: "sh", SL: "sh", TIME: "ret", WAIT: "ret", EXIT: "ret"};
  const TAG_TIP = {PASS: "게이트 통과", VETO: "게이트 거절", BUY: "가상 매수", WAIT: "체결 대기", TP: "목표가 청산", SL: "손절", TIME: "보유 기간 만료", EXIT: "기타 청산"};
  function actlogPage(){
    const L = D.actlog;
    if (!L || L.error) return `<section class="panel"><h2>행동 로그</h2>${fail(L) || '<p class="empty">기록 없음</p>'}</section>`;
    const rows = (L.rows || []).filter(x => (!ui.logDept || (x.depts || []).includes(ui.logDept)) && (!ui.logTag || x.tag === ui.logTag));
    const btn = (k, v, cur, lbl) => `<button class="btn2 ${cur === v ? "pri" : ""}" data-${k}="${esc(v)}" style="margin:0 4px 4px 0;padding:3px 9px">${lbl}</button>`;
    const fd = btn("ld", "", ui.logDept, "전체 부서") + (L.depts || []).map(d => btn("ld", d, ui.logDept, esc(LABEL[d] || d))).join("");
    const ft = btn("lt", "", ui.logTag, "전체 태그") + Object.entries(L.tags || {}).map(([t, n]) => btn("lt", t, ui.logTag, `${esc(t)} <span class="muted">${int(n)}</span>`)).join("");
    const tb = rows.slice(0, 200).map(x => `<tr><td class="num">${md(x.date)}</td><td style="text-align:left">${(x.depts || []).map(d => esc(LABEL[d] || d)).join(", ") || "–"}</td>
      <td>${esc(x.actor)}</td><td>${esc(x.action)}</td><td>${esc(x.ticker || "")}</td><td><span class="chip ${TAG_CLS[x.tag] || ""}" title="${esc(TAG_TIP[x.tag] || "")}">${esc(x.tag)}</span></td>
      <td class="why">${esc(x.why || "")}</td><td class="num ${sign(x.pnl)}">${isNum(x.pnl) ? sm(x.pnl) : ""}${isNum(x.r) ? ` <span class="muted">${x.r.toFixed(2)}R</span>` : ""}</td></tr>`).join("");
    return `<section class="panel" data-w="actlog"><h2>행동 로그 <small>누가·무엇을·왜 — 게이트 판정, 가상 매수·청산 (최근 ${int((L.rows || []).length)}건 / 전체 ${int(L.n)}건)</small> ${kind("섀도")}</h2>
      <div class="tabsel" style="margin-bottom:4px">${fd}</div><div class="tabsel" style="margin-bottom:8px">${ft}</div>
      ${tb ? `<div class="scroll hold"><table><thead><tr><th>날짜</th><th style="text-align:left">부서</th><th>주체</th><th>행동</th><th>종목</th><th>태그</th><th style="text-align:left">사유</th><th>손익</th></tr></thead><tbody>${tb}</tbody></table></div>` : '<p class="empty">조건에 맞는 기록이 없습니다.</p>'}</section>`;
  }
  function wireActlog(){
    document.getElementById("content").onclick = e => {
      const d = e.target.closest("[data-ld]"), t = e.target.closest("[data-lt]");
      if (d) { ui.logDept = d.dataset.ld; rerender(); } else if (t) { ui.logTag = t.dataset.lt; rerender(); }
    };
  }

  // ---------- 비용·실행 ----------
  function opsPage(){
    const O = D.ops;
    if (!O || O.error) return `<section class="panel"><h2>비용 추이</h2>${fail(O)}</section>`;
    const cd = O.cost_daily || [];
    const tk = (O.tokens || []).map(t => { const days = Math.ceil((Date.parse(t.date + "T00:00:00+09:00") - Date.now()) / 864e5);
      return `<div class="inner cd"><b class="num ${days <= 30 ? "warn" : ""}">D-${days}</b><div><b style="font-size:14px">${esc(t.title)}</b><br><span class="muted" style="font-size:13px">${esc(t.date)} 만료${days <= 30 ? " · 곧 교체 필요" : ""}</span></div></div>`; }).join("");
    return `<section class="panel" data-w="trend"><h2>API 비용 추이 <small>본사 AI 호출, 날짜별 (UTC), 최근 ${cd.length}일</small> ${kind("운영")}</h2>
        ${Chart.bars(cd.map(x => x.total || 0), cd.map(x => x.date), {fmt: v => "$" + v.toFixed(3)})}</section>
      <section class="panel" data-w="tokens"><h2>토큰 만료 카운트다운 <small>firm/dashboard.yaml reminders</small></h2>${tk || '<p class="empty">만료 일정 없음</p>'}</section>`;
  }

  // ---------- 개발 로그 ----------
  function devPage(){
    const V = D.devlog;
    if (!V || V.error) return `<section class="panel"><h2>개발 로그</h2>${fail(V)}</section>`;
    const tbl = t => `<h3 style="font-size:14px;margin:12px 0 6px">${esc(t.title || "")}</h3><div class="scroll"><table><thead><tr>${t.header.map(h => `<th style="text-align:left">${esc(h)}</th>`).join("")}</tr></thead>
      <tbody>${t.rows.map(r => `<tr>${r.map(c => `<td class="why" style="min-width:60px">${esc(c)}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${t.header.length}" class="muted">기록 없음</td></tr>`}</tbody></table></div>`;
    return `<section class="panel" data-w="approval"><h2>승인 대기 <small>docs/승인_대기.md · 마지막 갱신 ${esc(V.approval_updated || "–")}</small> ${kind("운영")}</h2>${(V.approval || []).map(tbl).join("") || '<p class="empty">표 없음</p>'}</section>
      <section class="panel" data-w="automerge"><h2>자동 머지·되돌리기 기록 <small>docs/자동변경_로그.md</small> ${kind("운영")}</h2>${(V.auto || []).map(tbl).join("") || '<p class="empty">표 없음</p>'}</section>`;
  }

  return {
    render(d){ D = d; shell(); },
    start(){ window.addEventListener("hashchange", () => { if (D && currentPw) { menuOpen = false; ui.courtSel = null; shell(); window.scrollTo(0, 0); } }); },
  };
})();
FolderApp.start();

/* Mab Cat's board in the console: the same screen the robot shows in board mode.
   Mab Cat writes the problem stroke by stroke; the child writes the answer in the box with a mouse,
   finger or pen. Messages: board_show / board_result / board_hint / board_rough / board_close in,
   board_answer / board_confirm / board_next / board_close out (docs/mabcat/WEBSOCKET_PROTOCOL.md). */
const Board = (() => {
  const W = 800, H = 380, AUTO_SEND_MS = 2500;
  const EXPR = { happy: '😊', excited: '🤩', thinking: '🤔', listening: '👂', speaking: '🗣️', concerned: '😟',
    surprised: '😮', neutral: '🙂', sleeping: '😴' };
  let root, canvas, ctx, send, isSpeaking, onToggle;
  let show = null, queue = [], progress = 0, raf = 0, ink = [], cur = null, idle = 0, busy = false;
  let mark = null, pendingNext = 0, nextTimer = 0, closing = 0;

  function mount(container, opts) {
    ({ send, isSpeaking, onToggle } = opts);
    root = document.createElement('div'); root.className = 'board hidden';
    root.innerHTML = `
      <div class="board-top"><span class="board-face">${MabCatArt.face('width="100%" height="100%"')}</span>
        <span class="board-expr" id="bExpr">🙂</span><span class="board-title" id="bTitle"></span>
        <span class="spacer"></span><span class="board-mic" id="bMic" title="Mab Cat is listening">🎤<i><b id="bLevel"></b></i></span>
        <span class="pill" id="bItem"></span>
        <button class="sm" id="bClose" title="Close the board">✕</button></div>
      <div class="board-area"><canvas width="800" height="380" aria-label="Mab Cat's board: write your answer in the box"></canvas>
        <div class="board-btns"><button id="bClear">🧽 Clear</button><button class="primary" id="bDone">✅ Done</button></div>
        <div class="board-ask hidden" id="bAsk"><span id="bAskText"></span><button class="primary" id="bYes">Yes</button><button id="bNo">No</button></div>
        <div class="board-note hidden" id="bNote"></div>
        <div class="board-rough hidden" id="bRough"><div id="bRoughSheet"></div><button class="primary" id="bMyTurn">✏️ My turn</button></div></div>`;
    container.appendChild(root);
    canvas = root.querySelector('canvas'); ctx = canvas.getContext('2d');
    canvas.addEventListener('pointerdown', down); canvas.addEventListener('pointermove', move);
    canvas.addEventListener('pointerup', up); canvas.addEventListener('pointercancel', up);
    root.querySelector('#bClear').onclick = () => { ink = []; clearTimeout(idle); draw(); };
    root.querySelector('#bDone').onclick = submit;
    root.querySelector('#bClose').onclick = () => send({ type: 'board_close' });
    root.querySelector('#bYes').onclick = () => confirm(true);
    root.querySelector('#bNo').onclick = () => confirm(false);
    root.querySelector('#bMyTurn').onclick = () => $b('#bRough').classList.add('hidden');
  }

  const $b = (s) => root.querySelector(s);
  const inBox = (p) => { const [x, y, w, h] = show.answer_box; return p.x >= x - 10 && p.x <= x + w + 10 && p.y >= y - 10 && p.y <= y + h + 10; };
  function pos(e) {
    const r = canvas.getBoundingClientRect();
    return { x: (e.clientX - r.left) * W / r.width, y: (e.clientY - r.top) * H / r.height, t: Math.round(performance.now()) };
  }

  /* ---------- child's ink ---------- */
  function down(e) {
    if (!show || busy) return;
    const p = pos(e); if (!inBox(p)) return note('Write your answer in the box ✍️', 1500);
    canvas.setPointerCapture(e.pointerId); clearTimeout(idle); cur = [p]; ink.push(cur); draw();
  }
  function move(e) {
    if (!cur) return;
    const p = pos(e), q = cur[cur.length - 1];
    if (Math.hypot(p.x - q.x, p.y - q.y) >= 2) { cur.push(p); draw(); }
  }
  function up() {
    if (!cur) return; cur = null;
    clearTimeout(idle); idle = setTimeout(submit, AUTO_SEND_MS);  // a pause means "I'm done"
  }
  function submit() {
    clearTimeout(idle);
    if (!show || busy || !ink.length) return;
    busy = true; note('Mab Cat is reading…');
    const t0 = ink[0][0].t;
    send({ type: 'board_answer', board_id: show.board_id,
      strokes: ink.map((s) => s.map((p) => [Math.round(p.x), Math.round(p.y), p.t - t0])) });
  }
  function confirm(yes) { $b('#bAsk').classList.add('hidden'); send({ type: 'board_confirm', board_id: show.board_id, yes }); }

  /* ---------- drawing ---------- */
  function addSteps(steps) { queue.push(...(steps || [])); animate(); }
  const units = (s) => (s.op === 'stroke' ? s.points.length : 3);
  function animate() {
    cancelAnimationFrame(raf);
    const total = queue.reduce((n, s) => n + units(s), 0);
    const tick = () => { progress = Math.min(total, progress + 1.6); draw(); if (progress < total) raf = requestAnimationFrame(tick); };
    tick();
  }
  function line(points, color, width) {
    if (!points.length) return;
    ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineCap = 'round'; ctx.lineJoin = 'round';
    ctx.beginPath(); ctx.moveTo(points[0][0], points[0][1]);
    for (const [x, y] of points.slice(1)) ctx.lineTo(x, y);
    if (points.length === 1) ctx.lineTo(points[0][0] + 0.1, points[0][1]);
    ctx.stroke();
  }
  function draw() {
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = '#fbfaf5'; ctx.fillRect(0, 0, W, H);
    if (!show) return;
    const [x, y, w, h] = show.answer_box;
    ctx.fillStyle = '#ffffff'; ctx.strokeStyle = '#94a3b8'; ctx.lineWidth = 3; ctx.setLineDash([12, 9]);
    ctx.beginPath(); ctx.roundRect(x, y, w, h, 18); ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
    let left = progress;
    for (const s of queue) {
      if (left <= 0) break;
      const n = units(s);
      if (s.op === 'stroke') line(s.points.slice(0, Math.ceil(Math.min(n, left))), s.color, s.width);
      else { ctx.fillStyle = s.color; ctx.beginPath(); ctx.arc(s.x, s.y, s.r * Math.min(1, left / n), 0, 7); ctx.fill(); }
      left -= n;
    }
    for (const s of ink) line(s.map((p) => [p.x, p.y]), '#111827', 12);
    if (mark) {
      ctx.font = '700 120px system-ui, sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.fillStyle = mark === '✓' ? '#16a34a' : '#dc2626'; ctx.fillText(mark, x + w - 10, y + 24);
    }
  }
  function note(text, ms) {
    const n = $b('#bNote'); n.textContent = text; n.classList.toggle('hidden', !text);
    if (ms) setTimeout(() => { if (n.textContent === text) n.classList.add('hidden'); }, ms);
  }
  function setOpen(on) { root.classList.toggle('hidden', !on); onToggle && onToggle(on); }

  /* ---------- server messages ---------- */
  function open(m) {
    clearInterval(nextTimer); pendingNext = 0; closing++;
    show = m; queue = []; progress = 0; ink = []; mark = null; busy = false;
    $b('#bRough').classList.add('hidden');
    $b('#bTitle').textContent = m.expression; $b('#bItem').textContent = `${m.item} / ${m.total}`;
    $b('#bItem').classList.toggle('hidden', m.total <= 1);  // one asked problem: no "1 / 1"
    $b('#bAsk').classList.add('hidden'); note('');
    const wasOpen = !root.classList.contains('hidden');
    setOpen(true); addSteps(m.steps);
    if (!wasOpen) root.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  function result(m) {
    if (!show || m.board_id !== show.board_id) return;
    busy = false; note('');
    if (m.support !== 'rough' && m.support !== 'walk') $b('#bRough').classList.add('hidden');  // working it out together: the paper stays
    if (m.status === 'confirm') {
      busy = true; $b('#bAskText').textContent = `Did you write ${m.read}?`; $b('#bAsk').classList.remove('hidden'); return;
    }
    if (m.status === 'unavailable') { busy = false; note('Say the answer out loud 🎤'); return; }
    if (m.next && !m.correct) ink = [];  // show Mab Cat's answer in a clean box
    if (m.correct) { mark = '✓'; busy = true; }
    else if (m.status !== 'unreadable') mark = '✗';
    if (m.status === 'unreadable') note('Write it again, nice and big ✍️', 2500);
    draw(); addSteps(m.steps);
    if (m.clear) setTimeout(() => { ink = []; mark = null; draw(); }, 1300);
    if (m.next) {  // move on once Mab Cat has finished talking
      busy = true; pendingNext = performance.now();
      clearInterval(nextTimer);
      nextTimer = setInterval(() => {
        if (performance.now() - pendingNext > 1800 && !isSpeaking()) {
          clearInterval(nextTimer); send({ type: 'board_next', board_id: show.board_id });
        }
      }, 300);
    }
  }
  function hint(m) { if (show && m.board_id === show.board_id) { $b('#bRough').classList.add('hidden'); addSteps(m.steps); } }
  /** board_rough: a smaller sum from the curriculum worked step by step, then the child's own sum to do. It
      stays until "My turn", an answer, or the next help (the answer box beside it stays free to write in).
      walk: the child's own sum worked out together, one small step per answer; lines before new_from stay. */
  function rough(m) {
    if (!show || m.board_id !== show.board_id) return;
    const open = !$b('#bRough').classList.contains('hidden');
    const keep = m.walk && open ? (m.new_from || 0) : 0;
    $b('#bRoughSheet').innerHTML = Lesson.roughSheet(m.title, m.lines, m.your_turn, keep ? 0.15 : 0.4, m.walk ? 0.6 : 1.6, keep);
    $b('#bMyTurn').classList.toggle('hidden', !!m.walk);
    $b('#bRough').classList.remove('hidden');
  }
  function close(m) {
    clearInterval(nextTimer); clearTimeout(idle);
    const s = m && m.summary;
    if (s && s.total) {
      note(`${'⭐'.repeat(Math.min(s.correct, 10))} ${s.correct} / ${s.total}`); busy = true;
      const me = ++closing;
      setTimeout(() => { if (me === closing) { show = null; setOpen(false); } }, 3500);
    } else { show = null; setOpen(false); }
  }
  function setExpression(e) { if (root) $b('#bExpr').textContent = EXPR[e] || '🙂'; }
  /** Mic level on the board's top bar (rms 0..1; null: mic off). */
  function setLevel(rms) {
    if (!root) return;
    $b('#bMic').classList.toggle('off', rms == null);
    $b('#bLevel').style.width = rms == null ? '0' : Math.min(100, rms * 400) + '%';
  }
  return { mount, open, result, hint, rough, close, setExpression, setLevel, get active() { return !!show; } };
})();

/* Mab Cat's lesson board in the console: the same lesson the robot shows on its screen.
   The server sends one step at a time (teach_show): Mab Cat draws the step's picture stroke by stroke,
   writes the words on the whiteboard one after another, marks the key words with a highlighter and says
   them. When she has finished speaking the board asks for the next step by itself (Auto), or the child
   taps Next. The lesson's questions come on the board too, then a done screen with stars.
   The picture's parts move after it is drawn; a tap on one pokes it and Mab Cat says what it is
   (teach_tap); a finger or mouse drawn over the picture leaves ink. A "find it" step asks for one part
   (the server says right or wrong: teach_mark); a "draw it" step gives pens, Clear and Done
   (teach_drawing, points in the picture's 100 x 100 box).
   In: teach_show / teach_close / teach_mark / quiz_question (with its picture) / quiz_help / answer_evaluation / teach_held. Out: teach_next /
   teach_back / teach_repeat / teach_close / teach_tap / teach_drawing, each with the step on screen; the Auto timer's teach_next carries auto: true,
   so the server can hold the lesson while the child said "wait" or interrupted Mab Cat
   (docs/mabcat/WEBSOCKET_PROTOCOL.md). */
const Lesson = (() => {
  const KIND = {
    title: ['📖', 'Today'], explain: ['🧑‍🏫', "Let's learn"], words: ['🔤', 'New words'], example: ['💡', 'Example'],
    activity: ['✋', 'Try it'], recap: ['⭐', 'Remember'], quiz: ['❓', 'Question'], done: ['🎉', 'Well done'],
    scene: ['👀', 'Look'], find: ['🔍', 'Find it'], draw: ['🖍️', 'Draw it'], worksheet: ['📝', 'Worksheet'], fun: ['🎈', 'Fun corner'],
  };
  const PENS = ['#1d2b53', '#16a34a', '#dc2626', '#f59e0b', '#2563eb'];
  const INK_STROKES = 60, INK_PTS = 1500, TAP_SLOP = 3;  // the robot's limits; slop in the 100 x 100 box
  const EXPR = { happy: '😊', excited: '🤩', thinking: '🤔', listening: '👂', speaking: '🗣️', concerned: '😟',
    surprised: '😮', neutral: '🙂', sleeping: '😴', encouraging: '😊', empathetic: '🤗' };
  const WORD_S = 0.11, QUIET_MS = 1400, DONE_MS = 3500, TALK_MS = 3000, REPLY_MS = 30000, VOICE_MS = 15000;
  let root, send, isSpeaking, onToggle, ttsOn, answer, loadImage;
  let cur = null, quiz = null, auto = true, timer = 0, shownAt = 0, quietSince = 0, spoke = false, writeMs = 0,
    replyWait = 0, talkedAt = 0;  // the child spoke: wait for Mab Cat's answer (talk())
  let ink = [], pen = PENS[0], press = null, shownPic = null;

  function mount(container, opts) {
    ({ send, isSpeaking, onToggle, ttsOn, answer, loadImage } = opts);
    root = document.createElement('div'); root.className = 'lesson hidden';
    root.innerHTML = `
      <div class="lesson-top"><span class="board-face">${MabCatArt.face('width="100%" height="100%"')}</span>
        <span class="board-expr" id="lExpr">🙂</span><span class="lesson-name" id="lName"></span>
        <span class="spacer"></span><span class="lesson-dots" id="lDots"></span>
        <span class="board-mic off" id="lMic" title="Mab Cat is listening">🎤<i><b id="lLevel"></b></i></span>
        <button class="sm" id="lBig" title="Bigger board">⤢</button>
        <button class="sm" id="lClose" title="Stop the lesson">✕</button></div>
      <div class="lesson-paper" id="lPaper">
        <div class="lesson-pic" id="lPic"></div>
        <div class="lesson-text"><span class="lesson-kind" id="lKind"></span>
          <h3 class="lesson-title" id="lTitle"></h3><div class="lesson-lines" id="lLines"></div>
          <div class="lesson-opts" id="lOpts"></div></div>
        <div class="lesson-stamp" id="lStamp"></div><div class="lesson-confetti" id="lConfetti"></div></div>
      <div class="lesson-ctrl"><button id="lBack" title="The step before">◀ Back</button>
        <button id="lRepeat" title="Say it again">🔁 Again</button>
        <label class="lesson-auto" title="Go on by itself when Mab Cat has finished talking"><input type="checkbox" id="lAuto" checked> Auto</label>
        <span class="spacer"></span><span class="faint lesson-hint" id="lHint"></span>
        <button class="primary" id="lNext">Next ▶</button></div>`;
    container.appendChild(root);
    $l('#lBack').onclick = () => act('teach_back');
    $l('#lRepeat').onclick = () => act('teach_repeat');
    $l('#lNext').onclick = next;
    $l('#lClose').onclick = () => { if (cur && cur.kind === 'done') close(); send({ type: 'teach_close' }); };
    $l('#lAuto').onchange = () => { auto = $l('#lAuto').checked; arm(); };
    $l('#lBig').onclick = () => setBig(!root.classList.contains('big'));
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && root.classList.contains('big')) setBig(false); });
  }
  const $l = (s) => root.querySelector(s);
  const esc = (s) => MC.esc(String(s ?? ''));
  function setBig(on) { root.classList.toggle('big', on); $l('#lBig').textContent = on ? '⤡' : '⤢'; $l('#lBig').title = on ? 'Smaller board' : 'Bigger board'; }
  function setOpen(on) {
    const was = !root.classList.contains('hidden');
    root.classList.toggle('hidden', !on); if (!on) setBig(false);
    onToggle && onToggle(on);
    if (on && !was) root.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  /* ---------- writing on the board ---------- */
  const clean = (w) => w.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
  /** One line, word by word, as if Mab Cat writes it; key words get the highlighter afterwards. */
  function writeLine(text, highlight, start) {
    const keys = new Set((highlight || []).flatMap((h) => String(h).split(/\s+/)).map(clean).filter(Boolean));
    let t = start;
    const html = String(text).split(/(\s+)/).map((w) => {
      if (!w.trim()) return w;
      const hl = keys.has(clean(w)), d = t; t += WORD_S;
      return `<span class="hw${hl ? ' hl' : ''}" style="--d:${d.toFixed(2)}s">${esc(w)}</span>`;
    }).join('');
    return { html: `<div class="lesson-line">${html}</div>`, end: t + 0.25 };
  }
  function words(lines, highlight, start = 0.5) {
    let t = start; const out = [];
    for (const l of lines || []) { const w = writeLine(l, highlight, t); out.push(w.html); t = w.end; }
    return { html: out.join(''), end: t };
  }
  function dots(step, total, quizOn) {
    const n = Math.min(total, 14);
    $l('#lDots').innerHTML = Array.from({ length: n }, (_, i) => `<i class="${i + 1 < step ? 'past' : i + 1 === step ? 'now' : ''}"></i>`).join('')
      + (quizOn ? '<i class="quiz now">?</i>' : '');
    $l('#lDots').title = `Step ${step} of ${total}`;
  }
  function picture(m) {
    const kind = KIND[m.kind] || KIND.explain;
    const drawing = m.kind === 'draw' && m.draw;
    const pic = drawing ? Pictures.svg(m.draw.picture, { faint: true })
      : m.picture && m.picture.shapes && m.picture.shapes.length ? Pictures.svg(m.picture)
        : `<div class="lesson-big-emoji">${kind[0]}</div>`;
    const badge = !drawing && m.picture && m.picture.emoji ? `<span class="lesson-badge">${m.picture.emoji}</span>` : '';
    shownPic = drawing ? null : m.picture;
    card(pic, badge, drawing, drawing && !ink.length ? '<span class="lesson-drawhint" id="lDrawHint">✏️ Draw here!</span>' : '');
    if (m.image && loadImage) {
      loadImage(m.image).then((src) => {
        if (cur === m && src) $l('#lPic').insertAdjacentHTML('beforeend', `<img class="lesson-img" src="${esc(src)}" alt="Illustration for ${esc(m.lesson_title)}">`);
      }).catch(() => {});
    }
  }
  /** The picture card: the picture, the ink canvas over it (taps and drawing), the tag for a part's name. */
  function card(pic, badge = '', drawing = false, extra = '') {
    $l('#lPic').innerHTML = `<div class="lesson-card${drawing ? ' drawing' : ''}"><div class="lesson-art" id="lArt">${pic}
      <canvas class="lesson-ink" id="lInk"></canvas><span class="lesson-tag" id="lTag"></span>${extra}</div>${badge}</div>`;
    inkSetup();
  }
  function stamp(mark) {
    const s = $l('#lStamp'); s.className = 'lesson-stamp'; s.textContent = mark || '';
    if (mark) { void s.offsetWidth; s.className = `lesson-stamp on ${mark === '✓' ? 'good' : 'bad'}`; }
  }
  function confetti(on) {
    const c = $l('#lConfetti'); c.innerHTML = '';
    if (!on || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const colours = ['#f59e0b', '#22c55e', '#3b82f6', '#ec4899', '#a855f7', '#ef4444'];
    c.innerHTML = Array.from({ length: 36 }, (_, i) => `<i style="left:${(i * 37) % 100}%;background:${colours[i % colours.length]};
      --d:${((i * 7) % 10) / 10}s;--x:${((i * 53) % 60) - 30}px;--r:${(i * 97) % 360}deg"></i>`).join('');
  }

  /* ---------- tapping and drawing on the picture ---------- */
  /** Pointer position in the picture's 100 x 100 box (the SVG's viewBox is -4 -4 108 108). */
  function boxPoint(e) {
    const r = $l('#lInk').getBoundingClientRect();
    const v = (c, a, n) => Math.round(Math.max(0, Math.min(100, (c - a) / n * 108 - 4)) * 10) / 10;
    return [v(e.clientX, r.left, r.width), v(e.clientY, r.top, r.height)];
  }
  const parts = () => (cur && shownPic && shownPic.parts) || [];
  /** The part under a point: the smallest box that holds it (as the robot does). */
  function partAt(x, y) {
    let best = -1, area = 1e9;
    parts().forEach((p, i) => {
      const [bx, by, bw, bh] = p.box || [0, 0, 0, 0];
      if (x >= bx && x <= bx + bw && y >= by && y <= by + bh && bw * bh < area) { best = i; area = bw * bh; }
    });
    return best;
  }
  const isFind = () => cur && cur.kind === 'find' && !quiz;
  const isDraw = () => cur && cur.kind === 'draw' && !quiz;
  function poke(i, cls = 'poke') {
    const g = $l(`#lArt .pic-part[data-g="${i}"]`) || $l('#lArt svg');
    if (!g) return;
    g.classList.remove('poke', 'right', 'wrong'); void g.getBoundingClientRect(); g.classList.add(cls);
    if (cls !== 'right') setTimeout(() => g.classList.remove(cls), cls === 'poke' ? 900 : 1400);
  }
  function tag(i) {
    const t = $l('#lTag'), p = parts()[i];
    if (!t) return;
    if (!p || isFind()) { t.className = 'lesson-tag'; return; }  // a find step: the label would give it away
    const [bx, by, bw] = p.box;
    t.textContent = p.label || p.name;
    t.style.left = `${(bx + bw / 2 + 4) / 108 * 100}%`; t.style.top = `${(by + 4) / 108 * 100}%`;
    t.className = 'lesson-tag'; void t.offsetWidth; t.className = 'lesson-tag on';
  }
  function tap(x, y) {
    const i = partAt(x, y);
    if (i < 0 || (!cur && !quiz)) return;
    poke(i);
    if (quiz) return;  // on a question the part only jumps: no name (it could give the answer away), nothing sent
    tag(i);
    clearInterval(timer);
    send({ type: 'teach_tap', step: cur.step, part: parts()[i].name });
  }
  function inkSetup() {
    const c = $l('#lInk');
    if (!c) return;
    const fit = () => {
      const r = c.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
      if (!r.width) return;
      c.width = Math.round(r.width * dpr); c.height = Math.round(r.height * dpr); redrawInk();
    };
    fit();
    if (window.ResizeObserver) new ResizeObserver(fit).observe(c);
    c.onpointerdown = (e) => {
      if (!cur || quiz || cur.kind === 'done') return;
      e.preventDefault(); c.setPointerCapture(e.pointerId);
      const p = boxPoint(e);
      press = { start: p, inking: isDraw(), stroke: null };
      if (press.inking) startStroke(p);
    };
    c.onpointermove = (e) => {
      if (!press) return;
      const p = boxPoint(e);
      if (!press.inking && Math.hypot(p[0] - press.start[0], p[1] - press.start[1]) > TAP_SLOP) {
        press.inking = true; startStroke(press.start);
      }
      if (press.inking) addPoint(p);
    };
    const end = (e, lost) => {
      if (!press) return;
      const p = press; press = null;
      if (!p.inking && !lost) tap(...p.start);
      else if (p.stroke && p.stroke.pts.length === 2) { p.stroke.pts.push(p.stroke.pts[0] + 0.4, p.stroke.pts[1]); redrawInk(); }  // a dot
    };
    c.onpointerup = (e) => end(e, false);
    c.onpointercancel = (e) => end(e, true);
  }
  const inkPoints = () => ink.reduce((n, s) => n + s.pts.length / 2, 0);
  function startStroke(p) {
    if (ink.length >= INK_STROKES || inkPoints() >= INK_PTS) { press.stroke = null; return; }
    press.stroke = { color: pen, pts: [p[0], p[1]] }; ink.push(press.stroke);
    const h = $l('#lDrawHint'); if (h) h.remove();
    $l('#lArt').classList.add('inked');  // the parts stand still while there is ink, as on the robot
    redrawInk();
  }
  function addPoint(p) {
    const s = press && press.stroke;
    if (!s || inkPoints() >= INK_PTS) return;
    const n = s.pts.length;
    if (Math.hypot(p[0] - s.pts[n - 2], p[1] - s.pts[n - 1]) < 0.8) return;
    s.pts.push(p[0], p[1]); redrawInk();
  }
  function redrawInk() {
    const c = $l('#lInk');
    if (!c) return;
    const x = c.getContext('2d'), k = c.width / 108;
    x.clearRect(0, 0, c.width, c.height);
    x.lineCap = 'round'; x.lineJoin = 'round'; x.lineWidth = 2.4 * k;
    for (const s of ink) {
      x.strokeStyle = s.color; x.beginPath();
      for (let i = 0; i < s.pts.length; i += 2) {
        const px = (s.pts[i] + 4) * k, py = (s.pts[i + 1] + 4) * k;
        i ? x.lineTo(px, py) : x.moveTo(px, py);
      }
      x.stroke();
    }
  }
  function inkClear() { ink = []; press = null; if (root && $l('#lArt')) { $l('#lArt').classList.remove('inked'); redrawInk(); } }
  /** Pens, Clear and Done for a "draw it" step. */
  function drawTools() {
    $l('#lOpts').innerHTML = PENS.map((c) => `<button class="lesson-pen${c === pen ? ' on' : ''}" data-pen="${c}" style="--c:${c}" title="Pen"></button>`).join('')
      + '<button class="lesson-opt-plain" id="lInkClear">🧽 Clear</button><button class="primary" id="lInkDone">✓ Done</button>';
    $l('#lOpts').querySelectorAll('[data-pen]').forEach((b) => {
      b.onclick = () => { pen = b.dataset.pen; $l('#lOpts').querySelectorAll('[data-pen]').forEach((x) => x.classList.toggle('on', x === b)); };
    });
    $l('#lInkClear').onclick = inkClear;
    $l('#lInkDone').onclick = () => {
      if (!cur) return;
      clearInterval(timer);
      send({ type: 'teach_drawing', step: cur.step, strokes: ink.map((s) => ({ color: s.color, pts: s.pts.slice() })) });
    };
  }
  /** The server's verdict on a find tap or a drawing: a tick or a cross; auto_next goes on after she speaks. */
  function mark(m) {
    if (!cur || (m.step != null && m.step !== cur.step)) return;
    stamp(m.correct ? '✓' : '✗');
    if (m.part != null) {
      const i = parts().findIndex((p) => p.name === m.part);
      if (i >= 0) poke(i, m.correct ? 'right' : 'wrong');
    }
    if (m.auto_next) {
      cur.auto_next = true; cur.marked = true; spoke = false; quietSince = 0; shownAt = performance.now(); writeMs = 0;
      $l('#lHint').textContent = m.correct ? '🌟' : '';
      arm();
    }
  }

  /* ---------- server messages ---------- */
  function show(m) {
    const same = cur && cur.step === m.step && cur.lesson_title === m.lesson_title;
    cur = m; quiz = null; spoke = false; quietSince = 0; replyWait = 0; talkedAt = 0; shownAt = performance.now();
    if (!same) ink = [];
    const kind = KIND[m.kind] || KIND.explain;
    $l('#lName').textContent = m.lesson_title || '';
    $l('#lKind').innerHTML = `${kind[0]} ${esc(kind[1])}`;
    $l('#lKind').className = `lesson-kind k-${esc(m.kind)}`;
    $l('#lTitle').innerHTML = writeLine(m.title || '', m.highlight, 0.1).html;
    let w = words(m.lines, m.highlight, 0.2 + (m.title || '').split(/\s+/).length * WORD_S);
    if (m.kind === 'done') {
      const stars = m.out_of ? Array.from({ length: Math.min(m.out_of, 10) }, (_, i) =>
        `<span class="star${i < m.stars ? ' on' : ''}" style="--d:${(0.3 + i * 0.25).toFixed(2)}s">★</span>`).join('') : '';
      w = { html: `<div class="lesson-stars">${stars}</div>${w.html}`, end: w.end };
    }
    $l('#lLines').innerHTML = w.html; writeMs = w.end * 1000;
    $l('#lOpts').innerHTML = m.kind === 'done' && m.next_lesson
      ? `<button class="primary" id="lNextLesson">Next lesson: ${esc(m.next_lesson.title)} ▶</button>` : '';
    if ($l('#lNextLesson')) $l('#lNextLesson').onclick = next;
    if (m.kind === 'draw') drawTools();
    if (m.check && (m.check.options || []).length) {  // accessibility: tap an answer to the step's question
      $l('#lOpts').innerHTML = m.check.options.map((o, i) => `<button class="lesson-opt" data-copt="${i}" style="--d:${(0.4 + i * 0.12).toFixed(2)}s">${esc(o)}</button>`).join('');
      $l('#lOpts').querySelectorAll('[data-copt]').forEach((b) => {
        b.onclick = () => { $l('#lOpts').querySelectorAll('button').forEach((x) => x.classList.toggle('picked', x === b));
          send({ type: 'student_message', text: m.check.options[+b.dataset.copt], input: 'touch' }); };
      });
    }
    $l('#lPaper').className = `lesson-paper k-${m.kind}`;
    void $l('#lPaper').offsetWidth; $l('#lPaper').classList.add('in');
    picture(m); stamp(''); confetti(m.kind === 'done');
    dots(m.step, m.total, false);
    $l('#lBack').disabled = m.step <= 1 || m.kind === 'done';
    $l('#lRepeat').disabled = m.kind === 'done';
    $l('#lNext').disabled = m.kind === 'done' && !m.next_lesson;
    $l('#lHint').textContent = m.kind === 'done' ? ''
      : m.kind === 'find' && m.find ? `🔍 Tap the ${m.find.label}`
        : m.kind === 'draw' && m.draw ? `🖍️ Draw a ${m.draw.label}, then tap Done`
          : m.waiting_for_student ? '🎤 Your turn — answer Mab Cat (it is fine to say "I don\'t know")'
          : (m.picture && (m.picture.parts || []).length ? 'Tap the picture, or ask Mab Cat anything 🎤' : 'Ask Mab Cat anything about it 🎤');
    setOpen(true); arm();
  }
  /** A lesson question on the board (the server asks them after the last step). */
  function ask(q) {
    if (!cur) return false;
    quiz = q; clearInterval(timer);
    $l('#lKind').innerHTML = `${KIND.quiz[0]} ${esc(KIND.quiz[1])} ${q.question_index} / ${q.total}`;
    $l('#lKind').className = 'lesson-kind k-quiz';
    $l('#lTitle').innerHTML = writeLine(q.text, [], 0.1).html;
    $l('#lLines').innerHTML = q.options ? '' : '<div class="lesson-line faint-line">Say your answer or type it below 🎤</div>';
    $l('#lOpts').innerHTML = (q.options || []).map((o, i) => `<button class="lesson-opt" data-opt="${i}" style="--d:${(0.4 + i * 0.12).toFixed(2)}s">${esc(o)}</button>`).join('');
    $l('#lOpts').querySelectorAll('[data-opt]').forEach((b) => {
      b.onclick = () => { $l('#lOpts').querySelectorAll('button').forEach((x) => x.classList.toggle('picked', x === b)); answer(q.options[+b.dataset.opt], +b.dataset.opt); };
    });
    $l('#lPaper').className = 'lesson-paper k-quiz'; void $l('#lPaper').offsetWidth; $l('#lPaper').classList.add('in');
    if (q.picture && q.picture.shapes && q.picture.shapes.length) { ink = []; shownPic = q.picture; card(Pictures.svg(q.picture)); }
    else { shownPic = null; $l('#lPic').innerHTML = '<div class="lesson-card"><div class="lesson-big-emoji wobble">❓</div></div>'; }
    stamp(''); confetti(false);
    dots(cur.total, cur.total, true);
    ['#lBack', '#lRepeat', '#lNext'].forEach((s) => { $l(s).disabled = true; });
    $l('#lHint').textContent = 'Have a go — it is fine to say "I don\'t know"';
    setOpen(true);
    return true;
  }
  /** Help under the question (quiz_help): a hint, the lesson's own step with its picture, or the answer
      worked out together. The question and its answers stay. */
  /** Mab Cat's rough sheet: a small example from the curriculum, written one line after another. */
  function roughSheet(title, lines, turn, start = 0.5, gap = 1.4, keep = 0) {  // keep: lines already written stay still
    const at = (i) => i < keep ? 'animation:none;opacity:1' : `animation-delay:${(start + (i - keep) * gap).toFixed(1)}s`;
    const rows = (lines || []).map((l, i) => `<div class="rough-line" style="${at(i)}">${esc(l)}</div>`);
    if (turn) rows.push(`<div class="rough-line rough-turn" style="${at(Math.max(rows.length, keep))}">✏️ ${esc(turn)}</div>`);
    return `<div class="rough"><div class="rough-title">📝 ${esc(title || 'Rough sheet')}</div>${rows.join('')}</div>`;
  }
  const blanks = (l) => esc(l).replace(/___/g, '<span class="blank">?</span>');
  /** Help under the question (quiz_help): a hint, a small example from the curriculum on the rough sheet,
      the lesson's own step with its picture, the answer to finish together, or said together. The question
      and its answers stay; nothing here gives the answer before "together". */
  function help(m) {
    if (!quiz || (m.question_index && m.question_index !== quiz.question_index)) return;
    const icon = { hint: '💡', example: '📝', walk: '🪜', explain: '🧑‍🏫', guided: '✏️', together: '🤝' }[m.kind] || '💡';
    $l('#lKind').innerHTML = `${icon} ${esc(m.title || '')}`;
    $l('#lKind').className = `lesson-kind k-help k-${esc(m.kind)}`;
    if (m.kind === 'example') {  // the rough sheet takes the picture's place; their own question to do below
      shownPic = null; ink = [];
      $l('#lPic').innerHTML = `<div class="lesson-card rough-card">${roughSheet(m.title, m.lines, m.your_turn)}</div>`;
      const after = (0.5 + ((m.lines || []).length + 1) * 1.4).toFixed(1);
      $l('#lLines').innerHTML = `<div class="rough-line rough-note" style="animation-delay:${after}s">${esc(m.note || 'Now you try yours!')}</div>`;
    } else if (m.kind === 'walk') {  // their own question worked out together on the sheet, one small step at a time
      const open = !!document.querySelector('#lPic .rough-card');
      const keep = open ? (m.new_from || 0) : 0;
      shownPic = null; ink = [];
      $l('#lPic').innerHTML = `<div class="lesson-card rough-card">${roughSheet(m.title, m.lines, m.your_turn, keep ? 0.15 : 0.4, 0.8, keep)}</div>`;
      $l('#lLines').innerHTML = `<div class="rough-line rough-note">${esc(m.ask || '')}</div>`;
    } else if (m.kind === 'guided') {
      $l('#lLines').innerHTML = (m.lines || []).map((l, i) => `<div class="rough-line guided" style="animation-delay:${(0.3 + i * 1.2).toFixed(1)}s">${blanks(l)}</div>`).join('');
    } else {
      $l('#lLines').innerHTML = words(m.lines, m.highlight, 0.2).html;
    }
    if (m.picture && m.picture.shapes && m.picture.shapes.length) { ink = []; shownPic = m.picture; card(Pictures.svg(m.picture)); }
    $l('#lHint').textContent = m.kind === 'together' ? 'Say it with Mab Cat 🎤' : m.kind === 'guided' ? 'Finish it — tell Mab Cat 🎤'
      : m.kind === 'walk' ? 'One small step at a time — say it 🎤'
      : 'Take your time — tell Mab Cat what you think 🎤';
  }
  function evaluated(ev) {
    if (!quiz) return;
    stamp(ev.correct ? '✓' : '✗');
    if (!ev.correct) $l('#lOpts').querySelectorAll('button.picked').forEach((b) => b.classList.add('wrong'));
    if (ev.correct) $l('#lOpts').querySelectorAll('button.picked').forEach((b) => b.classList.add('right'));
  }
  function close() {
    clearInterval(timer); cur = null; quiz = null; ink = []; press = null; confetti(false); setOpen(false);
  }

  /* ---------- moving on ---------- */
  function act(type) { if (cur && cur.kind !== 'done') { clearInterval(timer); send({ type, step: cur.step }); } }
  function next(byTimer) {
    if (!cur) return;
    clearInterval(timer);
    send(byTimer === true ? { type: 'teach_next', step: cur.step, auto: true } : { type: 'teach_next', step: cur.step });
  }
  /** The server held the lesson (paused, or interrupted): wait for "continue" or a tap on Next. */
  function held(m) {
    clearInterval(timer);
    if (root) $l('#lHint').textContent = m && m.reason === 'paused' ? '⏸ Waiting — say "continue" or tap Next'
      : m && m.reason === 'waiting_for_student' ? '🎤 Mab Cat is waiting for your answer'
        : '✋ Waiting — say "continue" or tap Next';
  }
  /** Mab Cat's voice for this step: start / end (tts_audio_start / tts_audio_end). */
  function speech(state) { if (state === 'start') { spoke = true; quietSince = 0; replyWait = 0; } }
  /** The child said something (or Mab Cat is answering them): the step waits, then gives them time
      after her answer before going on — the board never moves on before the reply. */
  function talk(done) {
    spoke = true; quietSince = 0;
    talkedAt = performance.now();
    // waiting for her answer (at most REPLY_MS), then for her voice to say it (at most VOICE_MS)
    replyWait = !done ? talkedAt : ttsOn && ttsOn() ? talkedAt - (REPLY_MS - VOICE_MS) : 0;
  }
  /** Auto: go on when she has finished saying the step (and the words are written), or after reading time. */
  function arm() {
    clearInterval(timer);
    if (!cur || !auto || !cur.auto_next || quiz) return;
    const text = [cur.title, ...(cur.lines || [])].join(' ');
    const readMs = cur.marked ? 2500 : Math.min(16000, 2500 + 65 * text.length);  // marked: only her short reply is left
    const me = cur;
    timer = setInterval(() => {
      if (cur !== me) return clearInterval(timer);
      const now = performance.now(), waited = now - shownAt;
      if (isSpeaking()) { spoke = true; quietSince = 0; return; }
      if (replyWait && now - replyWait < REPLY_MS) return;  // the child spoke: her answer comes first
      if (!quietSince) quietSince = now;
      let ready;
      if (spoke) ready = now - quietSince > (cur.kind === 'done' ? DONE_MS : talkedAt > shownAt ? TALK_MS : QUIET_MS);
      else if (ttsOn()) ready = waited > Math.max(readMs, 20000);  // no voice came: don't wait for ever
      else ready = waited > readMs;
      if (ready && waited > writeMs) next(true);
    }, 250);
  }

  function setExpression(e) { if (root) $l('#lExpr').textContent = EXPR[e] || '🙂'; }
  function setLevel(rms) {
    if (!root) return;
    $l('#lMic').classList.toggle('off', rms == null);
    $l('#lLevel').style.width = rms == null ? '0' : Math.min(100, rms * 400) + '%';
  }
  return { mount, show, ask, help, roughSheet, evaluated, close, speech, talk, setExpression, setLevel, held, mark,
    get active() { return !!cur; }, get quizOn() { return !!quiz; } };
})();

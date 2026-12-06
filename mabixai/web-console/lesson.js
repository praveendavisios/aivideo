/* Mab Cat's lesson board in the console: the same lesson the robot shows on its screen.
   The server sends one step at a time (teach_show): Mab Cat draws the step's picture stroke by stroke,
   writes the words on the whiteboard one after another, marks the key words with a highlighter and says
   them. When she has finished speaking the board asks for the next step by itself (Auto), or the child
   taps Next. The lesson's questions come on the board too, then a done screen with stars.
   In: teach_show / teach_close / quiz_question / answer_evaluation / teach_held. Out: teach_next / teach_back /
   teach_repeat / teach_close, each with the step on screen; the Auto timer's teach_next carries auto: true,
   so the server can hold the lesson while the child said "wait" or interrupted Mab Cat
   (docs/mabcat/WEBSOCKET_PROTOCOL.md). */
const Lesson = (() => {
  const KIND = {
    title: ['📖', 'Today'], explain: ['🧑‍🏫', "Let's learn"], words: ['🔤', 'New words'], example: ['💡', 'Example'],
    activity: ['✋', 'Try it'], recap: ['⭐', 'Remember'], quiz: ['❓', 'Question'], done: ['🎉', 'Well done'],
  };
  const EXPR = { happy: '😊', excited: '🤩', thinking: '🤔', listening: '👂', speaking: '🗣️', concerned: '😟',
    surprised: '😮', neutral: '🙂', sleeping: '😴', encouraging: '😊', empathetic: '🤗' };
  const WORD_S = 0.11, QUIET_MS = 1400, DONE_MS = 3500;
  let root, send, isSpeaking, onToggle, ttsOn, answer, loadImage;
  let cur = null, quiz = null, auto = true, timer = 0, shownAt = 0, quietSince = 0, spoke = false, writeMs = 0;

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
    const pic = m.picture ? Pictures.svg(m.picture) : `<div class="lesson-big-emoji">${kind[0]}</div>`;
    $l('#lPic').innerHTML = `<div class="lesson-card">${pic}${m.picture && m.picture.emoji ? `<span class="lesson-badge">${m.picture.emoji}</span>` : ''}</div>`;
    if (m.image && loadImage) {
      loadImage(m.image).then((src) => {
        if (cur === m && src) $l('#lPic').insertAdjacentHTML('beforeend', `<img class="lesson-img" src="${esc(src)}" alt="Illustration for ${esc(m.lesson_title)}">`);
      }).catch(() => {});
    }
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

  /* ---------- server messages ---------- */
  function show(m) {
    cur = m; quiz = null; spoke = false; quietSince = 0; shownAt = performance.now();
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
    $l('#lPaper').className = `lesson-paper k-${m.kind}`;
    void $l('#lPaper').offsetWidth; $l('#lPaper').classList.add('in');
    picture(m); stamp(''); confetti(m.kind === 'done');
    dots(m.step, m.total, false);
    $l('#lBack').disabled = m.step <= 1 || m.kind === 'done';
    $l('#lRepeat').disabled = m.kind === 'done';
    $l('#lNext').disabled = m.kind === 'done' && !m.next_lesson;
    $l('#lHint').textContent = m.kind === 'done' ? '' : 'Ask Mab Cat anything about it 🎤';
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
    $l('#lPic').innerHTML = '<div class="lesson-card"><div class="lesson-big-emoji wobble">❓</div></div>';
    stamp(''); confetti(false);
    dots(cur.total, cur.total, true);
    ['#lBack', '#lRepeat', '#lNext'].forEach((s) => { $l(s).disabled = true; });
    $l('#lHint').textContent = 'Have a go — it is fine to say "I don\'t know"';
    setOpen(true);
    return true;
  }
  function evaluated(ev) {
    if (!quiz) return;
    stamp(ev.correct ? '✓' : '✗');
    if (!ev.correct) $l('#lOpts').querySelectorAll('button.picked').forEach((b) => b.classList.add('wrong'));
    if (ev.correct) $l('#lOpts').querySelectorAll('button.picked').forEach((b) => b.classList.add('right'));
  }
  function close() {
    clearInterval(timer); cur = null; quiz = null; confetti(false); setOpen(false);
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
      : '✋ Waiting — say "continue" or tap Next';
  }
  /** Mab Cat's voice for this step: start / end (tts_audio_start / tts_audio_end). */
  function speech(state) { if (state === 'start') { spoke = true; quietSince = 0; } }
  /** Auto: go on when she has finished saying the step (and the words are written), or after reading time. */
  function arm() {
    clearInterval(timer);
    if (!cur || !auto || !cur.auto_next || quiz) return;
    const text = [cur.title, ...(cur.lines || [])].join(' ');
    const readMs = Math.min(16000, 2500 + 65 * text.length);
    const me = cur;
    timer = setInterval(() => {
      if (cur !== me) return clearInterval(timer);
      const now = performance.now(), waited = now - shownAt;
      if (isSpeaking()) { spoke = true; quietSince = 0; return; }
      if (!quietSince) quietSince = now;
      let ready;
      if (spoke) ready = now - quietSince > (cur.kind === 'done' ? DONE_MS : QUIET_MS);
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
  return { mount, show, ask, evaluated, close, speech, setExpression, setLevel, held,
    get active() { return !!cur; }, get quizOn() { return !!quiz; } };
})();

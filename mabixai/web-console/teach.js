(() => {

  /* the camera's reading, live (vision_state from the server: consoles only) */
  const VISION = { engaged: ['🙂 engaged', 'good'], present: ['🙂 here', 'good'], writing: ['✍️ writing', 'info'],
    confused: ['🤔 confused', 'warn'], frustrated: ['😣 struggling', 'bad'], distracted: ['👀 distracted', 'warn'], away: ['🚶 away', 'bad'] };
  function visionPill(m) {
    const el = document.getElementById('vision'); if (!el) return;
    if (!m.mode || m.mode === 'off') { el.classList.add('hidden'); return; }
    const [label, tone] = m.faults && m.faults.length ? ['📷 ' + m.faults.join(', '), 'bad'] : (VISION[m.state] || ['📷 watching', 'info']);
    el.textContent = 'Camera: ' + label; el.className = 'pill ' + tone;
  }
  const { $, esc, api } = MC;
  let ws = null, sessionId = null, player = new MC.Player(), mic = null, micSeq = 0, logLines = [], bins = 0;
  let currentQuiz = null, lastTeacher = null, langInfo = {};
  Robot.mount($('#robotBox'));
  /* the math board and the lesson board take the robot's screen; its face comes back when both are closed */
  const screens = { board: false, lesson: false };
  const onScreen = (k) => (on) => {
    screens[k] = on; $('#robot').style.display = screens.board || screens.lesson ? 'none' : '';
    document.querySelector('main .g3').classList.toggle('lesson-on', screens.lesson);  // a wider board for the lesson
  };
  Board.mount($('#robotBox'), { send: (m) => send(m), isSpeaking: () => player.playing, onToggle: onScreen('board') });
  Board.setLevel(null);
  Lesson.mount($('#robotBox'), {
    send: (m) => send(m), isSpeaking: () => player.playing, onToggle: onScreen('lesson'),
    ttsOn: () => $('#tts').checked, answer: (text, i) => answer(text, i),
    loadImage: async (url) => URL.createObjectURL(await api(url)),  // illustrations need the bearer token
  });
  /* the Hands-free and Barge-in switches are remembered on this computer */
  ['handsFree', 'bargeIn'].forEach((id) => {
    try { const v = localStorage.getItem('mabcat-' + id); if (v != null) $('#' + id).checked = v === '1'; } catch (e) { /* private mode */ }
  });
  $('#handsFree').onchange = () => {
    try { localStorage.setItem('mabcat-handsFree', $('#handsFree').checked ? '1' : '0'); } catch (e) { /* private mode */ }
    if ($('#handsFree').checked && sessionId && !mic) startMic(); else if (!$('#handsFree').checked && mic) stopMic();
  };
  $('#bargeIn').onchange = () => { try { localStorage.setItem('mabcat-bargeIn', $('#bargeIn').checked ? '1' : '0'); } catch (e) { /* private mode */ } };
  player.onstate = (playing) => {
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: playing ? 'playback_started' : 'playback_finished' }));
    if (!playing && Robot.state === 'speaking') Robot.set('listening');
  };

  /* ---------- log ---------- */
  function log(dir, msg) {
    const line = `${new Date().toLocaleTimeString()} ${dir} ${typeof msg === 'string' ? msg : JSON.stringify(msg)}`;
    logLines.push(line);
    if (dir === '·bin' && !$('#showBin').checked) return;
    const d = document.createElement('div'); d.className = { '→': 'out', '←': 'in', '!': 'err', '·bin': 'bin' }[dir] || '';
    d.textContent = line; $('#log').appendChild(d); $('#log').scrollTop = 1e9;
  }
  $('#dlLog').onclick = () => MC.download('mabcat-log.txt', logLines.join('\n'), 'text/plain');
  $('#clrLog').onclick = () => { $('#log').innerHTML = ''; logLines = []; };

  function send(msg) { if (!ws || ws.readyState !== 1) return MC.toast('Not connected'); ws.send(JSON.stringify(msg)); log('→', msg); }

  /* ---------- chat ---------- */
  function bubble(cls, html, meta = '') {
    $('#chatWelcome')?.remove();
    const d = document.createElement('div'); d.className = 'msg ' + cls; d.innerHTML = html + (meta ? `<div class="meta">${meta}</div>` : '');
    if (cls.startsWith('teacher')) {  // Mab Cat speaks: avatar + bubble
      const row = document.createElement('div'); row.className = 'msg-row teacher';
      row.innerHTML = MabCatArt.avatar(); row.appendChild(d); $('#chat').appendChild(row); lastTeacher = d;
    } else $('#chat').appendChild(d);
    $('#chat').scrollTop = 1e9; return d;
  }
  $('#chat').innerHTML = `<div id="chatWelcome" class="chat-welcome">${MabCatArt.robot()}
    <h3>Hi! I'm Mab Cat 👋</h3><p>Connect a session, then ask me anything or start a lesson — I'll teach from your curriculum.</p></div>`;
  /* which voice speaks each sentence (tts_sentence): shown under the teacher's bubble */
  const ENGINE = { kokoro: 'Kokoro', parler: 'Indic Parler-TTS', espeak: 'eSpeak (robotic)', gtts: 'Google TTS' };
  function voiceChip(m) {
    if (!lastTeacher) return;
    const tag = `🔊 ${ENGINE[m.engine] || m.engine}${m.voice ? ' · ' + m.voice : ''}${m.approximate ? ' (approximate)' : ''}`;
    let meta = lastTeacher.querySelector('.meta');
    if (!meta) { meta = document.createElement('div'); meta.className = 'meta'; lastTeacher.appendChild(meta); }
    if (![...meta.children].some((c) => c.textContent === tag)) meta.insertAdjacentHTML('beforeend', `<span>${esc(tag)}</span>`);
  }

  /* ---------- languages: names and voices come from the server (GET /api/v1/tts/languages) ---------- */
  const MIXED = { ml: 'Malayalam + English', hi: 'Hindi + English' };
  const SAMPLE = {
    en: 'Hello! I am Mab Cat. Shall we learn something new today?',
    hi: 'नमस्ते! मैं मैब कैट हूँ। चलो, आज कुछ नया सीखते हैं!',
    ml: 'നമസ്കാരം! ഞാൻ മാബ് ക്യാറ്റ് ആണ്. നമുക്ക് ഇന്ന് പുതിയ ഒരു കാര്യം പഠിക്കാം!',
    ta: 'வணக்கம்! நான் மேப் கேட். வா, இன்று புதிதாக ஒன்று கற்றுக்கொள்வோம்!',
    kn: 'ನಮಸ್ಕಾರ! ನಾನು ಮ್ಯಾಬ್ ಕ್ಯಾಟ್. ಬಾ, ಇವತ್ತು ಹೊಸದೊಂದು ಕಲಿಯೋಣ!',
  };
  const baseLang = () => ($('#lang').value === 'auto' ? null : $('#lang').value.split('-')[0]);
  async function loadLanguages() {
    let list; try { list = (await api('/api/v1/tts/languages')).languages; } catch (e) { return; }  // keep the built-in list
    const keep = $('#lang').value;
    langInfo = Object.fromEntries(list.map((l) => [l.code, l]));
    $('#lang').innerHTML = '<option value="auto">Auto</option>' + list.map((l) => {
      const label = l.native === l.name ? l.name : `${l.native} — ${l.name}`;
      return `<option value="${esc(l.code)}">${esc(label)}</option>` + (MIXED[l.code] ? `<option value="${esc(l.code)}-en">${esc(MIXED[l.code])}</option>` : '');
    }).join('');
    if ([...$('#lang').options].some((o) => o.value === keep)) $('#lang').value = keep;
    showVoice();
  }
  function showVoice() {
    const l = langInfo[baseLang() || 'en'];
    if (!l) { $('#voiceInfo').textContent = ''; return; }
    $('#voiceInfo').textContent = !l.speaks_with ? '⚠ no voice running for this language'
      : `🔊 ${ENGINE[l.speaks_with] || l.speaks_with}${l.voice ? ' · ' + l.voice : ''}${l.approximate ? ' — approximate; start Indic Parler-TTS for a natural voice' : ''}`;
  }
  $('#lang').onchange = showVoice;
  $('#voiceBtn').onclick = () => { const lang = baseLang() || 'en'; send({ type: 'tts_request', text: SAMPLE[lang] || SAMPLE.en, language: lang }); };
  const srcChips = (s) => (s || []).map((x) => `<span class="src">📄 ${esc(x.filename || 'source')} p.${esc(x.page)}</span>`).join('');

  /* ---------- sign-in & setup ---------- */
  async function afterLogin() {
    $('#loginCard').classList.add('hidden'); $('#setupCard').classList.remove('hidden');
    const [devices, students] = await Promise.all([api('/api/v1/devices'), api('/api/v1/students')]);
    $('#device').innerHTML = devices.map((d) => `<option value="${esc(d.id)}">${esc(d.id)} — ${esc(d.name)}</option>`).join('') || '<option value="">(register one under Robot devices)</option>';
    $('#student').innerHTML = students.map((s) => `<option value="${esc(s.id)}">${esc(s.display_name)} (grade ${esc(s.grade || '?')})${s.consent_learning ? '' : ' — no consent'}</option>`).join('');
    const linked = devices[0] && devices[0].student_id; if (linked) $('#student').value = linked;
    loadLessons(); loadLanguages();
  }
  $('#loginBtn').onclick = async () => { try { await MC.login($('#email').value, $('#pw').value); afterLogin(); } catch (e) { MC.toast(e.message); } };
  $('#pw').onkeydown = (e) => { if (e.key === 'Enter') $('#loginBtn').click(); };
  $('#logoutBtn').onclick = () => { MC.logout(); location.reload(); };
  if (document.documentElement.classList.contains('embedded')) {  // inside the Mabix app: signed in with the app's login
    $('#loginCard h2').textContent = 'Your sign-in for Mab Cat has expired — reload this page (or sign in below)';
  }
  if (MC.token()) afterLogin().catch(() => { MC.store.set('mabcat-token', null); $('#loginCard').classList.remove('hidden'); $('#setupCard').classList.add('hidden'); });

  /* ---------- lesson library: the curricula assigned to this student, every lesson in order ----------
     Mab Cat teaches only these (the server checks again when a lesson starts). Teach one lesson, or
     "Teach all" from the next unfinished one: she goes on to the following lesson by herself. */
  let library = [];
  const canAssign = () => ['admin', 'teacher', 'parent'].includes((MC.user() || {}).role);
  async function loadLessons() {
    const sid = $('#student').value; if (!sid) return;
    try { library = await api(`/api/v1/students/${encodeURIComponent(sid)}/library`); } catch (e) { library = []; MC.toast(e.message); }
    renderLibrary();
    renderToday(await api(`/api/v1/students/${encodeURIComponent(sid)}/today`).catch(() => null));
    $('#assignBtn').classList.toggle('hidden', !canAssign());
  }
  const ICONS = { MASTERED: ['🌟', 'mastered'], UNDERSTOOD: ['✅', 'understood'], PRACTICING: ['🟡', 'practising'],
    NEEDS_HELP: ['🆘', 'needs help'], IN_PROGRESS: ['🔵', 'started'], NOT_STARTED: ['⚪', 'not started'] };
  const STATUS = (l) => ICONS[l.status] || (l.done ? ['✅', 'finished'] : l.started ? ['🟡', 'started'] : ['⚪', 'not started']);
  /* ---------- accessibility (set on the Students page): captions, text size, contrast, font, "your turn" cue */
  let access = {};
  function applyAccess(a) {
    access = a || {};
    const b = document.body.classList;
    b.toggle('a11y-large', access.text_size === 'large'); b.toggle('a11y-xl', access.text_size === 'xl');
    b.toggle('a11y-contrast', !!access.high_contrast); b.toggle('a11y-dyslexia', !!access.dyslexia_font);
    let cap = document.getElementById('a11yCaption');
    if (access.captions && !cap) {
      cap = document.createElement('div'); cap.id = 'a11yCaption'; cap.className = 'a11y-caption'; cap.setAttribute('aria-live', 'polite');
      document.body.appendChild(cap);
    }
    if (cap) cap.classList.toggle('hidden', !access.captions);
  }
  function caption(text, yourTurn) {
    const cap = document.getElementById('a11yCaption');
    if (access.captions && cap) { cap.textContent = text || ''; }
    if (access.visual_cues && yourTurn) {
      const c = cap || document.body;
      c.classList.remove('a11y-turn'); void c.offsetWidth; c.classList.add('a11y-turn');
    }
  }
  function renderToday(t) {  // "what will we learn today": the next lesson, what to practise first, the road
    let box = document.getElementById('today');
    if (!box) { box = document.createElement('div'); box.id = 'today'; box.className = 'lib-cur'; $('#library').before(box); }
    if (!t) { box.innerHTML = ''; return; }
    const road = t.road.map((c) => `<div class="faint" style="margin-top:4px">${esc(c.title)}: ${c.lessons.map((l) => `<span title="${esc(l.title)} — ${esc(l.label)}">${(ICONS[l.status] || ['⚪'])[0]}</span>`).join('')} ${c.done}/${c.total}</div>`).join('');
    box.innerHTML = `<div class="lib-head"><b>📅 Today</b></div><div>${esc(t.say)}</div>
      ${t.lesson ? `<div class="faint">${esc(t.lesson.summary || '')}${t.lesson.key_terms.length ? ' · words: ' + t.lesson.key_terms.map(esc).join(', ') : ''}</div>
        ${t.lesson.videos.map((v) => v.media_url ? `<video controls preload="none" src="${esc(v.media_url)}" style="width:100%;margin-top:6px;border-radius:8px"></video>` : '').join('')}
        <button class="sm" data-today="${esc((t.practise_first[0] || t.lesson).node_id)}" style="margin-top:6px">▶ Start</button>` : ''}${road}`;
    const b = box.querySelector('[data-today]'); if (b) b.onclick = () => teachLesson(b.dataset.today, false);
  }
  function renderLibrary() {
    if (!library.length) {
      $('#library').innerHTML = `<div class="lib-empty">No curriculum is assigned to this student yet.${canAssign() ? '<br>Use <b>＋ Assign</b> to give one.' : ' Ask a teacher to assign one.'}</div>`;
      return;
    }
    $('#library').innerHTML = library.map((c, ci) => {
      const pct = c.lessons ? Math.round(100 * c.done / c.lessons) : 0;
      const ready = c.status === 'ready';
      const chapters = (c.chapters || []).map((ch) => `<details ${ch.lessons.some((l) => c.next && l.node_id === c.next.node_id) || c.chapters.length === 1 ? 'open' : ''}>
        <summary>${esc(ch.title)} · ${ch.lessons.filter((l) => l.done).length}/${ch.lessons.length}</summary>
        ${ch.lessons.map((l) => {
          const [icon, tip] = STATUS(l);
          return `<div class="lib-lesson${c.next && l.node_id === c.next.node_id ? ' next' : ''}"><span class="st" title="${tip}">${icon}</span>
            <span class="t" title="${esc(l.title)}">${esc(l.title)}</span>${l.mastery != null ? `<span class="faint">${Math.round(l.mastery * 100)}%</span>` : ''}
            <button class="sm" data-teach="${esc(l.node_id)}">▶ Teach</button></div>`;
        }).join('')}</details>`).join('');
      return `<div class="lib-cur"><div class="lib-head"><b>${esc(c.title)}</b>
          ${canAssign() ? `<button class="sm" data-revoke="${ci}" title="Take this curriculum away from the student (progress is kept)">✕</button>` : ''}</div>
        <div class="row" style="margin-top:4px"><span class="pill">${esc(c.subject || 'lesson')}${c.grade ? ' · grade ' + esc(c.grade) : ''}</span>
          ${c.language ? `<span class="pill info">${esc(c.language)}</span>` : ''}${ready ? '' : `<span class="pill warn">${esc(c.status)}</span>`}
          ${c.expires_at ? `<span class="pill warn" title="Mab Cat stops teaching it after this day">until ${esc(new Date(c.expires_at).toLocaleDateString())}</span>` : ''}</div>
        <div class="lib-bar"><i style="width:${pct}%"></i></div>
        <div class="row"><span class="faint">${c.done} of ${c.lessons} lessons finished</span><span class="spacer"></span>
          ${c.next ? `<button class="sm primary" data-course="${esc(c.next.node_id)}" title="Teach every lesson in order, starting with ${esc(c.next.title)}">▶ Teach all</button>` : (c.lessons ? '<span class="pill good">all done 🎉</span>' : '')}</div>
        ${chapters}</div>`;
    }).join('');
    $('#library').querySelectorAll('[data-teach]').forEach((b) => { b.onclick = () => teachLesson(b.dataset.teach, false); });
    $('#library').querySelectorAll('[data-course]').forEach((b) => { b.onclick = () => teachLesson(b.dataset.course, true); });
    $('#library').querySelectorAll('[data-revoke]').forEach((b) => { b.onclick = () => revoke(library[+b.dataset.revoke]); });
    const n = library.find((c) => c.next);
    $('#nextLesson').textContent = n ? `Recommended next: ${n.next.title}` : '';
  }
  async function teachLesson(nodeId, course) {
    if ($('#teachOn').value === 'robot') {
      const dev = $('#device').value; if (!dev) return MC.toast('Pick the robot device first');
      try {
        const r = await api(`/api/v1/devices/${encodeURIComponent(dev)}/teach`, { body: { node_id: nodeId, course } });
        bubble('system', `🤖 The robot is teaching “${esc(r.title || 'the lesson')}”${r.board ? '' : ' — its firmware has no lesson board yet, so the lesson is spoken'}`);
      } catch (e) { MC.toast(e.message); }
      return;
    }
    if (!sessionId) return MC.toast('Press “Connect & start session” first');
    send({ type: 'start_lesson', node_id: nodeId, course: !!course });
  }
  async function revoke(c) {
    if (!c || !confirm(`Take “${c.title}” away from this student? Their progress is kept.`)) return;
    try { await api(`/api/v1/assignments?student_id=${encodeURIComponent($('#student').value)}&curriculum_id=${encodeURIComponent(c.curriculum_id)}`, { method: 'DELETE' }); }
    catch (e) { MC.toast(e.message); }
    loadLessons();
  }
  $('#assignBtn').onclick = async () => {
    const box = $('#assignBox');
    if (!box.classList.contains('hidden')) return box.classList.add('hidden');
    let all = []; try { all = await api('/api/v1/curricula'); } catch (e) { return MC.toast(e.message); }
    const have = new Set(library.map((c) => c.curriculum_id));
    const ready = all.filter((c) => c.status === 'ready' && !have.has(c.id));
    $('#assignPick').innerHTML = ready.map((c) => `<option value="${esc(c.id)}">${esc(c.title)}${c.grade ? ' · grade ' + esc(c.grade) : ''}</option>`).join('')
      || '<option value="">(no other ready curriculum — upload one in the portal)</option>';
    box.classList.remove('hidden');
  };
  $('#assignGo').onclick = async () => {
    const cid = $('#assignPick').value; if (!cid) return;
    const until = $('#assignUntil').value;  // the end of that day, local time
    const end = until ? `&expires_at=${encodeURIComponent(new Date(until + 'T23:59:59').toISOString())}` : '';
    try { await api(`/api/v1/assignments?student_id=${encodeURIComponent($('#student').value)}&curriculum_id=${encodeURIComponent(cid)}${end}`, { method: 'POST' }); }
    catch (e) { return MC.toast(e.message); }
    $('#assignBox').classList.add('hidden'); loadLessons();
  };
  $('#student').onchange = loadLessons;

  /* ---------- WebSocket ---------- */
  $('#connectBtn').onclick = () => {
    if (ws) ws.close();
    const device = $('#device').value; if (!device) return MC.toast('Register a device first');
    ws = new WebSocket(MC.wsUrl(`/ws/mabcat/${encodeURIComponent(device)}`)); ws.binaryType = 'arraybuffer';
    $('#conn').textContent = 'connecting…'; $('#conn').className = 'pill warn';
    ws.onopen = () => { ws.send(JSON.stringify({ type: 'auth', user_token: MC.token() })); log('→', { type: 'auth', user_token: '***' }); };
    ws.onclose = (e) => { $('#conn').textContent = `disconnected (${e.code})`; $('#conn').className = 'pill bad'; setEnabled(false); stopMic(); clearInterval(hb); };
    ws.onmessage = (e) => (typeof e.data === 'string' ? onJson(JSON.parse(e.data)) : onBinary(e.data));
  };
  let hb;
  function setEnabled(on) { ['#text', '#sendBtn', '#micBtn', '#endBtn', '#voiceBtn', '#boardBtn'].forEach((s) => { $(s).disabled = !on; }); }

  function onBinary(buf) {
    const f = MC.unpackFrame(buf); if (!f) return log('!', 'bad binary frame');
    bins++; if (bins % 10 === 1) log('·bin', `tts frame stream=${f.streamId} seq=${f.seq} ${f.pcm.byteLength}B`);
    if (f.kind === 2) {
      lastStream = f.streamId;
      if (f.streamId !== dropStream) player.push(f.pcm);  // frames still on the way after a barge-in are dropped
    }
  }

  function onJson(m) {
    log('←', m);
    switch (m.type) {
      case 'connected':
        $('#conn').textContent = 'connected'; $('#conn').className = 'pill good';
        send({ type: 'session_start', student_id: $('#student').value, language: $('#lang').value === 'auto' ? undefined : $('#lang').value.split('-')[0],
          tts: $('#tts').checked, tts_sample_rate: +$('#ttsRate').value, features: ['board', 'teach'] });
        hb = setInterval(() => send({ type: 'heartbeat' }), 25000); break;
      case 'session_started':
        sessionId = m.session_id; setEnabled(true); loadLanguages(); loadLessons();  // curricula assigned since the page opened
        if ($('#handsFree').checked && !mic) startMic();  // hands-free: listen without a tap
        bubble('system', `Session ${esc(m.session_id)} with ${esc(m.student)}${m.voice_pipeline ? ` · voice: ${esc(m.voice_pipeline)}` : ''}`);
        if (m.language) $('#convLang').textContent = `🌐 ${m.language}`;
        applyAccess(m.accessibility); break;
      case 'accessibility_changed': applyAccess(m.accessibility); bubble('system', '♿ Accessibility settings updated'); break;
      case 'teacher_response': { Lesson.talk(true); caption(m.text, m.waiting_for_student || !!m.support);
        const meta = `<span>${esc(m.engine)}</span>${m.mode === 'curiosity' ? '<span>curiosity mode</span>' : m.in_curriculum === false ? '<span>not in curriculum</span>' : ''}${m.support ? `<span>${esc(m.support)}</span>` : ''}${srcChips(m.sources)}`;
        bubble('teacher', esc(m.text), meta); break; }
      case 'quiz_question': showQuiz(m); caption(m.text, true);
        if ($('#whereStep')) $('#whereStep').textContent = m.part ? ` · ${{ practice: 'Practice problem', assessment: 'Assessment', teacher: 'Teacher\'s question' }[m.part] || 'Question'} ${m.question_index} of ${m.total}` : ` · Question ${m.question_index} of ${m.total}`;
        break;
      case 'quiz_help': Lesson.help(m); break;
      case 'answer_evaluation': Lesson.evaluated(m); bubble('system', `${m.correct ? '✅ correct' : '❌ not yet'} · score ${m.score} · ${esc(m.evaluator)} · attempt ${m.attempt}`); break;
      case 'lesson_update':
        $('#lessonPill').textContent = m.step === 'completed' ? `completed ${m.score}` : `lesson: ${m.title || ''}`;
        $('#lessonPill').className = 'pill ' + (m.step === 'completed' ? 'good' : 'brand');
        if (m.where) {  // the curriculum, chapter and topic being taught, and its objective
          const w = m.where;
          $('#whereBox').innerHTML = `${[w.curriculum && w.curriculum.title, w.chapter && w.chapter.title, w.topic.title].filter(Boolean).map(esc).join(' › ')}<span id="whereStep"></span>${w.objective ? `<br>Objective: ${esc(w.objective)}` : ''}`;
          $('#whereBox').classList.remove('hidden');
        }
        if (m.step === 'completed') $('#whereBox').classList.add('hidden');
        if (m.step === 'completed') { $('#quizBox').classList.add('hidden'); currentQuiz = null; loadLessons(); }
        if (m.plan_generator) bubble('system', `Lesson plan: ${esc(m.plan_generator)} · ${m.questions} questions`); break;
      case 'teach_show': Lesson.show(m); break;
      case 'teach_mark': Lesson.mark(m); break;
      case 'teach_close': Lesson.close(); $('#quizBox').classList.add('hidden'); currentQuiz = null; $('#whereBox').classList.add('hidden');
        $('#lessonPill').textContent = 'free chat'; $('#lessonPill').className = 'pill'; break;
      case 'curriculum_changed': loadLessons(); bubble('system', `📚 Lessons ${m.action === 'revoked' ? 'removed' : 'added'} — the library is up to date`); break;
      case 'board_show': Board.open(m); break;
      case 'board_result': Board.result(m); if (m.read != null && m.confidence != null && m.status !== 'unavailable') bubble('student', `✍️ ${esc(m.read)}`, `<span>handwriting ${Math.round((m.confidence || 0) * 100)}%</span>`); break;
      case 'board_hint': Board.hint(m); break;
      case 'board_rough': Board.rough(m); break;
      case 'board_close': Board.close(m); break;
      case 'robot_expression': Board.setExpression(m.expression); Lesson.setExpression(m.expression); Robot.set(m.expression, m.ear_left, m.ear_right); $('#earL').value = m.ear_left ?? $('#earL').value; $('#earR').value = m.ear_right ?? $('#earR').value; break;
      case 'tts_audio_start': dropStream = null; player.start(m.sample_rate); Lesson.speech('start'); break;
      case 'tts_audio_end': if (m.interrupted) player.stop(); break;
      case 'tts_sentence': voiceChip(m);
        if (m.latency) $('#partial').textContent = `⏱ first sound ${m.latency.first_audio_ms ?? '?'} ms after the reply` +
          (m.latency.since_speech_end_ms != null ? ` · ${m.latency.since_speech_end_ms} ms after you stopped talking` : '');
        break;
      case 'language_changed':
        bubble('system', `🌐 Now talking in ${esc(m.native)} (${esc(m.name)})${m.explicit ? '' : ' — you kept speaking it'}`);
        if ([...$('#lang').options].some((o) => o.value === m.language)) { $('#lang').value = m.language; showVoice(); }
        $('#convLang').textContent = `🌐 ${m.native}`;
        break;
      case 'lesson_paused': Lesson.held({ reason: 'paused' }); bubble('system', '⏸ Lesson paused — say "continue"'); break;
      case 'lesson_resumed': bubble('system', '▶ Lesson continues'); break;
      case 'teach_held': Lesson.held(m); break;
      case 'interrupt_ack': if (m.reason === 'voice') bubble('system', `✋ interrupted (${m.unsaid_sentences} sentence(s) not said yet)`); break;
      case 'speech_resumed': bubble('system', '↩ That was only a noise — Mab Cat goes on where she stopped'); break;
      case 'standby': bubble('system', m.on ? '😴 Resting — say "Hey Mab Cat"' : '👋 Awake'); break;
      case 'vision_state': visionPill(m); break;
      case 'standby_ignored': break;  // resting: what was heard is not shown or kept
      case 'wake': bubble('system', '👋 "Hey Mab Cat" — awake'); break;
      case 'tts_error': bubble('system', `⚠ voice: ${esc(m.message || m.code || 'speech failed')}`); break;
      case 'stop_speaking': dropStream = lastStream; player.stop(); bubble('system', '✋ interrupted — Mab Cat stopped talking'); break;
      case 'student_transcript': Lesson.talk(); bubble('student', esc(m.text), `<span>🎤 ${esc(m.provider)}</span><span>${esc(m.language)}</span>`); break;
      case 'partial_transcript': $('#partial').textContent = `… ${m.text}`; break;
      case 'final_transcript': $('#partial').textContent = `final (${m.provider}, ${m.language}, ${m.processing_ms} ms)`; break;
      case 'speech_detected': Robot.set('listening', 25, 25); break;
      case 'media_ready': $('#images').insertAdjacentHTML('afterbegin', `<p><img src="${esc(m.url)}?t=${Date.now()}" alt="Generated illustration"></p>`); authImgs(); break;
      case 'usage_limit_reached': bubble('system', '⏰ Daily learning time reached'); break;
      case 'session_ended': bubble('system', `Session ended · ${m.summary.correct}/${m.summary.answers} correct · ${m.summary.learning_minutes} min`); sessionId = null; stopMic(); setEnabled(false); Board.close(); Lesson.close(); break;
      case 'error': case 'transcription_error': bubble('system', `⚠ ${esc(m.code)}: ${esc(m.message)}`); break;
      default: break;
    }
  }

  async function authImgs() {  // images need the bearer token, so fetch them as blobs
    for (const img of document.querySelectorAll('#images img[src^="/api/"]')) {
      try { const b = await api(img.getAttribute('src').split('?')[0]); img.src = URL.createObjectURL(b); } catch (e) { /* not ready */ }
    }
  }

  function showQuiz(q) {
    currentQuiz = q;
    bubble('teacher quiz', `<b>Question ${q.question_index}/${q.total}</b><br>${esc(q.text)}`);
    const box = $('#quizBox'); box.classList.remove('hidden');
    if (Lesson.ask(q)) { box.innerHTML = '<span class="faint">The question is on Mab Cat\'s board — tap an answer there, say it, or type it.</span>'; return; }
    box.innerHTML = q.options ? `<div class="row">${q.options.map((o, i) => `<button class="sm" data-opt="${i}">${esc(o)}</button>`).join('')}</div>`
      : '<span class="faint">Answer by typing or with 🎤 — answers are evaluated, not just accepted.</span>';
    box.querySelectorAll('[data-opt]').forEach((b) => { b.onclick = () => answer(q.options[+b.dataset.opt], +b.dataset.opt); });
  }
  function answer(text, optionIndex) {
    player.stop(); bubble('student', esc(text));
    const msg = { type: 'student_answer', text, input: optionIndex != null ? 'touch' : 'text' };
    if (optionIndex != null) { msg.option_index = optionIndex; msg.options = currentQuiz.options; }
    send(msg);
  }

  $('#sendBtn').onclick = () => {
    const t = $('#text').value.trim(); if (!t) return; $('#text').value = '';
    if (player.playing) { player.stop(); send({ type: 'interrupt' }); }
    if (currentQuiz) answer(t); else { Lesson.talk(); bubble('student', esc(t)); send({ type: 'student_message', text: t, session_id: sessionId, language: baseLang() || undefined }); }
  };
  $('#text').onkeydown = (e) => { if (e.key === 'Enter') $('#sendBtn').click(); };
  $('#endBtn').onclick = () => send({ type: 'session_end' });
  $('#boardBtn').onclick = () => send({ type: 'board_start', activity: 'math' });

  /* ---------- barge-in: talk over Mab Cat and she stops to listen ----------
     Her voice from the speakers reaches the microphone too. While she speaks (and a moment after), the mic
     audio goes to the server only when it is clearly louder than her echo for ~0.3 s: then she stops and the
     held audio (the start of the child's words) is sent. echoK learns how loud her echo is at the mic for
     her output level, so this works with or without the browser's echo cancellation; headphones are best.
     Otherwise the server gets silence while she speaks, so she never hears herself. */
  const BARGE = { min: 0.035, ratio: 2.5, chunks: 3, tailMs: 350, hold: 8 };
  let echoK = 1, loud = 0, held = [], outHist = [0, 0], echoUntil = 0, micRms = 0, dropStream = null, lastStream = null;
  function micChunk(pcm) {
    if (!ws || ws.readyState !== 1) return;
    const sendPcm = (b) => ws.send(MC.packFrame(1, 1, micSeq++, b));
    const now = performance.now();
    if (player.playing) echoUntil = now + BARGE.tailMs;
    if (now >= echoUntil) { held = []; loud = 0; sendPcm(pcm); return; }
    outHist.push(player.level()); outHist.shift();
    const out = Math.max(...outHist), threshold = Math.max(BARGE.min, BARGE.ratio * echoK * out);
    held.push(pcm); if (held.length > BARGE.hold) held.shift();
    if ($('#bargeIn').checked && micRms > threshold) loud++;
    else {
      loud = 0;
      if (out > 0.01) echoK = Math.min(2, Math.max(0.02, 0.8 * echoK + 0.2 * (micRms / out)));
    }
    if (loud >= BARGE.chunks) {  // the child is talking over Mab Cat
      loud = 0; echoUntil = 0; dropStream = lastStream; player.stop(); send({ type: 'interrupt' });
      bubble('system', '✋ You talked — Mab Cat stopped to listen');
      held.forEach(sendPcm); held = []; return;
    }
    sendPcm(new ArrayBuffer(pcm.byteLength));  // only her own voice: silence keeps the stream's timing
  }

  /* ---------- microphone over the teaching socket ---------- */
  let micStarting = false;
  async function startMic() {
    if (mic || micStarting) return;  // hands-free and the button may both ask
    micStarting = true;
    try {
      mic = await MC.startMic(micChunk, (rms) => {
        micRms = rms; $('#level').style.width = Math.min(100, rms * 400) + '%'; Board.setLevel(rms); Lesson.setLevel(rms);
      });
    } catch (e) {
      micStarting = false;
      $('#micState').textContent = 'mic blocked';
      bubble('system', `⚠ Microphone unavailable: ${esc(e.message)}`); return MC.toast('Microphone unavailable');
    }
    micStarting = false; micSeq = 0;
    send({ type: 'audio_start', student_id: $('#student').value, sample_rate: mic.sampleRate, channels: 1, audio_format: 'pcm_s16le',
      language: $('#lang').value, stream_id: 1 });
    $('#micBtn').textContent = '⏹ Stop'; $('#micBtn').classList.add('rec');
    $('#micState').textContent = `listening${$('#handsFree').checked ? ' (hands-free)' : ''} @ ${mic.sampleRate} Hz`;
    Robot.set('listening', 25, 25);
  }
  function stopMic() {
    if (!mic) return; mic.stop(); mic = null;
    if (ws && ws.readyState === 1) send({ type: 'audio_stop' });
    $('#micBtn').textContent = '🎤 Talk'; $('#micBtn').classList.remove('rec'); $('#micState').textContent = 'mic off'; $('#level').style.width = '0';
    Board.setLevel(null); Lesson.setLevel(null); held = []; loud = 0;
  }
  $('#micBtn').onclick = () => (mic ? stopMic() : startMic());

  /* ---------- robot commands ---------- */
  ['neutral', 'happy', 'excited', 'thinking', 'listening', 'speaking', 'sleeping', 'concerned', 'surprised'].forEach((x) => {
    const b = document.createElement('button'); b.className = 'sm'; b.textContent = x;
    b.onclick = () => { Robot.set(x); if (ws && ws.readyState === 1) send({ type: 'robot_expression', expression: x, ear_left: +$('#earL').value, ear_right: +$('#earR').value }); };
    $('#exprBtns').appendChild(b);
  });
  $('#sendEars').onclick = () => { Robot.set(Robot.state, +$('#earL').value, +$('#earR').value); send({ type: 'robot_expression', expression: Robot.state, ear_left: +$('#earL').value, ear_right: +$('#earR').value }); };
  ['#earL', '#earR'].forEach((s) => { $(s).oninput = () => Robot.set(Robot.state, +$('#earL').value, +$('#earR').value); });
})();

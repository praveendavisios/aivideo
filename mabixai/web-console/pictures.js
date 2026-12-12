/* Mab Cat's whiteboard pictures as SVG (the same shape lists the robot draws with LVGL).
   Shapes are in a 100 x 100 box: circle, ellipse, rect, poly, line, arc (see backend/teaching/pictures.py).
   Pictures.svg(pic, {animate, paper}) returns an <svg> string; with animate every outline is drawn
   like a pen stroke and the fill fades in after it, one shape after another (or at its "at", ms, when
   the picture gives one: maths scenes pause between the stages of working a problem out). */
const Pictures = (() => {
  const num = (v) => Math.round(v * 10) / 10;
  const attr = (o) => Object.entries(o).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => `${k}="${v}"`).join(' ');
  function arcPath(s) {
    let a0 = s.a0, a1 = s.a1; if (a1 <= a0) a1 += 360;
    const p = (a) => [num(s.x + s.r * Math.cos(a * Math.PI / 180)), num(s.y + s.r * Math.sin(a * Math.PI / 180))];
    const [x0, y0] = p(a0), [x1, y1] = p(a1);
    if (a1 - a0 >= 359.9) return `M${x0} ${y0} A${s.r} ${s.r} 0 1 1 ${num(2 * s.x - x0)} ${num(2 * s.y - y0)} A${s.r} ${s.r} 0 1 1 ${x0} ${y0}`;
    return `M${x0} ${y0} A${s.r} ${s.r} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${x1} ${y1}`;
  }
  const pts = (a) => { const o = []; for (let i = 0; i + 1 < a.length; i += 2) o.push(`${a[i]},${a[i + 1]}`); return o.join(' '); };
  function one(s, i, opts) {
    const fill = s.fill === 'bg' ? opts.paper : (s.fill || 'none');
    const stroke = s.line && s.lw ? s.line : undefined;
    const base = { fill, stroke, 'stroke-width': stroke ? s.lw : undefined, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
    if (opts.animate) {
      base.class = 'pic-s'; base.pathLength = '1';
      base.style = `--d:${(s.at != null ? s.at / 1000 : i * opts.step).toFixed(2)}s${stroke ? '' : ';--o:1'}`;
      if (!stroke && fill !== 'none') base.class += ' pic-fill';
    }
    switch (s.t) {
      case 'circle': return `<circle ${attr({ ...base, cx: s.x, cy: s.y, r: s.r })}/>`;
      case 'ellipse': return `<ellipse ${attr({ ...base, cx: s.x, cy: s.y, rx: s.rx, ry: s.ry })}/>`;
      case 'rect': return `<rect ${attr({ ...base, x: s.x, y: s.y, width: s.w, height: s.h, rx: s.r || undefined })}/>`;
      case 'poly': return `<polygon ${attr({ ...base, points: pts(s.pts) })}/>`;
      case 'line': return `<polyline ${attr({ ...base, fill: 'none', points: pts(s.pts) })}/>`;
      case 'arc': return `<path ${attr({ ...base, fill: 'none', d: arcPath(s) })}/>`;
      default: return '';
    }
  }
  const esc = (v) => String(v ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  /** Shapes with the same "g" are one part of a scene (pic.parts[g]): one <g> that moves (bob / sway /
      pulse) once the drawing is finished, and that a tap can poke. faint: the picture to copy in a
      "draw it" step, pale and without motion. */
  function svg(pic, opts = {}) {
    if (!pic || !pic.shapes) return '';
    const o = { animate: true, paper: '#fbfaf5', step: Math.min(0.18, 2.6 / Math.max(1, pic.shapes.length)), ...opts };
    if (o.faint) o.animate = false;
    const last = Math.max(0, ...pic.shapes.map((s, i) => (s.at != null ? s.at / 1000 : i * o.step)));
    const drawn = o.animate ? (last + 0.7).toFixed(2) : 0;
    let out = '', open = null;
    pic.shapes.forEach((s, i) => {
      const g = s.g ?? null;
      if (g !== open) {
        if (open !== null) out += '</g>';
        if (g !== null && !o.faint) {
          const p = (pic.parts || [])[g] || {};
          out += `<g class="pic-part${p.anim ? ' a-' + esc(p.anim) : ''}" data-g="${g}" style="--m:${drawn}s;--k:${(g * 0.37).toFixed(2)}s">`;
        }
        open = o.faint ? null : g;
      }
      out += one(s, i, o);
    });
    if (open !== null) out += '</g>';
    if (o.faint) out = `<g opacity=".22">${out}</g>`;
    return `<svg class="pic" viewBox="-4 -4 108 108" role="img" aria-label="${esc(pic.name)}">${out}</svg>`;
  }
  return { svg };
})();

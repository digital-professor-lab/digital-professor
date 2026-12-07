/**
 * Original Canvas 2D introduction. No remote assets, storage, or service access.
 *
 * initParticleIntro(overlay, {
 *   text = 'Learn differently.',
 *   color = '#2563eb', maxDpr = 1.5,
 *   onReady({canvas, text, reducedMotion, particleCount}),
 *   onCycleStart({cycle}), onUnavailable(error)
 * }) => { replay(), pause(), resume(), destroy(), getState(), canvas }
 *
 * The host owns overlay visibility, accessible text, buttons, focus, and dismissal.
 * Call destroy() when dismissing the overlay. It stops work and releases geometry
 * while preserving the last canvas frame for the host's exit fade.
 */
export function initParticleIntro(overlay, options = {}) {
  let disposed = false;
  let failed = false;
  let manuallyPaused = false;
  let intersecting = true;
  let frame = 0;
  let resizeFrame = 0;
  let lastStamp = null;
  let elapsed = 0;
  let lastCycle = -1;
  let width = 0;
  let height = 0;
  let dpr = 1;
  let ready = false;
  let reducedMotion = false;
  let media;
  let intersectionObserver;
  let resizeObserver;
  let points;
  let textLayout;
  let ambient = [];
  let canvas;
  let context;
  let textGradient;

  const text = typeof options.text === 'string' && options.text.trim()
    ? options.text.trim().slice(0, 128) : 'Learn differently.';
  const color = /^#[\da-f]{6}$/i.test(options.color || '') ? options.color : '#2563eb';
  const longCopy = text.length > 40;
  const holdUntil = longCopy ? 10 : 8;
  const duration = holdUntil + 3.6;
  const traverse = 3.05;
  const buckets = Array.from({length:10}, () => []);
  const cleanup = [];
  const clamp = (value, low = 0, high = 1) => Math.max(low, Math.min(high, value));
  const mix = (a, b, t) => a + (b - a) * t;
  const smooth = t => t * t * (3 - 2 * t);

  function callback(name, value) {
    try { options[name]?.(value); } catch { /* Host callbacks must not strand the introduction. */ }
  }

  function stopFrame() {
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    lastStamp = null;
  }

  function destroy() {
    if (disposed) return;
    disposed = true;
    stopFrame();
    if (resizeFrame) cancelAnimationFrame(resizeFrame);
    resizeFrame = 0;
    for (const remove of cleanup) remove();
    intersectionObserver?.disconnect();
    resizeObserver?.disconnect();
    points = null;
    textGradient = null;
    ambient = [];
    for (const bucket of buckets) bucket.length = 0;
  }

  function unavailable(error) {
    if (failed || disposed) return;
    failed = true;
    destroy();
    callback('onUnavailable', error instanceof Error ? error : new Error('The animation is unavailable.'));
  }

  const controller = {
    replay() {
      if (disposed) return;
      elapsed = 0;
      lastCycle = -1;
      manuallyPaused = false;
      lastStamp = null;
      render(reducedMotion ? 6 : 0, reducedMotion);
      start();
    },
    pause() { manuallyPaused = true; stopFrame(); },
    resume() { manuallyPaused = false; start(); },
    destroy,
    getState:() => ({destroyed:disposed, failed, reducedMotion, paused:manuallyPaused || !intersecting ||
      (typeof document !== 'undefined' && document.hidden), particleCount:points?.count || 0, text,
      layout:textLayout ? {...textLayout, lines:[...textLayout.lines]} : null}),
    get canvas() { return canvas; },
  };

  function randomFactory(seed) {
    let state = seed >>> 0;
    return () => {
      state += 0x6d2b79f5;
      let value = state;
      value = Math.imul(value ^ value >>> 15, value | 1);
      value ^= value + Math.imul(value ^ value >>> 7, value | 61);
      return ((value ^ value >>> 14) >>> 0) / 4294967296;
    };
  }

  function emitterAt(time, upper) {
    // Mirrored curves cross at the center; a short stagger keeps the drones apart.
    // Sampling particle births and drawing the drones use this same trajectory.
    const progress = clamp((time - (upper ? 0 : .18)) / traverse);
    const eased = progress * .88 + smooth(progress) * .12;
    return {
      x:mix(-70, width + 70, eased),
      y:height * mix(upper ? .205 : .685, upper ? .685 : .205, smooth(progress)),
    };
  }

  function sampleTargets(random) {
    const small = width < 760;
    const mask = document.createElement('canvas');
    const maskContext = mask.getContext('2d', {willReadFrequently:true});
    if (!maskContext) throw new Error('Canvas text sampling is unavailable.');
    const family = options.fontFamily || 'Arial, Helvetica, sans-serif';
    const availableWidth = width * (small ? .84 : .86);
    const top = Math.min(108, Math.max(84, height * .15));
    const bottom = Math.max(top + 48, height * .655);
    const availableHeight = bottom - top;
    const desktop = width >= 1100;
    const tablet = width >= 600 && !desktop;
    const preferredLines = desktop ? 3 : tablet ? 4 : 5;
    const columnUnits = desktop ? 13.4 : tablet ? 11.2 : 8.8;
    let fontSize = longCopy
      ? Math.min(width * (desktop ? .062 : tablet ? .08 : .105), desktop ? 110 : tablet ? 88 : 48,
        availableHeight / (preferredLines * 1.13))
      : small ? Math.min(width * .245, height * .16, 108) : Math.min(height * .24, 206);
    const setFont = () => { maskContext.font = `800 ${fontSize}px ${family}`; };
    const words = text.split(/\s+/);
    const wrap = limit => {
      const rows = [];
      let row = '';
      for (const word of words) {
        const candidate = row ? row + ' ' + word : word;
        if (row && maskContext.measureText(candidate).width > limit) { rows.push(row); row = word; }
        else row = candidate;
      }
      if (row) rows.push(row);
      return rows;
    };
    let lines;
    let metrics;
    let ascent;
    let descent;
    let lineHeight;
    for (let attempt = 0; attempt < 7; attempt++) {
      setFont();
      const columnWidth = longCopy ? Math.min(availableWidth, fontSize * columnUnits, 1500) : availableWidth;
      lines = longCopy || small ? wrap(columnWidth) : [text];
      metrics = lines.map(line => maskContext.measureText(line));
      ascent = Math.max(...metrics.map(value => value.actualBoundingBoxAscent || fontSize * .76));
      descent = Math.max(...metrics.map(value => value.actualBoundingBoxDescent || fontSize * .2));
      lineHeight = fontSize * (longCopy ? 1.13 : 1.08);
      const blockHeight = ascent + descent + (lines.length - 1) * lineHeight;
      const lineWidth = Math.max(...metrics.map(value => value.width));
      const fit = Math.min(1, availableWidth / lineWidth, availableHeight / (blockHeight + 24));
      if (fit >= .995) break;
      fontSize *= fit * .985;
    }
    const maskWidth = Math.ceil(Math.max(...metrics.map(value => value.width)) + 24);
    const maskHeight = Math.ceil(ascent + descent + (lines.length - 1) * lineHeight + 24);
    const centerY = clamp(height * .435, top + maskHeight / 2, bottom - maskHeight / 2);
    textLayout = {lines:[...lines], fontSize, centerY, width:maskWidth, height:maskHeight};
    mask.width = maskWidth;
    mask.height = maskHeight;
    setFont();
    maskContext.textAlign = 'center';
    maskContext.textBaseline = 'alphabetic';
    maskContext.fillStyle = '#000';
    for (let line = 0; line < lines.length; line++) {
      maskContext.fillText(lines[line], maskWidth / 2, 12 + ascent + line * lineHeight);
    }
    const pixels = maskContext.getImageData(0, 0, maskWidth, maskHeight).data;
    const candidates = [];
    for (let y = 0; y < maskHeight; y++) for (let x = 0; x < maskWidth; x++) {
      if (pixels[(y * maskWidth + x) * 4 + 3] > 145) candidates.push(y * maskWidth + x);
    }
    if (!candidates.length) throw new Error('The animation text could not be prepared.');
    const desired = small ? Math.round(clamp(width * 14, 6000, 9000)) : Math.round(clamp(width * height * .017, 12000, 22000));
    const count = Math.min(desired, candidates.length);
    const targets = new Float32Array(count * 2);
    for (let index = 0; index < count; index++) {
      const selected = index + Math.floor(random() * (candidates.length - index));
      [candidates[index], candidates[selected]] = [candidates[selected], candidates[index]];
      const pixel = candidates[index];
      targets[index * 2] = width / 2 + pixel % maskWidth - maskWidth / 2 + (random() - .5) * .45;
      targets[index * 2 + 1] = centerY + Math.floor(pixel / maskWidth) - maskHeight / 2 + (random() - .5) * .45;
    }
    return {count, targets, textWidth:maskWidth, centerY};
  }

  function prepare() {
    const random = randomFactory(29483 + Math.round(width) * 17 + Math.round(height));
    const sampled = sampleTargets(random);
    context.setTransform(dpr, 0, 0, dpr, 0, 0);
    textGradient = context.createLinearGradient((width - sampled.textWidth) / 2,
      textLayout.centerY - textLayout.height / 2, (width + sampled.textWidth) / 2,
      textLayout.centerY + textLayout.height / 2);
    textGradient.addColorStop(0, '#1742b8');
    textGradient.addColorStop(.5, color);
    textGradient.addColorStop(1, '#327ff1');
    const names = ['tx', 'ty', 'ox', 'oy', 'c1x', 'c1y', 'c2x', 'c2y', 'birth', 'flight',
      'size', 'alpha', 'phase', 'driftX', 'driftY', 'scatterDelay'];
    points = {count:sampled.count};
    for (const name of names) points[name] = new Float32Array(sampled.count);
    const left = (width - sampled.textWidth) / 2;
    for (let index = 0; index < sampled.count; index++) {
      const x = sampled.targets[index * 2];
      const y = sampled.targets[index * 2 + 1];
      const upper = random() < .46;
      const birth = clamp((x - left) / sampled.textWidth + (random() - .5) * .18) * 2.6 + random() * .13;
      const source = emitterAt(birth, upper);
      points.tx[index] = x;
      points.ty[index] = y;
      points.ox[index] = source.x;
      points.oy[index] = source.y + 7;
      points.c1x[index] = source.x + (random() - .5) * Math.min(230, width * .25);
      points.c1y[index] = source.y + (y >= source.y ? 1 : -1) * (height * .14 + random() * height * .1);
      points.c2x[index] = x + (random() - .5) * Math.min(180, width * .22);
      points.c2y[index] = y + (random() - .5) * Math.min(180, height * .22);
      points.birth[index] = birth;
      points.flight[index] = 1.15 + random() * 1.45;
      points.size[index] = .85 + random() * .75;
      points.alpha[index] = .62 + random() * .36;
      points.phase[index] = random() * Math.PI * 2;
      const direction = Math.atan2(y - sampled.centerY, (x - width / 2) * .65) + (random() - .5) * 1.4;
      const distance = 85 + random() * Math.min(width, height) * .38;
      points.driftX[index] = Math.cos(direction) * distance;
      points.driftY[index] = Math.sin(direction) * distance;
      points.scatterDelay[index] = random() * .65;
    }
    ambient = Array.from({length:width < 760 ? 40 : 90}, () => ({
      x:random() * width, y:height * (.12 + random() * .65), phase:random() * Math.PI * 2,
      size:.45 + random() * .55,
    }));
  }

  function bucketPoint(x, y, size, opacity) {
    if (opacity <= .025 || x < -10 || y < -10 || x > width + 10 || y > height + 10) return;
    const index = Math.round(clamp(opacity) * (buckets.length - 1));
    buckets[index].push(x, y, size);
  }

  function drawDrone(x, y, opacity, time) {
    context.save();
    context.translate(x, y);
    const scale = width < 760 ? .8 : 1;
    context.scale(scale, scale);
    context.globalAlpha = opacity;
    context.strokeStyle = color;
    context.lineWidth = 1.35;
    context.lineCap = 'round';
    context.lineJoin = 'round';
    context.beginPath();
    context.roundRect(-5, -3, 10, 6, 2);
    for (const dx of [-1, 1]) for (const dy of [-1, 1]) {
      context.moveTo(dx * 4, dy * 2);
      context.lineTo(dx * 12, dy * 7);
      context.moveTo(dx * 12 + 5, dy * 7);
      context.ellipse(dx * 12, dy * 7, 5, .8 + Math.abs(Math.sin(time * 32)) * .9, 0, 0, Math.PI * 2);
    }
    context.moveTo(0, 3); context.lineTo(0, 8);
    context.moveTo(-2, 8); context.lineTo(2, 8);
    context.stroke();
    context.restore();
  }

  function render(time, still = false) {
    if (disposed || !context || !points) return;
    const phase = still || (time >= 5.4 && time < holdUntil) ? 'hold' : time < 5.4 ? 'gather' : 'scatter';
    if (canvas.dataset.phase !== phase) canvas.dataset.phase = phase;
    context.setTransform(dpr, 0, 0, dpr, 0, 0);
    context.globalAlpha = 1;
    context.fillStyle = '#fff';
    context.fillRect(0, 0, width, height);
    for (const bucket of buckets) bucket.length = 0;
    const p = points;
    for (let index = 0; index < p.count; index++) {
      let x = p.tx[index];
      let y = p.ty[index];
      let alpha = p.alpha[index];
      const size = p.size[index];
      if (!still) {
        const age = time - p.birth[index];
        if (age < 0) continue;
        const progress = clamp(age / p.flight[index]);
        if (progress < 1) {
          const u = smooth(progress);
          const one = 1 - u;
          const a = one * one * one;
          const b = 3 * one * one * u;
          const c = 3 * one * u * u;
          const d = u * u * u;
          const curl = Math.sin(progress * Math.PI * 3 + p.phase[index]) * one * 13;
          x = a * p.ox[index] + b * p.c1x[index] + c * p.c2x[index] + d * x + curl;
          y = a * p.oy[index] + b * p.c1y[index] + c * p.c2y[index] + d * y + curl * .65;
          alpha *= clamp(age / .15) * mix(.48, 1, progress);
        } else {
          x += Math.sin(time * 1.6 + p.phase[index]) * .18;
          y += Math.cos(time * 1.4 + p.phase[index]) * .18;
        }
        const dissolve = clamp((time - holdUntil - p.scatterDelay[index]) / 2.5);
        if (dissolve > 0) {
          const outward = dissolve * dissolve;
          x += p.driftX[index] * outward + Math.sin(p.phase[index] + dissolve * 4) * dissolve * 12;
          y += p.driftY[index] * outward;
          alpha *= (1 - dissolve) * (1 - dissolve);
        }
      }
      bucketPoint(x, y, size, alpha);
    }
    if (!still) {
      const fade = clamp(time / 1.1) * clamp((duration - .5 - time) / 1.2);
      for (const point of ambient) bucketPoint(point.x + Math.sin(time * .3 + point.phase) * 8,
        point.y + Math.cos(time * .25 + point.phase) * 5, point.size, .1 * fade);
    }
    for (let index = 1; index < buckets.length; index++) {
      const values = buckets[index];
      if (!values.length) continue;
      context.fillStyle = textGradient;
      context.globalAlpha = index / (buckets.length - 1);
      context.beginPath();
      for (let offset = 0; offset < values.length; offset += 3) {
        const size = values[offset + 2];
        context.rect(values[offset] - size / 2, values[offset + 1] - size / 2, size, size);
      }
      context.fill();
    }
    context.globalAlpha = 1;
    if (!still && time < traverse + .45) {
      const alpha = clamp(time / .18) * clamp((traverse + .45 - time) / .45) * .78;
      const lowerDrone = emitterAt(time, false);
      const upperDrone = emitterAt(time, true);
      drawDrone(lowerDrone.x, lowerDrone.y, alpha, time);
      drawDrone(upperDrone.x, upperDrone.y, alpha, time);
    }
  }

  function tick(stamp) {
    frame = 0;
    if (disposed || manuallyPaused || reducedMotion || !intersecting || document.hidden) return;
    if (lastStamp !== null) elapsed += Math.min((stamp - lastStamp) / 1000, .06);
    lastStamp = stamp;
    const cycle = Math.floor(elapsed / duration);
    if (cycle !== lastCycle) { lastCycle = cycle; callback('onCycleStart', {cycle}); }
    try { render(elapsed % duration); }
    catch (error) { unavailable(error); return; }
    frame = requestAnimationFrame(tick);
  }

  function start() {
    if (disposed || manuallyPaused || !intersecting || document.hidden) return;
    if (reducedMotion) { render(6, true); return; }
    if (!frame) { lastStamp = null; frame = requestAnimationFrame(tick); }
  }

  function resize() {
    resizeFrame = 0;
    if (disposed) return;
    try {
      const bounds = overlay.getBoundingClientRect();
      const nextWidth = Math.max(1, Math.round(bounds.width || window.innerWidth));
      const nextHeight = Math.max(1, Math.round(bounds.height || window.innerHeight));
      const nextDpr = Math.max(1, Math.min(window.devicePixelRatio || 1, clamp(Number(options.maxDpr) || 1.5, 1, 2)));
      if (nextWidth === width && nextHeight === height && nextDpr === dpr && points) return;
      width = nextWidth;
      height = nextHeight;
      dpr = nextDpr;
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      prepare();
      render(reducedMotion ? 6 : elapsed % duration, reducedMotion);
      if (!ready) {
        ready = true;
        callback('onReady', {canvas, text, reducedMotion, particleCount:points.count});
      }
      start();
    } catch (error) { unavailable(error); }
  }

  function scheduleResize() {
    if (!disposed && !resizeFrame) resizeFrame = requestAnimationFrame(resize);
  }

  try {
    if (!overlay?.appendChild || typeof document === 'undefined') throw new Error('A valid overlay element is required.');
    canvas = overlay.querySelector('canvas') || document.createElement('canvas');
    canvas.setAttribute('aria-hidden', 'true');
    canvas.dataset.particleIntro = '';
    Object.assign(canvas.style, {position:'absolute', inset:'0', width:'100%', height:'100%', display:'block', pointerEvents:'none'});
    if (!canvas.parentNode) overlay.prepend(canvas);
    context = canvas.getContext('2d', {alpha:false});
    if (!context) throw new Error('Canvas 2D is unavailable.');
    media = window.matchMedia('(prefers-reduced-motion: reduce)');
    reducedMotion = media.matches;
    const motionChanged = () => {
      reducedMotion = media.matches;
      stopFrame();
      if (reducedMotion) render(6, true);
      else { elapsed = 0; lastCycle = -1; start(); }
    };
    if (media.addEventListener) { media.addEventListener('change', motionChanged); cleanup.push(() => media.removeEventListener('change', motionChanged)); }
    else { media.addListener(motionChanged); cleanup.push(() => media.removeListener(motionChanged)); }
    const visibilityChanged = () => { if (document.hidden) stopFrame(); else start(); };
    document.addEventListener('visibilitychange', visibilityChanged);
    cleanup.push(() => document.removeEventListener('visibilitychange', visibilityChanged));
    window.addEventListener('resize', scheduleResize, {passive:true});
    cleanup.push(() => window.removeEventListener('resize', scheduleResize));
    const contextLost = event => { event.preventDefault(); unavailable(new Error('The animation canvas was interrupted.')); };
    canvas.addEventListener('contextlost', contextLost);
    cleanup.push(() => canvas.removeEventListener('contextlost', contextLost));
    if (typeof ResizeObserver !== 'undefined') { resizeObserver = new ResizeObserver(scheduleResize); resizeObserver.observe(overlay); }
    if (typeof IntersectionObserver !== 'undefined') {
      intersectionObserver = new IntersectionObserver(entries => {
        intersecting = entries.some(entry => entry.isIntersecting);
        if (intersecting) start(); else stopFrame();
      }, {threshold:.005});
      intersectionObserver.observe(overlay);
    }
    resize();
  } catch (error) { unavailable(error); }
  return controller;
}

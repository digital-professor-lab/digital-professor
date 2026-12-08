// Loaded after the main page has registered its navigation and session handlers.
(() => {
  const mode = $('#professorMode');
  $('#provider').prepend($('#professorSetting'));
  mode.checked = !joinId && localStorage.getItem('dp-professor-mode') === 'yes';
  function updateMode() {
    $('#classNav').classList.toggle('hidden', !mode.checked);
  }
  mode.onchange = () => {
    localStorage.setItem('dp-professor-mode', mode.checked ? 'yes' : 'no');
    updateMode();
  };
  updateMode();
  let activity = localStorage.getItem('dp-professor-activity');
  function showJoinLink() {
    const url = new URL('/', location.origin);
    url.searchParams.set('class', activity);
    const link = document.createElement('a');
    link.href = url;
    link.textContent = url.href;
    const image = new Image(220, 220);
    image.style.backgroundColor = 'white';
    image.alt = 'Scan to join the quiz';
    image.src = '/api/class-activities/' + encodeURIComponent(activity) + '/qr';
    $('#classJoin').replaceChildren(image, document.createElement('br'), link);
    if (['127.0.0.1','localhost','[::1]'].includes(location.hostname)) {
      $('#classMessage').textContent = 'Open this app at its classroom Wi-Fi address before sharing a QR code with phones.';
    }
  }
  async function results() {
    if (!activity || !mode.checked || !$('#classroom').classList.contains('active')) return;
    const id = activity;
    try {
      const out = await api('/api/class-activities/' + encodeURIComponent(id) + '/results');
      if (activity !== id) return;
      const summary = document.createElement('p');
      summary.textContent = out.joined + ' joined. Topics with scored answers are ordered by lowest average first.';
      const list = document.createElement('ol');
      for (const topic of out.topics) {
        const row = document.createElement('li');
        row.textContent = topic.name + ' — ' + Math.round(100 * topic.mean_score) + '% across ' + topic.students + ' student(s)';
        list.append(row);
      }
      $('#classResults').replaceChildren(summary, list);
    } catch(error) { $('#classMessage').textContent = error.message; }
  }
  $('#classNav').addEventListener('click', () => {
    $('#classCourse').replaceChildren(...state.courses.map(c => new Option(c.course_name, c.course_id)));
    if (activity) { showJoinLink(); void results(); }
  });
  $('#openClass').onclick = async event => {
    const course = $('#classCourse').value;
    if (!course) { $('#classMessage').textContent = 'Publish a course first.'; return; }
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const out = await api('/api/courses/' + encodeURIComponent(course) + '/class-activities', {method:'POST'});
      activity = out.id;
      localStorage.setItem('dp-professor-activity', activity);
      $('#classMessage').textContent = 'Students can scan to join.';
      showJoinLink();
      await results();
    } catch(error) { $('#classMessage').textContent = error.message; }
    finally { button.disabled = false; }
  };
  setInterval(() => { if (!document.hidden) void results(); }, 5000);

  // Tutoring replies and scored questions use the same inline figure renderer.
  window.renderQuestionFigure = function(host, figure) {
    host.replaceChildren();
    if (!figure) return;
    const {points, x_label, y_label, kind} = figure;
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 540 280');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', y_label + ' versus ' + x_label + ', ' + kind + ' graph');
    svg.style.cssText = 'display:block;width:min(100%,540px);height:auto;background:white';
    function mark(tag, attrs, label) {
      const node = document.createElementNS(svg.namespaceURI, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      if (label !== undefined) node.textContent = label;
      svg.append(node);
    }
    function bounds(axis) {
      const values = points.map(pair => pair[axis]);
      const min = Math.min(...values), max = Math.max(...values);
      return min === max ? [min - 1, max + 1] : [min,max];
    }
    const [left,right] = bounds(0), [low,high] = bounds(1);
    const x = value => 70 + 425 * ((value-left)/(right-left));
    const y = value => 215 - 175 * ((value-low)/(high-low));
    const tick = value => Number(value.toPrecision(4)).toString();
    for (let n = 0; n <= 4; n++) {
      const vx = left + (right-left)*n/4, vy = low + (high-low)*n/4;
      mark('line', {x1:70,x2:495,y1:y(vy),y2:y(vy),stroke:'#dce5ef'});
      mark('text', {x:62,y:y(vy)+4,'text-anchor':'end','font-size':12}, tick(vy));
      mark('text', {x:x(vx),y:237,'text-anchor':'middle','font-size':12}, tick(vx));
    }
    mark('path',{d:'M70 40V215H495',fill:'none',stroke:'#34445b'});
    mark('text',{x:70,y:22,'font-size':14}, y_label);
    mark('text',{x:280,y:265,'font-size':14,'text-anchor':'middle'}, x_label);
    if (kind === 'line') mark('polyline',{points:points.map(([a,b])=>x(a)+','+y(b)).join(' '),fill:'none',stroke:'#005ea2','stroke-width':3});
    for (const [a,b] of points) mark('circle',{cx:x(a),cy:y(b),r:4,fill:'#005ea2'});
    const data = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = 'Read graph values';
    const values = document.createElement('p');
    values.textContent = x_label + ' / ' + y_label + ': ' + points.map(pair=>pair.join(' / ')).join('; ');
    data.append(summary, values);
    host.append(svg,data);
  };

  const assessmentFigure = $('#assessmentFigure');
  if (assessmentFigure.questionFigure) renderQuestionFigure(assessmentFigure, assessmentFigure.questionFigure);

  for (const host of document.querySelectorAll('.chat-figure')) {
    if (host.questionFigure) renderQuestionFigure(host, host.questionFigure);
  }
})();

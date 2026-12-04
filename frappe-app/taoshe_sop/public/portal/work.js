const captureModule = () => import('./capture.js?v=20261202-9');
const managementModule = () => import('./management.js?v=20261202-11');
let socketScript;
function loadSocket() {
  if (typeof window.io === 'function') return Promise.resolve();
  socketScript ??= new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = '/assets/taoshe_sop/portal/socket.io.min.js?v=4.8.3';
    script.onload = resolve;
    script.onerror = reject;
    document.head.append(script);
  });
  return socketScript;
}

const main = document.querySelector('main');
const nav = document.querySelector('#nav');
const dialog = document.querySelector('#sheet');
const body = document.querySelector('#sheet-body');
const KIND = 'daily_inspection';
const formatter = options => new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', ...options});
const clock = formatter({hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
const dateTime = formatter({month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
const dayLabel = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit'});
const isoDay = at => dayLabel.format(at);
export const h = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[char]);
const time = value => value ? clock.format(new Date(value)) : '';
const dated = value => value ? dateTime.format(new Date(value)) : '';
const span = task => time(task.opens) + '–' + time(task.due);
const text = (value, fallback = '—') => h(value || fallback);
const roleLabel = ({department,position}) => [department,position].filter(Boolean).join('·');
const personLabel = (person, name = person.display_name || person.name) => [roleLabel(person),name].filter(Boolean).join('·');
const opts = (items, selected = '') => items.map(([value, label]) => '<option value="' + h(value) + '"' + (value === selected ? ' selected' : '') + '>' + h(label) + '</option>').join('');
const submitButton = (label, disabled = false) => '<button class="primary" data-submit type="submit"' + (disabled ? ' disabled' : '') + '>' + h(label) + '</button>';
const msg = document.querySelector('#toast');
let toastTimer;
const toast = message => { msg.textContent = message; clearTimeout(toastTimer); toastTimer = setTimeout(() => msg.textContent = '', 3200); };
let session = null, page = 'daily', selectedDay = '', scope = 'mine', filter = 'all';
let taskScope = 'tasks', teamTaskDay = '';
let daily = {tasks:[],review:[]}, state = {}, inbox = {entries:[],unread:0};
let ordinary = {}, loadedDay = null;
let drift = 0, prepared = '', socket = null, cleanup = null, lastView = '';
let manageView, renderKey = '', navKey = '';
let taskView = null, seenNotices = null;
let previewEvents = null, lastPreviewPoll = 0, lastRefresh = 0;
let taskClock = null;
const sectionRequests = new Map(), sectionErrors = new Map();
const deadlineNotified = new Set();
const now = () => new Date(Date.now() + drift);
const overview = () => ['owner','manager'].includes(session?.access);

function uploadRequest(path, options, progress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(options.method, path);
    for (const [name, value] of Object.entries(options.headers)) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = event => { if (event.lengthComputable && event.total) progress(event.loaded / event.total); };
    xhr.upload.onload = () => progress(1);
    xhr.onload = () => resolve(new Response(xhr.responseText || null, {status: xhr.status}));
    xhr.onerror = xhr.onabort = () => reject(Error('上传连接中断'));
    xhr.send(options.body);
  });
}

async function request(path, payload, progress) {
  const options = {credentials: 'same-origin', cache: 'no-store', headers: {Accept:'application/json'}};
  if (payload !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    if (session?.csrf) options.headers['X-Frappe-CSRF-Token'] = session.csrf;
    options.body = JSON.stringify(payload);
  }
  let response;
  try { response = progress ? await uploadRequest(path, options, progress) : await fetch(path, options); }
  catch (_) { throw Error('网络连接中断，请稍后重试'); }
  let data;
  try { data = await response.json(); }
  catch (_) { throw Object.assign(Error('服务暂不可用，请稍后重试'), {status: response.status}); }
  if (!response.ok || data.exc) {
    let reason = data.message || data.exception || '请求失败，请重试';
    try { reason = JSON.parse(JSON.parse(data._server_messages).at(-1)).message || reason; } catch (_) {}
    throw Object.assign(Error(String(reason).replace(/^[\w.]+Error:\s*/, '').replace(/<[^>]*>/g, '')), {status: response.status});
  }
  return data.message;
}

const api = (name, query = {}) => request('/api/method/taoshe_sop.api.' + name + '?' + new URLSearchParams(query));
const send = (name, payload = {}, progress) => request('/api/method/taoshe_sop.api.' + name, payload, progress);

function readPhotoClock(force) {
  if (!force && taskClock) {
    const elapsed = performance.now() - taskClock.received;
    const wallElapsed = Date.now() - taskClock.wall;
    if (elapsed < 45000 && Math.abs(wallElapsed - elapsed) < 2000) {
      return {server_time_ms: taskClock.at + elapsed};
    }
  }
  return api('photo_location_clock');
}
const noticeNames = {new_task:'新任务',review:'待审核',returned:'退回补做',late_review:'逾期原因待审批',late_decided:'逾期原因审批结果'};

function hero(title, subtitle, actions = '') {
  return '<div class="hero"><div><h1>' + h(title) + '</h1>' + (subtitle ? '<p>' + h(subtitle) + '</p>' : '') + '</div>' + actions + '</div>';
}

function status(task) {
  if (task.task_kind === KIND && ['todo','returned'].includes(task.status) && now() >= new Date(task.due)) {
    return ({pending:['pending','原因待批'], approved:['approved','原因已批准'], rejected:['rejected','原因已驳回']})[task.late_state] || ['expired','逾期未交'];
  }
  return ({
    pending:['pending','待审核'], approved:['approved','已通过'], returned:['returned','待补做'],
    excused:['approved','已免做'],
  })[task.status] || (now() < new Date(task.opens) ? ['upcoming','未开始'] : ['open',task.task_kind === 'correction' ? '待整改' : '可执行']);
}

function taskCard(task) {
  const [style, label] = status(task);
  return '<button class="task" type="button" data-task="' + h(task.id) + '"><time>' + h(span(task)) + '</time><div><strong>' + h(task.title) +
    '</strong><small>' + h([task.service_date || isoDay(new Date(task.opens)),personLabel(task, task.assignee)].filter(Boolean).join(' · ')) +
    '</small></div><span class="status ' + style + '">' + label + '</span></button>';
}

const list = (tasks, empty, columns = true) => tasks.length ? '<div class="' + (columns ? 'grid' : 'task-list') + '">' + tasks.map(taskCard).join('') + '</div>'
  : '<div class="empty">' + h(empty) + '</div>';

const dailySection = () => 'daily:' + selectedDay;
const teamDay = () => teamTaskDay || isoDay(now());
const taskSection = () => taskScope === 'team_tasks' ? 'team_tasks:' + teamDay() : taskScope;
const sectionMessage = (section, loading = '正在加载任务…') => '<div class="empty" role="status">' +
  h(sectionErrors.get(section) || loading) + '</div>';

function render() {
  if (!session) return;
  const buttons = [['other','岗位任务'],['daily','每日巡查'],['review','审批'],['notice','消息' + (inbox.unread ? ' ' + inbox.unread : '')],['manage','工作台']];
  const nextNav = page + '.' + inbox.unread;
  if (navKey !== nextNav) {
    nav.innerHTML = '<div class="nav-inner">' + buttons.map(([key,name]) => '<button data-tab="' + key + '"' + (key === page ? ' aria-current="page"' : '') + '>' + h(name) + '</button>').join('') + '</div>';
    navKey = nextNav;
  }
  nav.hidden = false;
  if (page === 'manage' && manageView && lastView === 'manage') return;
  const taskKey = tasks => tasks?.map(task => [task.id, task.status, task.late_state, status(task)[0], task.title,
    task.opens, task.due, task.assignee, roleLabel(task)]);
  const dailyReady = loadedDay === selectedDay;
  const nextView = JSON.stringify([
    page, selectedDay, dailyReady, daily.day, scope, filter, taskScope,
    page === 'daily' ? [taskKey(daily.tasks), sectionErrors.get(dailySection())]
    : page === 'review' ? [taskKey(daily.review), taskKey(ordinary.review), sectionErrors.get(dailySection()), sectionErrors.get('review')]
    : page === 'other' ? [taskSection(), taskKey(ordinary[taskSection()]), sectionErrors.get(taskSection())]
    : page === 'notice' ? [inbox, !!seenNotices, sectionErrors.get('notice')] : null,
  ]);
  if (renderKey === nextView) return;
  renderKey = nextView;
  lastView = page;
  if (page === 'daily') {
    const mine = daily.tasks.filter(task => task.is_assignee);
    const tasks = session.can_view_team_tasks && scope === 'all' ? daily.tasks : mine;
    const done = tasks.filter(task => task.status === 'approved' || task.status === 'pending').length;
    const expired = tasks.filter(task => ['todo','returned'].includes(task.status) && now() >= new Date(task.due)).length;
    const shown = tasks.filter(task => filter === 'all' || (
      filter === 'open' ? status(task)[0] === 'open' :
      filter === 'expired' ? ['todo','returned'].includes(task.status) && now() >= new Date(task.due)
      : ['approved','pending'].includes(task.status)));
    main.innerHTML = hero('每日巡查', [personLabel(session),session.inspection_hours?.join(' / ')].filter(Boolean).join(' · '),
      '<label>巡查日期<input type="date" id="day" max="' + isoDay(now()) + '" value="' + h(selectedDay || daily.day || isoDay(now())) + '"></label>')
      + '<div class="stats"><div class="stat"><strong>' + (dailyReady ? tasks.length : '—') + '</strong><span>巡查任务</span></div>'
      + '<div class="stat"><strong>' + (dailyReady ? done : '—') + '</strong><span>已提交</span></div>'
      + '<div class="stat"><strong>' + (dailyReady ? expired : '—') + '</strong><span>逾期未交</span></div></div>'
      + '<div class="toolbar">' + (session.can_view_team_tasks ? '<select id="scope" aria-label="查看范围">' + opts([['mine','我的任务'],['all',overview() ? '全店巡查' : '本部门巡查']], scope) + '</select>' : '')
      + '<select id="filter" aria-label="任务状态">' + opts([['all','全部状态'],['open','开放提交'],['expired','逾期未交'],['done','已提交']], filter) + '</select></div>'
      + (dailyReady ? list(shown, tasks.length ? '没有符合筛选条件的任务。' : '这个日期没有巡查任务。') : sectionMessage(dailySection()));
  } else if (page === 'other') {
    const section = taskSection();
    const datePicker = taskScope === 'team_tasks' ? '<label>执行日期<input type="date" id="task-day" value="' + h(teamDay()) + '"></label>' : '';
    const selector = session.can_view_team_tasks ? '<div class="toolbar"><select id="task-scope" aria-label="查看范围">' +
      opts([['tasks','我的任务'],['team_tasks',overview() ? '全店任务' : '本部门任务']], taskScope) + '</select></div>' : '';
    main.innerHTML = hero('岗位任务', '', datePicker) + selector + (ordinary[section] ? list(ordinary[section], '暂无岗位任务。') : sectionMessage(section));
  } else if (page === 'review') {
    const late = daily.review.filter(task => task.late_state === 'pending');
    const submissions = daily.review.filter(task => task.status === 'pending');
    main.innerHTML = hero('待我审批','只显示当前账号可以处理的任务。') +
      (dailyReady ? '<h2>逾期原因</h2>' + list(late,'暂无待审批的逾期说明。') +
      '<h2 class="section">巡查提交</h2>' + list(submissions,'暂无待审核的巡查提交。') : sectionMessage(dailySection(), '正在加载巡查审批…')) +
      '<h2 class="section">其他任务</h2>' + (ordinary.review ? list(ordinary.review,'暂无其他待处理任务。') : sectionMessage('review'));
  } else if (page === 'notice') {
    main.innerHTML = hero('任务消息','') + (inbox.entries.length ? '<div class="task-list">' + inbox.entries.map(row =>
      '<button class="task notice ' + (row.is_read ? '' : 'unread') + '" data-notice="' + h(row.id) + '" data-task="' + h(row.task_id) + '">' +
      '<span>' + h(noticeNames[row.kind] || '任务消息') + '</span><div><strong>' + h(row.task_title) + '</strong><small>' + text(row.reason, dated(row.creation)) +
      '</small></div><span class="status">' + (row.is_read ? '已读' : '未读') + '</span></button>').join('') + '</div>' :
      seenNotices ? '<div class="empty">暂无消息。</div>' : sectionMessage('notice', '正在加载消息…'));
  } else if (page === 'manage') {
    main.innerHTML = hero('工作台',session.department) + '<p class="muted">正在加载工作台…</p>';
    const anchor = main.lastElementChild;
    managementModule().then(({management}) => {
      if (page !== 'manage' || !anchor.isConnected || !session) return;
      manageView = management({main, session, api, send, hero, opts, h, roleLabel, personLabel, list, sheet, bind, toast,
        refresh: () => refresh(true), getState: () => state, loadManagement});
    }).catch(() => { if (anchor.isConnected) anchor.textContent = '工作台加载中断，请刷新重试。'; });
  }
  main.setAttribute('aria-busy', 'false');
}

function showNoticeReminders(messages) {
  const fresh = seenNotices && messages.entries.find(row => !row.is_read && !seenNotices.has(row.id));
  seenNotices = new Set(messages.entries.map(row => row.id));
  if (fresh && !document.hidden) toast((noticeNames[fresh.kind] || '任务消息') + ' · ' + fresh.task_title);
}

function showDeadlineReminders(work) {
  if (document.hidden) return;
  const soon = (work.ending_soon || []).filter(task => !deadlineNotified.has(task.name));
  if (!soon.length) return;
  soon.forEach(task => deadlineNotified.add(task.name));
  toast(soon.length === 1 ? soon[0].title + ' · ' + time(soon[0].due) + ' 截止'
    : soon.length + ' 项任务将在 15 分钟内截止');
}

function refreshSection(key, load, apply, force = false) {
  const account = session;
  if (!account) return Promise.resolve();
  const existing = sectionRequests.get(key);
  if (existing && !force) return existing;
  const current = () => account === session && sectionRequests.get(key) === request;
  const request = Promise.resolve().then(load).then(value => {
    if (!current()) return;
    sectionErrors.delete(key);
    lastRefresh = Date.now();
    apply(value);
    render();
  }).catch(error => {
    if (!current()) return;
    if (error.status === 401 || error.status === 403) { clearSession(); login(error.message); }
    else {
      sectionErrors.set(key, error.message);
      render();
    }
  }).finally(() => {
    if (current()) sectionRequests.delete(key);
  });
  sectionRequests.set(key, request);
  return request;
}

function loadDaily(force) {
  const initial = prepared !== isoDay(now());
  const day = selectedDay;
  const account = session;
  return refreshSection(dailySection(), async () => {
    const started = performance.now();
    const work = await (initial ? send('prepare_daily_work', {day}) : api('daily_work', {day, summary:1}));
    const received = performance.now();
    const roundTrip = received - started;
    const stamp = Date.parse(work.server_time);
    if (account === session && Number.isFinite(stamp)) {
      if (initial) prepared = isoDay(new Date(stamp));
      if (roundTrip <= 4000) taskClock = {at:stamp + roundTrip / 2, received, wall:Date.now()};
    }
    return work;
  }, work => {
    if (day !== selectedDay) return;
    daily = work;
    loadedDay = day;
    drift = Date.parse(work.server_time) - Date.now();
    showDeadlineReminders(work);
  }, force);
}

function loadManagement(force = false) {
  return refreshSection('manage', () => api('state', {list_view:'management'}), generic => {
    const initial = !state.server_time;
    state = generic;
    manageView?.update(initial);
  }, force);
}

async function refresh(force = false) {
  if (!session) return;
  const active = page;
  const ordinaryList = active === 'other' ? taskScope : active === 'review' ? 'review' : '';
  const sections = [];
  if (ordinaryList) {
    const section = active === 'other' ? taskSection() : ordinaryList;
    const query = {list_view:ordinaryList, ...(ordinaryList === 'team_tasks' ? {day:teamDay()} : {})};
    sections.push(refreshSection(section, () => api('state', query),
      result => { ordinary[section] = result[ordinaryList]; }, force));
  }
  if (active === 'manage') sections.push(loadManagement(force));
  sections.push(loadDaily(force), refreshSection('notice', () => api('task_inbox'), messages => {
    inbox = messages;
    showNoticeReminders(messages);
  }, force));
  void syncOpenTask();
  await Promise.all(sections);
}

function clearSession() {
  session = null; socket?.disconnect(); socket = null;
  previewEvents?.close(); previewEvents = null;
  lastPreviewPoll = 0; lastRefresh = 0;
  taskClock = null;
  state = {}; daily = {tasks:[],review:[]}; inbox = {entries:[],unread:0};
  ordinary = {}; loadedDay = null;
  taskScope = 'tasks'; teamTaskDay = '';
  sectionRequests.clear(); sectionErrors.clear();
  lastView = ''; page = 'daily'; selectedDay = ''; prepared = ''; renderKey = ''; navKey = '';
  taskView = null; seenNotices = null; deadlineNotified.clear();
  manageView = null;
  if (dialog.open) dialog.close();
  nav.hidden = true;
  document.querySelector('#account').replaceChildren();
}

async function syncInternetPreview(account) {
  let cursor = '';
  while (session === account) {
    if (document.hidden) {
      await new Promise(resolve => setTimeout(resolve, 2500));
      continue;
    }
    try {
      const update = await request('/preview-poll?' + new URLSearchParams(cursor ? {cursor} : {}));
      if (session !== account) return;
      lastPreviewPoll = Date.now();
      if (cursor && update.cursor !== cursor) void refresh();
      cursor = update.cursor;
    } catch (error) {
      if (error.status === 401 || error.status === 403) { void refresh(); return; }
      await new Promise(resolve => setTimeout(resolve, 2500));
    }
  }
}

function login(error = '') {
  main.setAttribute('aria-busy', 'false');
  main.innerHTML = '<div class="panel login"><h1>员工登录</h1><form><label>姓名拼音首字母（大写）<input name="usr" autocomplete="username" autocapitalize="characters" autocorrect="off" spellcheck="false" placeholder="例如 ZS" maxlength="256" required></label>'
    + '<label>密码<input type="password" name="pwd" autocomplete="current-password" required></label>'
    + '<p class="error" role="alert">' + h(error) + '</p>' + submitButton('登录') + '</form></div>';
  bind(main.querySelector('form'), async (data) => {
    const account = data.get('usr').normalize('NFKC').trim().toUpperCase();
    if (!/^[A-Z]+$/.test(account)) throw Error('请输入姓名拼音的大写首字母，例如张三输入 ZS');
    await send('portal_login', {usr:account,pwd:data.get('pwd')});
    await start(await api('bootstrap'));
  }, false);
}

async function start(account) {
  session = account;
  page = overview() ? 'manage' : 'other';
  scope = account.access === 'owner' ? 'all' : 'mine';
  if (account.wechat_media) import('./wechat.js?v=20261202-9')
    .then(({prepareWechat}) => prepareWechat(url => send('wechat_media_config', {url})))
    .catch(() => {});
  document.querySelector('#account').innerHTML = '<small>' + h(personLabel(account)) + '</small><button class="quiet" id="logout">退出</button>';
  document.querySelector('#logout').onclick = async () => {
    try { await request('/api/method/logout', {}); clearSession(); login(); } catch (error) { toast(error.message); }
  };
  if (account.realtime_site) {
    loadSocket().then(() => {
      if (session !== account || typeof window.io !== 'function') return;
      socket = window.io(location.origin + '/' + account.realtime_site, {
        withCredentials:true, reconnectionDelayMax:10000, reconnectionAttempts:5,
      });
      socket.on('taoshe_portal_changed', () => { if (!document.hidden) void refresh(); });
      socket.on('connect', () => refresh());
    }).catch(() => {});
  } else if (account.preview_poll) {
    void syncInternetPreview(account);
  } else if (account.preview_realtime && typeof EventSource === 'function') {
    previewEvents = new EventSource('/preview-events');
    for (const event of ['ready', 'changed']) {
      previewEvents.addEventListener(event, () => { if (!document.hidden) void refresh(); });
    }
  }
  render();
  await refresh();
}

function sheet(title, html) {
  if (cleanup) { cleanup(); cleanup = null; }
  taskView = null;
  document.querySelector('#sheet-title').textContent = title;
  body.innerHTML = html;
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  return body;
}

document.querySelector('#close-sheet').onclick = () => dialog.close();
dialog.addEventListener('close', () => { if (cleanup) cleanup(); cleanup = null; taskView = null; });

function bind(form, action, close = true) {
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (form.dataset.busy) return;
    const error = form.querySelector('.error');
    if (error) error.textContent = '';
    const buttons = [...form.querySelectorAll('button[type=submit]')];
    const pressed = event.submitter;
    const label = pressed?.textContent;
    form.dataset.busy = '1';
    buttons.forEach(button => button.disabled = true);
    if (pressed) pressed.textContent = '正在提交…';
    try {
      await action(new FormData(form), event.submitter);
      if (close && dialog.open) dialog.close();
    } catch (failure) {
      if (error) error.textContent = failure.message;
      else toast(failure.message);
    } finally {
      delete form.dataset.busy;
      if (pressed) pressed.textContent = label;
      buttons.forEach(button => button.disabled = false);
      form.dispatchEvent(new Event('update'));
    }
  });
}

const errorLine = '<p class="error" role="alert"></p>';
const noteField = (name,label,required = true) => '<label>' + h(label) + '<textarea name="' + name + '" maxlength="500"' + (required ? ' required' : '') + '></textarea></label>';

function evidence(target, taskId, action, query = {}) {
  const grid = document.createElement('div'), status = document.createElement('p'), more = document.createElement('button');
  grid.className = 'photo-grid';
  status.className = 'muted';
  status.setAttribute('role', 'status');
  more.className = 'quiet';
  more.type = 'button';
  target.replaceChildren(grid, status, more);
  let attempt = query.attempt_id;
  async function load(offset) {
    const pageQuery = action === 'evidence' ? {offset, ...(attempt ? {attempt_id:attempt} : {})} : {};
    more.hidden = true;
    status.textContent = '正在加载照片…';
    try {
      const [data, {showPhotos}] = await Promise.all([api(action, {task_id:taskId, ...pageQuery, ...query}), captureModule()]);
      if (!target.isConnected) return;
      attempt = data.attempt_id || attempt;
      showPhotos(grid, (data.photos || []).map((encoded,i) => ({encoded,...data.locations?.[i]})), null, true);
      if (data.photos_expired) grid.replaceChildren();
      status.textContent = data.photos_expired ? '照片保留期已满。' : grid.childElementCount ? '' : '暂无照片。';
      if (data.next_offset != null) {
        more.textContent = '加载更多照片';
        more.hidden = false;
        more.onclick = () => void load(data.next_offset);
      }
    } catch (error) {
      status.textContent = error.message;
      more.textContent = '重新加载照片';
      more.hidden = false;
      more.onclick = () => void load(offset);
    }
  }
  void load(0);
}

function loadWhenOpened(target, load) {
  if (!target) return;
  const details = target.closest('details');
  const onToggle = () => {
    if (!details.open) return;
    details.removeEventListener('toggle', onToggle);
    load(target);
  };
  details.addEventListener('toggle', onToggle);
  onToggle();
}

function checksForm(task) {
  return task.inspection_checks.map((check,i) => '<fieldset class="check" data-index="' + i + '"><legend>' + h(check.label) +
    '</legend><p>' + h(check.standard) + '</p><label>检查结果<select name="outcome' + i + '" required>' +
    opts([['','请选择'],['pass','合格'],['issue','异常'],['na','不适用']]) + '</select></label>'
    + '<div class="check-note" hidden>' + noteField('note' + i,'异常现场处理或不适用原因',false) + '</div>'
    + '<div class="check-issue" hidden><label>处理负责人<input name="person' + i + '" maxlength="100"></label><label>整改期限（北京时间）<input type="datetime-local" name="due' + i + '"></label></div></fieldset>').join('');
}

function connectChecks(form) {
  for (const field of form.querySelectorAll('fieldset[data-index]')) {
    const result = field.querySelector('select');
    result.onchange = () => {
      const note = field.querySelector('.check-note'), issue = field.querySelector('.check-issue');
      note.hidden = !['issue','na'].includes(result.value);
      issue.hidden = result.value !== 'issue';
      note.querySelector('textarea').required = !note.hidden;
      issue.querySelectorAll('input').forEach(node => node.required = !issue.hidden);
    };
  }
}

function captureForm(form, task, {camera, authorizePhotoPayload, stagePhotoPayload}) {
  const root = form.querySelector('[data-camera]');
  const geostatus = form.querySelector('[data-geostatus]');
  const check = form.querySelector('[data-verify]');
  const submit = form.querySelector('[data-submit]');
  const guidance = form.querySelector('[data-submit-guide]');
  check.hidden = false;
  let fixPending = false, locationBlocked = false;
  const taskLabel = task.task_kind === KIND ? span(task) : task.shift || '任务';
  const capture = camera(root, (task.site || session.site) + ' · ' + taskLabel + ' · ' + session.name,
    message => { form.querySelector('.error').textContent = message; });
  function update() {
    const expired = task.task_kind === KIND && now() >= new Date(task.due);
    const missing = Math.max(0, task.photo_count - capture.photos.length);
    const busy = fixPending || !!form.dataset.busy;
    root.inert = busy;
    submit.disabled = expired || busy || missing > 0 || locationBlocked;
    const hint = expired ? '巡查已截止，只能提交逾期原因。' :
      missing ? '还需拍摄 ' + missing + ' 张现场照片。' :
      locationBlocked ? '请按定位提示处理，再点「验证手机定位」。' : '提交时会自动核验手机定位。';
    if (guidance.textContent !== hint) guidance.textContent = hint;
    check.disabled = busy || expired;
    const late = form.querySelector('[data-deadline]');
    if (late) late.hidden = !expired;
  }
  root.addEventListener('photoschange', update);
  form.addEventListener('update', update);
  async function packet(forUpload = false) {
    fixPending = true;
    geostatus.textContent = '正在核验手机定位…';
    update();
    try {
      const result = await authorizePhotoPayload(session, capture.photos, readPhotoClock,
        position => send('authorize_photo_upload', {task_id:task.id, ...position}), !forUpload);
      locationBlocked = false;
      geostatus.textContent = forUpload ? '定位已核验，正在上传照片，请保持页面开启。'
        : '定位核验通过，当前位置在门店照片上传范围内。' + (session.photo_site?.name || '');
      if (!forUpload) form.querySelector('.error').textContent = '';
      if (!forUpload) return result;
      return await stagePhotoPayload(result,
        batch => send('upload_task_photo_batch', {task_id:task.id, ...batch}),
        (done, count) => { geostatus.textContent = '已上传 ' + done + ' / ' + count + ' 张，请保持页面开启。'; });
    } catch (error) {
      locationBlocked = /定位|当前位置/.test(error.message);
      geostatus.textContent = error.message;
      throw error;
    }
    finally { fixPending = false; update(); }
  }
  check.onclick = () => { void packet().catch(() => {}); };
  const timer = setInterval(update, 1000);
  const deadline = form.querySelector('[data-deadline]');
  if (deadline) deadline.onclick = () => openTask(task.id);
  update();
  cleanup = () => { clearInterval(timer); capture.close(); };
  return packet;
}

function clockPhase(task) {
  if (task.task_kind !== KIND || !['todo','returned'].includes(task.status)) return '';
  return now() < new Date(task.opens) ? 'upcoming' : now() >= new Date(task.due) ? 'expired' : 'open';
}

function taskFingerprint(task) {
  return JSON.stringify([task.status, task.sop_version, task.late_state, task.reviewed_at,
    task.can_review, task.can_review_late, clockPhase(task)]);
}

async function syncOpenTask(manual = false) {
  const view = taskView;
  if (!view || !dialog.open || view.loading || body.querySelector('form[data-busy]')) return;
  view.loading = true;
  try {
    const task = await api('notice_task', {task_id:view.id});
    if (taskView !== view) return;
    if (taskFingerprint(task) !== view.fingerprint) {
      const versionChanged = task.status === view.status && task.sop_version !== view.version;
      await openTask(view.id, task);
      if (versionChanged) toast('执行标准已更新，请核对要求后重新填写');
    } else if (manual) {
      toast('已是最新执行标准');
    }
  } catch (error) {
    if (manual && taskView === view) toast(error.message);
  } finally { view.loading = false; }
}

async function openTask(id, loaded = null, title = '') {
  const summary = loaded || daily.tasks.find(task => task.id === id) || ordinary[taskSection()]?.find(task => task.id === id);
  const model = sheet(summary?.title || title || '任务详情', '<p role="status">正在加载任务详情…</p>');
  const was = model.querySelector('p');
  const cameraReady = summary?.photo_count && summary.is_assignee && ['todo','returned'].includes(summary.status) &&
    now() >= new Date(summary.opens) && (summary.task_kind !== KIND || now() < new Date(summary.due)) ? captureModule().catch(() => null) : null;
  try {
    const task = loaded || await api('notice_task', {task_id:id});
    if (!dialog.open || !was.isConnected) return;
    const inspection = task.task_kind === KIND;
    const working = task.is_assignee && ['todo','returned'].includes(task.status) && now() >= new Date(task.opens);
    const expired = inspection && now() >= new Date(task.due);
    const canExplain = working && expired && !['pending','approved'].includes(task.late_state);
    const canSubmit = working && !expired;
    const [style, label] = status(task);
    const noReviewer = inspection && !task.has_direct_reviewer;
    const records = task.inspection_records?.length ? '<details><summary>留痕与交接标准</summary><div>' +
      task.inspection_records.map(row => '<p><strong>' + h(row.label) + '</strong> ' + h(row.standard) + '</p>').join('') + '</div></details>' : '';
    const template = '<section class="panel"><span class="status ' + style + '">' + label + '</span><p><strong>' +
      h(task.service_date || isoDay(new Date(task.opens))) + '　' + h(span(task)) + '</strong>　' +
      h(personLabel(task, task.assignee)) + '</p><p class="desc">' + h(task.instructions) + '</p>' +
      (task.inspection_source ? '<p class="muted">依据　' + h(task.inspection_source) + '</p>' : '') + records +
      (noReviewer ? '<p class="warn">尚未配置直属审批人，请联系员工管理员。</p>' : '') + '</section>';
    const resultLabels = {pass:'合格',issue:'异常',na:'不适用'};
    const report = task.inspection_results?.length ? '<section class="panel"><h2>逐项巡查结果</h2>' + task.inspection_results.map(row =>
      '<p><strong>' + h(row.point + ' · ' + resultLabels[row.outcome]) + '</strong> ' + h(row.note) +
      (row.responsible ? '<br><span class="muted">' + h(row.responsible + ' · 截止 ' + dated(row.due)) + '</span>' : '') + '</p>').join('') + '</section>' : '';
    const correction = task.task_kind === 'correction' ? '<section class="panel"><h2>检查发现</h2><p class="desc">' + h(task.inspection_note) + '</p>' +
      (task.inspection_photos_expired ? '<p class="muted">问题照片保留期已满。</p>' :
        task.has_inspection_photos ? '<details><summary>查看问题照片</summary><div data-issue></div></details>' : '') +
      '<details><summary>整改与复核历史</summary><div data-correction></div></details></section>' : '';
    const existing = task.has_submission ? '<section class="panel"><h2>已提交</h2><p class="desc">' + h(task.submission_note) + '</p>' +
      '<details><summary>查看提交照片</summary><div data-evidence></div></details>' + (task.review_note ? '<p class="muted">' + h(task.reviewer_name + ' · ' + task.review_note) + '</p>' : '') + '</section>' : '';
    const latePanel = task.late_state ? '<section class="panel"><h2>逾期说明记录</h2><div data-history></div></section>' : '';
    const normalReview = task.can_review && task.status === 'pending' ? '<form class="panel" data-review>' +
      noteField('note','审核意见（退回时必填）',false) + errorLine +
      '<div class="actions"><button class="primary" type="submit" value="approved">通过</button><button class="quiet" type="submit" value="returned">退回补做</button></div></form>' : '';
    const skip = overview() && task.can_review && !inspection && task.task_kind !== 'correction' &&
      ['todo','returned'].includes(task.status) ? '<details class="panel"><summary>批准免做</summary><div><form data-excuse>' +
      noteField('note','免做原因') + errorLine + submitButton('确认免做') + '</form></div></details>' : '';
    const lateReview = task.can_review_late && task.late_state === 'pending' ? '<form class="panel" data-late-review>' +
      noteField('note','审批意见（驳回时必填）',false) + errorLine +
      '<div class="actions"><button class="primary" type="submit" value="approved">批准原因</button><button class="quiet" type="submit" value="rejected">驳回原因</button></div></form>' : '';
    const explanation = canExplain ? '<form class="panel" data-explain><h2>申报逾期原因</h2><p>此任务的提交时段已结束。逾期说明会交直属上级审批。</p>'
      + noteField('reason','逾期原因') + errorLine + submitButton('提交逾期说明') + '</form>' : '';
    const work = canSubmit ? '<form class="panel" data-work>' + (inspection ? checksForm(task) :
      task.sop_version ? '<button class="quiet" type="button" data-latest>刷新执行标准</button>' : '') +
      noteField('note',inspection ? '本轮记录与交接（填写取数、凭据或处理情况）' : '完成说明',
        inspection || task.photo_count === 0 || task.task_kind === 'correction') +
      '<div data-camera' + (!task.photo_count ? ' hidden' : '') + '></div><div class="actions"><button type="button" class="quiet" data-verify hidden>验证手机定位</button>' +
      '<span class="muted" data-geostatus aria-live="polite"></span></div>' +
      '<p class="muted" data-submit-guide aria-live="polite"></p>' + errorLine + submitButton('提交审核',task.photo_count > 0) +
      (inspection ? '<button class="quiet" type="button" data-deadline hidden>时段已结束，填写逾期原因</button>' : '') + '</form>' : '';
    sheet(task.title, template + correction + report + existing + latePanel + work + explanation + normalReview + lateReview + skip);
    taskView = {id, fingerprint:taskFingerprint(task), task, status:task.status,
      version:task.sop_version, loading:false};
    const latest = body.querySelector('[data-latest]');
    if (latest) latest.onclick = () => syncOpenTask(true);
    loadWhenOpened(body.querySelector('[data-evidence]'), target => evidence(target,id,'evidence',{with_locations:'1'}));
    loadWhenOpened(body.querySelector('[data-issue]'), target => evidence(target,id,'inspection_evidence'));
    const history = body.querySelector('[data-history]');
    if (history) api('late_history',{task_id:id}).then(({entries}) => history.innerHTML = entries.map(entry =>
      '<p class="desc"><strong>' + h(({pending:'待审批',approved:'已批准',rejected:'已驳回'})[entry.decision]) + '　' +
      h(dated(entry.submitted_at)) + '</strong><br>' + h(entry.reason) + (entry.decision_note ? '<br>' + h(entry.decision_note) : '') + '</p>').join(''))
      .catch(error => history.textContent = error.message);
    loadWhenOpened(body.querySelector('[data-correction]'), target => {
      target.textContent = '正在加载历史…';
      api('correction_history',{task_id:id}).then(({attempts}) => {
        target.innerHTML = attempts.map(row => '<div class="check"><p>' + h(dated(row.submitted_at) + ' · ' + row.submission_note) +
          '</p><p class="muted">' + h([row.reviewer_name,row.note].filter(Boolean).join(' · ')) +
          '</p><button class="quiet" data-attempt="' + h(row.id) + '">查看凭证</button><div></div></div>').join('') || '暂无整改凭证';
        for (const button of target.querySelectorAll('[data-attempt]')) button.onclick = () => evidence(button.nextElementSibling,id,'evidence',{with_locations:'1',attempt_id:button.dataset.attempt});
      }).catch(error => target.textContent = error.message);
    });
    const form = body.querySelector('[data-work]');
    if (form) {
      if (inspection) connectChecks(form);
      const capture = task.photo_count ? await (cameraReady || captureModule().catch(() => null)) : null;
      if (!form.isConnected || !dialog.open) return;
      if (task.photo_count && !capture) {
        form.querySelector('.error').textContent = '相机组件加载中断，请刷新网页后重试。';
        return;
      }
      const packet = capture ? captureForm(form, task, capture) : () => ({photos:[], locations:[]});
      bind(form, async data => {
        const payload = await packet(true);
        const results = inspection ? task.inspection_checks.map((_,i) => ({
          outcome:data.get('outcome'+i),note:data.get('note'+i),responsible:data.get('person'+i),
          due:data.get('due'+i) ? data.get('due'+i)+'+08:00' : '',
        })) : undefined;
        const uploadStatus = form.querySelector('[data-geostatus]');
        const showProgress = payload.photos.length ? fraction => {
          const percent = Math.floor(fraction * 20) * 5;
          const message = percent === 100 ? '照片已发送，正在保存任务…' : '正在上传照片 ' + percent + '%…';
          if (uploadStatus.textContent !== message) uploadStatus.textContent = message;
        } : undefined;
        if (payload.staged_photo_count) uploadStatus.textContent = '照片已上传，正在保存任务…';
        await send('submit',{task_id:id,submission_note:data.get('note'),sop_version:task.sop_version,...payload,inspection_results:results}, showProgress);
        toast('已提交审核'); void refresh(true);
      });
    }
    for (const [selector, endpoint, payload, confirmation] of [
      ['[data-explain]','explain_late',(form) => ({reason:form.get('reason')}),'逾期说明已提交'],
      ['[data-review]','review',(form,btn) => ({decision:btn.value,note:form.get('note')}),'审核结果已保存'],
      ['[data-late-review]','decide_late',(form,btn) => ({decision:btn.value,note:form.get('note')}),'逾期审批结果已保存'],
      ['[data-excuse]','excuse',(form) => ({note:form.get('note')}),'已批准免做'],
    ]) {
      const item = body.querySelector(selector);
      if (item) bind(item, async (form,btn) => {
        await send(endpoint,{task_id:id,...payload(form,btn)});
        toast(confirmation); void refresh(true);
      });
    }
  } catch (error) { if (dialog.open && was.isConnected) was.textContent = error.message; }
}

nav.addEventListener('click', event => {
  const tab = event.target.closest('[data-tab]');
  if (!tab) return;
  page = tab.dataset.tab;
  render();
  void refresh();
});

main.addEventListener('change', event => {
  if (event.target.id === 'day') {
    selectedDay = event.target.value; render(); void refresh();
  } else if (event.target.id === 'scope') { scope = event.target.value; render(); }
  else if (event.target.id === 'task-scope') { taskScope = event.target.value; render(); void refresh(); }
  else if (event.target.id === 'task-day') { teamTaskDay = event.target.value; render(); void refresh(); }
  else if (event.target.id === 'filter') { filter = event.target.value; render(); }
});

main.addEventListener('click', event => {
  const button = event.target.closest('[data-task]');
  if (!button) return;
  void openTask(button.dataset.task, null, button.querySelector('strong')?.textContent);
  if (button.dataset.notice) {
    void send('read_task_notice',{notice_id:button.dataset.notice}).then(() => refresh(true)).catch(error => toast(error.message));
  }
});

document.addEventListener('visibilitychange', () => { if (!document.hidden) void refresh(); });
setInterval(() => {
  if (document.hidden) return;
  const live = socket?.connected || previewEvents?.readyState === 1 || Date.now() - lastPreviewPoll < 18000;
  if (!live || Date.now() - lastRefresh > 26000) void refresh();
}, 6500);
setInterval(() => {
  if (!session || document.hidden) return;
  if (page === 'daily') render();
  if (taskView && taskFingerprint(taskView.task) !== taskView.fingerprint) void syncOpenTask();
}, 1000);
if (document.body.dataset.loginReady) login();
else api('bootstrap').then(start).catch(error => login([401,403,417].includes(error.status) ? '' : error.message));

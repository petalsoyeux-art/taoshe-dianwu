const config = require('../../config');
const {createPortal, isSessionExpired, selectApiOrigin} = require('../../services/portal');
const {workbench} = require('./workbench');

const portal = createPortal(wx, selectApiOrigin(wx, config));
const noticeLabels = {new_task:'新任务', review:'待审批', returned:'退回补做', late_review:'逾期原因待审批', late_decided:'逾期审批结果'};
const outcomes = ['pass', 'issue', 'na'];
const outcomeLabels = ['选择检查结果', '合格', '异常', '不适用'];
const lateDecisions = {pending:'待审批', approved:'已批准', rejected:'已驳回'};
const dailyKind = 'daily_inspection';
const dailyStatuses = ['全部状态', '待处理', '已提交', '未开始', '可执行', '待补做', '待审核', '已通过',
  '逾期未交', '原因待批', '原因已批准', '原因已驳回', '已免做'];
const emptyDailyFilters = {status:'', department:'', position:''};
const pageSize = 24;
const taskPageSize = tab => tab === 'daily' ? 12 : pageSize;
const firstNoticePage = 25;
const refreshInterval = 6500;
const plainTime = (value, offset = 0) => new Date(new Date(value).getTime() + offset).toISOString();
const beijing = value => value ? plainTime(value, 8 * 3600000).slice(0, 16).replace('T', ' ') : '';

function platform(name, options = {}) {
  return new Promise((resolve, reject) => wx[name]({...options, success:resolve, fail:reject}));
}

function readPhoto(path) {
  return new Promise((resolve, reject) => wx.getFileSystemManager().readFile({filePath:path, encoding:'base64',
    success: result => resolve(result.data), fail:reject,
  }));
}

async function capturePhoto(now) {
  let response;
  try {
    response = await platform('chooseMedia', {count:1, mediaType:['image'], sourceType:['camera'], camera:'back'});
  } catch (error) {
    if (/cancel|取消/i.test(error.errMsg || error.message || '')) return null;
    throw new Error('无法打开相机，请检查小程序的相机权限');
  }
  const path = response.tempFiles?.[0]?.tempFilePath;
  if (!path) return null;
  const capturedAt = plainTime(now());
  const image = await platform('compressImage', {src:path, quality:60, compressedWidth:1440})
    .catch(() => { throw new Error('照片处理失败，请重新拍摄'); });
  return {path:image.tempFilePath, capturedAt};
}

async function encodePhoto(photo) {
  const image = await readPhoto(photo.path);
  if (!image.startsWith('/9j/') || image.length > 2796204) throw new Error('照片须为每张不超过 2 MB 的 JPEG，请重新拍摄');
  return image;
}

function inspectionResults(checks, current) {
  if (!checks.length) throw new Error('未加载巡查检查项，请返回后重新打开任务');
  return checks.map(check => {
    const outcome = outcomes[check.outcomeIndex];
    if (!outcome) throw new Error('请填写「' + check.label + '」的结果');
    const note = check.note.trim();
    if (outcome !== 'pass' && !note) throw new Error('请填写「' + check.label + '」的记录或不适用原因');
    if (outcome !== 'issue') return {outcome, note};
    const responsible = check.responsible.trim();
    if (!responsible) throw new Error('请填写「' + check.label + '」的异常负责人');
    const deadline = check.due.trim().replace('T', ' ');
    const due = deadline.replace(' ', 'T') + ':00+08:00';
    const instant = Date.parse(due);
    if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(deadline) || !Number.isFinite(instant) ||
        beijing(instant) !== deadline || instant <= current) {
      throw new Error('「' + check.label + '」的整改截止时间须晚于当前北京时间，格式为 YYYY-MM-DD HH:mm');
    }
    return {outcome, note, responsible, due};
  });
}

function displayTask(task, current) {
  const inspection = task.task_kind === dailyKind;
  const active = ['todo', 'returned'].includes(task.status);
  const expired = inspection && current >= Date.parse(task.due);
  const opened = current >= Date.parse(task.opens);
  const status = (expired && active ? {pending:'原因待批', approved:'原因已批准', rejected:'原因已驳回'}[task.late_state] || '逾期未交' :
    {pending:'待审核', returned:'待补做', approved:'已通过', excused:'已免做'}[task.status] || (opened ? '可执行' : '未开始'));
  const tone = ['待补做', '逾期未交', '原因已驳回'].includes(status) ? 'urgent' :
    ['待审核', '原因待批'].includes(status) ? 'waiting' :
    ['可执行', '已通过', '原因已批准'].includes(status) ? 'ready' : 'quiet';
  const day = beijing(task.opens), due = beijing(task.due);
  const late = task.late_explanation;
  return {...task, statusLabel:status, period:day + ' 至 ' + (day.slice(0,10) === due.slice(0,10) ? due.slice(11) : due),
    listPeriod:day ? day.slice(5) + '–' + (day.slice(0,10) === due.slice(0,10) ? due.slice(11) : due.slice(5)) : '',
    tone, kindLabel:inspection ? '每日巡查' : task.task_kind === 'correction' ? '整改工单' : '',
    person:[task.department, task.position, task.assignee].filter(Boolean).join('·'),
    lateExplanation:late ? {...late, statusLabel:lateDecisions[late.decision] || '', time:beijing(late.submitted_at)} : null,
    noteRequired:!task.photo_count || inspection || task.task_kind === 'correction',
    working:task.is_assignee && active && opened && !expired,
    canExplain:task.is_assignee && active && expired && !['pending','approved'].includes(task.late_state),
  };
}

function dailyPicker(options, selected) {
  return {options, index:Math.max(0, options.indexOf(selected))};
}

function dailyFiltersFor(rows, team, filters) {
  const {status, department, position} = filters;
  const departmentRows = team && department ? rows.filter(row => row.department === department) : rows;
  const options = (key, all, source) => {
    const values = new Set(source.map(row => row[key]).filter(Boolean));
    if (filters[key]) values.add(filters[key]);
    return dailyPicker([all, ...[...values].sort()], filters[key]);
  };
  const scoped = team && position ? departmentRows.filter(row => row.position === position) : departmentRows;
  const filteredTasks = scoped.filter(row => {
    if (!status) return true;
    if (status === '已提交') return ['pending','approved'].includes(row.status);
    if (status === '待处理') return team
      ? ['可执行','待补做','逾期未交','原因已驳回'].includes(row.statusLabel)
      : row.working || row.canExplain;
    return row.statusLabel === status;
  });
  return {
    filteredTasks,
    dailyFiltered:!!(status || (team && (department || position))),
    dailyPickers:{
      status:dailyPicker(dailyStatuses, status),
      department:options('department', '全部部门', team ? rows : []),
      position:options('position', '全部岗位', team ? departmentRows : []),
    },
  };
}

Page({
  data: {profile:null, tab:'home', notices:[], task:null, team:false, busy:false, loading:false, error:'',
    photos:[], note:'', checks:[], verified:false, evidence:[], outcomeLabels, unread:0, summary:null,
    tools:[], tool:'', toolForm:null, toolRows:[], toolRowCount:0, toolLimit:12, toolDetail:null, issuePhotos:[], issueEvidence:[],
    noticeLimit:firstNoticePage, noticeMore:false, listLimit:pageSize, filter:'all',
    taskCount:0, filteredTaskCount:0, visibleTasks:[],
    dailyDate:'', dailyToday:'', dailyFilters:emptyDailyFilters, dailyFiltered:false,
    dailyPickers:dailyFiltersFor([], false, emptyDailyFilters).dailyPickers,
    syncWarning:false, photoProgress:null, formEditing:false},

  ...workbench({portal, beijing, displayTask, capturePhoto, encodePhoto, platform}),

  onShow() {
    clearInterval(this.timer);
    if (this.data.profile && !this.data.busy) void this.refresh();
    this.timer = setInterval(() => { if (this.data.profile && !this.data.busy) void this.refresh({quiet:true}); }, refreshInterval);
  },
  onHide() { clearInterval(this.timer); },
  onUnload() {
    clearInterval(this.timer);
    this.refreshId = (this.refreshId || 0) + 1;
    this.clearViews();
    this.removeEvidence();
  },

  async onPullDownRefresh() {
    try {
      if (this.data.profile && !this.data.busy) {
        if (this.data.tool && !this.data.task && !this.data.toolForm && !this.data.toolDetail) {
          await this.run(() => this.loadTool(true));
        } else {
          await this.refresh();
        }
      }
    } finally { wx.stopPullDownRefresh(); }
  },

  formatAccount(event) {
    return event.detail.value.normalize('NFKC').toUpperCase().replace(/[^A-Z]/g, '');
  },
  async authenticate(event) {
    if (this.data.busy) return;
    const {account, password} = event.detail.value;
    if (!account.trim() || !password) return this.setData({error:'请输入员工账号和密码'});
    await this.run(async () => {
      const profile = await portal.login(account, password);
      this.preparedDay = '';
      this.clearViews();
      this.setData({profile, tools:this.availableTools(profile), tab:'home', summary:null, unread:0, dailyDate:'', loading:true,
        dailyFilters:emptyDailyFilters, ...this.taskList([], pageSize, {tab:'daily', team:false, dailyFilters:emptyDailyFilters})});
    });
    if (this.data.profile && this.data.tab === 'home') {
      await this.refresh();
      if (this.data.profile && this.data.tab === 'home' && this.data.summary) {
        const daily = {tab:'daily'};
        if (!this.views.has(this.viewKey(daily))) void this.loadView(daily).catch(() => {});
      }
    }
  },
  async logout() {
    await this.run(async () => {
      try { await portal.logout(); }
      finally { this.resetSession(); }
    });
  },
  resetSession(error = '') {
    portal.clear();
    this.removeEvidence();
    this.preparedDay = '';
    this.clearViews();
    this.refreshId = (this.refreshId || 0) + 1;
    this.setData({profile:null, task:null, tab:'home', team:false, notices:[], summary:null, unread:0, error,
      loading:false, syncWarning:false, tool:'', toolForm:null, toolRows:[], toolRowCount:0, toolDetail:null,
      issuePhotos:[], photos:[], evidence:[], issueEvidence:[], note:'', checks:[], verified:false, formEditing:false,
      noticeLimit:firstNoticePage, noticeMore:false, listLimit:pageSize, filter:'all',
      ...this.taskList([], pageSize, {tab:'home', filter:'all'})});
  },
  async run(action) {
    if (this.data.busy) return;
    this.setData({busy:true, error:''});
    try { await action(); }
    catch (error) {
      if (this.data.profile && isSessionExpired(error)) this.resetSession('登录已失效，请重新登录');
      else this.setData({error:error.message || '操作未完成，请重试'});
    }
    finally { this.setData({busy:false}); }
  },
  now() { return Date.now() + (this.drift || 0); },
  focusForm() { this.setData({formEditing:true}); },
  blurForm() { this.setData({formEditing:false}); },
  clearViews() { this.views = new Map(); this.inflightViews = new Map(); },
  viewKey({tab, team, task, noticeLimit, dailyDate} = this.data, day = beijing(this.now()).slice(0,10)) {
    return task ? 'detail:' + task.id :
      [tab, tab === 'daily' ? false : team, tab === 'messages' ? noticeLimit : 0, tab === 'daily' && dailyDate ? dailyDate : day].join(':');
  },
  async viewRequest(key, query) {
    this.views ||= new Map();
    const pending = this.inflightViews ||= new Map();
    if (pending.has(key)) return pending.get(key);
    const request = query().finally(() => pending.delete(key));
    pending.set(key, request);
    return request;
  },
  rememberView(views, key, result) {
    if (views !== this.views) return;
    views.delete(key);
    if (views.size >= 32) views.delete(views.keys().next().value);
    views.set(key, {result, stamp:Date.now()});
  },
  loadResource(key, read, freshness) {
    const views = this.views ||= new Map();
    const existing = views.get(key);
    if (existing && Date.now() - existing.stamp < freshness) return Promise.resolve(existing.result);
    return this.viewRequest(key, async () => {
      const result = await read();
      this.rememberView(views, key, result);
      return result;
    });
  },
  loadView(view) {
    const key = this.viewKey(view);
    const views = this.views ||= new Map();
    return this.viewRequest(key, async () => {
      const result = await this.queryView(view);
      const cacheKey = result.clock ? this.viewKey(view, beijing(result.clock).slice(0,10)) : key;
      this.rememberView(views, cacheKey, result);
      return result;
    });
  },
  async dailySnapshot(day) {
    if (day) return portal.get('daily_work', {day, summary:1, include_reviews:0});
    const today = beijing(this.now()).slice(0, 10);
    const homeKey = this.viewKey({tab:'home', team:false}, today);
    const prepared = this.preparedDay === today || this.views?.get(homeKey)?.result.day === today ||
      (await this.inflightViews?.get(homeKey)?.catch(() => null))?.day === today;
    if (prepared) return portal.get('daily_work', {summary:1, include_reviews:0});
    return portal.send('prepare_daily_work', {include_reviews:0});
  },
  async queryView({tab, team, task, noticeLimit, dailyDate}) {
    if (task) return {task:await portal.get('notice_task',{task_id:task.id})};
    if (tab === 'home') {
      const ready = this.preparedDay === beijing(this.now()).slice(0, 10);
      const overview = ready ? await portal.get('mobile_overview') : await portal.send('prepare_mobile_overview');
      return {clock:overview.server_time, day:overview.day, unread:overview.unread,
        summary:{date:overview.day, patrol:overview.patrol_total ? overview.patrol_submitted + '/' + overview.patrol_total : '0',
          pending:overview.pending, ending:overview.ending_soon.map(entry => ({id:entry.name, title:entry.title, due:beijing(entry.due).slice(11)}))}};
    }
    if (tab === 'messages') {
      const inbox = await portal.get('task_inbox',{limit:noticeLimit});
      return {unread:inbox.unread, noticeMore:inbox.has_more, notices:inbox.entries.map(entry =>
        ({...entry, label:noticeLabels[entry.kind] || '任务消息', time:beijing(entry.creation).slice(5)}))};
    }
    if (tab === 'daily') {
      const daily = await this.dailySnapshot(dailyDate);
      return {clock:daily.server_time, day:daily.day, rows:daily.tasks};
    }
    if (tab === 'review') {
      const review = await portal.get('mobile_review');
      return {clock:review.server_time, rows:review.review};
    }
    const scope = team ? 'team_tasks' : 'tasks';
    const response = await portal.get('state',{list_view:scope});
    return {rows:response[scope]};
  },
  renderView({rows, task:rawTask, clock, day, ...updates}, cached = false) {
    if (clock && !cached) this.drift = Date.parse(clock) - Date.now();
    const today = beijing(this.now()).slice(0,10);
    if (day === today && !cached) this.preparedDay = day;
    if (rows) {
      const {tab, team, listLimit} = this.data;
      const scoped = tab === 'daily' && !team ? rows.filter(row => row.is_assignee) : rows;
      const current = this.now();
      Object.assign(updates, this.taskList(scoped.map(row => displayTask(row, current)), listLimit));
      if (tab === 'daily') updates.dailyToday = today;
    }
    if (rawTask) {
      const task = displayTask(rawTask, this.now());
      if (task.working && this.data.task?.sop_version !== task.sop_version) {
        Object.assign(updates,{photos:[], verified:false, note:'', error:'执行标准已更新，请核对要求后重新填写',
          checks:(task.inspection_checks || []).map(check => ({label:check.label, instruction:check.standard,
            outcomeIndex:-1, note:'', responsible:'', due:''}))});
      }
      if (this.data.task?.submission_attempt !== task.submission_attempt ||
          (task.submission_photos_expired && !this.data.evidenceExpired)) {
        this.removeEvidence(this.data.evidence);
        Object.assign(updates,{evidence:[], evidenceOffset:task.submission_photos_expired ? null : 0,
          evidenceAttempt:null, evidenceExpired:!!task.submission_photos_expired});
      }
      if (task.inspection_photos_expired && this.data.issueEvidence.length) {
        this.removeEvidence(this.data.issueEvidence);
        updates.issueEvidence = [];
      }
      updates.task = task;
    }
    const changed = Object.fromEntries(Object.entries(updates).filter(([name, value]) =>
      JSON.stringify(value) !== JSON.stringify(this.data[name])));
    if (Object.keys(changed).length) this.setData(changed);
  },
  async refresh({quiet=false} = {}) {
    const {profile, tab, team, task, tool, noticeLimit, dailyDate} = this.data;
    if (!profile || (tool && !task)) return;
    const view = {tab, team, task, noticeLimit, dailyDate};
    const key = this.viewKey(view);
    const requestId = this.refreshId = (this.refreshId || 0) + 1;
    this.views ||= new Map();
    const views = this.views;
    try {
      const result = await this.loadView(view);
      if (views !== this.views) return;
      if (this.refreshId === requestId) {
        this.renderView(result);
        if (this.data.syncWarning || this.data.error) this.setData({syncWarning:false, ...(this.data.task ? {} : {error:''})});
      }
    } catch (error) {
      if (this.refreshId === requestId) {
        if (isSessionExpired(error)) {
          this.resetSession('登录已失效，请重新登录');
        } else if (error.status === 403 && task) {
          views.delete(key);
          this.removeEvidence();
          this.setData({task:null, error:error.message, formEditing:false});
        } else if (quiet || (!task && views.has(key))) {
          this.setData({syncWarning:true});
        } else {
          this.setData({error:error.message});
        }
      }
    } finally {
      if (this.refreshId === requestId && this.data.loading) this.setData({loading:false});
    }
  },

  switchTab(event) {
    if (this.data.busy) return;
    const {tab, team} = event.currentTarget.dataset;
    if (tab === this.data.tab && !team && !this.data.team) return;
    this.removeEvidence();
    this.setData({tab, task:null, tool:'', toolForm:null, listLimit:taskPageSize(tab), filter:'all', error:'', syncWarning:false,
      team:team === true, dailyToday:beijing(this.now()).slice(0,10)});
    wx.pageScrollTo({scrollTop:0, duration:0});
    this.showCachedView();
  },
  toggleTeam() {
    const {tab, team} = this.data;
    this.setData({team:!team, listLimit:taskPageSize(tab), filter:'all', error:'', syncWarning:false});
    const cached = tab === 'daily' && this.views?.get(this.viewKey());
    if (cached) {
      this.renderView(cached.result, true);
      return;
    }
    this.showCachedView();
  },
  showCachedView() {
    this.refreshId = (this.refreshId || 0) + 1;
    const cached = this.views?.get(this.viewKey());
    if (cached) {
      this.setData({loading:false});
      this.renderView(cached.result, true);
    } else if (this.data.tab === 'home' && this.data.summary) {
      this.setData({loading:false});
      void this.refresh({quiet:true});
      return;
    } else {
      const empty = this.data.tab === 'messages' ? {notices:[], noticeMore:false} :
        this.data.tab === 'home' ? {summary:null} : this.taskList([], this.data.listLimit);
      this.setData({...empty, loading:true});
    }
    if (!cached || Date.now() - cached.stamp >= refreshInterval) void this.refresh({quiet:!!cached});
  },
  taskList(rows, limit, {tab, team, dailyFilters, filter} = this.data) {
    this.taskRows = rows;
    let controls = {};
    let matching = rows;
    if (tab === 'daily') {
      const {filteredTasks, ...dailyControls} = dailyFiltersFor(rows, team, dailyFilters);
      matching = filteredTasks;
      controls = dailyControls;
    } else if (filter === 'action') {
      matching = rows.filter(row => row.working || row.canExplain);
    } else if (filter === 'submitted') {
      matching = rows.filter(row => ['pending','approved'].includes(row.status));
    }
    this.matchingTasks = matching;
    return {taskCount:rows.length, filteredTaskCount:matching.length, visibleTasks:matching.slice(0, limit), ...controls};
  },
  changeFilter(event) {
    const filter = event.currentTarget.dataset.filter;
    this.setData({filter, listLimit:pageSize, ...this.taskList(this.taskRows, pageSize, {...this.data, filter})});
  },
  changeDailyFilter(event) {
    const {key} = event.currentTarget.dataset;
    const index = Number(event.detail.value);
    const dailyFilters = {...this.data.dailyFilters, [key]:index ? this.data.dailyPickers[key].options[index] : ''};
    if (key === 'department') dailyFilters.position = '';
    const limit = taskPageSize('daily');
    this.setData({dailyFilters, listLimit:limit, ...this.taskList(this.taskRows, limit, {...this.data, dailyFilters})});
  },
  changeDailyDate(event) {
    const date = event.detail.value;
    const dailyDate = date === this.data.dailyToday ? '' : date;
    if (dailyDate === this.data.dailyDate) return;
    this.setData({dailyDate, listLimit:taskPageSize('daily'), error:'', syncWarning:false});
    this.showCachedView();
  },
  resetDailyFilters() {
    const {dailyDate} = this.data;
    const limit = taskPageSize('daily');
    this.setData({dailyDate:'', dailyFilters:emptyDailyFilters, listLimit:limit,
      ...this.taskList(this.taskRows, limit, {...this.data, dailyFilters:emptyDailyFilters}),
      ...(dailyDate ? {error:'', syncWarning:false} : {})});
    if (dailyDate) this.showCachedView();
  },
  showMoreRows() {
    const listLimit = this.data.listLimit + taskPageSize(this.data.tab);
    this.setData({listLimit, visibleTasks:this.matchingTasks.slice(0, listLimit)});
  },
  moreNotices() {
    if (this.data.loading) return;
    this.setData({noticeLimit:Math.min(100, this.data.noticeLimit + firstNoticePage), loading:true});
    void this.refresh();
  },
  retryView() {
    this.setData({error:'', syncWarning:false, loading:true});
    void this.refresh();
  },
  async open(event) {
    const {id, notice} = event.currentTarget.dataset;
    if (this.data.busy) return;
    this.refreshId = (this.refreshId || 0) + 1;
    await this.run(async () => {
      const view = {task:{id}};
      const cached = this.views?.get(this.viewKey(view));
      const {task:result} = cached && Date.now() - cached.stamp < refreshInterval ? cached.result : await this.loadView(view);
      this.setData({task:displayTask(result, this.now()), photos:[], note:'', verified:false, evidence:[], issueEvidence:[], formEditing:false,
        checks:(result.inspection_checks || []).map(check => ({label:check.label, instruction:check.standard,
          outcomeIndex:-1, note:'', responsible:'', due:''})), loading:false,
        evidenceOffset:result.submission_photos_expired ? null : 0, evidenceAttempt:null, evidenceExpired:!!result.submission_photos_expired});
      wx.pageScrollTo({scrollTop:0, duration:0});
    });
    if (notice && this.data.task?.id === id) void this.markNoticeRead(notice);
  },
  async markNoticeRead(id) {
    const item = this.data.notices.find(entry => entry.id === id);
    if (!item || item.is_read) return;
    const views = this.views;
    try {
      await portal.send('read_task_notice', {notice_id:id});
      if (views !== this.views || !this.data.profile) return;
      const messages = this.data.notices;
      if (!messages.some(entry => entry.id === id && !entry.is_read)) return;
      for (const key of views.keys()) {
        if (key.startsWith('home:') || key.startsWith('messages:')) views.delete(key);
      }
      this.setData({notices:messages.map(entry => entry.id === id ? {...entry, is_read:1} : entry),
        unread:Math.max(0, this.data.unread - 1)});
    } catch (_) { /* Inbox refresh can recover after a network interruption. */ }
  },
  back() {
    this.refreshId = (this.refreshId || 0) + 1;
    this.removeEvidence();
    this.setData({task:null, error:'', syncWarning:false, formEditing:false});
    wx.pageScrollTo({scrollTop:0, duration:0});
    if (!this.data.tool) this.showCachedView();
  },
  updateNote(event) { this.setData({note:event.detail.value}); },
  updateCheck(event) {
    const {index, field} = event.currentTarget.dataset;
    const value = field === 'outcomeIndex' ? Number(event.detail.value) - 1 : event.detail.value;
    this.setData({['checks[' + index + '].' + field]:value});
  },

  async takePhoto() {
    await this.run(async () => {
      const photo = await capturePhoto(() => this.now());
      if (photo) this.setData({photos:[...this.data.photos, photo], verified:false});
    });
  },
  removePhoto(event) {
    const index = event.currentTarget.dataset.index;
    this.setData({photos:this.data.photos.filter((_photo, current) => current !== index), verified:false});
  },
  async location() {
    const start = Date.now();
    const clock = portal.get('photo_location_clock').then(result => result.server_time_ms - (start + Date.now()) / 2);
    const position = platform('getLocation', {type:'wgs84', isHighAccuracy:true, highAccuracyExpireTime:3000})
      .then(fix => ({fix, observed:Date.now()}))
      .catch(() => { throw new Error('无法获取手机定位，请开启定位并允许小程序访问'); });
    const [drift, {fix, observed}] = await Promise.all([clock, position]);
    this.drift = drift;
    return {latitude:fix.latitude, longitude:fix.longitude, accuracy:fix.accuracy, observed_at:plainTime(observed + drift)};
  },
  async verifyLocation() {
    await this.run(async () => {
      this.setData({verified:false});
      await portal.send('authorize_photo_upload', {task_id:this.data.task.id,
        photo_count:this.data.photos.length, upload_location:await this.location(), verify_only:true});
      this.setData({verified:true});
    });
  },
  async submit() {
    await this.run(async () => {
      const {task, note, photos, checks} = this.data;
      const data = {task_id:task.id, photos:[], submission_note:note.trim(), sop_version:task.sop_version, photo_source:'miniprogram'};
      if (task.task_kind === dailyKind) data.inspection_results = inspectionResults(checks, this.now());
      if (task.noteRequired && !data.submission_note) throw new Error('请填写完成说明');
      if (photos.length < task.photo_count) throw new Error('请至少拍摄 ' + task.photo_count + ' 张现场照片');
      if (photos.length) {
        let result;
        try {
          result = await portal.send('authorize_photo_upload', {task_id:task.id,
            photo_count:photos.length, upload_location:await this.location()});
        } catch (error) {
          this.setData({verified:false});
          throw error;
        }
        let staged = 0, images = [], locations = [], size = 0;
        const sendBatch = async () => {
          await portal.send('upload_task_photo_batch', {task_id:task.id, ticket:result.ticket, photo_count:photos.length,
            start:staged, photos:images, locations});
          staged += images.length;
          images = []; locations = []; size = 0;
          this.setData({photoProgress:staged});
        };
        this.setData({photoProgress:0});
        try {
          for (const photo of photos) {
            const image = await encodePhoto(photo);
            if (images.length && size + image.length > 900000) await sendBatch();
            images.push(image);
            locations.push({captured_at:photo.capturedAt});
            size += image.length;
          }
          if (images.length) await sendBatch();
        } finally {
          this.setData({photoProgress:null});
        }
        Object.assign(data, {location_enabled:true, photo_upload_ticket:result.ticket, staged_photo_count:photos.length});
      }
      await portal.send('submit', data);
      this.clearViews();
      this.removeEvidence();
      this.setData({photos:[], note:'', verified:false, evidence:[], evidenceOffset:0, evidenceAttempt:null, evidenceExpired:false});
      await this.refresh();
    });
  },
  async decide(event) {
    const {method, decision} = event.currentTarget.dataset;
    await this.run(async () => {
      const {task, note} = this.data;
      const comment = note.trim();
      if (!comment && method === 'explain_late') throw new Error('请填写逾期原因');
      if (!comment && ['returned','rejected'].includes(decision)) throw new Error('请填写退回或驳回意见');
      await portal.send(method, {task_id:task.id, ...(method === 'explain_late' ? {reason:comment} : {decision, note:comment})});
      this.clearViews();
      this.setData({note:''});
      await this.refresh();
    });
  },
  async readEvidence() {
    await this.run(async () => {
      const {task, evidence, evidenceOffset, evidenceAttempt} = this.data;
      const query = {task_id:task.id, offset:evidenceOffset};
      if (evidenceAttempt) query.attempt_id = evidenceAttempt;
      const result = await portal.get('evidence', query);
      if (result.photos_expired) {
        this.removeEvidence(this.data.evidence);
        this.setData({evidence:[], evidenceExpired:true, evidenceOffset:null});
        return;
      }
      const next = await this.cacheEvidence(result.photos);
      this.setData({evidence:[...evidence, ...next], evidenceOffset:result.next_offset, evidenceAttempt:result.attempt_id});
    });
  },
  async readIssueEvidence() {
    await this.run(async () => {
      const result = await portal.get('inspection_evidence',{task_id:this.data.task.id});
      if (result.photos_expired) {
        this.setData({'task.inspection_photos_expired':true});
        return;
      }
      this.setData({issueEvidence:await this.cacheEvidence(result.photos)});
    });
  },
  async cacheEvidence(photos) {
    const paths = [];
    const prefix = wx.env.USER_DATA_PATH + '/task-photo-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    try {
      for (const [index, data] of photos.entries()) {
        const filePath = prefix + '-' + index + '.jpg';
        paths.push(filePath);
        await new Promise((resolve, reject) => wx.getFileSystemManager().writeFile({filePath, data, encoding:'base64', success:resolve, fail:reject}));
      }
    } catch (_) {
      this.removeEvidence(paths);
      throw new Error('无法读取这些照片，请重试');
    }
    (this.evidenceFiles ||= []).push(...paths);
    return paths;
  },
  previewEvidence(event) {
    const {path, issue} = event.currentTarget.dataset;
    wx.previewImage({urls:issue ? this.data.issueEvidence : this.data.evidence, current:path});
  },
  removeEvidence(paths = this.evidenceFiles || []) {
    for (const filePath of paths) wx.getFileSystemManager().unlink({filePath});
    this.evidenceFiles = (this.evidenceFiles || []).filter(path => !paths.includes(path));
  },
});

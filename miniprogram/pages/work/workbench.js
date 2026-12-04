const isOverview = profile => ['owner', 'manager'].includes(profile.access);
const person = row => [row.department, row.position, row.display_name || row.name].filter(Boolean).join('·');
const option = (value, label) => ({value, label});
const people = rows => rows.map(row => option(row.name, person(row)));
const roles = [option('employee','员工'), option('supervisor','主管'),
  option('department_manager','部门经理'), option('manager','店长')];
const photoOptions = [option(0,'完成说明'), option(1,'现场照片')];
const publishScopes = [option('person','指定员工'),option('department','指定部门'),option('all','全部可派发')];
const requestId = () => Date.now() + '-' + Math.random().toString(36).slice(2);
const toolPageSize = 12;
const historyPageSize = 4;
const toolFreshness = 12000;
const text = (key, label, max = 100, extra = {}) => ({key, label, max, type:'text', required:true, ...extra});
const area = (key, label, max, required = true) => ({...text(key, label, max), type:'textarea', required});
const select = (key, label, options, scope = '') => ({key, label, options, scope, type:'select', required:true});
const date = (key, label) => ({key, label, type:'date', required:true});
const time = (key, label) => ({key, label, type:'time', required:true});
const toggle = (key, label) => ({key, label, type:'switch'});

const formSections = {
  create_correction: [
    ['问题内容', ['title','location','inspection_note','instructions']],
    ['整改对象', ['sop_code','staff']],
    ['整改期限', ['date','ends_at'], true],
  ],
  save_shift: [
    ['班次安排', ['staff','date','shift']],
    ['当班要求', ['locations','is_lead']],
  ],
  save_staff: [
    ['账号资料', ['display_name','login_initials','password','site']],
    ['岗位与权限', ['department','position','access','staff_admin']],
  ],
  publish_sop: [
    ['执行标准', ['steps','shots','other_evidence']],
    ['版本与验收', ['change_note','photo_count']],
  ],
};

const tools = [
  {id:'publish', name:'发布任务', caption:'指定员工或部门', icon:'send', allowed:p => p.can_publish},
  {id:'correction', name:'新建整改', caption:'拍摄问题并限时派单', icon:'issue', allowed:isOverview},
  {id:'team', name:'全店工作', caption:'查看任务与整改进度', icon:'team', allowed:isOverview},
  {id:'schedule', name:'岗位与排班', caption:'查班次、添加排班', icon:'calendar', allowed:p => p.can_publish && p.position !== '副厨'},
  {id:'staff', name:'员工管理', caption:'账号、岗位与管理权限', icon:'staff', allowed:p => p.can_manage_staff},
  {id:'sop', name:'岗位 SOP', caption:'查看标准和历史版本', icon:'book', allowed:() => true},
  {id:'performance', name:'月度绩效', caption:'查阅完成情况', icon:'chart', allowed:() => true},
];

function optionsByDepartment(rows) {
  const counts = new Map();
  for (const {department} of rows) {
    if (department) counts.set(department, (counts.get(department) || 0) + 1);
  }
  return [...counts].map(([department, count]) => ({value:department, label:department, count}));
}

function workbench({portal, beijing, displayTask, capturePhoto, encodePhoto, platform}) {
  const scrollTop = () => wx.pageScrollTo({scrollTop:0, duration:0});
  const success = title => wx.showToast({title, icon:'success'});
  return {
    availableTools(profile) { return tools.filter(item => item.allowed(profile)).map(({allowed, ...item}) => item); },
    async openTool(event) {
      const id = event.currentTarget.dataset.tool;
      const item = this.data.tools.find(tool => tool.id === id);
      if (!item || this.data.busy) return;
      this.refreshId = (this.refreshId || 0) + 1;
      this.staffDirectory = null;
      this.toolCatalog = [];
      this.management = null;
      this.toolMatches = [];
      this.setData({tool:id, toolTitle:item.name, toolForm:null, toolRows:[], toolDetail:null, toolSearch:'',
        toolMonth:0, toolOffset:null, toolKind:'', toolKindIndex:0, toolKinds:['全部工作','每日巡查','整改工单'],
        loading:false, toolLimit:toolPageSize, toolRowCount:0, issuePhotos:[], formEditing:false, error:''});
      scrollTop();
      await this.run(() => this.loadTool());
    },
    closeTool() {
      if (this.data.busy) return;
      const {tool, toolForm, toolDetail} = this.data;
      if (toolForm && !['publish', 'correction'].includes(tool)) {
        this.setData({toolForm:null, issuePhotos:[], formEditing:false, error:''});
      } else if (toolDetail && !toolForm) {
        this.setData({toolDetail:null, error:''});
      } else {
        this.setData({tool:'', toolForm:null, toolDetail:null, toolRows:[], toolRowCount:0, issuePhotos:[], formEditing:false, error:''});
        this.showCachedView();
      }
      scrollTop();
    },
    async retryTool() { await this.run(() => this.loadTool(true)); },
    async loadTool(force = false) {
      const tool = this.data.tool;
      const read = (key, method, query) => this.loadResource('tool:' + key, () => portal.get(method, query), force ? 0 : toolFreshness);
      const compact = this.data.profile.compact_work_lists ? {summary:1} : {};
      switch (tool) {
        case 'team': return this.readTeam(0, force);
        case 'sop': {
          const catalog = await read('sop', 'sop_catalog', compact);
          this.toolCatalog = catalog.rows;
          this.searchTool({detail:{value:this.data.toolSearch}});
          return;
        }
        case 'staff': {
          this.staffDirectory = await read('staff', 'staff_management');
          this.searchTool({detail:{value:this.data.toolSearch}});
          return;
        }
        case 'correction': {
          const [management, catalog] = await Promise.all([
            read(tool, 'state', {list_view:'management', section:tool}),
            read('correction-sops', 'sop_catalog', {include_custom:1, ...compact}),
          ]);
          this.management = management;
          this.correctionSops = catalog.rows;
          break;
        }
        default: this.management = await read(tool, 'state', {list_view:'management', section:tool});
      }
      const today = beijing(this.now()).slice(0, 10);
      switch (tool) {
        case 'publish': {
          const rows = this.management.publish_staff;
          if (!rows.length) throw new Error('没有可派发任务的员工');
          this.showToolForm('发布任务', 'create_assessment', [
            text('title','任务名称'), area('instructions','任务要求',2000),
            select('scope','派发范围',publishScopes),
            select('staff','接收员工',[option('','请选择员工'),...people(rows)],'person'),
            select('department','接收部门',[option('','请选择部门'),...optionsByDepartment(rows)],'department'),
            date('date','执行日期'), time('ends_at','截止时间'), select('photo_count','验收凭据',photoOptions),
          ], {scope:'person', date:today, ends_at:'23:59', request_id:requestId()});
          return;
        }
        case 'correction': {
          const rows = this.management.staff.filter(row => row.name !== this.data.profile.staff_id);
          if (!rows.length) throw new Error('没有可派发的整改负责人');
          const due = beijing(this.now() + 2 * 3600000);
          this.showToolForm('新建整改工单', 'create_correction', [
            text('title','整改事项'), text('location','发现位置'), area('inspection_note','检查发现',1500),
            area('instructions','整改要求',1500), select('sop_code','对应 SOP',
              this.correctionSops.map(row => option(row.code, row.title + ' · V' + row.version))),
            select('staff','整改负责人',people(rows)), date('date','截止日期'), time('ends_at','截止时间'),
          ], {date:due.slice(0,10), ends_at:due.slice(11), request_id:requestId()});
          return;
        }
        case 'schedule':
          this.setToolList(this.management.roster.map((row, index) => ({...row, id:index, person:person(row)})));
          return;
        case 'performance': return this.setPerformance(this.data.toolMonth);
      }
    },
    searchTool(event) {
      const phrase = event.detail.value.trim().toUpperCase();
      const rows = this.data.tool === 'staff' ? this.staffDirectory?.staff || [] : this.toolCatalog;
      const matches = phrase ? rows.filter(row =>
        [row.title, row.code, person(row), row.login_account].filter(Boolean).join(' ').toUpperCase().includes(phrase)) : rows;
      this.setToolList(matches, {toolSearch:event.detail.value});
    },
    setToolList(rows, updates = {}, limit = toolPageSize) {
      this.toolMatches = rows;
      this.setData({toolRows:rows.slice(0, limit), toolLimit:limit, toolRowCount:rows.length, ...updates});
    },
    showMoreToolRows() {
      this.setToolList(this.toolMatches, {}, this.data.toolLimit + toolPageSize);
    },
    setPerformance(month) {
      if (!this.management) return;
      const rows = this.management[month ? 'previous_performance' : 'performance'];
      this.setToolList(rows.map((row, index) => ({...row, id:index, person:person(row)})), {toolMonth:month});
    },
    changePerformance(event) { this.setPerformance(Number(event.currentTarget.dataset.month)); },
    async readTeam(offset, force = false) {
      const kind = this.data.toolKind;
      const page = this.data.profile.compact_work_lists ? {page_size:24} : {};
      const read = () => portal.get('owner_work', {summary:1, kind, offset, ...page});
      const result = offset ? await read() : await this.loadResource('tool:team:' + kind, read, force ? 0 : toolFreshness);
      const additions = result.tasks.map(task => displayTask(task, this.now()));
      this.setToolList(offset ? [...this.toolMatches, ...additions] : additions, {toolOffset:result.next_offset},
        offset ? this.data.toolLimit + toolPageSize : toolPageSize);
    },
    async changeTeamKind(event) {
      const value = Number(event.detail.value);
      await this.run(async () => {
        this.setToolList([], {toolKind:['','daily_inspection','correction'][value], toolKindIndex:value, toolOffset:null});
        await this.readTeam(0);
      });
    },
    async moreTeam() { await this.run(() => this.readTeam(this.data.toolOffset)); },
    showToolForm(title, method, fields, values) {
      values = {...values};
      fields = fields.map(field => {
        if (values[field.key] == null) values[field.key] = field.options?.[0]?.value ?? '';
        return field.options ? {...field, selectedIndex:Math.max(0, field.options.findIndex(row => row.value === values[field.key]))} : field;
      });
      const fieldIndex = Object.fromEntries(fields.map((field,index) => [field.key,index]));
      const sections = (formSections[method] || []).map(([name, keys, paired = false]) => ({
        name, paired, indexes:keys.map(key => fieldIndex[key]).filter(index => index !== undefined),
      })).filter(section => section.indexes.length);
      const form = {title, method, fields, values, fieldIndex, sections};
      this.setData({toolForm:form, issuePhotos:[], formEditing:false, error:'',
        ...(method === 'create_assessment' ? {publishStatus:this.publishSummary(form), publishToday:beijing(this.now()).slice(0,10)} : {})});
      scrollTop();
    },
    setToolInput(event) {
      const form = this.data.toolForm;
      const {key, index = form.fieldIndex[key]} = event.currentTarget.dataset;
      const field = form.fields[index];
      const selectedIndex = field.options ? Number(event.detail.value) : -1;
      const value = field.options ? field.options[selectedIndex]?.value : event.detail.value;
      if (value !== undefined) this.updateToolField(form, field, index, value, selectedIndex);
    },
    choosePublishOption(event) {
      const form = this.data.toolForm;
      const {key, value} = event.currentTarget.dataset;
      const index = form.fieldIndex[key];
      const field = form.fields[index];
      const selectedIndex = field.options.findIndex(choice => String(choice.value) === String(value));
      if (selectedIndex >= 0) this.updateToolField(form, field, index, field.options[selectedIndex].value, selectedIndex);
    },
    updateToolField(form, field, index, value, selectedIndex) {
      const update = {['toolForm.values.' + field.key]:value};
      if (selectedIndex >= 0) update['toolForm.fields[' + index + '].selectedIndex'] = selectedIndex;
      if (form.method === 'create_assessment') {
        update.publishStatus = this.publishSummary({...form, values:{...form.values, [field.key]:value}});
        if (this.data.error) update.error = '';
      }
      this.setData(update);
    },
    publishSummary({values, fields, fieldIndex}) {
      const staff = fields[fieldIndex.staff].options;
      const department = fields[fieldIndex.department].options.find(choice => choice.value === values.department);
      const recipients = values.scope === 'all' ? staff.length - 1 :
        values.scope === 'department' ? department?.count || 0 : values.staff ? 1 : 0;
      const cutoff = Date.parse(values.date + 'T' + values.ends_at + ':00+08:00');
      const invalidTime = !Number.isFinite(cutoff) || values.ends_at === '00:00' || cutoff <= this.now();
      return {recipients, invalidTime, ready:!!(recipients && values.title.trim() && values.instructions.trim() && !invalidTime)};
    },
    async photographIssue() {
      if (this.data.issuePhotos.length >= 5) return;
      await this.run(async () => {
        const photo = await capturePhoto(() => this.now());
        if (photo) this.setData({issuePhotos:[...this.data.issuePhotos, photo]});
      });
    },
    removeIssue(event) {
      this.setData({issuePhotos:this.data.issuePhotos.filter((_, index) => index !== event.currentTarget.dataset.index)});
    },
    addShift() {
      const rows = this.management?.shift_staff || [];
      if (!rows.length) return this.setData({error:'没有可排班的员工'});
      this.showToolForm('添加排班', 'save_shift', [
        select('staff','员工',people(rows)), date('date','排班日期'), text('shift','班次',60),
        area('locations','房号或巡查点（每行一项）',1000,false), toggle('is_lead','当班负责人'),
      ], {date:beijing(this.now()).slice(0,10)});
    },
    editStaff(event) {
      const directory = this.staffDirectory;
      if (!directory) return;
      const row = directory.staff.find(item => item.id === event.currentTarget.dataset.id);
      if (row && (!row.can_edit || !row.enabled)) return;
      const fields = [
        text('display_name','员工姓名',80), text('login_initials','姓名拼音首字母（选填）',80,{required:false}),
        ...(!row ? [text('password','初始密码（至少 6 位数字）',128,{type:'password'}),
          select('site','门店',directory.sites.map(site => option(site,site)))] : []),
        select('department','部门',directory.departments.map(value => option(value,value))),
        text('position','岗位名称',60), select('access','任务权限',directory.can_appoint_manager ? roles : roles.slice(0,3)),
        ...(directory.can_delegate ? [toggle('staff_admin','二级管理权限')] : []),
      ];
      this.showToolForm(row ? '编辑员工' : '添加员工', 'save_staff', fields, row ? {
        id:row.id, revision:row.revision, display_name:row.display_name, login_initials:row.login_initials,
        department:row.department, position:row.position, access:row.access, staff_admin:row.staff_admin,
      } : {});
    },
    async disableStaff(event) {
      const row = this.staffDirectory.staff.find(item => item.id === event.currentTarget.dataset.id);
      if (!row?.can_edit || !row.enabled) return;
      await this.run(async () => {
        const choice = await platform('showModal',{title:'停用员工账号', content:'停用「' + row.display_name + '」的登录权限？',
          confirmText:'停用', confirmColor:'#964b35'});
        if (!choice.confirm) return;
        await portal.send('disable_staff',{staff_id:row.id, revision:row.revision});
        this.clearViews();
        success('账号已停用');
        await this.loadTool();
      });
    },
    async openSop(event) {
      const row = this.toolCatalog.find(item => item.code === event.currentTarget.dataset.code);
      if (!row) return;
      await this.run(async () => {
        const history = await this.loadResource('tool:history:' + row.code,
          () => portal.get('sop_history',{code:row.code}), toolFreshness);
        this.sopVersions = history.rows;
        this.setData({toolDetail:{...row, version:history.rows[0]?.version || row.version, rows:history.rows.slice(0, historyPageSize)},
          sopVersionCount:history.rows.length, canReviseSop:isOverview(this.data.profile)});
        scrollTop();
      });
    },
    showMoreSop() {
      const limit = this.data.toolDetail.rows.length + historyPageSize;
      this.setData({'toolDetail.rows':this.sopVersions.slice(0, limit)});
    },
    reviseSop() {
      const {toolDetail} = this.data;
      const active = toolDetail.rows.find(row => row.version === toolDetail.version);
      if (!active) return;
      this.showToolForm('修订岗位 SOP', 'publish_sop', [
        area('steps','执行步骤',3000), area('shots','拍照要求',1500,false), area('other_evidence','验收标准',1500),
        area('change_note','修订说明',500), select('photo_count','验收凭据',photoOptions),
      ], {code:toolDetail.code, version:toolDetail.version, steps:active.steps, shots:active.shots,
        other_evidence:active.other_evidence, photo_count:active.photo_count ? 1 : 0});
    },
    async saveToolForm() {
      await this.run(async () => {
        const {fields, method, values} = this.data.toolForm;
        const payload = {...values};
        for (const field of fields) {
          if (field.scope && field.scope !== payload.scope) {
            delete payload[field.key];
            continue;
          }
          if (typeof payload[field.key] === 'string') payload[field.key] = payload[field.key].trim();
          if (field.required && (payload[field.key] === '' || payload[field.key] == null)) throw new Error('请填写或选择' + field.label);
        }
        let message = '已保存';
        if (method === 'create_assessment' && this.publishSummary(this.data.toolForm).invalidTime) {
          throw new Error('截止时间须晚于当前北京时间，且不能选 00:00');
        }
        if (method === 'create_correction') {
          const photos = this.data.issuePhotos;
          if (!photos.length) throw new Error('请至少拍摄一张问题照片');
          const encoded = await Promise.all(photos.map(encodePhoto));
          const authorization = await portal.send('authorize_photo_upload',{correction_request_id:payload.request_id,
            photo_count:photos.length, upload_location:await this.location()});
          Object.assign(payload,{photo_count:1, photo_source:'miniprogram', location_enabled:true, photo_upload_ticket:authorization.ticket,
            inspection_photos:encoded, inspection_photo_times:photos.map(photo => ({captured_at:photo.capturedAt})),
            sop_version:this.correctionSops.find(row => row.code === payload.sop_code).version});
        }
        if (method === 'save_shift') payload.locations = payload.locations.split('\n').map(value => value.trim()).filter(Boolean);
        if (method === 'save_staff') {
          if (payload.password && !/^[0-9]{6,128}$/.test(payload.password)) throw new Error('初始密码须为至少 6 位数字');
          payload.login_initials = payload.login_initials.normalize('NFKC').toUpperCase();
        }
        const result = await portal.send(method,{payload});
        this.clearViews();
        if (method === 'create_assessment') message = '已派发给 ' + result.assigned + ' 人';
        if (method === 'create_correction') message = '整改工单已派发';
        if (method === 'publish_sop') message = '已发布新版本';
        this.setData({toolForm:null, toolDetail:null, issuePhotos:[], formEditing:false});
        success(message);
        if (['publish','correction'].includes(this.data.tool)) {
          this.setData({tool:'', toolRows:[], toolRowCount:0});
          this.showCachedView();
        } else {
          await this.loadTool();
        }
      });
    },
  };
}

module.exports = {workbench};

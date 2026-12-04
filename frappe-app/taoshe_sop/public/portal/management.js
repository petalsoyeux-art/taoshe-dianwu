export function management(ctx) {
  const {main, session, api, send, hero, opts, h, roleLabel, personLabel, list, sheet, bind, toast, refresh, getState, loadManagement} = ctx;
  const isOverview = ['owner','manager'].includes(session.access);
  const isPublisher = session.can_publish;
  const canSchedule = isPublisher && session.position !== '副厨';
  const tools = [
    ...(isOverview ? [['team','全店工作'], ['correction','新建整改工单']] : []),
    ...(isPublisher ? [['publish','发布任务']] : []),
    ...(canSchedule ? [['schedule','岗位与排班']] : []),
    ...(session.can_manage_staff ? [['staff','员工管理']] : []),
    ['sop','岗位 SOP'], ['performance','月度绩效'],
  ];
  const panel = html => '<div class="panel">' + html + '</div>';
  const error = '<p class="error" role="alert"></p>';
  const submit = name => '<button class="primary" type="submit">' + name + '</button>';
  const edit = (name,label,value='',type='text',required=true) => '<label>' + label + '<input type="' + type + '" name="' + name + '" value="' + h(value) + '"' + (required ? ' required' : '') + '></label>';
  const area = (name,label,value='',required=true) => '<label>' + label + '<textarea name="' + name + '"' + (required ? ' required' : '') + '>' + h(value) + '</textarea></label>';
  const select = (name,label,items,current='') => '<label>' + label + '<select name="' + name + '" required>' + opts(items,current) + '</select></label>';
  const today = () => new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());
  const isoTime = date => new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(date);
  const requestId = () => globalThis.crypto?.randomUUID?.() || String(Date.now()) + Math.random().toString(36).slice(2);
  const peopleOptions = rows => rows.map(person => [person.name,personLabel(person)]);
  const roleKey = person => JSON.stringify([person.department,person.position]);
  const levels = [['employee','员工'],['supervisor','主管'],['department_manager','部门经理'],['manager','店长']];
  let screen = isOverview ? 'team' : 'sop';
  let generation = 0, teamFilter = {kind:'',employee:'',status:''}, otherMonth = false, teamKey = '', teamRows = [], nextOffset = null;
  let loadedStaff, catalog, runningTeam = false, staffDepartment = '';
  main.innerHTML = hero('工作台',session.department) + '<div class="toolbar">' + tools.map(([key,name]) =>
    '<button class="quiet" type="button" data-manage="' + key + '">' + name + '</button>').join('') + '</div><div id="management-content"></div>';
  const content = main.querySelector('#management-content');

  const successful = message => { toast(message); void refresh(); };
  const op = (title, html, handler) => {
    const root = sheet(title, '<form>' + html + error + submit('保存') + '</form>');
    const form = root.querySelector('form');
    bind(form, handler);
    return form;
  };
  function assign() {
    const people = getState().publish_staff || [];
    if (!people.length) { toast('没有可发布任务的员工'); return; }
    const id = requestId();
    const names = peopleOptions(people);
    const positions = new Map();
    for (const person of people) {
      const key = roleKey(person);
      if (!positions.has(key)) positions.set(key, {department:person.department,position:person.position,names:[]});
      positions.get(key).names.push(person.display_name);
    }
    const positionOptions = Array.from(positions, ([key,group]) => [key,personLabel(group,group.names.join('、'))]);
    op('发布专项任务',edit('title','任务名称') + area('instructions','任务要求')
      + select('scope','派发范围',[['person','指定员工'],['position','指定岗位'],['all','全部可派发员工']])
      + '<div data-person>' + select('staff','员工',names) + '</div><div data-position hidden>' +
      select('position','岗位',positionOptions) + '</div>'
      + edit('date','执行日期',today(),'date') + edit('ends_at','截止时间','23:59','time')
      + select('photo_count','验收凭据',[['0','完成说明'],['1','现场照片']], '0'),
    async data => {
      const payload = {...Object.fromEntries(data),request_id:id,photo_count:Number(data.get('photo_count'))};
      if (payload.scope === 'position') {
        const target = positions.get(payload.position);
        if (!target) throw Error('请选择要派发任务的岗位');
        payload.position = target.position;
        payload.department = target.department;
      } else {
        delete payload.position;
      }
      const result = await send('create_assessment',{payload});
      successful('已派发给 ' + result.assigned + ' 人');
    }).onchange = event => {
      if (event.target.name === 'scope') {
        event.currentTarget.querySelector('[data-person]').hidden = event.target.value !== 'person';
        event.currentTarget.querySelector('[data-position]').hidden = event.target.value !== 'position';
      }
    };
  }

  async function corrective() {
    const persons = (getState().staff || []).filter(p => p.name !== session.staff_id);
    if (!persons.length) { toast('没有可派发的整改负责人'); return; }
    const [{rows}, {camera, authorizePhotoPayload}] = await Promise.all([
      api('sop_catalog',{include_custom:'1'}), import('./capture.js?v=20261202-9'),
    ]);
    const id = requestId();
    const due = new Date(Date.now()+7200000);
    const dueDay = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(due);
    const root = sheet('新建整改工单','<form>' + edit('title','整改事项') + edit('location','发现位置') +
      area('inspection_note','检查发现') + area('instructions','整改要求') +
      select('sop_code','对应 SOP',rows.map(row => [row.code,row.title + ' · V' + row.version])) +
      select('staff','整改负责人',peopleOptions(persons)) + edit('date','截止日期',dueDay,'date') + edit('ends_at','截止时间',isoTime(due),'time') +
      '<h3>问题照片</h3><div data-camera></div>' + error + submit('派发整改工单') + '</form>');
    const form = root.querySelector('form'), cameraRoot = form.querySelector('[data-camera]');
    const capture = camera(cameraRoot,session.site + ' · 整改检查 · ' + session.name,message => form.querySelector('.error').textContent = message, 5);
    const sync = () => form.querySelector('button[type=submit]').disabled = !capture.photos.length || !!form.dataset.busy;
    cameraRoot.addEventListener('photoschange',sync);
    form.addEventListener('update',sync);
    form.closest('dialog').addEventListener('close',capture.close,{once:true});
    sync();
    bind(form, async data => {
      const position = await authorizePhotoPayload(session,capture.photos, () => api('photo_location_clock'),
        fix => send('authorize_photo_upload', {correction_request_id:id, ...fix}));
      const payload = {...Object.fromEntries(data),request_id:id,photo_count:1,
        sop_version:rows.find(row => row.code === data.get('sop_code')).version,
        inspection_photos:position.photos,inspection_photo_times:position.locations,
        photo_upload_ticket:position.photo_upload_ticket,location_enabled:true};
      await send('create_correction',{payload});
      successful('整改工单已派发');
    });
  }

  async function loadTeam(index = 0) {
    if (runningTeam) return;
    const run = generation, filters = teamFilter;
    runningTeam = true;
    try {
      const results = await api('owner_work',{...filters,offset:index,summary:1});
      if (run !== generation || filters !== teamFilter) return;
      teamRows = index ? [...teamRows,...results.tasks] : results.tasks;
      nextOffset = results.next_offset;
      const key = JSON.stringify(teamRows) + nextOffset;
      if (key === teamKey) return;
      teamKey = key;
      content.innerHTML = '<div class="toolbar"><select name="kind" aria-label="工作类型">' +
        opts([['','全部工作'],['correction','整改工单'],['daily_inspection','每日巡查']],filters.kind) +
        '</select><select name="employee" aria-label="员工">' +
        opts([['','全部员工'],...peopleOptions(getState().staff || [])],filters.employee) +
        '</select><select name="status" aria-label="任务状态">' +
        opts([['','全部状态'],['todo','待执行'],['pending','待审核'],['returned','待补做'],['approved','已通过'],['excused','已免做']],filters.status) +
        '</select></div>' +
        list(teamRows,'暂无任务记录。') + (nextOffset == null ? '' : '<button class="quiet more" type="button">加载更多</button>');
      for (const control of content.querySelectorAll('select')) control.onchange = e => {
        teamFilter = {...teamFilter,[e.target.name]:e.target.value};
        teamKey = '';
        void loadTeam().catch(failure => toast(failure.message));
      };
      const more = content.querySelector('.more');
      if (more) more.onclick = () => loadTeam(nextOffset);
    } finally { runningTeam = false; }
  }

  async function openSop() {
    const token = generation;
    const response = await api('sop_catalog');
    if (token !== generation) return;
    catalog = response.rows;
    content.innerHTML = '<label>搜索岗位或任务<input id="sop-search" type="search" placeholder="搜索 SOP"></label><div data-sops></div>';
    const search = content.querySelector('input'), cards = content.querySelector('[data-sops]');
    const populate = () => {
      const phrase = search.value.trim();
      const wanted = catalog.filter(row => [row.title,roleLabel(row),row.code].join(' ').includes(phrase));
      cards.innerHTML = wanted.map((row,i) => panel('<h3>' + h(row.title) + '</h3><p class="muted">' + h([roleLabel(row),'V' + row.version].filter(Boolean).join(' · ')) +
        '</p><button class="quiet" data-sop-index="' + i + '">查看标准</button>')).join('') || '<div class="empty">没有匹配的 SOP。</div>';
      for (const button of cards.querySelectorAll('[data-sop-index]')) button.onclick = () => { void sop(wanted[Number(button.dataset.sopIndex)]).catch(x => toast(x.message)); };
    };
    search.oninput = populate;
    populate();
  }

  async function sop(item) {
    const versions = await api('sop_history',{code:item.code});
    const markup = versions.rows.map(row => '<details' + (row.version === item.version ? ' open' : '') + '><summary>V' +
      h(row.version) + ' · ' + h(row.change_note) + '</summary><div><p class="desc">' + h(row.steps) + '</p><p>' +
      h(row.shots) + '</p><p>' + h(row.other_evidence) + '</p></div></details>').join('');
    const role = roleLabel(item);
    const root = sheet(item.title,(role ? '<p class="muted">' + h(role) + '</p>' : '') + markup +
      (isOverview ? '<button class="quiet" data-revise>修订 SOP</button>' : ''));
    const revise = root.querySelector('[data-revise]');
    if (revise) revise.onclick = () => op('修订 SOP', area('steps','执行步骤',item.steps) + area('shots','拍照要求',item.shots,false)
      + area('other_evidence','验收标准',item.other_evidence) + area('change_note','修订说明') +
      select('photo_count','验收凭据',[['0','完成说明'],['1','现场照片']],item.photo_count ? '1':'0'),async data => {
      await send('publish_sop',{payload:{...Object.fromEntries(data),code:item.code,version:item.version,photo_count:Number(data.get('photo_count'))}});
      successful('已发布新版本'); void openSop();
    });
  }

  async function staff() {
    const token = generation;
    const data = await api('staff_management');
    if (token !== generation) return;
    loadedStaff = data;
    content.innerHTML = '<button class="primary" data-new-staff>添加员工</button><div class="toolbar">'
      + '<label>搜索员工<input type="search" data-search></label><label>部门<select data-department-filter>'
      + opts([['','全部部门'],...data.departments.map(department => [department,department])],staffDepartment)
      + '</select></label></div><div data-staff-list></div>';
    const search = content.querySelector('[data-search]'), rows = content.querySelector('[data-staff-list]');
    const departmentFilter = content.querySelector('[data-department-filter]');
    const populate = () => {
      const term = search.value.trim().toUpperCase();
      const found = data.staff.filter(p => (!staffDepartment || p.department === staffDepartment) &&
        [personLabel(p),p.login_account].join(' ').toUpperCase().includes(term));
      rows.innerHTML = found.map((p,i) => panel('<h3>' + h(personLabel(p)) + '</h3><p class="muted">' +
        h([p.management_level ? p.management_level+'级管理员':'',p.enabled?'启用':'停用'].filter(Boolean).join(' · ')) +
        '</p><p class="muted">登录账号　' + h(p.login_account || '待填写姓名拼音首字母') + '</p>' + (p.can_edit && p.enabled ? '<div class="actions"><button type="button" class="quiet" data-staff="' + i + '">编辑</button>' +
        (p.inspection_approvers ? '<button type="button" class="quiet" data-supervisor="' + i + '">设置直属审批人</button>' : '') +
        '<button type="button" class="quiet warn" data-disable="' + i + '">停用账号</button></div>' : ''))).join('') || '暂无员工。';
      rows.querySelectorAll('[data-staff]').forEach(b => b.onclick = () => editStaff(found[Number(b.dataset.staff)]));
      rows.querySelectorAll('[data-supervisor]').forEach(b => b.onclick = () => setSupervisor(found[Number(b.dataset.supervisor)]));
      rows.querySelectorAll('[data-disable]').forEach(b => b.onclick = () => {
        const person = found[Number(b.dataset.disable)];
        op('停用员工账号', '<p>确定停用 ' + h(person.display_name) + ' 的工作台账号？</p>',async () => {
          await send('disable_staff',{staff_id:person.id,revision:person.revision});
          successful('员工账号已停用'); void staff();
        });
      });
    };
    content.querySelector('[data-new-staff]').onclick = () => editStaff();
    search.oninput = populate;
    departmentFilter.onchange = () => { staffDepartment = departmentFilter.value; populate(); };
    populate();
  }

  function setSupervisor(person) {
    op('设置直属审批人',select('supervisor',h(personLabel(person)),[['','自动选择唯一直属上级'],
      ...person.inspection_approvers.map(row => [row.id,personLabel(row)])],person.inspection_supervisor),async data => {
      await send('set_inspection_supervisor',{staff_id:person.id,revision:person.revision,supervisor:data.get('supervisor')});
      await send('prepare_inspection_day');
      successful('直属审批人已更新'); void staff();
    });
    const choice = document.querySelector('#sheet select[name=supervisor]');
    // 空值表示自动匹配唯一审批人。
    choice.required = false;
  }

  function editStaff(person) {
    const preset = loadedStaff.presets, options = Object.keys(preset);
    const selectedPosition = options.includes(person?.position) ? person.position : person ? 'custom' : options[0];
    const positionGroups = loadedStaff.departments.map(department => {
      const positions = options.filter(position => preset[position].department === department);
      return positions.length ? '<optgroup label="' + h(department) + '">' +
        opts(positions.map(position => [position,roleLabel({department,position})]),selectedPosition) + '</optgroup>' : '';
    }).join('');
    const form = op(person ? '编辑员工' : '添加员工',
      edit('display_name','员工姓名',person?.display_name) +
      edit('login_initials','姓名拼音首字母（选填）',person?.login_initials,'text',false) +
      '<p class="muted" id="staff-initials-hint">系统会自动生成首字母。多音字可在这里填写正确的大写首字母。</p>' + (person ? '' :
      edit('password','初始密码','','password') + '<p class="muted" id="staff-password-hint">请输入 6 至 128 位数字。</p>' +
      select('site','门店',loadedStaff.sites.map(site => [site,site]))) +
      '<label>岗位名称<select name="preset" required>' + positionGroups +
      opts([['custom','自定义岗位']],selectedPosition) + '</select></label>' +
      '<div data-custom-position>' + edit('position','自定义岗位名称',person?.position) + '</div>' + select('department','部门',
        [['','请选择部门'],...loadedStaff.departments.map(department => [department,department])],person?.department) +
      select('access','任务权限',levels.filter(([key]) => key !== 'manager' || loadedStaff.can_appoint_manager),person?.access) +
      (loadedStaff.can_delegate ? '<label class="check-label"><input type="checkbox" name="staff_admin"' + (person?.staff_admin ? ' checked' : '') + '>二级管理权限</label>' : ''),
    async data => {
      const payload = Object.fromEntries(data);
      payload.department = form.elements.department.value;
      payload.position = form.elements.position.value;
      payload.login_initials = payload.login_initials.normalize('NFKC').trim().toUpperCase();
      await send('save_staff',{payload:{...payload,id:person?.id,revision:person?.revision,staff_admin:data.has('staff_admin')}});
      successful('员工资料已保存'); void staff();
    });
    const password = form.elements.password;
    const initials = form.elements.login_initials;
    initials.maxLength = 80;
    initials.autocapitalize = 'characters';
    initials.setAttribute('aria-describedby', 'staff-initials-hint');
    if (password) {
      password.minLength = 6;
      password.maxLength = 128;
      password.pattern = '[0-9]{6,128}';
      password.inputMode = 'numeric';
      password.autocomplete = 'new-password';
      password.setAttribute('aria-describedby', 'staff-password-hint');
    }
    const setPreset = () => {
      const key = form.elements.preset.value;
      const active = preset[key];
      form.elements.department.disabled = !!active;
      form.elements.position.disabled = !!active;
      form.querySelector('[data-custom-position]').hidden = !!active;
      if (!active) return;
      form.elements.position.value = key;
      form.elements.department.value = active.department;
      if (active.access) form.elements.access.value = active.access;
    };
    form.elements.preset.onchange = setPreset;
    setPreset();
  }

  function schedule() {
    const current = getState();
    const people = current.schedule_staff || current.publish_staff || [];
    const shiftStaff = current.shift_staff || people;
    content.innerHTML = '<div class="actions"><button class="primary" data-shift>添加排班</button><button class="quiet" data-template>新建岗位 SOP</button></div>' +
      '<h2 class="section">近期排班</h2>' + (current.roster || []).map(row => panel('<strong>' + h([personLabel(row),row.shift].filter(Boolean).join(' · ')) + '</strong> ' + h(row.date))).join('') +
      '<h2 class="section">岗位模板</h2>' + (current.templates || []).map((row,i) => panel('<h3>' + h(row.title) + '</h3><p>' +
      h([roleLabel(row),row.shift,row.starts_at + '–' + row.ends_at].filter(Boolean).join(' · ')) + '</p><button class="quiet" data-edit-template="' + i + '">编辑模板</button>')).join('');
    content.querySelector('[data-shift]').onclick = () => {
      if (!shiftStaff.length) { toast('没有可排班的员工'); return; }
      op('添加排班', select('staff','员工',peopleOptions(shiftStaff)) + edit('date','日期',today(),'date') + edit('shift','班次') +
        area('locations','房号或巡查点（每行一项）','',false) + '<label class="check-label"><input type="checkbox" name="is_lead">当班负责人</label>',async data => {
        await send('save_shift',{payload:{...Object.fromEntries(data),is_lead:data.has('is_lead'),locations:String(data.get('locations')).split(/\n/).map(v => v.trim()).filter(Boolean)}});
        successful('排班已保存');
      });
    };
    const templateEditor = item => {
      const positions = new Map(people.map(row => [roleKey(row),row]));
      if (!positions.size) { toast('没有可配置 SOP 的岗位'); return; }
      op(item?'编辑岗位 SOP':'新建岗位 SOP',select('position','部门与岗位',Array.from(positions, ([key,row]) => [key,roleLabel(row)]),item ? roleKey(item) : '') +
        edit('title','任务名称',item?.title) + area('instructions','执行标准',item?.instructions) + edit('shift','适用班次',item?.shift) +
        edit('starts_at','开始时间',item?.starts_at,'time') + edit('ends_at','截止时间',item?.ends_at,'time') +
        select('assignment','分配方式',[['person','按员工'],['lead','仅当班负责人'],['location','按巡查点']],item?.assignment) +
        select('photo_count','验收凭据',[['0','完成说明'],['1','现场照片']],item?.photo_count ? '1':'0') +
        '<label class="check-label"><input type="checkbox" name="enabled"' + (item == null || item.enabled ? ' checked' : '') + '>启用模板</label>',async data => {
        const person = positions.get(data.get('position'));
        await send('save_template',{payload:{...Object.fromEntries(data),name:item?.name,version:item?.version,
          position:person.position,department:person.department,site:person.site,
          photo_count:Number(data.get('photo_count')),enabled:data.has('enabled')}});
        successful('岗位 SOP 已保存');
      });
    };
    content.querySelector('[data-template]').onclick = () => templateEditor();
    content.querySelectorAll('[data-edit-template]').forEach(b => b.onclick = () => templateEditor(current.templates[Number(b.dataset.editTemplate)]));
  }

  function performance() {
    const rows = getState()[otherMonth?'previous_performance':'performance'] || [];
    content.innerHTML = '<div class="toolbar"><select aria-label="月份">' + opts([['current','本月'],['previous','上月']],otherMonth?'previous':'current') +
      '</select></div>' + (rows.length ? rows.map(row => panel('<strong>' + h(personLabel(row)) +
      '</strong><p>应做 ' + h(row.due) + ' · 按时 ' + h(row.on_time) + ' · 待审 ' + h(row.pending) + ' · 逾期通过 ' + h(row.late) +
      ' · 未完成 ' + h(row.missing) + '</p>')).join('') : '<div class="empty">暂无绩效记录。</div>');
    content.querySelector('select').onchange = e => { otherMonth = e.target.value === 'previous'; performance(); };
  }

  async function change(key) {
    if (['publish','correction','schedule','performance'].includes(key) && !getState().server_time) {
      await loadManagement();
      if (!content.isConnected || !getState().server_time) return;
    }
    if (key === 'publish') { assign(); return; }
    if (key === 'correction') { await corrective(); return; }
    screen = key;
    generation += 1;
    teamKey = '';
    content.innerHTML = '<p class="muted">正在加载…</p>';
    if (screen === 'team') await loadTeam();
    else if (screen === 'sop') await openSop();
    else if (screen === 'staff') await staff();
    else if (screen === 'schedule') schedule();
    else if (screen === 'performance') performance();
  }

  main.querySelectorAll('[data-manage]').forEach(button => button.onclick = () => change(button.dataset.manage).catch(e => toast(e.message)));
  void change(screen).catch(e => { content.textContent = e.message; });
  return {update: initial => {
    if (!content.isConnected) return;
    if (screen === 'team' && initial) {
      const employee = content.querySelector('select[name=employee]');
      if (employee) employee.innerHTML = opts([['','全部员工'],...peopleOptions(getState().staff || [])],teamFilter.employee);
    } else if (screen === 'team' && teamRows.length <= 50) void loadTeam().catch(e => toast(e.message));
    if (screen === 'schedule') schedule();
    if (screen === 'performance') performance();
  }};
}

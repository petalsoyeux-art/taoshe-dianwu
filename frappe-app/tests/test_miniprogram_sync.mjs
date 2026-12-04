import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import portalModule from '../../miniprogram/services/portal.js';

const {createPortal, isSessionExpired, selectApiOrigin} = portalModule;
const root = fileURLToPath(new URL('../../', import.meta.url));
const startFixture = `
from datetime import datetime, timedelta
import web_fixture as fixture
fixture.seed([datetime(2026, 12, 2, 9, 45, tzinfo=fixture.SHANGHAI)])
fixture.inspections.dispatch_day(fixture.api.now() - timedelta(days=1))
server = fixture.PreviewServer(('127.0.0.1', 0), fixture.Handler)
print(server.server_port, flush=True)
server.serve_forever()
`;

test('development builds use the trial origin only when production is unconfigured', () => {
  const config = {apiOrigin:'', developmentApiOrigin:'https://trial.example.test'};
  const platform = envVersion => ({getAccountInfoSync:() => ({miniProgram:{envVersion}})});
  assert.equal(selectApiOrigin(platform('develop'), config), config.developmentApiOrigin);
  for (const version of ['trial', 'release']) assert.equal(selectApiOrigin(platform(version), config), '');
  assert.equal(selectApiOrigin(platform('develop'), {...config, apiOrigin:'https://work.example.test'}), 'https://work.example.test');
});

test('request failures distinguish expired sessions, permission errors and non-API responses', async () => {
  assert.equal(isSessionExpired({status:403,message:'请登录'}),true);
  assert.equal(isSessionExpired({status:403,message:'无权访问此任务'}),false);
  const wrongEndpoint = createPortal({request({success}) {
    success({statusCode:200,data:'<!doctype html><title>反向代理</title>'});
  }}, 'https://work.example.test');
  await assert.rejects(wrongEndpoint.get('mobile_overview'), /酒店服务返回异常/);
});

test('web assignment, miniprogram photo submission and web review share one task and inbox', {timeout:12000}, async t => {
  const fixture = spawn('python3', ['-u', '-c', startFixture], {
    cwd:root,
    env:{...process.env, PYTHONPATH:'frappe-app:frappe-app/tests', PYTHONDONTWRITEBYTECODE:'1'},
    stdio:['ignore','pipe','inherit'],
  });
  t.after(() => fixture.kill());
  const [port] = await Promise.race([once(fixture.stdout, 'data'), once(fixture, 'exit').then(([code]) => {
    throw Error('试跑后端提前退出 ' + code);
  })]);
  const origin = 'http://127.0.0.1:' + String(port).trim();
  const base = '/api/method/taoshe_sop.api.';
  let webCookie = '', csrf = '';

  async function web(method, payload, expected = 200) {
    const response = await fetch(origin + base + method, {
      method: payload === undefined ? 'GET' : 'POST',
      headers: {Cookie:webCookie, 'Content-Type':'application/json', 'X-Frappe-CSRF-Token':csrf},
      body: payload === undefined ? undefined : JSON.stringify(payload),
    });
    const result = await response.json();
    assert.equal(response.status, expected, JSON.stringify(result));
    const cookie = response.headers.get('set-cookie');
    if (cookie) webCookie = cookie.split(';')[0];
    return result.message;
  }

  const mini = createPortal({request(options) {
    fetch(options.url, {method:options.method, headers:options.header,
      body:options.data === undefined ? undefined : JSON.stringify(options.data)}).then(async response => {
      options.success({statusCode:response.status, header:Object.fromEntries(response.headers), data:await response.json()});
    }).catch(options.fail);
  }}, origin);

  await web('portal_login', {usr:'YSDZ', pwd:'local-demo-only'});
  csrf = (await web('bootstrap')).csrf;
  const guard = await mini.login('YSAB', 'local-demo-only');
  assert.equal(guard.position, '安保');
  await web('create_assessment', {payload:{scope:'person', staff:guard.staff_id, title:'双端同步巡查',
    instructions:'拍摄门岗工作台', date:'2026-12-02', ends_at:'18:00', photo_count:1, request_id:'miniprogram-sync'}});
  const tasks = await mini.get('state', {list_view:'tasks'});
  const task = tasks.tasks.find(row => row.title === '双端同步巡查');
  assert.ok(task);
  const inbox = await mini.get('task_inbox');
  const notice = inbox.entries.find(row => row.task_id === task.id && row.kind === 'new_task');
  assert.ok(notice);
  await mini.send('read_task_notice', {notice_id:notice.id});

  const submitPhoto = async note => {
    const clock = await mini.get('photo_location_clock');
    const stamp = new Date(clock.server_time_ms).toISOString();
    const upload = await mini.send('authorize_photo_upload', {task_id:task.id, photo_count:1,
      upload_location:{latitude:guard.photo_site.latitude, longitude:guard.photo_site.longitude, accuracy:8, observed_at:stamp}});
    await mini.send('upload_task_photo_batch', {task_id:task.id, ticket:upload.ticket, start:0, photo_count:1,
      photos:[Buffer.from([255, 216, 255, 224, 255, 217]).toString('base64')], locations:[{captured_at:stamp}]});
    await mini.send('submit', {task_id:task.id, photos:[], submission_note:note, location_enabled:true,
      photo_upload_ticket:upload.ticket, staged_photo_count:1, photo_source:'miniprogram'});
  };

  await submitPhoto('现场记录');
  assert.equal((await web('state?list_view=review')).review.find(row => row.id === task.id).status, 'pending');
  assert.ok((await web('mobile_review')).review.some(row => row.id === task.id));
  assert.ok((await web('mobile_overview')).pending > 0);
  assert.equal((await web('evidence?task_id=' + task.id + '&offset=0')).photos.length, 1);
  await assert.rejects(mini.send('review', {task_id:task.id, decision:'approved'}), {status:403});
  await web('review', {task_id:task.id, decision:'returned', note:'补做交接记录'});
  const returned = await mini.get('notice_task', {task_id:task.id});
  assert.equal(returned.status, 'returned');
  assert.equal(returned.review_note, '补做交接记录');
  assert.ok((await mini.get('task_inbox')).entries.some(row => row.task_id === task.id && row.kind === 'returned'));
  await submitPhoto('已补做交接记录');
  await web('review', {task_id:task.id, decision:'approved'});
  assert.equal((await mini.get('notice_task', {task_id:task.id})).status, 'approved');
  await web('portal_login', {usr:'YSAB', pwd:'local-demo-only'});
  assert.equal((await web('task_inbox')).entries.find(row => row.id === notice.id).is_read, 1);
  assert.equal((await web('notice_task?task_id=' + task.id)).submission_note, '已补做交接记录');

  let definition;
  const calls = [];
  let releaseDaily;
  let delayFirstDaily = true;
  const dailyGate = new Promise(resolve => { releaseDaily = resolve; });
  let holdCorrection = false;
  let releaseCorrection;
  const correctionGate = new Promise(resolve => { releaseCorrection = resolve; });
  let noticeRead;
  let releaseNotice;
  const noticeGate = new Promise(resolve => { releaseNotice = resolve; });
  let responseOverride;
  const localFiles = new Set();
  globalThis.Page = value => { definition = value; };
  globalThis.wx = {
    getAccountInfoSync:() => ({miniProgram:{envVersion:'develop'}}),
    pageScrollTo() {},
    showToast() {},
    env:{USER_DATA_PATH:'/test'},
    chooseMedia(options) { options.fail({errMsg:'chooseMedia:fail cancel'}); },
    getLocation(options) {
      options.success({latitude:guard.photo_site.latitude, longitude:guard.photo_site.longitude, accuracy:8});
    },
    getFileSystemManager() {
      return {
        readFile(options) { options.success({data:Buffer.from([255,216,255,224,255,217]).toString('base64')}); },
        writeFile(options) { localFiles.add(options.filePath); options.success(); },
        unlink(options) { localFiles.delete(options.filePath); },
      };
    },
    request(options) {
      const url = new URL(options.url);
      const method = url.pathname.split('.').at(-1);
      calls.push(method);
      if (responseOverride?.method === method) {
        options.success(responseOverride.response);
        return;
      }
      const read = () => fetch(origin + url.pathname + url.search,{method:options.method, headers:options.header,
        body:options.data === undefined ? undefined : JSON.stringify(options.data),
      }).then(async response => options.success({statusCode:response.status, header:Object.fromEntries(response.headers),
        data:await response.json()})).catch(options.fail);
      if (method === 'daily_work' && delayFirstDaily) {
        delayFirstDaily = false;
        void dailyGate.then(read);
      } else if (holdCorrection && (url.searchParams.get('section') === 'correction' || method === 'sop_catalog')) {
        void correctionGate.then(read);
      } else if (method === 'read_task_notice') {
        noticeRead = noticeGate.then(read);
      } else void read();
    },
  };
  t.after(() => { delete globalThis.Page; delete globalThis.wx; });
  await import('../../miniprogram/pages/work/index.js');
  const page = {...definition, data:structuredClone(definition.data), setData(values) {
    for (const [key, value] of Object.entries(values)) {
      const path = key.replace(/\[(\d+)\]/g, '.$1').split('.');
      let root = this.data;
      for (const part of path.slice(0,-1)) root = root[part];
      root[path.at(-1)] = value;
    }
  }};
  const action = (dataset = {}, value) => ({currentTarget:{dataset}, detail:{value}});
  const fields = updates => {
    for (const [key, value] of Object.entries(updates)) {
      const index = page.data.toolForm.fields.findIndex(field => field.key === key);
      const control = page.data.toolForm.fields[index];
      page.setToolInput(action({index}, control.options ? control.options.findIndex(row => row.value === value) : value));
    }
  };
  const openTool = async tool => {
    await page.openTool(action({tool}));
    assert.equal(page.data.error,'');
  };
  await page.authenticate(action({}, {account:'YSDZ', password:'local-demo-only'}));
  assert.equal(page.data.tab,'home');
  assert.equal(page.data.summary.patrol,'0/9');
  assert.deepEqual(calls.splice(0), ['portal_login','bootstrap','prepare_mobile_overview','daily_work']);
  page.switchTab(action({tab:'daily'}));
  page.toggleTeam();
  const sharedRefresh = page.refresh();
  assert.deepEqual(calls, []);
  releaseDaily();
  await sharedRefresh;
  const teamCount = page.data.filteredTaskCount;
  assert.ok(teamCount > 12);
  assert.equal(page.data.visibleTasks.length,12);
  page.showMoreRows();
  assert.equal(page.data.visibleTasks.length,Math.min(24, teamCount));
  page.toggleTeam();
  assert.equal(page.data.filteredTaskCount,9);
  assert.ok(page.data.visibleTasks.every(task => task.is_assignee));
  assert.deepEqual(calls, []);
  const pickDaily = (key, label) => {
    const index = page.data.dailyPickers[key].options.indexOf(label);
    assert.ok(index >= 0, label);
    page.changeDailyFilter(action({key}, String(index)));
  };
  pickDaily('status','待处理');
  assert.ok(page.data.visibleTasks.length > 0 && page.data.visibleTasks.every(task => task.working || task.canExplain));
  page.resetDailyFilters();
  page.switchTab(action({tab:'home'}));
  assert.equal(page.data.summary.patrol,'0/9');
  assert.deepEqual(calls, []);
  page.switchTab(action({tab:'daily'}));
  assert.equal(page.data.loading,false);
  assert.equal(page.data.filteredTaskCount,9);
  assert.deepEqual(calls, []);
  page.toggleTeam();
  assert.deepEqual(calls, []);
  assert.equal(page.data.filteredTaskCount,teamCount);
  pickDaily('department','餐饮部');
  assert.deepEqual(page.data.dailyPickers.position.options, ['全部岗位','厨师长']);
  pickDaily('position','厨师长');
  pickDaily('status','逾期未交');
  assert.ok(page.data.visibleTasks.length > 0 && page.data.visibleTasks.every(task =>
    task.department === '餐饮部' && task.position === '厨师长' && task.statusLabel === '逾期未交'));
  assert.deepEqual(calls, []);
  page.changeDailyDate(action({}, '2026-12-01'));
  await page.refresh();
  assert.deepEqual(calls.splice(0), ['daily_work']);
  assert.equal(page.preparedDay,'2026-12-02');
  assert.ok(page.data.visibleTasks.length > 0 && page.data.visibleTasks.every(task =>
    task.service_date === '2026-12-01' && task.statusLabel === '逾期未交'));
  pickDaily('department','前厅部');
  assert.equal(page.data.dailyFilters.position,'');
  assert.deepEqual(page.data.dailyPickers.position.options, ['全部岗位','前厅经理']);
  pickDaily('status','已通过');
  assert.equal(page.data.filteredTaskCount,0);
  page.resetDailyFilters();
  assert.equal(page.data.dailyDate,'');
  assert.equal(page.data.filteredTaskCount,teamCount);
  assert.deepEqual(calls, []);
  page.toggleTeam();
  assert.ok(page.data.visibleTasks.every(task=>task.is_assignee));
  const currentPatrol = page.data.visibleTasks.find(task=>task.working);
  assert.ok(currentPatrol);
  await page.open(action({id:currentPatrol.id}));
  assert.equal(page.data.outcomeLabels[0],'选择检查结果');
  page.updateCheck(action({index:0,field:'outcomeIndex'}, '1'));
  assert.equal(page.data.checks[0].outcomeIndex,0);
  await page.takePhoto();
  assert.deepEqual(page.data.photos,[]);
  assert.equal(page.data.error,'');
  calls.length = 0;
  await page.submit();
  assert.match(page.data.error,/请填写「.+」的结果/);
  assert.deepEqual(calls, []);
  page.back();
  page.switchTab(action({tab:'review'}));
  await page.refresh();
  assert.deepEqual(calls.splice(0), ['mobile_review']);
  page.switchTab(action({tab:'home'}));
  assert.equal(page.data.summary.patrol,'0/9');
  assert.deepEqual(page.data.tools.map(tool => tool.id), ['publish','correction','team','schedule','staff','sop','performance']);
  await page.open(action({id:task.id}));
  assert.equal(page.data.task.title,'双端同步巡查');
  page.back();
  await page.open(action({id:task.id}));
  page.back();
  assert.deepEqual(calls.splice(0), ['notice_task']);
  await openTool('publish');
  page.closeTool();
  await openTool('publish');
  assert.deepEqual(calls.splice(0), ['state']);
  assert.equal(page.data.toolForm.values.staff,'');
  assert.equal(page.data.publishStatus.recipients,0);
  assert.equal(page.data.publishStatus.ready,false);
  page.choosePublishOption(action({key:'scope',value:'all'}));
  assert.equal(page.data.publishStatus.recipients,page.management.publish_staff.length);
  page.choosePublishOption(action({key:'scope',value:'department'}));
  assert.equal(page.data.publishStatus.recipients,0);
  fields({title:'小程序工作台派发', instructions:'验证指定部门', department:'前厅部', ends_at:'00:00'});
  assert.equal(page.data.publishStatus.recipients,2);
  assert.equal(page.data.toolForm.values.position,undefined);
  assert.equal(page.data.publishStatus.invalidTime,true);
  assert.equal(page.data.publishStatus.ready,false);
  fields({ends_at:'20:00'});
  assert.equal(page.data.publishStatus.ready,true);
  await page.saveToolForm();
  assert.equal(page.data.error,'');
  assert.ok((await web('state?list_view=tasks')).tasks.some(row=>row.title === '小程序工作台派发'));
  assert.ok((await web('task_inbox')).entries.some(row=>row.task_title === '小程序工作台派发'));

  calls.length = 0;
  holdCorrection = true;
  const pendingCorrection = openTool('correction');
  assert.deepEqual(calls, ['state','sop_catalog']);
  holdCorrection = false;
  releaseCorrection();
  await pendingCorrection;
  const correctionForm = page.data.toolForm;
  const deadline = correctionForm.sections.find(section=>section.paired);
  assert.deepEqual(deadline.indexes.map(index=>correctionForm.fields[index].key), ['date','ends_at']);
  fields({title:'小程序工作台整改', location:'门岗', inspection_note:'发现问题', instructions:'复位并拍照', staff:guard.staff_id});
  page.setData({issuePhotos:[{path:'test-camera.jpg', capturedAt:new Date(page.now()).toISOString()}]});
  await page.saveToolForm();
  assert.equal(page.data.error,'');
  const correction = (await web('state?list_view=tasks')).tasks.find(row=>row.title === '小程序工作台整改');
  assert.equal((await web('inspection_evidence?task_id=' + correction.id)).photos.length,1);

  await openTool('team');
  assert.equal(page.data.toolRowCount,24);
  assert.equal(page.data.toolRows.length,12);
  assert.equal(page.data.toolOffset,24);
  page.showMoreToolRows();
  assert.equal(page.data.toolRows.length,24);
  await page.moreTeam();
  assert.ok(page.data.toolRowCount > 24);
  assert.equal(new Set(page.data.toolRows.map(row=>row.id)).size,page.data.toolRows.length);
  page.closeTool();

  await openTool('staff');
  assert.ok(page.data.toolRows.some(row=>row.login_account === 'YSAB'));
  page.editStaff(action());
  assert.deepEqual(page.data.toolForm.sections.map(section=>section.name), ['账号资料','岗位与权限']);
  fields({display_name:'演示前台', login_initials:'YSQTA', password:'123456', department:'前厅部', position:'前厅接待'});
  await page.saveToolForm();
  assert.equal(page.data.error,'');
  assert.ok(page.data.toolRows.some(row=>row.login_account === 'YSQTA'));
  page.closeTool();

  await openTool('schedule');
  page.addShift();
  assert.deepEqual(page.data.toolForm.sections.map(section=>section.name), ['班次安排','当班要求']);
  fields({staff:guard.staff_id, date:'2026-12-03', shift:'早班', locations:'门岗\n前厅'});
  await page.saveToolForm();
  assert.equal(page.data.error,'');
  assert.ok(page.data.toolRows.some(row=>row.date === '2026-12-03' && row.position === '安保'));
  page.closeTool();

  await openTool('sop');
  assert.equal(page.data.toolRows.length,12);
  assert.ok(page.data.toolRowCount > 12);
  const hiddenSop = page.toolCatalog.at(-1);
  page.searchTool(action({}, hiddenSop.code));
  assert.ok(page.data.toolRows.some(row=>row.code === hiddenSop.code));
  calls.length = 0;
  await page.openSop(action({code:hiddenSop.code}));
  assert.equal(page.data.error,'');
  assert.ok(page.data.toolDetail.rows.length);
  page.closeTool();
  await page.openSop(action({code:hiddenSop.code}));
  page.closeTool();
  assert.deepEqual(calls.splice(0), ['sop_history']);
  page.closeTool();
  await openTool('performance');
  page.changePerformance(action({month:1}));
  assert.equal(page.data.toolMonth,1);
  await page.logout();
  await page.authenticate(action({}, {account:'YSAB', password:'local-demo-only'}));
  assert.equal(page.data.tab,'home');
  assert.deepEqual(page.data.tools.map(tool=>tool.id),['sop','performance']);
  await web('portal_login', {usr:'YSDZ', pwd:'local-demo-only'});
  await web('create_assessment', {payload:{scope:'person', staff:guard.staff_id, title:'小程序批量照片',
    instructions:'验证批量上传', date:'2026-12-02', ends_at:'18:00', photo_count:1, request_id:'mini-photo-batch'}});
  const assigned = (await mini.get('state',{list_view:'tasks'})).tasks.find(row=>row.title === '小程序批量照片');
  await page.open(action({id:assigned.id}));
  page.setData({photos:[0,1,2].map(index => ({path:'camera-' + index, capturedAt:new Date(page.now()).toISOString()})),
    note:'三个现场角度', verified:true});
  responseOverride = {method:'upload_task_photo_batch', response:{statusCode:502,data:{message:'上传暂时失败'}}};
  await page.submit();
  assert.equal(page.data.photos.length,3);
  assert.equal(page.data.verified,true);
  assert.equal(page.data.task.status,'todo');
  responseOverride = null;
  calls.length = 0;
  await page.submit();
  assert.equal(page.data.error,'');
  assert.equal(calls.filter(method=>method === 'upload_task_photo_batch').length,1);
  assert.equal((await web('evidence?task_id=' + assigned.id + '&offset=0')).photos.length,3);
  await page.readEvidence();
  assert.equal(localFiles.size,3);
  const openDetail = await mini.get('notice_task',{task_id:assigned.id});
  page.renderView({task:{...openDetail,submission_photos_expired:true}});
  assert.equal(page.data.evidenceExpired,true);
  assert.equal(localFiles.size,0);
  page.switchTab(action({tab:'messages'}));
  await page.refresh();
  const unread = page.data.notices.find(entry=>entry.task_id === assigned.id && !entry.is_read);
  assert.ok(unread);
  await page.open(action({id:assigned.id,notice:unread.id}));
  assert.equal(page.data.task.id,assigned.id);
  assert.equal(page.data.busy,false);
  assert.equal(page.data.notices.find(entry=>entry.id === unread.id).is_read,0);
  releaseNotice();
  await noticeRead;
  assert.equal(page.data.notices.find(entry=>entry.id === unread.id).is_read,1);

  page.back();
  responseOverride = {method:'sop_catalog',response:{statusCode:403,data:{message:'无权访问此任务'}}};
  await page.openTool(action({tool:'sop'}));
  assert.equal(page.data.profile.position,'安保');
  assert.equal(page.data.error,'无权访问此任务');
  responseOverride.response.data.message = '请登录';
  await page.retryTool();
  assert.equal(page.data.profile,null);
  assert.equal(page.data.error,'登录已失效，请重新登录');
});

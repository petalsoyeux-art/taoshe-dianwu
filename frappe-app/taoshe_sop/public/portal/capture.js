import {hasWechatCamera, takeWechatPhoto, wechatPosition} from './wechat.js?v=20261202-9';

const outputLimit = 2 * 1024 * 1024;
const zhTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});

export function showPhotos(root, photos, remove, append = false) {
  const start = append ? root.childElementCount : 0;
  if (!append) root.replaceChildren();
  photos.forEach((photo, offset) => {
    const index = start + offset;
    const figure = document.createElement('figure');
    const open = document.createElement('button');
    const image = new Image();
    image.alt = '现场照片 ' + (index + 1);
    image.src = 'data:image/jpeg;base64,' + photo.encoded;
    open.type = 'button';
    open.dataset.view = '';
    open.append(image);
    open.onclick = () => {
      const view = document.createElement('dialog');
      const close = document.createElement('button');
      close.type = 'button';
      close.textContent = '关闭照片';
      close.className = 'quiet';
      close.onclick = () => view.close();
      const enlarged = image.cloneNode();
      enlarged.className = 'full-photo';
      view.append(close, enlarged);
      document.body.append(view);
      view.addEventListener('close', () => view.remove(), {once: true});
      view.showModal();
    };
    figure.append(open);
    if (photo.captured_at) {
      const caption = document.createElement('figcaption');
      caption.textContent = zhTime.format(new Date(photo.captured_at));
      figure.append(caption);
    }
    if (remove) {
      const discard = document.createElement('button');
      discard.type = 'button';
      discard.className = 'quiet';
      discard.textContent = '移除';
      discard.onclick = () => remove(index);
      figure.append(discard);
    }
    root.append(figure);
  });
}

function stamp(source, width, height, at, label) {
  if (!width || !height) throw Error('没有读到照片，请重拍');
  const canvas = document.createElement('canvas');
  const ratio = Math.min(1, 1440 / Math.max(width, height));
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext('2d');
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  const font = Math.max(13, Math.round(canvas.width / 37));
  const bar = Math.round(font * 3.2);
  const top = Math.max(0, canvas.height - bar);
  ctx.fillStyle = '#13251bd9';
  ctx.fillRect(0, top, canvas.width, bar);
  ctx.fillStyle = '#fff';
  ctx.font = font + 'px sans-serif';
  ctx.textBaseline = 'top';
  ctx.fillText(label, font / 2, top + font / 3, canvas.width - font);
  ctx.fillText(zhTime.format(at) + ' 北京时间', font / 2, top + font * 1.7, canvas.width - font);
  for (const quality of [.82, .66, .52, .4]) {
    const encoded = canvas.toDataURL('image/jpeg', quality).split(',')[1];
    if (encoded.length <= 320 * 1024 || (quality === .52 && encoded.length <= 720000)
        || (quality === .4 && encoded.length * .75 <= outputLimit)) {
      return {encoded, captured_at: at.toISOString()};
    }
  }
  throw Error('照片过大，请重拍');
}

function loadPhoto(src) {
  const image = new Image();
  return new Promise((resolve, reject) => {
    image.onload = () => resolve(image);
    image.onerror = () => reject(Error('无法读取相机照片，请重拍'));
    image.src = src;
  });
}

export function camera(root, label, reporter, limit = Infinity) {
  const photos = [];
  root.innerHTML = '<div class="photo-grid"></div><div class="actions"><button class="quiet take" type="button">拍摄现场照片</button>'
    + '<input type="file" accept="image/*" capture="environment" hidden><button class="primary shutter" type="button" hidden>拍摄</button></div>'
    + '<video id="camera-preview" playsinline muted autoplay hidden></video><p class="muted count"></p>';
  const grid = root.querySelector('.photo-grid'), take = root.querySelector('.take');
  const shutter = root.querySelector('.shutter'), video = root.querySelector('video'), file = root.querySelector('input');
  let stream = null, active = true, opening = false;
  function stop() {
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
    video.srcObject = null;
    video.hidden = true;
    shutter.hidden = true;
  }
  function update(changed = false) {
    root.querySelector('.count').textContent = '已拍 ' + photos.length + (Number.isFinite(limit) ? ' / ' + limit : '') + ' 张';
    take.disabled = opening || photos.length >= limit;
    if (changed) {
      const shown = grid.childElementCount;
      const append = shown < photos.length;
      showPhotos(grid, append ? photos.slice(shown) : photos,
        index => { photos.splice(index, 1); update(true); }, append);
      root.dispatchEvent(new Event('photoschange'));
    }
  }
  take.onclick = async () => {
    if (stream) { stop(); return; }
    if (opening || photos.length >= limit) return;
    if (hasWechatCamera()) {
      opening = true;
      update();
      try {
        const src = await takeWechatPhoto();
        if (src && active) {
          const image = await loadPhoto(src);
          if (active && photos.length < limit) {
            photos.push(stamp(image, image.naturalWidth, image.naturalHeight, new Date(), label));
            update(true);
          }
        }
      } catch (error) { if (active) reporter(error.message); }
      finally { opening = false; if (active) update(); }
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) { file.click(); return; }
    opening = true;
    update();
    try {
      const opened = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: 'environment'}}});
      if (!active) { opened.getTracks().forEach(track => track.stop()); return; }
      stream = opened;
      video.srcObject = stream;
      video.hidden = false;
      shutter.hidden = false;
      await video.play();
    } catch (error) {
      stop();
      if (!active) return;
      if (error.name === 'NotAllowedError') reporter('请在手机权限设置中允许此网页使用相机，或用系统相机拍摄。');
      file.click();
    } finally {
      opening = false;
      if (active) update();
    }
  };
  shutter.onclick = () => {
    try {
      if (photos.length >= limit) return;
      photos.push(stamp(video, video.videoWidth, video.videoHeight, new Date(), label));
      stop();
      update(true);
    } catch (error) { reporter(error.message); }
  };
  file.onchange = async () => {
    const chosen = file.files[0];
    file.value = '';
    if (!chosen || photos.length >= limit) return;
    const url = URL.createObjectURL(chosen);
    try {
      const image = await loadPhoto(url);
      if (active && photos.length < limit) {
        photos.push(stamp(image, image.naturalWidth, image.naturalHeight, new Date(), label));
        update(true);
      }
    } catch (error) { reporter(error.message); }
    finally { URL.revokeObjectURL(url); }
  };
  update();
  return {photos, close: () => { active = false; stop(); }};
}

function distance(a, b) {
  const rad = v => v * Math.PI / 180;
  const lat = rad(a.latitude - b.latitude);
  const lng = rad(a.longitude - b.longitude);
  const arc = Math.sin(lat / 2) ** 2
    + Math.cos(rad(a.latitude)) * Math.cos(rad(b.latitude)) * Math.sin(lng / 2) ** 2;
  return 6378137 * 2 * Math.asin(Math.sqrt(Math.max(0, Math.min(1, arc))));
}

const noLocation = '暂未取得手机定位，请确认手机定位已开启，并到门店内信号较好的位置重试';
const staleLocation = '手机未返回实时定位，请确认已开启精确定位，再点「验证手机定位」';

export function browserLocation(geolocation, validate, timeout = 12000) {
  if (!geolocation) throw Error('当前浏览环境无法定位，请用手机打开 HTTPS 工作台');
  return new Promise((resolve, reject) => {
    let watch, done = false, lastError = Error(noLocation);
    const tracking = typeof geolocation.watchPosition === 'function';
    const stop = () => { if (watch !== undefined) geolocation.clearWatch(watch); };
    const finish = (error, fix) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      stop();
      if (error) reject(error);
      else resolve(fix);
    };
    const timer = setTimeout(() => finish(lastError), timeout);
    const receive = position => {
      if (done) return;
      try {
        finish(null, validate(position.coords, position.timestamp));
      } catch (error) {
        lastError = error;
        if (!tracking || error.outside) finish(error);
      }
    };
    const unavailable = error => {
      if (error.code === 1) finish(Error('定位未授权，请开启手机定位并允许网页使用精确位置'));
      else if (!tracking) finish(lastError);
    };
    const options = {enableHighAccuracy: true, maximumAge: 0, timeout};
    try {
      if (tracking) {
        watch = geolocation.watchPosition(receive, unavailable, options);
        if (done) stop();
      } else {
        geolocation.getCurrentPosition(receive, unavailable, options);
      }
    } catch (_) { finish(Error(noLocation)); }
  });
}

function verifiedFix(coords, timestamp, site) {
  const age = Date.now() - timestamp;
  const acquired = performance.now() - Math.max(0, age);
  if (!Number.isFinite(timestamp) || age < -10000 || age > (site?.max_age_s ?? 30) * 1000) {
    throw Error(staleLocation);
  }
  const {latitude, longitude, accuracy} = coords;
  const where = {latitude, longitude, accuracy};
  if (![latitude, longitude, accuracy].every(Number.isFinite) ||
      Math.abs(latitude) > 90 || Math.abs(longitude) > 180) {
    throw Error('手机定位数据无效，请重新获取定位');
  }
  if (site) {
    const meters = distance(where, site);
    if (meters > site.radius_m && accuracy > 0 && accuracy <= site.max_accuracy_m) {
      throw Object.assign(Error('当前位置不在门店照片上传范围内'), {outside: true});
    }
    if (where.accuracy <= 0 || where.accuracy > site.max_accuracy_m || meters + where.accuracy > site.radius_m) {
      throw Error('手机定位精度不足，请在门店内信号较好的位置重试');
    }
  }
  return {where, acquired};
}

async function clockAnchor(readClock, force) {
  const start = performance.now();
  const {server_time_ms: at} = await readClock(force);
  const midpoint = (start + performance.now()) / 2;
  if (!Number.isFinite(at)) throw Error('无法同步定位时间，请稍后重试');
  return {at, midpoint};
}

async function readFix(site) {
  const validate = (coords, timestamp) => verifiedFix(coords, timestamp, site);
  const wechat = await wechatPosition();
  if (wechat) return validate(wechat, Date.parse(wechat.observed_at));
  return browserLocation(navigator.geolocation, validate);
}

async function currentFix(site, readClock, force) {
  const [fix, clock] = await Promise.all([readFix(site), clockAnchor(readClock, force)]);
  // Preserve the fix's original age even when clock synchronization finishes later.
  return {...fix.where, observed_at: new Date(clock.at + fix.acquired - clock.midpoint).toISOString()};
}

export async function authorizePhotoPayload(session, photos, readClock, validate, verifyOnly = false) {
  const selected = photos.slice();
  if (!verifyOnly && !selected.length) return {photos: [], locations: []};
  const grant = async (forceClock = false) => validate({
    photo_count: Math.max(1, selected.length),
    upload_location: await currentFix(session.photo_site, readClock, forceClock),
    ...(verifyOnly ? {verify_only: true} : {}),
  });
  let approval;
  try { approval = await grant(); }
  catch (error) {
    if (!error.message.includes('手机定位已过期')) throw error;
    try { approval = await grant(true); }
    catch (retryError) {
      if (retryError.message.includes('手机定位已过期')) throw Error('定位核验超时，请检查网络后重试');
      throw retryError;
    }
  }
  if (verifyOnly) return approval;
  return {photos: selected.map(photo => photo.encoded),
    locations: selected.map(photo => ({captured_at: photo.captured_at})),
    location_enabled: true, photo_upload_ticket: approval.ticket};
}

export async function stagePhotoPayload(payload, sendBatch, progress) {
  const {photos, locations, photo_upload_ticket: ticket} = payload;
  const count = photos.length;
  const batchBytes = 4 * 1024 * 1024;
  if (photos.reduce((total, photo) => total + photo.length, 0) <= batchBytes * 2) return payload;

  for (let start = 0; start < count;) {
    let end = start + 1;
    let bytes = photos[start].length;
    while (end < count && bytes + photos[end].length <= batchBytes) {
      bytes += photos[end].length;
      end++;
    }
    await sendBatch({ticket, photo_count: count, start, photos: photos.slice(start, end), locations: locations.slice(start, end)});
    progress(end, count);
    start = end;
  }
  return {...payload, photos: [], locations: [], staged_photo_count: count};
}

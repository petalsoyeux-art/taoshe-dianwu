let bridge = null;
let initializing = null;

export function prepareWechat(getConfig) {
  if (!/MicroMessenger/i.test(navigator.userAgent)) return;
  if (!initializing) initializing = initialize(getConfig).catch(() => { bridge = null; initializing = null; });
}

async function initialize(getConfig) {
  const config = await getConfig(location.href.split('#', 1)[0]);
  if (!config.enabled) return;
  if (!window.wx) {
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = 'https://res.wx.qq.com/open/js/jweixin-1.6.0.js';
      script.onload = resolve;
      script.onerror = reject;
      document.head.append(script);
    });
  }
  const wx = window.wx;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(Error('微信相机初始化超时')), 8000);
    wx.ready(() => { clearTimeout(timer); resolve(); });
    wx.error(() => { clearTimeout(timer); reject(Error('微信相机初始化失败')); });
    wx.config({
      appId: config.appId, timestamp: config.timestamp, nonceStr: config.nonceStr,
      signature: config.signature, jsApiList: ['chooseImage','getLocalImgData','getLocation'],
    });
  });
  bridge = wx;
}

function call(name, input, error) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(Error(error)), name === 'chooseImage' ? 180000 : 12000);
    const done = (fn, value) => { clearTimeout(timer); fn(value); };
    try {
      bridge[name]({...input, success: data => done(resolve, data), cancel: () => done(resolve, null),
        fail: () => done(reject, Error(error))});
    } catch (_) { done(reject, Error(error)); }
  });
}

export const hasWechatCamera = () => typeof bridge?.chooseImage === 'function' && typeof bridge?.getLocalImgData === 'function';

export async function takeWechatPhoto() {
  const photo = await call('chooseImage', {count:1, sizeType:['compressed'], sourceType:['camera']}, '微信相机启动失败');
  if (!photo?.localIds?.[0]) return null;
  const data = await call('getLocalImgData', {localId:photo.localIds[0]}, '无法读取微信相机照片');
  const image = (data?.localData || '').replace(/\s/g, '');
  if (!image) throw Error('没有读到照片，请重拍');
  return image.startsWith('data:') ? image.replace(/^data:image\/jgp/i,'data:image/jpeg') : 'data:image/jpeg;base64,' + image;
}

export async function wechatPosition() {
  if (typeof bridge?.getLocation !== 'function') return null;
  try {
    const position = await call('getLocation', {type:'wgs84'}, '暂未取得手机定位');
    if ([position?.latitude,position?.longitude,position?.accuracy].every(Number.isFinite) && position.accuracy > 0) {
      return {latitude:position.latitude,longitude:position.longitude,accuracy:position.accuracy,
        observed_at:new Date().toISOString()};
    }
  } catch (_) {}
  return null;
}

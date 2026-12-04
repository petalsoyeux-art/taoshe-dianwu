const API = '/api/method/taoshe_sop.api.';

function isSessionExpired(error) {
  return error.status === 401 || error.type === 'AuthenticationError' ||
    (error.status === 403 && /请登录|登录已失效|会话凭证不正确|账号尚未配置陶舍酒店员工权限|员工 App 账号已停用/.test(error.message));
}

function selectApiOrigin(platform, {apiOrigin, developmentApiOrigin}) {
  if (apiOrigin) return apiOrigin;
  return platform.getAccountInfoSync?.()?.miniProgram?.envVersion === 'develop' ? developmentApiOrigin || '' : '';
}

function createPortal(platform, apiOrigin) {
  const origin = apiOrigin.replace(/\/$/, '');
  let cookie = '', csrf = '';

  function request(path, data) {
    if (!/^https:\/\/[^/?#]+$/.test(origin) && !/^http:\/\/(?:127\.0\.0\.1|localhost)(?::[0-9]+)?$/.test(origin)) {
      return Promise.reject(new Error('请先配置酒店系统服务地址'));
    }
    return new Promise((resolve, reject) => {
      platform.request({
        url: origin + path,
        method: data === undefined ? 'GET' : 'POST',
        data,
        header: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
          ...(cookie ? {Cookie: cookie} : {}),
          ...(csrf && data !== undefined ? {'X-Frappe-CSRF-Token': csrf} : {}),
        },
        success(response) {
          const body = response.data || {};
          if (response.statusCode < 200 || response.statusCode >= 300 || body.exc) {
            let message = body.message || body.exception || '请求失败，请重试';
            try {
              const messages = JSON.parse(body._server_messages);
              message = JSON.parse(messages[messages.length - 1]).message || message;
            } catch (_) { /* Fall back to the API error. */ }
            reject(Object.assign(new Error(String(message).replace(/<[^>]*>/g, '')),
              {status:response.statusCode, type:body.exc_type}));
            return;
          }
          if (typeof body !== 'object' || Array.isArray(body)) {
            reject(new Error('酒店服务返回异常，请稍后重试'));
            return;
          }
          resolve(response);
        },
        fail(error) {
          const message = /not in domain list|合法域名/i.test(error?.errMsg || '') ?
            '微信尚未允许访问此服务域名，请联系管理员配置 request 合法域名' : '网络连接失败，请重试';
          reject(new Error(message));
        },
      });
    });
  }

  async function get(method, query = {}) {
    const parameters = Object.keys(query).map(key =>
      encodeURIComponent(key) + '=' + encodeURIComponent(query[key])).join('&');
    return (await request(API + method + (parameters ? '?' + parameters : ''))).data.message;
  }

  async function send(method, data = {}) {
    return (await request(API + method, data)).data.message;
  }

  function clear() { cookie = ''; csrf = ''; }

  async function login(account, password) {
    clear();
    const response = await request(API + 'portal_login', {usr: account.trim().toUpperCase(), pwd: password});
    const headers = response.header || {};
    const setCookie = Object.keys(headers).find(key => key.toLowerCase() === 'set-cookie');
    const raw = [].concat(response.cookies || [], setCookie ? headers[setCookie] : []);
    const session = raw.join(',').match(/(?:^|,\s*)(__Host-taoshe-trial|sid)=([A-Za-z0-9_.~-]+)(?=;|,|$)/);
    if (!session) throw new Error('未能建立登录会话，请重新登录');
    cookie = session[1] + '=' + session[2];
    try {
      const profile = await get('bootstrap');
      csrf = profile.csrf;
      return profile;
    } catch (error) {
      clear();
      throw error;
    }
  }

  async function logout() {
    try { await request('/api/method/logout', {}); }
    finally { clear(); }
  }

  return {get, send, login, logout, clear};
}

module.exports = {createPortal, isSessionExpired, selectApiOrigin};

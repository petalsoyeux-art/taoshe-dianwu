import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {authorizePhotoPayload, browserLocation, showPhotos, stagePhotoPayload} from '../taoshe_sop/public/portal/capture.js';

const site = JSON.parse(readFileSync(new URL('../taoshe_sop/photo_site.json', import.meta.url), 'utf8'));
const hotel = {latitude: site.latitude, longitude: site.longitude, accuracy: 8};
const serverTime = Date.parse('2026-12-01T19:51:00+08:00');
const readClock = async () => ({server_time_ms: serverTime});
const image = {encoded: 'sample', captured_at: new Date(serverTime).toISOString()};

function usePosition(t, read) {
  const saved = Object.getOwnPropertyDescriptor(navigator, 'geolocation');
  Object.defineProperty(navigator, 'geolocation', {configurable: true, value: {
    getCurrentPosition: (receive, fail) => read(receive, fail),
  }});
  t.after(() => {
    if (saved) Object.defineProperty(navigator, 'geolocation', saved);
    else delete navigator.geolocation;
  });
}

test('waits for a fresh browser fix and stops watching when it is received', async t => {
  t.mock.method(Date, 'now', () => serverTime - 120000);
  const stopped = [];
  Object.defineProperty(navigator, 'geolocation', {configurable: true, value: {
    watchPosition(receive, _, options) {
      assert.equal(options.maximumAge, 0);
      receive({coords: hotel, timestamp: Date.now() - 90000});
      queueMicrotask(() => receive({coords: hotel, timestamp: Date.now() - 3000}));
      return 1;
    },
    clearWatch: id => stopped.push(id),
  }});
  t.after(() => { delete navigator.geolocation; });

  const payload = await authorizePhotoPayload({photo_site: site}, [image], readClock, proof => {
    assert.equal(proof.photo_count, 1);
    assert.ok(Math.abs(Date.parse(proof.upload_location.observed_at) - (serverTime - 3000)) < 250);
    return {ticket: 'authorized'};
  });
  assert.deepEqual(stopped, [1]);
  assert.deepEqual(payload, {photos: ['sample'], locations: [{captured_at: image.captured_at}],
    location_enabled: true, photo_upload_ticket: 'authorized'});
});

test('rejects expired, outside, imprecise and denied browser locations before uploading', async t => {
  let outcome;
  usePosition(t, (receive, fail) => outcome(receive, fail));
  const session = {photo_site: site};
  const noUpload = () => assert.fail('invalid client fix must not reach preflight');
  for (const [coords, freshness, message] of [
    [hotel, 31000, /未返回实时定位/],
    [{...hotel, longitude: hotel.longitude + .01}, 0, /不在门店/],
    [{...hotel, accuracy: 55}, 0, /精度不足/],
  ]) {
    outcome = receive => receive({coords, timestamp: Date.now() - freshness});
    await assert.rejects(authorizePhotoPayload(session, [image], readClock, noUpload), message);
  }
  outcome = (_, fail) => fail({code: 1});
  await assert.rejects(authorizePhotoPayload(session, [image], readClock, noUpload), /未授权/);
});

test('clears the browser watch when only unusable location fixes arrive', async () => {
  const stopped = [];
  const location = {
    watchPosition(receive) { receive({coords: hotel, timestamp: 0}); return 2; },
    clearWatch: id => stopped.push(id),
  };
  await assert.rejects(browserLocation(location, () => { throw Error('stale sample'); }, 5), /stale sample/);
  assert.deepEqual(stopped, [2]);
});

test('checks location without photos and retries an expired server check with a new fix', async t => {
  let reads = 0;
  usePosition(t, receive => { reads++; receive({coords: hotel, timestamp: Date.now()}); });
  let checks = 0;
  const forceClock = [];
  const trackedClock = force => { forceClock.push(force); return readClock(); };
  const result = await authorizePhotoPayload({photo_site: site}, [], trackedClock, proof => {
    assert.equal(proof.verify_only, true);
    assert.equal(proof.photo_count, 1);
    if (++checks === 1) throw Error('手机定位已过期，请重新获取定位');
    return {verified: true};
  }, true);
  assert.equal(reads, 2);
  assert.equal(checks, 2);
  assert.deepEqual(forceClock, [false, true]);
  assert.deepEqual(result, {verified: true});
});

test('requests a fresh device location while waiting for the server clock', async t => {
  let unlockClock, fixes = 0;
  const clockPending = new Promise(resolve => { unlockClock = resolve; });
  usePosition(t, receive => { fixes++; receive({coords: hotel, timestamp: Date.now()}); });
  const upload = authorizePhotoPayload({photo_site: site}, [image], () => clockPending, () => ({ticket: 'ready'}));
  await Promise.resolve();
  assert.equal(fixes, 1, 'locating must start while the clock request is pending');
  unlockClock({server_time_ms: serverTime});
  assert.equal((await upload).photo_upload_ticket, 'ready');
});

test('batches uploads by bytes and preserves every photo and timestamp in order', async () => {
  const photos = Array.from({length: 9}, (_, index) => String(index).repeat(1024 * 1024));
  const locations = photos.map((_, index) => ({captured_at: new Date(serverTime + index * 1000).toISOString()}));
  const packet = {photos, locations, photo_upload_ticket: 'authorized', location_enabled: true};
  const batches = [], progress = [];
  const staged = await stagePhotoPayload(packet, async batch => batches.push(batch),
    (done, total) => progress.push([done, total]));
  assert.deepEqual(batches.map(batch => batch.start), [0, 4, 8]);
  assert.deepEqual(batches.flatMap(batch => batch.photos), photos);
  assert.deepEqual(batches.flatMap(batch => batch.locations), locations);
  assert.ok(batches.every(batch => batch.photo_count === 9 && batch.ticket === 'authorized'));
  assert.deepEqual(progress, [[4, 9], [8, 9], [9, 9]]);
  assert.deepEqual(staged, {...packet, photos: [], locations: [], staged_photo_count: 9});

  const small = {...packet, photos: Array(25).fill('sample'), locations: Array(25).fill(locations[0])};
  assert.strictEqual(await stagePhotoPayload(small, () => assert.fail('small uploads can stay inline')), small);
});

test('the next evidence page appends its photos and keeps the running photo numbers', t => {
  class Element {
    children = [];
    dataset = {};
    get childElementCount() { return this.children.length; }
    append(node) { this.children.push(node); }
    replaceChildren() { this.children = []; }
  }
  globalThis.Image = Element;
  globalThis.document = {createElement: () => new Element()};
  t.after(() => { delete globalThis.Image; delete globalThis.document; });
  const grid = new Element();
  showPhotos(grid, Array(4).fill(image));
  showPhotos(grid, [image, image], null, true);
  assert.equal(grid.childElementCount, 6);
  assert.equal(grid.children[5].children[0].children[0].alt, '现场照片 6');
});

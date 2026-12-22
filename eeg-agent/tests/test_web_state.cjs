// Targeted privacy/race regressions against actual frontend functions.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const source = fs.readFileSync(path.join(__dirname,'../eeg_memory/web/workbench.js'),'utf8');
const prefix = source.slice(0,source.indexOf("document.addEventListener('click'"));
const local = new Map();
const timers = [];
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
const test = new AsyncFunction('assert','localStorage','window','performance','crypto',`${prefix}
  render = () => {};
  event = () => {};
  go = () => {};
  api = async () => ({...defaults, model:'deepseek-pro', budget:11, memory:false});
  await setAccount({email:'a@example.invalid', name:'A'});
  state.capture.subject = 'ACCOUNT-A-RECORD';
  state.capture.duration = 10;
  analyze();
  assert.equal(state.analyzing,true);
  await setAccount({email:'b@example.invalid', name:'B'});
  assert.equal(state.capture.subject,'EEG-001');
  assert.equal(state.capture.duration,0);
  assert.equal(state.result,null);
  assert.equal(state.analyzing,false);
  window.flush();
  assert.equal(state.result,null,'prior-account pending analysis must not reappear');
  state.capture.subject='B-RECORD';
  await setAccount({email:'b@example.invalid', name:'B'});
  assert.equal(state.capture.subject,'B-RECORD','same-account refresh keeps working session');
  await setAccount(null);
  assert.equal(state.capture.subject,'EEG-001');
  assert.equal(state.events.length,1);
  console.log('PASS: account isolation, pending analysis cancellation, same-account refresh, logout reset');

  analyze();
  window.flush();
  generateReport();
  const example = state.reports[0];
  assert.equal(example.origin,'合成示例');
  assert.equal(example.captureId,null);
  assert.doesNotMatch(sessionPanel(), /<li class="done"><span>03/);

  startCapture('FIRST-RECORD');
  const captureId = state.capture.id;
  performance.at += 7300;
  stopCapture();
  analyze();
  window.flush();
  generateReport();
  const captured = state.reports[0];
  assert.equal(captured.origin,'合成采集');
  assert.equal(captured.captureId,captureId);
  assert.equal(captured.sampleRate,256);
  assert.equal(captured.firstSample,588);
  assert.equal(captured.endSample,1868);
  assert.equal(captured.samples,1280);
  assert.match(sessionPanel(), /<li class="done"><span>03/);
  assert.ok(reportContent(captured).includes(captureId));
  assert.ok(reportContent(captured).includes('[588, 1868)'));

  startCapture('SECOND-RECORD');
  assert.notEqual(state.capture.id,captureId);
  assert.doesNotMatch(sessionPanel(), /<li class="done"><span>03/);
  loadReports();
  assert.equal(state.reports[0].captureId,captureId);
  assert.ok(reportContent({...captured, sampleRate:undefined, captureId:undefined}).includes('窗口样本索引未记录'));
  console.log('PASS: example origin, capture-specific report, exact sample range, and legacy report rendering');
`);
test(assert, {getItem:k=>local.get(k)??null,setItem:(k,v)=>local.set(k,v)},
  {setTimeout:fn=>timers.push(fn),flush:()=>{while(timers.length) timers.shift()();}},
  {at:1000,now(){return this.at;}}, require('node:crypto').webcrypto)
  .catch(error=>{console.error(error);process.exitCode=1;});

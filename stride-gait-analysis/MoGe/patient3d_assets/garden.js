/*
 * Three.js AnimationMixer / GLTFLoader integration adapted from the r170
 * skeletal-animation blending example. Three.js authors, MIT; full notice in
 * vendor/LICENSE-three.txt. Character and authored animations: Kay Lousberg,
 * KayKit Adventurers 1.0, CC0; notice in vendor/LICENSE-KayKit.txt.
 * The Qt event adapter, bilateral step rewards and garden UI are Stride-specific.
 */
import * as THREE from './vendor/three.module.js';
import { GLTFLoader } from './vendor/loaders/GLTFLoader.js';
import { PatientAudio } from './patient_audio.js';

const $ = (id) => document.getElementById(id);
const clamp = THREE.MathUtils.clamp;
const state = { session:null, status:'idle', cycles:0, steps:0, coins:0, goal:80, pair:null, reference:null, reference_cycles:5, affected_side:null, cue:'', pending_side:null, next_coin_step:2 };
state.training_score=null;state.pickup_sound_enabled=true;
const diagnostics = { ready:false, errors:[], modelLoaded:false, frameCount:0, trackCounts:[], collected:0, rewardSteps:[] };
let sequence = -1;
let avatar = null;
let qtBridge = null;
const audio=new PatientAudio((request,kind,status,detail)=>{
  if(qtBridge) qtBridge.audioResult(request.session,request.request_id,kind,status,detail);
});
let distance = 0;
let displayedCoins = 0;
let displayedSteps = 0;
let displayedPendingSide = null;
let nextCoinStep = 2;
let move = null;
let queue = [];
let toastUntil = 0;
const STEP_DISTANCE = 0.82;
const STEP_SECONDS = 0.55;
const particles = [];
const actorScale = 1.85;

function fail(error) {
  const message = String(error && error.message || error);
  diagnostics.errors.push(message);
  console.error(message);
  $('loading').classList.add('loaded');
  $('error').hidden = false;
  $('error').textContent = '三维画面暂时无法启动。请确认显卡支持 WebGL 2，并重新打开患者窗口。详情：' + message;
}
window.addEventListener('error', (event) => fail(event.error || event.message));
window.addEventListener('unhandledrejection', (event) => fail(event.reason));

const scene = new THREE.Scene();
scene.background = new THREE.Color('#e9f0e6');
scene.fog = new THREE.Fog('#e9f0e6', 18, 62);
const camera = new THREE.PerspectiveCamera(35, innerWidth / innerHeight, 0.1, 110);
const renderer = new THREE.WebGLRenderer({ antialias:true, alpha:false });
renderer.setPixelRatio(Math.min(devicePixelRatio, 1.5));
renderer.setSize(innerWidth, innerHeight);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.25;
$('world').appendChild(renderer.domElement);
scene.add(new THREE.HemisphereLight('#fff8de', '#8aab91', 2.7));
const sunlight = new THREE.DirectionalLight('#fff5da', 3.2);
sunlight.position.set(-5, 10, 7);
sunlight.castShadow = true;
sunlight.shadow.mapSize.set(2048, 2048);
Object.assign(sunlight.shadow.camera, { left:-12, right:12, top:13, bottom:-13, near:1, far:35 });
sunlight.shadow.normalBias = 0.035;
sunlight.shadow.bias = -0.0001;
scene.add(sunlight);
const rim = new THREE.DirectionalLight('#e9f6ee', 1.3);
rim.position.set(5, 4, -8);
scene.add(rim);

const material = (color, roughness=0.9) => new THREE.MeshStandardMaterial({ color, roughness, metalness:0 });
const grassMaterial = material('#abc59c');
const ground = new THREE.Mesh(new THREE.PlaneGeometry(240, 240), grassMaterial);
ground.rotation.x = -Math.PI / 2;
ground.receiveShadow = true;
scene.add(ground);
const path = new THREE.Mesh(new THREE.PlaneGeometry(4.9, 220), material('#d8c8a2'));
path.rotation.x = -Math.PI / 2;
path.position.set(0, 0.012, -75);
path.receiveShadow = true;
scene.add(path);

// Reusable environment geometry; the artist-made rig remains the focal point.
const paving = [];
const pavingGeo = new THREE.BoxGeometry(4.76, 0.035, STEP_DISTANCE*0.94);
const pavingMats = ['#e5d8b8','#e0d2ae','#e9dcc0'].map((color) => material(color));
for (let i=0; i<80; i++) {
  const mesh = new THREE.Mesh(pavingGeo, pavingMats[i%3]);
  mesh.receiveShadow = true;
  scene.add(mesh);
  paving.push(mesh);
}
const treeTrunk = new THREE.CylinderGeometry(0.10, 0.17, 1.8, 7);
const treeCrown = new THREE.IcosahedronGeometry(1, 1);
const trees = [];
const crowns = ['#87aa7f','#729c79','#8eaf85','#99b488'].map((c) => material(c));
const trunkMat = material('#ad9875');
for (let i=0; i<44; i++) {
  const group = new THREE.Group();
  const trunk = new THREE.Mesh(treeTrunk, trunkMat);
  trunk.position.y = 0.9;
  const crown = new THREE.Mesh(treeCrown, crowns[i%4]);
  crown.position.y = 2.5;
  crown.scale.set(1.15, 1.8 + (i%3)*0.2, 1.15);
  crown.castShadow = i<20;
  trunk.castShadow = i<20;
  group.add(trunk, crown);
  const side = i%2 ? -1 : 1;
  group.position.x = side*(4.4 + ((i*17)%13)*0.44);
  group.scale.setScalar(0.8 + (i%5)*0.14);
  group.userData.baseZ = -i*1.65 + 10;
  scene.add(group);
  trees.push(group);
}
const flowerGeo = new THREE.IcosahedronGeometry(0.085, 0);
const flowers = new THREE.InstancedMesh(flowerGeo, material('#eacb86'), 320);
const dummy = new THREE.Object3D();
const flowerColors = ['#edd69b','#e5bac2','#c8c2df','#f3ebc6'].map((c) => new THREE.Color(c));
for (let i=0; i<320; i++) {
  const side = i%2 ? -1 : 1;
  dummy.position.set(side*(2.28+((i*29)%17)*0.11),0.12+((i*7)%4)*0.025,-i*0.18);
  dummy.scale.setScalar(0.8+(i%5)*0.1);
  dummy.updateMatrix();
  flowers.setMatrixAt(i,dummy.matrix);
  flowers.setColorAt(i,flowerColors[i%4]);
}
scene.add(flowers);
const stones = [];
const stoneGeo = new THREE.DodecahedronGeometry(0.32, 0);
for (let i=0; i<32; i++) {
  const stone = new THREE.Mesh(stoneGeo, material(i%2 ? '#bcc1a5':'#b0b99c'));
  stone.position.x = (i%2 ? -1:1)*(2.4+(i%3)*0.3);
  stone.position.y = 0.10;
  stone.scale.set(1,0.58,0.8);
  stone.userData.baseZ = -i*1.65+6;
  stone.receiveShadow = true;
  scene.add(stone);stones.push(stone);
}
const sign = new THREE.Group();
const post = new THREE.Mesh(new THREE.BoxGeometry(0.12,1.65,0.12),material('#a7906d'));
post.position.y=0.825;
const board = new THREE.Mesh(new THREE.BoxGeometry(0.84,0.34,0.08),material('#b79d72'));
board.position.set(0.19,1.45,0);
sign.add(post,board);sign.position.set(-2.7,0,-6);scene.add(sign);

const coinMaterial = new THREE.MeshStandardMaterial({color:'#e7bb55',metalness:0.65,roughness:0.28});
const coinFace = new THREE.MeshStandardMaterial({color:'#f7dc83',metalness:0.45,roughness:0.35});
const coinRingGeo = new THREE.TorusGeometry(0.20,0.03,8,24);
const coinDiscGeo = new THREE.CylinderGeometry(0.18,0.18,0.025,24);
const ghostMaterial = new THREE.MeshBasicMaterial({color:'#ffe69a',transparent:true,opacity:0.72,depthTest:false,depthWrite:false,toneMapped:false});
const ghostFaceMaterial = new THREE.MeshBasicMaterial({color:'#ffe19a',transparent:true,opacity:0.14,depthTest:false,depthWrite:false,toneMapped:false});
const coins = [];
for (let i=0;i<24;i++) {
  const group = new THREE.Group();
  const ring = new THREE.Mesh(coinRingGeo,coinMaterial);
  const disc = new THREE.Mesh(coinDiscGeo,coinFace);
  disc.rotation.x=Math.PI/2;
  const ghost=new THREE.Group();
  const outline=new THREE.Mesh(coinRingGeo,ghostMaterial);
  const face=new THREE.Mesh(coinDiscGeo,ghostFaceMaterial);face.rotation.x=Math.PI/2;
  outline.renderOrder=100;face.renderOrder=99;
  ghost.add(outline,face);ghost.visible=false;
  group.userData.ghost=ghost;
  group.add(ring,disc,ghost);scene.add(group);coins.push(group);
}
const particleGeo = new THREE.IcosahedronGeometry(0.035,0);
function collectCoin(coinId,stepOrdinal,position) {
  displayedCoins = coinId;
  diagnostics.collected++;
  diagnostics.rewardSteps.push(stepOrdinal);
  if(qtBridge) qtBridge.coinCollected(state.session,coinId,stepOrdinal);
  $('coin-toast').classList.add('visible');
  $('coin-toast').classList.remove('compact');
  toastUntil=performance.now()+850;
  for(let i=0;i<9;i++) {
    const mesh = new THREE.Mesh(particleGeo,coinMaterial);
    mesh.position.copy(position);
    scene.add(mesh);
    particles.push({mesh,age:0,v:new THREE.Vector3(Math.sin(i*2.4)*0.7,1.1+(i%3)*0.2,Math.cos(i*2.4)*0.6)});
  }
  updateHud();
}

// One complete authored full-body clip. Each observed foot event advances
// half a walk loop and one cell; two different feet complete a coin reward.
// No per-frame landmark retargeting, separate limb clocks or synthetic steps.
class WalkingCharacter {
  constructor(gltf) {
    this.model=gltf.scene;
    this.legMeshes=[];
    this.meshes=[];
    this.weight=0;
    this.phase=0;
    this.model.traverse((node)=>{
      if(/Knife|Crossbow|Throwable|Rogue_Cape/i.test(node.name)) node.visible=false;
      if(node.isMesh) {node.castShadow=true;node.receiveShadow=true;}
      if(node.isSkinnedMesh && /Rogue_Leg(Left|Right)/i.test(node.name)) this.legMeshes.push(node);
    });
    this.model.traverseVisible((node)=>{if(node.isMesh) this.meshes.push(node);});
    scene.add(this.model);
    const walk=THREE.AnimationClip.findByName(gltf.animations,'Walking_A');
    const idle=THREE.AnimationClip.findByName(gltf.animations,'Idle');
    if(!walk || !idle) throw new Error('缺少作者提供的步行或站立动画');
    this.duration=walk.duration;
    this.mixer=new THREE.AnimationMixer(this.model);
    this.walking=this.mixer.clipAction(walk).play();
    this.walking.paused=true;
    this.walking.setEffectiveWeight(0);
    this.standing=this.mixer.clipAction(idle).play();
    this.standing.setEffectiveWeight(1);
    diagnostics.trackCounts=[walk.tracks.length];
    this.mixer.update(0);
    this.model.updateMatrixWorld(true);
    const box=new THREE.Box3();
    this.meshes.forEach((node)=>{
      if(node.isSkinnedMesh) node.computeBoundingBox();
      else node.geometry.computeBoundingBox();
      box.union((node.boundingBox||node.geometry.boundingBox).clone().applyMatrix4(node.matrixWorld));
    });
    const scale=actorScale/(box.max.y-box.min.y);
    this.model.scale.setScalar(scale);
    this.model.position.y=-box.min.y*scale+0.015;
    this.model.rotation.y=Math.PI;
    diagnostics.modelLoaded=true;
  }
  advance(dt,moving,phase) {
    this.phase=phase;
    this.weight+=((moving?1:0)-this.weight)*(1-Math.exp(-dt/0.12));
    this.walking.setEffectiveWeight(this.weight);
    this.standing.setEffectiveWeight(1-this.weight);
    this.walking.time=(phase%1)*this.duration;
    this.mixer.update(dt);
    this.model.updateMatrixWorld(true);
    let sole=Infinity;
    this.legMeshes.forEach((mesh)=>{
      mesh.computeBoundingBox();
      sole=Math.min(sole,mesh.boundingBox.clone().applyMatrix4(mesh.matrixWorld).min.y);
    });
    if(Number.isFinite(sole)) this.model.position.y+=0.015-sole;
  }
  reset() { this.phase=0;this.weight=0; }
}

function resetVisual(snapshot) {
  audio.stopAll();
  Object.assign(state,{reference_cycles:5,affected_side:null},snapshot);
  audio.setCoinEnabled(state.pickup_sound_enabled);
  queue=[];move=null;
  distance=state.steps*STEP_DISTANCE;displayedSteps=state.steps;displayedCoins=state.coins;
  displayedPendingSide=state.pending_side;nextCoinStep=state.next_coin_step;
  diagnostics.collected=0;diagnostics.rewardSteps=[];
  particles.forEach((p)=>scene.remove(p.mesh));particles.length=0;
  if(avatar) avatar.reset();
  $('coin-toast').classList.remove('visible');
  updateHud();
}
function dispatch(envelope) {
  if(envelope.schema!==2 || envelope.seq<=sequence) return;
  const kind=envelope.kind,data=envelope.data;
  if(kind==='reset'||kind==='begin'||kind==='snapshot') {
    sequence=envelope.seq;resetVisual(data);
    audio.prepare().then(()=>{
      if(qtBridge) qtBridge.audioResult(envelope.session,0,'engine','ready','cached_local_audio');
    }).catch((error)=>{
      if(qtBridge) qtBridge.audioResult(envelope.session,0,'engine','error',String(error));
    });
    return;
  }
  if(envelope.session!==state.session) return;
  sequence=envelope.seq;
  if(kind==='cycle') {state.cycles=data.cycles;state.pair=data.pair;state.reference=data.reference;}
  if(kind==='steps') {
    for(const step of data.steps) {
      if(step.ordinal>state.steps) {state.steps=step.ordinal;state.pending_side=step.pending_side;state.next_coin_step=step.next_coin_step;queue.push(step);}
    }
    state.coins=data.coins;
  }
  if(kind==='cue') {state.cue=data.text;$('coin-toast').classList.remove('compact');}
  if(kind==='training_score') state.training_score=data;
  if(kind==='training_reference') state.reference_cycles=[5,10].includes(data.cycles)?data.cycles:5;
  if(kind==='affected_side') state.affected_side=['left','right'].includes(data.side)?data.side:null;
  if(kind==='pickup_sound_setting') {state.pickup_sound_enabled=data.enabled;audio.setCoinEnabled(data.enabled);}
  if(kind==='coin_audio') {audio.playCoin({...data,session:envelope.session});return;}
  if(kind==='voice_audio') {audio.playVoice({...data,session:envelope.session});return;}
  if(kind==='coin_audio_stop') {audio.stopCoins();return;}
  if(kind==='voice_audio_stop') {audio.stopVoice(data.request_id);return;}
  if(kind==='pause'||kind==='finish') {
    audio.stopAll();
    state.status=kind==='finish'?'finished':'paused';
    queue=[];move=null;distance=state.steps*STEP_DISTANCE;displayedSteps=state.steps;displayedCoins=state.coins;
  displayedPendingSide=state.pending_side;nextCoinStep=state.next_coin_step;
  }
  updateHud();
}

function placeReferenceLines() {
  const maximum=state.pair?Math.max(...state.pair,state.reference||0)*1.32:1;
  for(const side of ['left','right']) {
    const line=$(side+'-reference-line');
    line.style.display=state.reference?'block':'none';
    if(state.reference) {
      const chart=$(side+'-chart').getBoundingClientRect();
      const space=$(side+'-bar').parentElement.getBoundingClientRect();
      line.style.bottom='';
      line.style.top=(space.bottom-chart.top-space.height*state.reference/maximum-1)+'px';
      const window=[5,10].includes(state.reference_cycles)?state.reference_cycles:5;
      $(side+'-reference-label').textContent=(state.cycles<=window?'近':'前')+window+'周期 '+state.reference.toFixed(2)+' s';
      line.title=state.cycles<=window?'尝试期已完成周期的双侧平均支撑时间':'当前周期之前'+window+'个周期的双侧平均支撑时间，每周期更新';
    }
  }
}
function updateHud() {
  $('steps').textContent=displayedSteps;
  $('coins').textContent=displayedCoins;
  const scores=state.training_score;
  for(const type of ['recent','stage']) {
    const item=scores&&scores[type],value=item?item.score_100:null;
    $(type+'-score').textContent=value!==null&&value!==undefined?Math.round(value):'—';
    $(type+'-score-card').classList.toggle('pending',value===null||value===undefined);
  }
  const recent=scores&&scores.recent,stage=scores&&scores.stage;
  $('recent-score-status').textContent=recent&&recent.status==='scored'?'近 '+scores.window+' 周期参考':'准备 '+(recent?recent.history_count:0)+'/'+(scores?scores.window:5);
  $('stage-score-status').textContent=stage&&stage.reference_seconds!==null?'目标 '+stage.reference_seconds.toFixed(2)+' s':'目标未设置';
  $('recent-score-card').title=recent&&recent.baseline_seconds!==null?'本周期相对此前 '+scores.window+' 个完整周期；参考 '+recent.baseline_seconds.toFixed(3)+' s':'先积累历史，再对下一个完整周期评分';
  $('stage-score-card').title=stage&&stage.source?'目标来源：'+stage.source:'医生端可设置阶段目标；未设置时不生成阶段分';
  $('sound-toggle').textContent=state.pickup_sound_enabled?'♪':'♩';
  $('sound-toggle').title=state.pickup_sound_enabled?'拾取音效：开':'拾取音效：关';
  $('sound-toggle').setAttribute('aria-label',$('sound-toggle').title);
  $('sound-toggle').setAttribute('aria-pressed',String(state.pickup_sound_enabled));
  $('progress').style.width=Math.min(100,displayedSteps/state.goal*100)+'%';
  $('connection').textContent=state.preview?'外观预览 · 未连接测量':state.status==='running'?'正在跟随脚步':state.status==='finished'?'本次训练已结束':state.status==='paused'?'已暂停':'等待医生开始';
  $('connection').classList.toggle('running',state.status==='running');
  $('journey-caption').textContent=state.status==='finished'?'完成 '+displayedSteps+' 步，收获 '+displayedCoins+' 枚金币。':displayedPendingSide?(displayedPendingSide==='left'?'左脚已完成，接着迈出右脚。':'右脚已完成，接着迈出左脚。'):'第一格迈步，第二格收获金币。';
  const referenceCycles=[5,10].includes(state.reference_cycles)?state.reference_cycles:5;
  const trial=!state.reference||state.cycles<=referenceCycles;
  $('phase-badge').textContent=state.cycles?(trial?'尝试 '+Math.min(referenceCycles,state.cycles)+'/'+referenceCycles:'训练中'):'准备中';
  $('phase-badge').classList.toggle('trial',trial&&state.cycles>0);
  const maximum=state.pair?Math.max(...state.pair,state.reference||0)*1.32:1;
  for(let side=0;side<2;side++) {
    const name=side===0?'left':'right',value=state.pair&&state.pair[side];
    const affected=state.affected_side===name;
    $(name+'-affected-mark').hidden=!affected;
    $(name+'-panel').setAttribute('aria-label',(side===0?'左脚':'右脚')+'支撑时间反馈'+(affected?'，患侧':''));
    $(name+'-value').textContent=value?value.toFixed(2):'—';
    $(name+'-bar').style.height=value?value/maximum*100+'%':'0';
    $(name+'-bar').style.background=trial?'#a8c7dc':value>state.reference*1.10?'#eab8b1':value<state.reference*.90?'#ecd99d':'#a9c7a2';
    $(name+'-cycles').textContent=state.cycles?'已记录 '+state.cycles+' 个周期':'等待第一个完整周期';
  }
  placeReferenceLines();
  const instruction=state.preview?'这是外观预览，尚未连接患者数据。':state.cue||(state.status==='finished'?'今天的旅程完成啦，辛苦了。':state.status==='running'?(state.reference?'步伐很好，轻松向前。':'找到舒服的节奏，稳稳向前。'):'等医生准备好，我们一起出发。');
  $('prompt-text').textContent=instruction;
  $('prompt-detail').textContent=state.cue?'跟随提示调整脚步，不用着急。':'左右脚各走一步，完成一组收获金币。';
  $('prompt').classList.toggle('correction',Boolean(state.cue));
  $('live-cue').hidden=!state.cue;
  $('live-cue').textContent=state.cue;
}

const layout={actor:null,left:null,right:null};
const worldToClip=new THREE.Matrix4();
function pixel(point) {
  const p=point.clone().project(camera);
  return {x:(p.x+1)*innerWidth/2,y:(1-p.y)*innerHeight/2};
}
function actorRect() {
  const points=[];
  for(const x of [-0.45,0.45]) for(const y of [0,actorScale]) for(const z of [-0.22,0.22]) points.push(pixel(new THREE.Vector3(x,y,z)));
  const top=pixel(new THREE.Vector3(0,actorScale,0)).y-8;
  const bottom=pixel(new THREE.Vector3(0,0,0)).y+8;
  return {left:Math.min(...points.map((p)=>p.x))-12,right:Math.max(...points.map((p)=>p.x))+12,top,bottom,height:bottom-top};
}
function feedbackLayout() {
  camera.updateMatrixWorld(true);
  // The enlarged progress card needs real space above the avatar. Shift the
  // camera's composition, keeping the model and its walking scale unchanged.
  const journeyBottom=document.querySelector('.journey').getBoundingClientRect().bottom;
  const promptTop=$('prompt').getBoundingClientRect().top;
  const previousShift=camera.view&&camera.view.enabled?-camera.view.offsetY:0;
  const projected=actorRect();
  const shift=clamp(journeyBottom+12-(projected.top-previousShift),0,
                    Math.max(0,promptTop-18-(projected.bottom-previousShift)));
  if(Math.abs(shift-previousShift)>.1) {
    if(shift>.1) camera.setViewOffset(innerWidth,innerHeight,0,-shift,innerWidth,innerHeight);
    else camera.clearViewOffset();
  }
  worldToClip.multiplyMatrices(camera.projectionMatrix,camera.matrixWorldInverse);
  layout.actor=actorRect();
  const edge=innerWidth<=800?18:Math.max(28,(innerWidth-1760)/2+28);
  const width=clamp(innerWidth*0.195,172,330);
  const upper=journeyBottom+18;
  const lower=promptTop-22;
  const height=Math.min(lower-upper,Math.max(300,layout.actor.height*1.18));
  const top=clamp(layout.actor.top-(height-layout.actor.height)/2,upper,Math.max(upper,lower-height));
  let changed=false;
  for(const side of ['left','right']) {
    const panel=$(side+'-panel');
    const desired={top:top+'px',height:height+'px',width:width+'px',[side]:edge+'px'};
    for(const [key,value] of Object.entries(desired)) if(panel.style[key]!==value) {panel.style[key]=value;changed=true;}
    const box=panel.getBoundingClientRect();
    layout[side]={left:box.left,right:box.right,top:box.top,bottom:box.bottom,height:box.height,width:box.width};
  }
  if(changed) placeReferenceLines();
}
function positionCoins(now) {
  if(!layout.actor) return;
  const focal=innerHeight/(2*Math.tan(THREE.MathUtils.degToRad(camera.fov/2)));
  const headerBottom=document.querySelector('.journey').getBoundingClientRect().bottom;
  const footerTop=$('prompt').getBoundingClientRect().top;
  coins.forEach((coin,i)=>{
    const ordinal=nextCoinStep+i*2;
    // Coins sit on the CENTER of the path, in front of the avatar. The
    // highlighted outline keeps the next collectible readable through a body
    // occlusion; it no longer detours into a side lane.
    coin.position.set(0,0.55+Math.sin(now*1.7+i)*0.018,distance-ordinal*STEP_DISTANCE);
    coin.lookAt(camera.position);
    coin.rotateY(Math.sin(now*0.8+i)*0.12);
    const screen=pixel(coin.position);
    const depth=-coin.position.clone().applyMatrix4(camera.matrixWorldInverse).z;
    const rawRadius=0.24*focal/depth;
    const available=Math.min(screen.x-layout.left.right-10,layout.right.left-screen.x-10,
                            screen.y-headerBottom-10,footerTop-screen.y-10);
    const scale=clamp(available/rawRadius,0,1);
    coin.scale.setScalar(scale);
    const radius=rawRadius*scale;
    coin.userData.ordinal=ordinal;coin.userData.screen=screen;coin.userData.radius=radius;
    coin.visible=depth>0&&available>=12;
    const body=layout.actor;
    coin.userData.ghost.visible=i===0&&screen.x+radius>body.left&&screen.x-radius<body.right&&screen.y+radius>body.top&&screen.y-radius<body.bottom;
  });
  const cue=$('live-cue');
  if(!cue.hidden) {
    const coin=coins[0],point=coin.userData.screen,radius=coin.userData.radius;
    const height=cue.getBoundingClientRect().height;
    const minimum=headerBottom+10+height/2,maximum=footerTop-10-height/2;
    let center=clamp(innerHeight*0.36,minimum,maximum);
    cue.style.top=center+'px';
    const box=cue.getBoundingClientRect();
    if(coin.visible&&point.x+radius>box.left&&point.x-radius<box.right&&point.y+radius>box.top&&point.y-radius<box.bottom) {
      const above=point.y-radius-14-height/2,below=point.y+radius+14+height/2;
      if(above>=minimum) center=clamp(above,minimum,maximum);
      else if(below<=maximum) center=clamp(below,minimum,maximum);
      cue.style.top=center+'px';
    }
  } else cue.style.top='';
  // Long spoken instructions can make the footer taller. Place the reward
  // in available space instead of covering a score, prompt or collectible.
  const toast=$('coin-toast');
  if(!toast.classList.contains('visible')) return;
  const width=toast.offsetWidth,height=toast.offsetHeight;
  const coin=coins[0],point=coin.userData.screen,radius=coin.userData.radius;
  const cueBox=cue.hidden?null:cue.getBoundingClientRect();
  const blocks=[layout.left,layout.right,
    {...layout.actor,top:layout.actor.top+8,bottom:layout.actor.bottom-8}];
  if(cueBox) blocks.push(cueBox);
  if(coin.visible) blocks.push({left:point.x-radius,right:point.x+radius,top:point.y-radius,bottom:point.y+radius});
  const margin=innerHeight<=760?3:10;
  const centers=[innerWidth/2,(layout.left.right+layout.actor.left)/2,(layout.actor.right+layout.right.left)/2];
  const placement=(w,h)=>{
    for(const top of [footerTop-margin-h,cueBox?cueBox.top-14-h:0,headerBottom+12]) {
      for(const center of centers) {
        if(center-w/2<8||center+w/2>innerWidth-8||top<headerBottom+margin||top+h>footerTop-margin) continue;
        if(!blocks.some((b)=>center+w/2>b.left&&center-w/2<b.right&&top+h>b.top&&top<b.bottom)) return {center,top};
      }
    }
    return null;
  };
  let spot=placement(width,height);
  if(!spot&&!toast.classList.contains('compact')) {
    toast.classList.add('compact');
    spot=placement(toast.offsetWidth,toast.offsetHeight);
  }
  toast.style.visibility=spot?'visible':'hidden';
  if(spot) {toast.style.left=spot.center+'px';toast.style.top=spot.top+'px';}
}

function animateTravel(dt,now) {
  let available=state.status==='running'?dt:0;
  while(available>0&&(move||queue.length)) {
    if(!move) {
      move={step:queue.shift(),from:distance,age:0};
      if(move.step.coin!==null) nextCoinStep=move.step.ordinal;
      else if(move.step.ordinal>=nextCoinStep) nextCoinStep=move.step.next_coin_step;
    }
    const consumed=Math.min(available,STEP_SECONDS-move.age);
    move.age+=consumed;available-=consumed;
    const t=Math.min(1,move.age/STEP_SECONDS);
    distance=move.from+(move.step.ordinal*STEP_DISTANCE-move.from)*t;
    if(t>=1-1e-8) {
      displayedSteps=move.step.ordinal;
      displayedPendingSide=move.step.pending_side;
      if(move.step.coin!==null) collectCoin(move.step.coin,move.step.ordinal,coins[0].position.clone());
      nextCoinStep=move.step.next_coin_step;
      move=null;updateHud();
    }
  }
  if(now*1000>toastUntil) $('coin-toast').classList.remove('visible');
  const first=Math.floor(distance/STEP_DISTANCE)-6;
  paving.forEach((stone,i)=>{
    const ordinal=first+i;
    stone.position.set(0,0.031,distance-ordinal*STEP_DISTANCE);
    stone.material=pavingMats[Math.abs(ordinal)%2];
  });
  trees.forEach((tree)=>tree.position.z=((tree.userData.baseZ+distance+85)%85)-70);
  stones.forEach((stone)=>stone.position.z=((stone.userData.baseZ+distance+60)%60)-51);
  flowers.position.z=distance%8;
  sign.position.z=((distance+20)%38)-18;
  positionCoins(now);
  for(let i=particles.length-1;i>=0;i--) {
    const p=particles[i];p.age+=dt;p.v.y-=dt*2;p.mesh.position.addScaledVector(p.v,dt);p.mesh.scale.setScalar(Math.max(0,1-p.age/0.65));
    if(p.age>0.65) {scene.remove(p.mesh);particles.splice(i,1);}
  }
}
const cameraTarget=new THREE.Vector3();
function updateCamera(dt) {
  const portrait=innerWidth/innerHeight<1;
  const position=new THREE.Vector3(2.7,2.1,portrait?8.0:5.8);
  camera.position.lerp(position,1-Math.exp(-dt/0.35));
  cameraTarget.lerp(new THREE.Vector3(0,0.9,0),1-Math.exp(-dt/0.35));
  camera.lookAt(cameraTarget);
}
$('sound-toggle').addEventListener('click',()=>{if(qtBridge) qtBridge.setPickupSound(!state.pickup_sound_enabled);});
$('fullscreen').addEventListener('click',()=>{if(document.fullscreenElement) document.exitFullscreen();else document.documentElement.requestFullscreen();});
window.addEventListener('resize',()=>{camera.clearViewOffset();camera.aspect=innerWidth/innerHeight;camera.updateProjectionMatrix();renderer.setSize(innerWidth,innerHeight);updateHud();});

const clock=new THREE.Clock();
camera.position.set(2.7,2.1,5.8);cameraTarget.set(0,0.9,0);camera.lookAt(cameraTarget);
function frame() {
  requestAnimationFrame(frame);
  const dt=Math.min(clock.getDelta(),0.08),now=performance.now()/1000;
  updateCamera(dt);feedbackLayout();animateTravel(dt,now);
  if(avatar) avatar.advance(dt,state.status==='running'&&Boolean(move||queue.length),distance/STEP_DISTANCE*0.5);
  renderer.render(scene,camera);diagnostics.frameCount++;
}
window.strideGarden={dispatch,state,diagnostics,
  getAudio:()=>audio.diagnostics(),stopAudio:()=>audio.stopAll(),
  getAnimation:()=>avatar?{phase:avatar.phase,weight:avatar.weight,wholeBody:true}:null,
  getLayout:()=>layout,getDisplayedSteps:()=>displayedSteps,
  getDistance:()=>distance,getDisplayedCoins:()=>displayedCoins,
  getNextCoin:()=>{
    const coin=coins[0],ray=new THREE.Raycaster();
    if(!avatar) return null;
    const direction=coin.position.clone().sub(camera.position);const length=direction.length();
    ray.set(camera.position,direction.normalize());
    const blocked=ray.intersectObjects(avatar.meshes,false).some((hit)=>hit.distance<length-0.1);
    const outlineVisible=coin.userData.ghost.visible;
    return {ordinal:coin.userData.ordinal,visible:coin.visible,screen:coin.userData.screen,radius:coin.userData.radius,blockedByAvatar:blocked,outlineVisible,readable:coin.visible&&(!blocked||outlineVisible),world:coin.position.toArray()};
  }};
updateHud();frame();
new GLTFLoader().load('./models/Rogue.glb',(gltf)=>{
  try {
    avatar=new WalkingCharacter(gltf);diagnostics.ready=true;
    $('loading').classList.add('loaded');
    if(window.qt && window.QWebChannel) {
      new QWebChannel(qt.webChannelTransport,(channel)=>{
        qtBridge=channel.objects.strideBridge;
        qtBridge.event.connect((payload)=>dispatch(JSON.parse(payload)));
        qtBridge.ready();
      });
    } else {
      $('connection').textContent='外观预览 · 未连接测量';
      $('prompt-text').textContent='这是外观预览，尚未连接患者数据。';
    }
  } catch(error) {fail(error);}
},undefined,fail);

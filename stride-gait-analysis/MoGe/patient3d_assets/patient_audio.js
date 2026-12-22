// Cached local PCM audio. Native Qt multimedia device calls must never block
// the doctor's GUI thread. Voice and coins use independent mixing channels.
export class PatientAudio {
  constructor(report) {
    this.report=report;
    this.context=null;
    this.loading=null;
    this.buffers=new Map();
    this.voice=null;
    this.coins=new Set();
    this.generation=0;
    this.coinGeneration=0;
    this.coinEnabled=true;
    this.stats={ready:false,coinStarted:0,voiceStarted:0,voiceEnded:0,errors:[]};
  }
  async prepare() {
    if(this.loading) return this.loading;
    this.loading=(async()=>{
      const Audio=window.AudioContext||window.webkitAudioContext;
      if(!Audio) throw new Error('当前浏览器不支持本地音频');
      this.context=new Audio({latencyHint:'interactive'});
      this.voiceGain=this.context.createGain();
      this.voiceGain.gain.value=.75;
      this.voiceGain.connect(this.context.destination);
      this.coinGain=this.context.createGain();
      this.coinGain.gain.value=.22;
      this.coinGain.connect(this.context.destination);
      const response=await fetch('./audio/voice/voice_manifest.json');
      if(!response.ok) throw new Error('无法读取本地语音清单');
      const manifest=await response.json();
      const paths=['coin_pickup.wav',...Object.values(manifest.phrases).map((p)=>'voice/'+p.file)];
      await Promise.all(paths.map(async(path)=>{
        try {
          const response=await fetch('./audio/'+path);
          if(!response.ok) throw new Error('无法读取 '+path);
          const buffer=await this.context.decodeAudioData(await response.arrayBuffer());
          this.buffers.set(path,buffer);
        } catch(error) {this.stats.errors.push(String(error));}
      }));
      await this.resume();
      this.stats.ready=true;
    })();
    return this.loading;
  }
  async resume() {
    if(this.context.state==='running') return;
    let timer;
    try {
      await Promise.race([this.context.resume(),new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(new Error('本地音频未能启动')),2000);
      })]);
    } finally {clearTimeout(timer);}
    if(this.context.state!=='running') throw new Error('本地音频处于暂停状态');
  }
  source(buffer,gain,when) {
    const node=this.context.createBufferSource();
    node.buffer=buffer;
    node.connect(gain);
    node.start(when);
    return node;
  }
  async playCoin(request) {
    const generation=this.generation,coinGeneration=this.coinGeneration;
    try {
      await this.prepare();
      await this.resume();
      if(generation!==this.generation||coinGeneration!==this.coinGeneration||!this.coinEnabled) {
        this.report(request,'coin','cancelled','session_or_sound_changed');return;
      }
      const buffer=this.buffers.get('coin_pickup.wav');
      if(!buffer) throw new Error('拾取音效未加载');
      const entry={request,node:this.source(buffer,this.coinGain,this.context.currentTime+.01)};
      this.coins.add(entry);
      entry.node.onended=()=>{
        if(this.coins.delete(entry)) this.report(request,'coin','ended','');
        entry.node.disconnect();
      };
      this.stats.coinStarted++;
      this.report(request,'coin','started','');
    } catch(error) {
      this.stats.errors.push(String(error));
      this.report(request,'coin','error',String(error));
    }
  }
  async playVoice(request) {
    this.stopVoice();
    const voice={request,nodes:[],cancelled:false};
    this.voice=voice;
    try {
      await this.prepare();
      await this.resume();
      if(this.voice!==voice||voice.cancelled) return;
      const buffers=request.files.map((file)=>this.buffers.get('voice/'+file));
      if(!buffers.length||buffers.some((buffer)=>!buffer)) throw new Error('语音片段未加载');
      let when=this.context.currentTime+.02;
      for(const buffer of buffers) {
        const node=this.source(buffer,this.voiceGain,when);
        voice.nodes.push(node);
        node.onended=()=>node.disconnect();
        when+=buffer.duration;
      }
      voice.nodes[voice.nodes.length-1].onended=()=>{
        voice.nodes.forEach((node)=>node.disconnect());
        if(this.voice===voice&&!voice.cancelled) {
          this.voice=null;this.stats.voiceEnded++;
          this.report(request,'voice','ended','');
        }
      };
      this.stats.voiceStarted++;
      this.report(request,'voice','started','');
    } catch(error) {
      if(this.voice===voice) {
        this.voice=null;
        voice.nodes.forEach((node)=>{try{node.stop();}catch(_){}});
        this.stats.errors.push(String(error));
        this.report(request,'voice','error',String(error));
      }
    }
  }
  stopVoice(requestId=null) {
    const voice=this.voice;
    if(!voice||(requestId!==null&&voice.request.request_id!==requestId)) return;
    this.voice=null;voice.cancelled=true;
    voice.nodes.forEach((node)=>{try{node.stop();}catch(_){}});
    this.report(voice.request,'voice','cancelled','new_instruction_or_session');
  }
  stopCoins() {
    this.coinGeneration++;
    for(const entry of this.coins) {
      this.report(entry.request,'coin','cancelled','sound_or_session_changed');
      try{entry.node.stop();}catch(_){}
    }
    this.coins.clear();
  }
  setCoinEnabled(enabled) {
    this.coinEnabled=enabled;
    if(!enabled) this.stopCoins();
  }
  stopAll() {
    this.generation++;
    this.stopVoice();this.stopCoins();
  }
  diagnostics() {
    return {...this.stats,contextState:this.context?this.context.state:'loading',
      cachedBuffers:this.buffers.size,voicePlaying:Boolean(this.voice),coinsPlaying:this.coins.size};
  }
}

// I04 host adapter. All indexing/ranking is performed by the actual MemOS core.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import readline from 'node:readline';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';

const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8').replace(/^\uFEFF/, ''));
const pkg = JSON.parse(fs.readFileSync(path.join(cfg.package_root, 'package.json'), 'utf8'));
if (pkg.name !== '@memtensor/memos-local-plugin' || pkg.version !== '2.0.16-beta.1') throw Error('Unexpected MemOS package');
const modelManifest = JSON.parse(fs.readFileSync(cfg.embedding_manifest, 'utf8'));
for (const file of modelManifest.files) {
  const target = path.resolve(cfg.model_base, modelManifest.id, file.name);
  const base = path.resolve(cfg.model_base) + path.sep;
  if (!target.startsWith(base) || crypto.createHash('sha256').update(fs.readFileSync(target)).digest('hex') !== file.sha256) {
    throw Error('Embedding model integrity mismatch');
  }
}
const require = createRequire(path.join(cfg.package_root, 'package.json'));
const transformerEntry = require.resolve('@huggingface/transformers').replace(/\.cjs$/, '.mjs');
const transformers = await import(pathToFileURL(transformerEntry).href);
transformers.env.allowRemoteModels = false;
transformers.env.allowLocalModels = true;
transformers.env.localModelPath = path.resolve(cfg.model_base).replaceAll('\\', '/') + '/';
transformers.env.cacheDir = path.join(cfg.home, 'model-cache');
const memos = await import(pathToFileURL(path.join(cfg.package_root, 'dist/core/index.js')).href);
const cores = new Map();
const agent = 'eegagent';

async function getCore(partition) {
  if (!/^[a-f0-9]{64}$/.test(partition)) throw Error('Invalid memory partition');
  if (cores.has(partition)) return cores.get(partition);
  if (cores.size >= 8) {
    const first = cores.keys().next().value;
    await cores.get(first).shutdown();
    cores.delete(first);
  }
  const root = path.join(cfg.home, partition);
  const home = {root, configFile:path.join(root,'config.yaml'), dataDir:path.join(root,'data'),
    dbFile:path.join(root,'data/memos.db'), skillsDir:path.join(root,'skills'),
    logsDir:path.join(root,'logs'), daemonDir:path.join(root,'daemon')};
  for (const directory of [home.dataDir, home.skillsDir, home.logsDir, home.daemonDir]) fs.mkdirSync(directory,{recursive:true});
  const config = memos.resolveConfig({
    embedding:{provider:'local',model:modelManifest.id},
    llm:{provider:'',apiKey:'',fallbackToHost:false},
    algorithm:{lightweightMemory:{enabled:true},
      capture:{synthReflections:false,alphaScoring:false,embedTraces:true},
      retrieval:{llmFilterEnabled:false,includeLowValue:true,minTraceSim:0.05,relativeThresholdFloor:0}},
    hub:{enabled:false}, telemetry:{enabled:false},
    logging:{console:{enabled:false},file:{enabled:false},audit:{enabled:false},
      llmLog:{enabled:false},perfLog:{enabled:false},eventsLog:{enabled:false}}
  });
  const core = await memos.bootstrapMemoryCore({agent,namespace:{agentKind:agent,profileId:partition},
    home,config,autoRecovery:false,telemetry:null,initLogging:true,pkgVersion:pkg.version});
  cores.set(partition,core);
  return core;
}

async function dispatch(req) {
  if (req.method === 'close') {
    for (const core of cores.values()) await core.shutdown();
    cores.clear();
    return {closed:true};
  }
  const core = await getCore(req.partition);
  const namespace = {agentKind:agent,profileId:req.partition};
  if (req.method === 'health') {
    const health = await core.health();
    return {ok:health.ok,version:health.version,embedder:health.embedder,
      embedding_stats:await core.embeddingMaintenanceStats(),llm_available:health.llm.available};
  }
  if (req.method === 'put') {
    if (!/^[A-Za-z0-9_-]{1,48}$/.test(req.memory_id) || typeof req.text !== 'string' || req.text.length > 1200) throw Error('Invalid experience');
    const sessionId = 'eeg-' + req.memory_id;
    let traces = await core.listTraces({sessionId,limit:100});
    if (!traces.length) {
      await core.openSession({agent,sessionId,namespace});
      const episodeId = await core.openEpisode({sessionId,userMessage:req.text});
      await core.onTurnEnd({agent,sessionId,episodeId,namespace,agentText:req.text,toolCalls:[],ts:Date.now()});
      traces = await core.listTraces({sessionId,limit:100});
      for (const trace of traces) await core.updateTrace(trace.id,{tags:['eeg-experience',req.memory_id]});
    }
    if (!traces.length) throw Error('MemOS capture did not persist a trace');
    return {refs:traces.map(t=>t.id),backend:'memos-local',version:pkg.version};
  }
  if (req.method === 'search') {
    if (typeof req.query !== 'string' || req.query.length > 240 || !Number.isInteger(req.limit) || req.limit < 1 || req.limit > 12) throw Error('Invalid retrieval query');
    const result = await core.searchMemory({agent,namespace,query:req.query,reason:'tool_driven',
      topK:{tier1:1,tier2:req.limit,tier3:1},deadlineAt:Date.now()+30000});
    return {hits:result.hits.map(hit=>({ref_id:hit.refId,score:hit.score,kind:hit.refKind})),
      embedding_stats:await core.embeddingMaintenanceStats(),backend:'memos-local'};
  }
  if (req.method === 'delete') {
    if (!Array.isArray(req.refs) || req.refs.length > 100) throw Error('Invalid trace list');
    return core.deleteTraces(req.refs);
  }
  throw Error('Unknown memory operation');
}

// Serialize RPC so a query and feedback update cannot interleave within a host request.
const lines = readline.createInterface({input:process.stdin,crlfDelay:Infinity});
for await (const line of lines) {
  let req;
  try {
    if (line.length > 20000) throw Error('RPC request too large');
    req = JSON.parse(line);
    const result = await dispatch(req);
    process.stdout.write(JSON.stringify({id:req.id,result})+'\n');
    if (req.method === 'close') break;
  } catch (error) {
    process.stderr.write(String(error.stack || error)+'\n');
    process.stdout.write(JSON.stringify({id:req?.id,error:'MemOS request failed'})+'\n');
  }
}
for (const core of cores.values()) await core.shutdown();

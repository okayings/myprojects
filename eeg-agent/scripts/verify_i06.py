"""Exercise HTTP/MCP with the frozen scientific tools and an offline planner."""

from argparse import ArgumentParser
import asyncio
import json
from pathlib import Path
import sys
from time import monotonic, sleep

from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from eeg_memory.agent_service import http_app, mcp_server
from eeg_memory.agents import DataProcessingAgent
from eeg_memory.application import ApplicationService
from eeg_memory.asset_tools import AssetConfig, AssetTools
from eeg_memory.identity_tools import IdentityTools
from eeg_memory.model_client import DeepSeekClient, DeepSeekConfig


class OfflineFixedWindowController(DeepSeekClient):
    """Produces the expected messages in a transport fixture. Numeric inference is real."""

    def complete(self, messages):
        context = json.loads(messages[-1]["content"])["context"]
        if context.get("memory_curation"):
            action = {"text":"Inspect the input and apply the current compatible registered protocol.",
                      "source_ids":[context["observations"][0]["memory_id"]]}
        elif "authorized_windows" in context:
            steps = [{"task_id":"prepare","role":"data_processing","objective":"Prepare input","window_index":0,"depends_on":[]}]
            if context["mode"] != "quality":
                steps.append({"task_id":"analyze","role":"recognition_analysis","objective":"Interpret the bound evidence",
                              "window_index":None,"depends_on":["prepare"]})
            action = {"steps":steps}
        elif context["inputs"].get("mode") in {"rms", "quality"}:
            action = DataProcessingAgent().decide({"context": context["inputs"],
                                                   "observations": context["observations"]}).model_dump(mode="json")
        else:
            tool_args = None
            seen = {item["capability"]: item["output"] for item in context["observations"]}
            inputs = context["inputs"]
            for cap in context["allowed_capabilities"]:
                if cap not in seen:
                    if cap == "feature_summary":
                        arguments = {"artifact_ids": inputs["artifact_ids"]}
                    elif cap in {"subject_verification", "emotion_classification"}:
                        arguments = {"artifact_id": inputs["artifact_ids"][0]}
                    elif cap == "read_experience":
                        arguments = {"query":"EEG protocol and fixed model input", "limit":3}
                    else:
                        arguments = {"record": inputs["record"]}
                    tool_args = (cap, arguments)
                    break
            if tool_args:
                action = {"kind":"tool","capability":tool_args[0],"arguments":tool_args[1],"reason":"Offline fixture"}
            else:
                action = {"kind":"complete","reason":"Evidence present","summary":"Fixture: real tool issued its decision."}
        return {"id":"offline-i06-fixture","model":"offline-i06-fixture","finish_reason":"stop",
                "content":json.dumps(action),"usage":{"prompt_tokens":0,"completion_tokens":0}}


def service(args, directory):
    return ApplicationService(directory,"i06-check",OfflineFixedWindowController(DeepSeekConfig(
        api_key="offline-test-only",model="offline-i06-fixture")),
        AssetTools(AssetConfig.load(args.assets)),identities=IdentityTools(args.identity))


def await_http(http, job):
    deadline = monotonic()+60
    while job["status"] in {"queued","running"} and monotonic() < deadline:
        sleep(.1)
        job = http.get(f"/v1/runs/{job['run_id']}").json()
    return job


async def mcp_check(args, http_rms):
    cmd = [*sys.argv[1:], "--mcp-child"]
    params = StdioServerParameters(command=sys.executable,args=["-m","scripts.verify_i06",*cmd])
    async with stdio_client(params) as (read,write), ClientSession(read,write) as session:
        await session.initialize()
        names = [item.name for item in (await session.list_tools()).tools]
        assert {"submit_analysis","analysis_status","cancel_analysis","resume_analysis","query_experience"} <= set(names), names

        async def call(name, **kwargs):
            reply = await session.call_tool(name,kwargs)
            assert not reply.isError, reply.content
            if reply.structuredContent is not None:
                return reply.structuredContent
            return json.loads(reply.content[0].text)

        mcp_rms = await call("analysis_status", run_id=http_rms["run_id"])
        assert mcp_rms == http_rms, mcp_rms
        body = {"operation":"mcp-different","record":"id-q03","mode":"identity"}
        job = await call("submit_analysis",body=body)
        while job["status"] in {"queued","running"}:
            await asyncio.sleep(.15)
            job = await call("analysis_status",run_id=job["run_id"])
        assert job["status"]=="succeeded", job
        assert job["result"]["verifications"][0]["decision"]=="rejected", job
        replay = await call("submit_analysis",body=body)
        assert replay["run_id"]==job["run_id"] and replay["result"]==job["result"], replay
        return {"tools":names,"run":job,"idempotent":True,"shared_edf_run_id":mcp_rms["run_id"]}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--identity",type=Path,required=True)
    parser.add_argument("--assets",type=Path,default=Path(".run/i03/assets.json"))
    parser.add_argument("--mcp-child",action="store_true")
    args = parser.parse_args()
    if args.mcp_child:
        local = service(args,args.output/"http")
        try:
            mcp_server(local).run()
        finally:
            local.close()
        return
    args.output.mkdir(parents=True,exist_ok=False)
    local = service(args,args.output/"http")
    token = "fixture-operator-token-000000"
    with TestClient(http_app(local,token)) as http:
        assert http.get("/v1/runs/missing").status_code == 401
        http.headers["Authorization"] = f"Bearer {token}"
        body = {"operation":"http-same","record":"id-q01","mode":"identity"}
        response = http.post("/v1/runs",json=body)
        assert response.status_code==202, response.text
        job = response.json()
        assert http.post("/v1/runs",json={**body,"record":"id-q02"}).status_code==409
        cancelled = http.post("/v1/runs",json={**body,"operation":"cancel-queued"}).json()
        assert http.post(f"/v1/runs/{cancelled['run_id']}/cancel").json()["status"]=="cancelled"
        job = await_http(http,job)
        assert job["status"]=="succeeded", job
        assert job["result"]["verifications"][0]["decision"]=="verified", job
        assert http.post("/v1/runs",json=body).json()["run_id"]==job["run_id"]
        assert http.get(f"/v1/runs/{cancelled['run_id']}").json()["result"] is None
        emotion = await_http(http,http.post("/v1/runs",json={
            "operation":"http-emotion","record":"emo-001","mode":"emotion","remember":True,
        }).json())
        assert emotion["status"]=="pending_review", emotion
        approval = http.post(f"/v1/runs/{emotion['run_id']}/review",json={"approved":True})
        assert approval.status_code==200, approval.text
        emotion = approval.json()
        assert emotion["status"]=="succeeded" and emotion["result"]["write"]["status"]=="saved", emotion
        assert abs(emotion["result"]["predictions"][0]["positive_probability"]-.4170398606032887)<1e-9
        assert http.post(f"/v1/runs/{emotion['run_id']}/review",json={"approved":True}).status_code==409

        def edf_job(mode):
            response = http.post("/v1/runs", json={"operation": f"http-{mode}", "record": "raw-eeg-001",
                                                     "mode": mode, "window_s": 10})
            response.raise_for_status()
            analysis = await_http(http, response.json())
            assert analysis["status"] == "succeeded", analysis
            return analysis

        rms = edf_job("rms")
        measurement, = rms["result"]["measurements"]
        assert measurement["window"] == {"start_s": 0.0, "end_s": 10.0}
        assert measurement["unit"] == "uV" and measurement["evidence_id"]
        recording = local.assets.inspect("raw-eeg-001")
        direct = local.assets.measure("raw-eeg-001", recording, 0, 10)
        assert measurement["rms_uv"].keys() == direct.keys() and len(direct) == 64
        rms_difference = max(abs(measurement["rms_uv"][name] - value) for name, value in direct.items())
        assert rms_difference <= 1e-6, rms_difference
        quality = edf_job("quality")
        check, = quality["result"]["recording_checks"]
        assert check["inspection"] == "metadata_only" and check["sampling_hz"] == 160
        assert check["channels"] == list(recording.channels) and check["evidence_id"]
    result = {"controller":"offline-i06-fixture","scientific_tool":"real frozen identity worker",
              "http":job,"http_emotion_review":emotion,"queued_cancel":True,
              "edf_rms":rms,"edf_quality":quality,"rms_max_absolute_difference_uv":rms_difference,
              "mcp":asyncio.run(asyncio.wait_for(mcp_check(args, rms),60))}
    (args.output/"result.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    print(json.dumps({"HTTP":"verified","MCP":"rejected","offline_controller":True,"queued_cancel":True,
                      "edf_channels":len(direct),"rms_max_absolute_difference_uv":rms_difference}))


if __name__ == "__main__":
    main()

"""Submit two real identity runs using the production MCP entry point."""

from argparse import ArgumentParser
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from eeg_memory.delegation_store import TaskStore
from eeg_memory.model_ledger import ModelLedger


ROOT = Path(__file__).resolve().parents[1]
PROJECT = "i06-live"
CASES = (("id-q01", "verified"), ("id-q03", "rejected"))
ENV = ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL")


async def verify(output, assets, identity):
    service_dir = output / "operator"
    params = StdioServerParameters(
        command=sys.executable,
        cwd=str(ROOT),
        args=["-m", "eeg_memory", "--db-dir", str(service_dir), "--assets", str(assets),
              "--identity-config", str(identity), "agent-mcp", "--project", PROJECT],
        env={key:os.environ[key] for key in ENV if key in os.environ},
    )
    report = {"controller":"deepseek", "budget":{"root_count":2,"per_root_calls":16,
               "per_root_micro_usd":50000}, "cases":[]}

    def save():
        (output/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")

    async with stdio_client(params) as channels, ClientSession(*channels) as session:
        await session.initialize()
        report["tools"] = [tool.name for tool in (await session.list_tools()).tools]
        save()

        async def call(name, arguments):
            response = await session.call_tool(name, arguments)
            if response.isError:
                raise RuntimeError(f"MCP tool failed: {name}")
            return response.structuredContent or json.loads(response.content[0].text)

        tasks = TaskStore(service_dir/"delegation")
        ledger = ModelLedger(tasks)
        for index,(record, expected) in enumerate(CASES,1):
            request = {"operation":f"live-identity-{index}","mode":"identity","record":record}
            job = await call("submit_analysis",{"body":request})
            run_id = job["run_id"]
            entry = {"record":record,"expected_decision":expected,"job":job}
            report["cases"].append(entry)
            save()
            async with asyncio.timeout(240):
                while job["status"] in {"queued","running"}:
                    await asyncio.sleep(1)
                    job = await call("analysis_status",{"run_id":run_id})
            trace = tasks.run(PROJECT,run_id)["report"] or {}
            calls = ledger.rows(PROJECT,run_id)
            public = job["result"] or {}
            decisions = public.get("verifications",[])
            entry.update(job=job, conclusion=trace.get("conclusion"),
                         model_calls=len(calls),
                         receipt_ids=[row["receipt"]["id"] for row in calls if row["receipt"]],
                         local_cost_micro_usd=sum(row["charged_micro_usd"] for row in calls),
                         verification_tool_calls=[{
                             "capability":row["capability"],"state":row["state"],
                         } for row in tasks.calls(PROJECT,run_id)],
                         decision_pass=job["status"]=="succeeded" and len(decisions)==1 and
                                       decisions[0]["decision"]==expected)
            save()
            if "HTTP 402" in (entry["conclusion"] or ""):
                report["provider_blocked"] = "HTTP 402"
                save()
                break


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--assets",type=Path,default=ROOT/".run/i03/assets.json")
    parser.add_argument("--identity",type=Path,default=ROOT/".run/i06-identity-v2/manifest.json")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True,exist_ok=False)
    asyncio.run(verify(output,args.assets.resolve(),args.identity.resolve()))


if __name__ == "__main__":
    main()

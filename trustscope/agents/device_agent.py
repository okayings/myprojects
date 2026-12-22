"""Collect actual Windows security posture and report it to the configured gateway."""
import argparse
import hashlib
import hmac
import os
import platform
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from backend.config import load_settings, load_secrets

DEFAULT_GATEWAY = "http://127.0.0.1:5000"


def powershell_check(command):
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, timeout=10, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            return "OFF", "query_failed"
        value = result.stdout.strip()
        return ("ON", "ok") if value == "ON" else ("OFF", "disabled_or_unavailable")
    except subprocess.TimeoutExpired:
        return "OFF", "query_timeout"
    except OSError:
        return "OFF", "query_unavailable"


def check_firewall():
    command = (
        "$ErrorActionPreference='Stop'; "
        "$profiles=@(Get-NetFirewallProfile); "
        "if ($profiles.Count -gt 0 -and @($profiles | Where-Object { -not $_.Enabled }).Count -eq 0) "
        "{ 'ON' } else { 'OFF' }"
    )
    return powershell_check(command)


def check_disk_encryption():
    # Require the OS volume to be fully encrypted and its protection enabled.
    command = (
        "$ErrorActionPreference='Stop'; "
        "$volume=Get-BitLockerVolume -MountPoint $env:SystemDrive; "
        "if ($volume.VolumeStatus -eq 'FullyEncrypted' -and $volume.ProtectionStatus -eq 'On') "
        "{ 'ON' } else { 'OFF' }"
    )
    return powershell_check(command)


def collect_posture(executor):
    firewall = executor.submit(check_firewall)
    disk = executor.submit(check_disk_encryption)
    fw, fw_detail = firewall.result()
    encryption, disk_detail = disk.result()
    return {
        "firewall": fw,
        "disk": encryption,
        "os": f"{platform.system()} {platform.release()}",
        "scan_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "firewall_detail": fw_detail,
        "disk_detail": disk_detail,
    }


def report_status(session, gateway_url, user_id, device_info, agent_secret):
    timestamp = str(time.time())
    message = f"{user_id}:{device_info['firewall']}:{device_info['disk']}:{timestamp}"
    signature = hmac.new(agent_secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    return session.post(
        gateway_url.rstrip("/") + "/api/report_status",
        json={"user_id": user_id, "device_info": device_info},
        headers={"X-Agent-Timestamp": timestamp, "X-Agent-Signature": signature},
        timeout=3,
    )


def run_agent(user_id, gateway_url=None, interval_seconds=5, max_reports=None):
    secret = load_secrets(load_settings())["agent"]
    gateway_url = gateway_url or os.getenv("TRUSTSCOPE_GATEWAY_URL", DEFAULT_GATEWAY)
    attempts = succeeded = 0
    with ThreadPoolExecutor(max_workers=2) as executor, requests.Session() as session:
        while max_reports is None or attempts < max_reports:
            started = time.monotonic()
            attempts += 1
            info = collect_posture(executor)
            try:
                response = report_status(session, gateway_url, user_id, info, secret)
                if response.status_code == 200:
                    succeeded += 1
                status = str(response.status_code)
            except requests.RequestException as error:
                status = type(error).__name__
            elapsed = time.monotonic() - started
            print(
                f"report={attempts} status={status} firewall={info['firewall']}"
                f"({info['firewall_detail']}) disk={info['disk']}({info['disk_detail']}) "
                f"elapsed={elapsed:.2f}s",
                flush=True,
            )
            if max_reports is None or attempts < max_reports:
                # Cadence includes collection and reporting time.
                time.sleep(max(0, interval_seconds - elapsed))
    return {"attempted": attempts, "succeeded": succeeded}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", help="绑定的项目身份 ID")
    parser.add_argument("--reports", type=int, help="有限次采集，用于验证")
    parser.add_argument("--interval", type=float, default=5)
    args = parser.parse_args()
    user = (args.user or input("请输入当前绑定该设备的用户 ID: ")).strip()
    if not user or args.interval < 1 or (args.reports is not None and args.reports < 1):
        parser.error("账号不能为空，采集次数为正数，间隔至少 1 秒")
    try:
        result = run_agent(user, interval_seconds=args.interval, max_reports=args.reports)
        print(f"summary={result}", flush=True)
        return 0 if result["attempted"] == result["succeeded"] else 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

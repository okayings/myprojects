"""Small alignment export from finalized cycles; independent of UI/NumPy."""
import csv
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import tempfile

FIELDS = ("周期序号", "开始时间_北京时间", "结束时间_北京时间", "相对开始_s", "相对结束_s",
          "步态周期_s", "参考足", "左支撑相_s", "左摆动相_s", "右支撑相_s", "右摆动相_s")
BEIJING = timezone(timedelta(hours=8))


def number(value):
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def export_qualified_cycles(filename, records, session_start, status_of):
    """status_of is the existing terminal counting policy, passed by the UI.

    This is a full snapshot of the finalized valid history, not raw observations.
    No grades or scores are written. Unavailable phase durations remain blank.
    """
    rows, seen = [], set()
    origin = number(session_start)
    for record in records:
        if status_of(record) != "VALID":
            continue
        start, end, period = (number(record.get(k)) for k in ("st", "ed", "circle"))
        side = record.get("cycle_side")
        if (start is None or end is None or period is None or end <= start or period <= 0
                or abs(end-start-period) > .01 or side not in ("left", "right")):
            raise ValueError("终审保留周期缺少有效的起止时间、周期时长或参考足，CSV 未写入")
        key = (side, start, end)
        if key in seen:
            continue
        seen.add(key)
        row = {"开始时间_北京时间":datetime.fromtimestamp(start,BEIJING).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
               "结束时间_北京时间":datetime.fromtimestamp(end,BEIJING).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
               "相对开始_s":round(start-origin,6) if origin is not None and origin>0 else None,
               "相对结束_s":round(end-origin,6) if origin is not None and origin>0 else None,
               "步态周期_s":round(period,6), "参考足":"左足" if side=="left" else "右足"}
        for english, chinese in (("left","左"),("right","右")):
            phase = (record.get("foot_phases") or {}).get(english) or {}
            for key, label in (("stance_seconds","支撑相"),("swing_seconds","摆动相")):
                value = number(phase.get(key))
                row[chinese+label+"_s"] = round(value,6) if value is not None and value>=0 else None
        rows.append((start, side, row))
    rows.sort(key=lambda item:(item[0],item[1]))
    filename = Path(filename)
    filename.parent.mkdir(parents=True,exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8-sig",newline="",dir=filename.parent,
                                         prefix=filename.name+".",suffix=".tmp",delete=False) as output:
            temp_name = output.name
            writer=csv.DictWriter(output,fieldnames=FIELDS)
            writer.writeheader()
            for index, (_, _, row) in enumerate(rows,1):
                writer.writerow({"周期序号":index,**row})
        os.replace(temp_name, filename)
    finally:
        if temp_name and Path(temp_name).exists():
            Path(temp_name).unlink()
    return len(rows)

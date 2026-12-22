"""Align Walking Garden TXT cycles with plantar-pressure stance CSV exports.

Standard library only. No input files are changed. See README.md for definitions.
"""
from __future__ import annotations

import argparse
import bisect
import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import glob
import hashlib
import html
import io
import json
import math
from pathlib import Path
import re
import statistics as stats
import sys
import tempfile
from collections import Counter, defaultdict

VERSION = "1.2.0"
BEIJING = timezone(timedelta(hours=8))


@dataclass
class Cycle:
    uid: str
    side: str
    start: float
    end: float | None
    period: float | None
    stance: float | None
    swing: float | None
    valid: bool = True
    reason: str = ""
    quality: str = "unknown"
    source: str = ""
    line: int = 0
    number: int = 0
    reported_stance: float | None = None
    input_format: str = "legacy"
    record_number: int | None = None
    video_start: float | None = None
    video_end: float | None = None
    relative_start: float | None = None
    relative_end: float | None = None
    left_stance: float | None = None
    left_swing: float | None = None
    right_stance: float | None = None
    right_swing: float | None = None
    left_training_status: str = ""
    right_training_status: str = ""
    audit_status: str = ""
    review_hint: str = ""


def colon_fields(body):
    fields = {}
    for line in body.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep:
            fields[key] = value.strip()
    return fields


def new_log_blocks(text, path):
    """Read only UI cycle entries. Raw observation snapshots are a different set."""
    header = re.compile(r"^[ \t]*周期[ \t]+(\d+)[（(]记录[ \t]+(\d+)[）)]"
                        r"[ \t]+周期时长[ \t]+([^\n]+?)\s+s[ \t]+·[ \t]+视频[ \t]+"
                        r"([\d.]+)\s+s\s*→\s*([\d.]+)\s+s[ \t]*\r?$", re.M)
    blocks = list(header.finditer(text))
    declared = len(re.findall(r"^[ \t]*周期[ \t]+\d+[（(]记录", text, re.M))
    if not blocks or len(blocks) != declared:
        raise ValueError(f"新版实时日志周期标题不完整或无法解析：{path}")
    # Terminal audits are keyed by candidate ID, never by the compatibility
    # observation number. Conflicting terminal audits must not be guessed away.
    audits = {}
    audit_heads = list(re.finditer(r"^[ \t]*终审周期\s+\d+[（(]候选\s+(\d+)[）)][ \t]*\r?$", text, re.M))
    for i, match in enumerate(audit_heads):
        body = text[match.end():audit_heads[i+1].start() if i+1<len(audit_heads) else len(text)]
        body = re.split(r"\n(?=\S)", body, maxsplit=1)[0]
        fields = colon_fields(body)
        number = int(match.group(1))
        if number in audits and audits[number] != fields:
            raise ValueError(f"重复候选终审数据冲突：{path}，候选 {number}")
        audits[number] = fields
    result = []
    for i, match in enumerate(blocks):
        body = text[match.end():blocks[i+1].start() if i+1<len(blocks) else len(text)]
        clock = re.search(r"^北京时间\s+开始\s+(\d{4}-\d\d-\d\d[^·\n]+?)\s*·\s*结束\s+([^\n]+)",body,re.M)
        side = re.search(r"^周期来源[^\n]*参考侧\s+(左足|右足|left|right)",body,re.M)
        if not clock or not side:
            raise ValueError(f"新版周期缺少北京时间或参考侧：{path}，周期 {match.group(1)}")
        side = {"左足":"left","右足":"right","left":"left","right":"right"}[side.group(1)]
        fields = {"开始时间(北京时间)":clock.group(1).strip(),"结束时间(北京时间)":clock.group(2).strip(),
                  "步态周期时长":match.group(3)+" s","周期来源":f"ui_cycle_log ({side})"}
        extra = {"input_format":"ui_cycle_log","record_number":int(match.group(2)),
                 "video_start":finite(match.group(4)),"video_end":finite(match.group(5))}
        for chinese, english in (("左","left"),("右","right")):
            phase = re.search(r"^"+chinese+r"足\s+支撑相\s+([^·\n]+)\s*·\s*摆动相\s+([^·\n]+)\s*·\s*([^\n]+)",body,re.M)
            if not phase:
                raise ValueError(f"新版周期缺少{chinese}足相位行：{path}，周期 {match.group(1)}")
            fields[chinese+"支撑相时间"],fields[chinese+"摆动相时间"] = phase.group(1).strip(),phase.group(2).strip()
            extra[english+"_stance"] = optional_seconds(phase.group(1))
            extra[english+"_swing"] = optional_seconds(phase.group(2))
            extra[english+"_training_status"] = phase.group(3).strip()
        audit = audits.get(extra["record_number"])
        if audit:
            audit_side = re.search(r"\((left|right)\)",audit.get("周期来源",""))
            if not audit_side or audit_side.group(1)!=side or any(
                abs(timestamp(audit.get(key,""))-timestamp(fields[key]))>.002
                for key in ("开始时间(北京时间)","结束时间(北京时间)")):
                raise ValueError(f"实时日志与同编号终审的时间或侧别不一致：{path}，记录 {extra['record_number']}")
            fields["检测质量等级(诊断)"] = audit.get("终审检测等级","unknown")
            extra["audit_status"] = audit.get("终审计数状态","")
            extra["review_hint"] = audit.get("人工复核提示（不改变检测等级）","")
        result.append((int(match.group(1)), text.count("\n",0,match.start())+1, fields, extra))
    return result


def qualified_csv_blocks(text, path):
    reader = csv.DictReader(io.StringIO(text))
    required = {"周期序号", "开始时间_北京时间", "结束时间_北京时间", "相对开始_s", "相对结束_s",
                "步态周期_s", "参考足", "左支撑相_s", "左摆动相_s", "右支撑相_s", "右摆动相_s"}
    if not required.issubset(reader.fieldnames or []):
        raise ValueError(f"系统 CSV 缺少列（请使用系统导出的精简周期 CSV）：{path}，"+
                         ", ".join(sorted(required-set(reader.fieldnames or []))))
    result=[]
    for row in reader:
        number=finite(row['周期序号'],'周期序号')
        if not number.is_integer() or number<1:
            raise ValueError(f"CSV 第 {reader.line_num} 行周期序号不是正整数")
        side={"左足":"left","右足":"right","left":"left","right":"right"}.get(row['参考足'].strip())
        if side is None:
            raise ValueError(f"CSV 第 {reader.line_num} 行参考足无法识别")
        fields={"开始时间(北京时间)":row['开始时间_北京时间'],"结束时间(北京时间)":row['结束时间_北京时间'],
                "步态周期时长":row['步态周期_s'],"周期来源":f"qualified_csv ({side})",
                "检测质量等级(诊断)":"VALID"}
        extra={"input_format":"qualified_csv","relative_start":optional_seconds(row['相对开始_s']),
               "relative_end":optional_seconds(row['相对结束_s'])}
        if (extra['relative_start'] is None)!=(extra['relative_end'] is None):
            raise ValueError(f"CSV 第 {reader.line_num} 行相对起止时间应成对填写或留空")
        for chinese, english in (("左","left"),("右","right")):
            for label, name in (("支撑相","stance"),("摆动相","swing")):
                value=row[chinese+label+'_s']
                fields[chinese+label+'时间']=value
                extra[english+'_'+name]=optional_seconds(value)
        result.append((int(number),reader.line_num,fields,extra))
    return result


def read_text(path):
    data = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            text = data.decode(encoding)
            if "\x00" not in text:
                return text
        except UnicodeError:
            pass
    raise ValueError(f"无法识别文件编码：{path}")


def finite(value, label="数值"):
    try:
        value = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label}不是有效数字：{value!r}") from exc
    if not math.isfinite(value):
        raise ValueError(f"{label}必须是有限数值")
    return value


def timestamp(text):
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=BEIJING)
    return value.timestamp()


def datetime_text(value):
    return datetime.fromtimestamp(value, BEIJING).isoformat(timespec="milliseconds")


def optional_seconds(text):
    if text is None or text.strip() in ("未知", "unknown", "", "—", "empty"):
        return None
    return finite(text.strip().removesuffix(" s"))


def parse_system(paths, default_side=None):
    cycles, warnings, seen = [], [], {}
    for path in paths:
        text = read_text(path)
        is_csv = Path(path).suffix.lower()=='.csv'
        is_new = not is_csv and ("步态周期实时日志" in text or bool(re.search(r"^周期\s+\d+[（(]记录",text,re.M)))
        if is_csv:
            entries=qualified_csv_blocks(text,path)
        elif is_new:
            entries = new_log_blocks(text, path)
            warnings.append(f"新版实时日志：采用界面周期及其候选终审，忽略兼容观察快照和审计排除记录：{path}")
        else:
            blocks = list(re.finditer(r"^[ \t]*周期[ \t]+(\d+)[ \t]*\r?$", text, re.M))
            entries = [(int(block.group(1)), text.count("\n",0,block.start())+1,
                        colon_fields(text[block.end():blocks[i+1].start() if i+1<len(blocks) else len(text)]), {})
                       for i, block in enumerate(blocks)]
        if is_csv and not entries:
            raise ValueError(f"精简 CSV 没有合格周期（只有表头），暂不能进行周期对齐：{path}")
        if not entries and "暂无步态周期" not in text:
            raise ValueError(f"TXT 中未找到周期区块：{path}")
        for cycle_number, line_number, fields, extra in entries:
            location = f"{path}:{line_number}"
            try:
                start = timestamp(fields["开始时间(北京时间)"])
                finish = timestamp(fields["结束时间(北京时间)"])
                period = optional_seconds(fields.get("步态周期时长"))
            except (ValueError, KeyError) as exc:
                raise ValueError(f"周期时间无法解析 {location}：{exc}") from exc
            side_match = re.search(r"\((left|right)\)", fields.get("周期来源", ""), re.I)
            side = side_match.group(1).lower() if side_match else (default_side or "unknown")
            prefix = "左" if side == "left" else "右" if side == "right" else "?"
            stance = optional_seconds(fields.get(prefix + "支撑相时间"))
            swing = optional_seconds(fields.get(prefix + "摆动相时间"))
            issues = []
            if finish <= start:
                issues.append("non_positive_interval")
            if period is None or period <= 0:
                issues.append("missing_or_non_positive_period")
            elif abs((finish - start) - period) > .01:
                issues.append("period_timestamp_conflict")
            if side == "unknown":
                issues.append("unknown_anchor_side")
            if extra.get("video_start") is not None:
                if extra["video_start"] < 0 or extra["video_end"] <= extra["video_start"]:
                    issues.append("invalid_video_interval")
                elif period is not None and abs(extra["video_end"]-extra["video_start"]-period)>.01:
                    issues.append("video_period_conflict")
            if extra.get("relative_start") is not None:
                if extra['relative_start'] < 0 or extra['relative_end'] <= extra['relative_start']:
                    issues.append('invalid_relative_interval')
                elif period is not None and abs(extra['relative_end']-extra['relative_start']-period)>.01:
                    issues.append('relative_period_conflict')
            if stance is not None and (stance < 0 or (period is not None and stance > period + .01)):
                issues.append("invalid_anchor_stance")
            if swing is not None and swing < 0:
                issues.append("negative_anchor_swing")
            if period is not None and stance is not None and swing is not None:
                if abs(stance + swing - period) > .01:
                    issues.append("phase_sum_conflict")
            quality = fields.get("检测质量等级(诊断)", "unknown")
            cycle = Cycle(f"S{len(cycles)+1:04d}", side, start, finish, period, stance, swing,
                          not issues, ";".join(issues), quality, str(path), line_number,
                          cycle_number, **extra)
            key = (side, start, finish)
            signature = (period, stance, swing, quality, tuple(sorted(extra.items())))
            if key in seen:
                if seen[key] != signature:
                    raise ValueError(f"相同时间和侧别的周期数据冲突：{location}")
                warnings.append(f"已去除重复周期：{location}")
                continue
            seen[key] = signature
            cycles.append(cycle)
        if is_new and any(c.source==str(path) and c.quality=="unknown" for c in cycles):
            warnings.append(f"部分新版界面周期无可关联终审等级，质量记为 unknown；训练快慢状态不作为质量等级：{path}")
    if not cycles:
        raise ValueError("所选系统文件不含可对齐周期；精简 CSV 没有合格周期时只有表头。")
    cycles.sort(key=lambda c: (c.start, c.side))
    for i, cycle in enumerate(cycles, 1):
        cycle.uid = f"S{i:04d}"
    return cycles, warnings


def parse_pressure(path):
    reader = csv.DictReader(io.StringIO(read_text(path)))
    required = {"side", "cycle", "start_time_s", "end_time_s", "duration_s",
                "valid_for_time", "complete", "complete_entry", "complete_exit"}
    if not required.issubset(reader.fieldnames or []):
        raise ValueError("压力 CSV 缺少列：" + ", ".join(sorted(required - set(reader.fieldnames or []))))
    sides = defaultdict(list)
    seen = set()
    for line, row in enumerate(reader, 2):
        side = row["side"].strip().lower()
        if side not in ("left", "right"):
            raise ValueError(f"压力 CSV 第 {line} 行 side 应为 left/right")
        number_value = finite(row["cycle"], f"第 {line} 行 cycle")
        if number_value < 1 or not number_value.is_integer():
            raise ValueError(f"压力 CSV 第 {line} 行 cycle 应为正整数")
        number = int(number_value)
        if (side, number) in seen:
            raise ValueError(f"压力 CSV 出现重复侧别与周期编号：{side}/{number}")
        seen.add((side, number))
        start, end = (finite(row[k], f"第 {line} 行 {k}") for k in ("start_time_s", "end_time_s"))
        duration = finite(row["duration_s"], f"第 {line} 行 duration_s")
        flags = {}
        for key in ("valid_for_time", "complete", "complete_entry", "complete_exit"):
            flag = row[key].strip().lower()
            if flag not in ("true", "false", "1", "0"):
                raise ValueError(f"压力 CSV 第 {line} 行 {key} 应为 TRUE/FALSE")
            flags[key] = flag in ("true", "1")
        issues = [key + "=false" for key, value in flags.items() if not value]
        if start < 0 or end <= start or duration <= 0:
            issues.append("invalid_stance_interval")
        if abs(end - start - duration) > .001:
            issues.append("stance_duration_conflict")
        sides[side].append((number, start, end, duration, issues, line))
    if not sides:
        raise ValueError("压力 CSV 没有数据行")
    cycles = []
    for side in sorted(sides):
        # Keep invalid rows in the sequence: never bridge across rejected contacts.
        rows = sorted(sides[side], key=lambda r: r[1])
        for index, (number, start, toe_off, duration, issues, line) in enumerate(rows):
            issues = list(issues)
            end, period, swing = None, None, None
            if index + 1 == len(rows):
                issues.append("no_next_same_foot_contact")
            else:
                next_number, end, _, _, next_issues, _ = rows[index + 1]
                period, swing = end - start, end - toe_off
                if next_number != number + 1:
                    issues.append("non_consecutive_cycle_number")
                if next_issues:
                    issues.append("next_contact_invalid")
                if period <= 0 or swing < 0:
                    issues.append("overlapping_or_non_positive_stride")
            cycles.append(Cycle(f"P-{side}-{number:04d}", side, start, end, period,
                                toe_off - start, swing, not issues, ";".join(issues),
                                "reference", str(path), line, number, duration))
    return sorted(cycles, key=lambda c: (c.start, c.side))


def ordered_pairs(system, pressure, origin, offset, tolerance, swap=False):
    """Maximize pairs, then minimize start residuals; never use duration to match."""
    pairs = []
    for side in ("left", "right"):
        left = [i for i, c in enumerate(system) if c.valid and c.side == side]
        mapped_side = {"left": "right", "right": "left"}[side] if swap else side
        right = [j for j, c in enumerate(pressure) if c.valid and c.side == mapped_side]
        n, m = len(left), len(right)
        previous = [(0, 0.0)] * (m + 1)
        trace = [bytearray(m + 1) for _ in range(n + 1)]
        for i in range(1, n + 1):
            current = [(0, 0.0)] * (m + 1)
            for j in range(1, m + 1):
                best, move = previous[j], 1
                if current[j - 1] > best:
                    best, move = current[j - 1], 2
                residual = system[left[i - 1]].start - origin - pressure[right[j - 1]].start - offset
                if abs(residual) <= tolerance:
                    count, cost = previous[j - 1]
                    candidate = (count + 1, cost - abs(residual))
                    if candidate > best:
                        best, move = candidate, 3
                current[j], trace[i][j] = best, move
            previous = current
        i, j = n, m
        while i and j:
            move = trace[i][j]
            if move == 3:
                pairs.append((left[i - 1], right[j - 1]))
                i, j = i - 1, j - 1
            elif move == 1:
                i -= 1
            else:
                j -= 1
    return sorted(pairs, key=lambda p: system[p[0]].start)


def estimate_offset(system, pressure, origin, tolerance, swap=False):
    """Constant-offset search. Periodicity can leave multiple plausible shifts."""
    bins = defaultdict(list)
    step = min(.025, tolerance / 5)
    for side in ("left", "right"):
        mapped = {"left": "right", "right": "left"}[side] if swap else side
        ss = [c.start - origin for c in system if c.valid and c.side == side]
        pp = [c.start for c in pressure if c.valid and c.side == mapped]
        # Bound candidate generation for long recordings, preserving the time span.
        ss = [ss[round(i * (len(ss) - 1) / 199)] for i in range(200)] if len(ss) > 200 else ss
        pp = [pp[round(i * (len(pp) - 1) / 199)] for i in range(200)] if len(pp) > 200 else pp
        for a in ss:
            for b in pp:
                value = a - b
                bins[round(value / step)].append(value)
    if not bins:
        raise ValueError("没有可按同侧对齐的有效周期，请检查侧别、完整性及时间字段。")
    candidates = [stats.median(values) for _, values in sorted(bins.items(), key=lambda p: -len(p[1]))[:2000]]
    lookup = {side: sorted(c.start for c in pressure if c.valid and c.side == side)
              for side in ("left", "right")}

    def rough(offset):
        used, total = set(), 0.0
        for c in system:
            if not c.valid:
                continue
            side = {"left": "right", "right": "left"}[c.side] if swap else c.side
            pp = lookup[side]
            target = c.start - origin - offset
            k = bisect.bisect_left(pp, target)
            options = [j for j in (k - 1, k) if 0 <= j < len(pp) and (side, j) not in used]
            if options:
                j = min(options, key=lambda j: abs(pp[j] - target))
                error = abs(pp[j] - target)
                if error <= tolerance:
                    used.add((side, j)); total += error
        return len(used), -total

    candidates.sort(key=rough, reverse=True)
    # Evaluate separate peaks, retaining nearby candidates to refine each peak.
    peaks = []
    for offset in candidates:
        if all(abs(offset - x) > tolerance / 2 for x in peaks):
            peaks.append(offset)
        if len(peaks) >= 40:
            break
    ranked = []
    for offset in peaks:
        pairs = ordered_pairs(system, pressure, origin, offset, tolerance, swap)
        if not pairs:
            continue
        offset = stats.median(system[i].start - origin - pressure[j].start for i, j in pairs)
        pairs = ordered_pairs(system, pressure, origin, offset, tolerance, swap)
        mae = stats.mean(abs(system[i].start - origin - pressure[j].start - offset) for i, j in pairs)
        ranked.append({"offset_seconds": offset, "matched_count": len(pairs), "start_mae_s": mae})
    if not ranked:
        raise ValueError("自动估计没有找到满足时间容差的周期配对")
    ranked.sort(key=lambda r: (-r["matched_count"], r["start_mae_s"]))
    distinct = []
    for item in ranked:
        if all(abs(item["offset_seconds"] - other["offset_seconds"]) > 2 * tolerance for other in distinct):
            distinct.append(item)
    return ranked[0]["offset_seconds"], distinct[:8]


def error_metrics(values):
    """Input tuples are (system, reference), units seconds; bias is system-reference."""
    if not values:
        return {"n": 0, "bias_s": None, "mae_s": None, "rmse_s": None,
                "mape_pct": None, "difference_sd_s": None, "loa_low_s": None, "loa_high_s": None}
    errors = [a - b for a, b in values]
    bias = stats.mean(errors)
    sd = stats.stdev(errors) if len(errors) > 1 else None
    ratios = [abs(a - b) / abs(b) * 100 for a, b in values if b != 0]
    return {"n": len(errors), "bias_s": bias, "mae_s": stats.mean(map(abs, errors)),
            "rmse_s": math.sqrt(stats.mean(e * e for e in errors)),
            "mape_pct": stats.mean(ratios) if ratios else None, "difference_sd_s": sd,
            "loa_low_s": bias - 1.96 * sd if sd is not None else None,
            "loa_high_s": bias + 1.96 * sd if sd is not None else None}


def write_csv(path, rows, fields):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()})


def source_record(path):
    path = Path(path).resolve()
    return {"path": str(path), "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def run(args):
    tolerance = finite(args.tolerance, "匹配容差")
    if tolerance <= 0:
        raise ValueError("匹配容差必须大于 0")
    paths = []
    for name in args.gait:
        found = sorted(glob.glob(name))
        if not found:
            raise ValueError(f"TXT 文件不存在：{name}")
        paths.extend(Path(p).resolve() for p in found)
    paths = list(dict.fromkeys(paths))
    pressure_path = Path(args.pressure).resolve()
    system, warnings = parse_system(paths, args.default_side)
    pressure = parse_pressure(pressure_path)
    origin = min(c.start for c in system)
    alignment_count = sum((bool(args.auto_align), args.pressure_zero is not None,
                           args.offset_seconds is not None, args.anchor_pressure is not None or args.anchor_system is not None))
    if alignment_count != 1:
        raise ValueError("请选择且仅选择一种对齐方式：自动估计、压力0秒北京时间、同步事件或直接偏移秒数。")
    candidates = []
    if args.auto_align:
        offset, candidates = estimate_offset(system, pressure, origin, tolerance, args.swap_sides)
        mode = "automatic_exploratory"
        warnings.append("自动偏移由当前数据拟合，开始时间误差不是独立精度评价；周期性步行可能错开整周期，需用外部同步点核验。")
        if len(candidates) > 1 and candidates[1]["matched_count"] >= candidates[0]["matched_count"] - 1:
            warnings.append("存在配对数量接近的其他时间偏移，请查看偏移候选.csv，不应仅凭匹配数量确定正确同步位置。")
    elif args.pressure_zero is not None:
        offset = timestamp(args.pressure_zero) - origin
        mode = "manual_pressure_zero"
    elif args.offset_seconds is not None:
        offset = finite(args.offset_seconds, "偏移秒数")
        mode = "manual_offset"
    else:
        if args.anchor_pressure is None or args.anchor_system is None:
            raise ValueError("同步事件需要同时填写 --anchor-pressure 和 --anchor-system")
        pressure_anchor = finite(args.anchor_pressure, "同步事件压力秒数")
        if pressure_anchor < 0:
            raise ValueError("同步事件压力秒数不能为负")
        offset = timestamp(args.anchor_system) - pressure_anchor - origin
        mode = "manual_anchor"
    if not args.same_trial_confirmed:
        warnings.append("尚未确认两份输入属于同一次步行，结果仅作流程检查。")
    warnings.append("固定偏移对齐，不缩放时间、不按周期时长挑选配对；时间容差为技术匹配设置，不代表临床合格标准。")
    rejected = sum(c.quality.upper() == "REJECT" for c in system)
    if rejected:
        warnings.append(f"系统 {len(system)} 个周期中有 {rejected} 个 REJECT，全部保留；另列非 REJECT 已知质量子集，不能据此忽略低质量周期。")
    if args.swap_sides:
        warnings.append("已手动交换压力仪左右侧映射；原始侧别仍保留在导出表中。")
    invalid_system = sum(not c.valid for c in system)
    if invalid_system:
        warnings.append(f"{invalid_system} 个系统周期字段无效，已保留但未参与匹配，详见系统步态周期.csv。")
    pairs = ordered_pairs(system, pressure, origin, offset, tolerance, args.swap_sides)
    sys_used, ref_used = {i for i, _ in pairs}, {j for _, j in pairs}
    mapped_pressure_side = lambda s: {"left": "right", "right": "left"}[s] if args.swap_sides else s
    rows = []
    for i, j in pairs:
        a, b = system[i], pressure[j]
        row = {"系统ID": a.uid, "系统原编号": a.number, "系统文件": a.source, "压力ID": b.uid,
               "系统侧别": a.side, "压力原侧别": b.side, "系统质量": a.quality,
               "系统记录编号": a.record_number, "系统视频开始_s": a.video_start,
               "系统视频结束_s": a.video_end, "系统相对开始_s": a.relative_start,
               "系统相对结束_s": a.relative_end, "系统终审状态": a.audit_status,
               "人工复核提示": a.review_hint,
               "系统开始_北京时间": datetime_text(a.start), "压力开始_s": b.start,
               "压力映射开始_北京时间": datetime_text(origin + offset + b.start),
               "开始误差_s": a.start - origin - offset - b.start,
               "结束误差_s": a.end - origin - offset - b.end}
        for label, attr in (("周期", "period"), ("本侧支撑", "stance"), ("本侧摆动", "swing")):
            av, bv = getattr(a, attr), getattr(b, attr)
            row.update({f"系统{label}_s": av, f"压力{label}_s": bv,
                        f"{label}误差_s": av - bv if av is not None and bv is not None else None,
                        f"{label}绝对百分比误差": abs(av-bv)/bv*100 if av is not None and bv is not None and bv > 0 else None})
        rows.append(row)

    metrics = []
    for subset in ("全部匹配", "非REJECT且质量已知"):
        for side in ("all", "left", "right"):
            selected = [(system[i], pressure[j]) for i, j in pairs
                        if (side == "all" or system[i].side == side)
                        and (subset == "全部匹配" or system[i].quality.upper() not in ("REJECT", "UNKNOWN", ""))]
            for label, attr in (("周期", "period"), ("本侧支撑", "stance"), ("本侧摆动", "swing")):
                values = [(getattr(a, attr), getattr(b, attr)) for a, b in selected
                          if getattr(a, attr) is not None and getattr(b, attr) is not None]
                metrics.append({"子集": subset, "侧别": side, "指标": label, **error_metrics(values)})
    smin, smax = min(c.start-origin for c in system), max(c.end-origin for c in system)
    pmin, pmax = min(c.start+offset for c in pressure), max(c.end+offset if c.end is not None else c.start+c.stance+offset for c in pressure)
    overlap = (max(smin, pmin), min(smax, pmax))
    present_sides = {c.side for c in system if c.valid}
    eligible = {j for j, c in enumerate(pressure) if c.valid and mapped_pressure_side(c.side) in present_sides
                and c.start+offset >= overlap[0]-tolerance and c.end+offset <= overlap[1]+tolerance}
    eligible_used = ref_used & eligible
    unmatched = []
    for name, cycles, used in (("system", system, sys_used), ("pressure", pressure, ref_used)):
        for index, c in enumerate(cycles):
            if index in used:
                continue
            reason = c.reason if not c.valid else "no_start_within_tolerance"
            if name == "pressure" and c.valid:
                if mapped_pressure_side(c.side) not in present_sides:
                    reason = "side_not_reported_by_system"
                elif index not in eligible:
                    reason = "outside_shared_full_cycle_window"
            unmatched.append({"来源": name, "ID": c.uid, "原侧别": c.side, "原编号": c.number,
                              "原因": reason, "原文件": c.source, "源行号": c.line})
    summary = {"version": VERSION, "created_at": datetime.now(BEIJING).isoformat(), "alignment_mode": mode,
               "same_trial_confirmed": bool(args.same_trial_confirmed),
               "time_alignment_fitted_to_current_cycles": mode == "automatic_exploratory",
               "origin_beijing": datetime_text(origin), "offset_seconds": offset,
               "pressure_zero_beijing": datetime_text(origin + offset), "swap_pressure_sides": bool(args.swap_sides),
               "mapping": "system_epoch = system_origin_epoch + offset_seconds + pressure_seconds",
               "match_rule": "same mapped foot; monotonic one-to-one; start tolerance only; maximize count then minimize start residual",
               "tolerance_s": tolerance, "system_cycle_count": len(system), "system_invalid_count": invalid_system,
               "system_input_formats": dict(Counter(c.input_format for c in system)),
               "system_quality_counts": dict(Counter(c.quality for c in system)),
               "system_reject_count": rejected, "pressure_stance_count": len(pressure),
               "pressure_valid_stride_count": sum(c.valid for c in pressure), "matched_count": len(pairs),
               "unmatched_system_count": len(system)-len(sys_used), "unmatched_pressure_count": len(pressure)-len(ref_used),
               "shared_window_eligible_pressure_count": len(eligible),
               "shared_window_matched_pressure_count": len(eligible_used),
               "shared_window_match_fraction": len(eligible_used)/len(eligible) if eligible else None,
               "alignment_candidates": candidates, "metrics": metrics, "warnings": warnings,
               "sources": [source_record(p) for p in [*paths, pressure_path]]}
    if not pairs:
        warnings.append("没有满足时间容差的配对；请核查偏移符号、同步点、侧别及两个文件的时间范围。")
    # Never overwrite existing results: every run gets a separate directory.
    output_root = Path(args.output).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=datetime.now(BEIJING).strftime("对齐_%Y%m%d_%H%M%S_%f_"),dir=output_root))
    cycle_fields = list(asdict(system[0]))
    for name, cycles in (("系统步态周期.csv", system), ("压力步态周期.csv", pressure)):
        write_csv(run_dir/name, [asdict(c) for c in cycles], cycle_fields)
    comparison_fields = ["系统ID", "系统原编号", "系统文件", "压力ID", "系统侧别", "压力原侧别", "系统质量",
                         "系统记录编号", "系统视频开始_s", "系统视频结束_s", "系统相对开始_s", "系统相对结束_s", "系统终审状态", "人工复核提示",
                         "系统开始_北京时间", "压力开始_s", "压力映射开始_北京时间", "开始误差_s", "结束误差_s"]
    for label in ("周期", "本侧支撑", "本侧摆动"):
        comparison_fields.extend([f"系统{label}_s", f"压力{label}_s", f"{label}误差_s", f"{label}绝对百分比误差"])
    write_csv(run_dir/"逐周期对比.csv", rows, comparison_fields)
    write_csv(run_dir/"未匹配周期.csv", unmatched, ["来源", "ID", "原侧别", "原编号", "原因", "原文件", "源行号"])
    write_csv(run_dir/"误差汇总.csv", metrics, ["子集", "侧别", "指标", *error_metrics([]).keys()])
    write_csv(run_dir/"偏移候选.csv", candidates, ["offset_seconds", "matched_count", "start_mae_s"])
    (run_dir/"report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    make_html(run_dir/"对齐报告.html", summary, system, pressure, pairs, origin, offset, rows)
    return run_dir, summary


def make_html(path, summary, system, pressure, pairs, origin, offset, rows):
    esc = lambda value: html.escape(str(value))
    start = min(min(c.start-origin for c in system), min(c.start+offset for c in pressure))
    finish = max(max(c.end-origin for c in system), max(c.start+c.stance+offset for c in pressure))
    span = max(1.0, finish-start)
    x = lambda value: 105+(value-start)/span*1040
    svg = ['<svg viewBox="0 0 1200 260" role="img" aria-label="两套设备周期对齐时间轴">']
    p_used, s_used = {j for _, j in pairs}, {i for i, _ in pairs}
    for k in range(11):
        t = start+span*k/10
        svg.append(f'<path d="M{x(t):.2f} 20V220" stroke="#ddd"/><text x="{x(t):.2f}" y="242" font-size="12" text-anchor="middle">{t:.1f}s</text>')
    for side, y in (("left", 40), ("right", 140)):
        svg.append(f'<text x="4" y="{y+15}" font-size="13">{esc(side)} 压力</text><text x="4" y="{y+51}" font-size="13">{esc(side)} 系统</text>')
        for kind, cycles, used, yy, color in (("pressure", pressure, p_used, y, "#2576a5"), ("system", system, s_used, y+36, "#d27528")):
            for i, c in enumerate(cycles):
                mapped = {"left":"right", "right":"left"}[c.side] if kind=="pressure" and summary["swap_pressure_sides"] else c.side
                if mapped != side:
                    continue
                a = c.start+offset if kind=="pressure" else c.start-origin
                b = (c.end+offset if c.end is not None else a+c.stance) if kind=="pressure" else c.end-origin
                stroke = "#b72435" if i not in used else "white"
                svg.append(f'<rect x="{x(a):.2f}" y="{yy}" width="{max(.5,x(b)-x(a)):.2f}" height="22" fill="{color}" fill-opacity="{1 if c.valid else .25}" stroke="{stroke}"><title>{esc(c.uid)}; {a:.3f}–{b:.3f}s; quality={esc(c.quality)}; {esc(c.reason)}</title></rect>')
    svg.append('</svg>')
    metrics = [m for m in summary["metrics"] if m["子集"]=="全部匹配" and m["侧别"]=="all"]
    fmt = lambda v: "—" if v is None else f"{v:.4f}"
    metric_rows = ''.join(f'<tr><td>{m["指标"]}</td><td>{m["n"]}</td><td>{fmt(m["bias_s"])}</td><td>{fmt(m["mae_s"])}</td><td>{fmt(m["rmse_s"])}</td><td>{fmt(m["mape_pct"])}</td></tr>' for m in metrics)
    table_rows = ''.join('<tr>'+''.join(f'<td>{esc(fmt(r[k]) if isinstance(r[k],float) else r[k])}</td>' for k in ("系统ID","压力ID","系统侧别","系统质量","开始误差_s","系统周期_s","压力周期_s","周期误差_s"))+'</tr>' for r in rows)
    warning_html = ''.join(f'<li>{esc(w)}</li>' for w in summary["warnings"])
    candidates_html = ''.join(f'<tr><td>{c["offset_seconds"]:.6f}</td><td>{c["matched_count"]}</td><td>{c["start_mae_s"]:.6f}</td></tr>' for c in summary["alignment_candidates"])
    sources = ''.join(f'<li>{esc(s["path"])}<br><small>SHA256 {s["sha256"]}</small></li>' for s in summary["sources"])
    status = "自动估计：需用同步点核验" if summary["alignment_mode"]=="automatic_exploratory" else "手动时间映射：请确认同步点来自独立记录"
    content = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>步行花园 · 压力仪对齐报告</title>
<style>body{{font:16px/1.65 "Microsoft YaHei",sans-serif;color:#20343a;background:#f5f7f5;margin:0}}main{{max-width:1180px;margin:auto;padding:28px}}section{{background:white;border:1px solid #dce5df;border-radius:12px;padding:20px;margin:18px 0}}h1{{font-size:27px}}h2{{font-size:20px}}table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{border-bottom:1px solid #ddd;text-align:left;padding:9px;white-space:nowrap}}th{{background:#e9f0ec}}.scroll{{overflow:auto}}.warning{{background:#fff6de}}small{{color:#617575;overflow-wrap:anywhere}}svg{{width:100%;min-width:780px}}a{{color:#176449}}</style>
<main><h1>步行花园 · 足底压力对齐</h1><p>{esc(status)} · {esc(summary["created_at"])}</p>
<section class="warning"><ul>{warning_html}</ul></section>
<section><h2>时间对应关系</h2><p>压力仪 0 秒 → <b>{esc(summary["pressure_zero_beijing"])}</b>（北京时间）<br>系统时间 = {esc(summary["origin_beijing"])} + 压力秒数 + ({offset:.6f}) 秒。无时间缩放。</p>
<p>系统 {len(system)} 个周期；压力 {len(pressure)} 段支撑 / {summary["pressure_valid_stride_count"]} 个有效完整周期；配对 {len(pairs)} 个。系统未匹配 {summary["unmatched_system_count"]} 个。<br>共同时间范围内、系统实际报告侧别的有效完整压力周期：匹配 {summary["shared_window_matched_pressure_count"]} / {summary["shared_window_eligible_pressure_count"]}。其他侧别和边界周期单独保留。</p></section>
<section><h2>对齐时间轴</h2><p>横轴相对首个系统周期开始；蓝色为压力周期，橙色为系统周期，红框为未匹配，淡色为无效或末尾不完整周期。悬停查看原编号。</p><div class="scroll">{''.join(svg)}</div></section>
<section><h2>周期与本侧支撑 / 摆动误差</h2><p>误差 = 系统 − 压力；单位秒。只比较周期锚定脚，不将另一只脚的截断相位混入评价。开始时间仅用于配对，周期时长不参与配对评分。</p><div class="scroll"><table><tr><th>指标</th><th>n</th><th>偏差 s</th><th>MAE s</th><th>RMSE s</th><th>MAPE %</th></tr>{metric_rows}</table></div><p>分左右侧、质量子集及差值标准差、描述性 95% 一致性界限见 <a href="误差汇总.csv">误差汇总.csv</a>；一致性界限为均值±1.96×样本标准差，不是置信区间，也不是临床合格阈值。n=0 时留空。</p></section>
<section><h2>逐周期对比</h2><div class="scroll"><table><tr><th>系统ID</th><th>压力ID</th><th>系统侧别</th><th>质量</th><th>开始误差 s</th><th>系统周期 s</th><th>压力周期 s</th><th>周期误差 s</th></tr>{table_rows}</table></div></section>
<section><h2>其他偏移候选</h2><p>偏移值均相对首个系统周期；自动模式下周期性信号可能有多个解。手动同步时本表为空。</p><table><tr><th>偏移 s</th><th>匹配数</th><th>开始 MAE s（拟合内）</th></tr>{candidates_html}</table></section>
<section><h2>导出与来源</h2><p><a href="逐周期对比.csv">逐周期对比</a> · <a href="压力步态周期.csv">压力周期计算</a> · <a href="系统步态周期.csv">系统解析</a> · <a href="未匹配周期.csv">未匹配明细</a> · <a href="偏移候选.csv">偏移候选</a> · <a href="report.json">完整参数和审计记录</a></p><ul>{sources}</ul></section></main></html>'''
    Path(path).write_text(content, encoding="utf-8")


def parser():
    p = argparse.ArgumentParser(description="步行花园 TXT 与足底压力支撑期 CSV 对齐；无参数打开图形界面。")
    p.add_argument("--gui", action="store_true")
    p.add_argument("--gait", nargs="+", help="本次测量的精简 CSV 或 TXT；可多个文件或通配符，请勿混选两种格式")
    p.add_argument("--pressure", help="压力仪的支撑期.csv")
    p.add_argument("--output", default=str(Path(sys.executable if getattr(sys,"frozen",False) else __file__).resolve().parent/"output"))
    p.add_argument("--auto-align", action="store_true", help="自动估计固定偏移，仅作探索，需同步点核验")
    p.add_argument("--pressure-zero", help="压力 CSV 0 秒对应的北京时间，例如 2026-12-01T09:00:00.000")
    p.add_argument("--anchor-pressure", type=float, help="同一个同步动作在压力 CSV 中的秒数")
    p.add_argument("--anchor-system", help="同一个同步动作在系统时间轴上的北京时间")
    p.add_argument("--offset-seconds", type=float, help="映射：系统相对首周期秒数 = 压力秒数 + 此值；支持负数")
    p.add_argument("--tolerance", type=float, default=.25, help="开始事件匹配容差，秒，默认 0.25；不用于限制时长误差")
    p.add_argument("--swap-sides", action="store_true", help="手动交换压力左右映射（镜像问题需独立确认）")
    p.add_argument("--default-side", choices=["left", "right"], help="仅给未注明侧别的旧 TXT 补充锚定脚")
    p.add_argument("--same-trial-confirmed", action="store_true", help="确认输入属于同一次步行")
    return p


def gui(initial=None):
    import threading
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    import os
    import webbrowser
    root = tk.Tk()
    root.title("步行花园 · 足底压力数据对齐")
    root.geometry("900x690")
    frame = ttk.Frame(root, padding=20); frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="足底压力与步行花园 · 周期对齐", font=("Microsoft YaHei",17)).grid(row=0,column=0,columnspan=3,sticky="w",pady=(0,14))
    initial = initial or parser().parse_args([])
    chosen = list(initial.gait or [])
    text_paths = tk.StringVar(value=(f"已选择 {len(chosen)} 个文件："+"; ".join(Path(s).name for s in chosen)) if chosen else "")
    pressure = tk.StringVar(value=initial.pressure or "")
    output = tk.StringVar(value=initial.output)
    def choose_gait():
        selected = filedialog.askopenfilenames(title="选择系统精简 CSV 或 TXT（请勿混选两种格式）", filetypes=[("步态输出","*.csv *.txt"),("系统精简 CSV","*.csv"),("步态 TXT","*.txt")])
        if selected:
            chosen[:] = selected; text_paths.set(f"已选择 {len(chosen)} 个文件："+"; ".join(Path(s).name for s in chosen))
    for row, label, var, command in (
        (1,"系统 CSV / TXT",text_paths,choose_gait),
        (2,"压力支撑期 CSV",pressure,lambda: pressure.set(filedialog.askopenfilename(filetypes=[("支撑期 CSV","*.csv")]) or pressure.get())),
        (3,"结果保存目录",output,lambda: output.set(filedialog.askdirectory() or output.get()))):
        ttk.Label(frame,text=label).grid(row=row,column=0,sticky="w",pady=6)
        ttk.Entry(frame,textvariable=var,state="readonly" if row==1 else "normal").grid(row=row,column=1,sticky="ew",padx=8)
        ttk.Button(frame,text="选择",command=command).grid(row=row,column=2)
    initial_mode = "压力0秒的北京时间" if initial.pressure_zero is not None else "同一个同步事件" if initial.anchor_pressure is not None else "直接输入偏移秒数" if initial.offset_seconds is not None else "自动估计（需核验）"
    mode = tk.StringVar(value=initial_mode)
    ttk.Label(frame,text="对齐方式").grid(row=4,column=0,sticky="w",pady=10)
    mode_box = ttk.Combobox(frame,textvariable=mode,state="readonly",values=["自动估计（需核验）","压力0秒的北京时间","同一个同步事件","直接输入偏移秒数"])
    mode_box.grid(row=4,column=1,sticky="ew",padx=8)
    zero, anchor_p, anchor_s, offset, tolerance = [tk.StringVar(value="" if v is None else str(v)) for v in (initial.pressure_zero,initial.anchor_pressure,initial.anchor_system,initial.offset_seconds,initial.tolerance)]
    entries = {}
    for row,label,var in ((5,"压力0秒北京时间",zero),(6,"同步事件：压力秒数",anchor_p),(7,"同步事件：系统北京时间",anchor_s),(8,"直接偏移（秒）",offset),(9,"开始匹配容差（秒）",tolerance)):
        ttk.Label(frame,text=label).grid(row=row,column=0,sticky="w",pady=5)
        entries[row] = ttk.Entry(frame,textvariable=var)
        entries[row].grid(row=row,column=1,sticky="ew",padx=8)
    def show_mode(event=None):
        active = {"自动估计（需核验）":set(),"压力0秒的北京时间":{5},"同一个同步事件":{6,7},"直接输入偏移秒数":{8}}[mode.get()]
        for row in (5,6,7,8):
            entries[row].configure(state="normal" if row in active else "disabled")
    mode_box.bind("<<ComboboxSelected>>",show_mode)
    show_mode()
    ttk.Label(frame,text="北京时间格式：2026-12-01 09:00:00.000；只需填写所选方式对应的字段。",wraplength=760).grid(row=10,column=0,columnspan=3,sticky="w",pady=8)
    same, swap = tk.BooleanVar(value=initial.same_trial_confirmed), tk.BooleanVar(value=initial.swap_sides)
    ttk.Checkbutton(frame,text="我确认两份数据属于同一次步行",variable=same).grid(row=11,column=0,columnspan=3,sticky="w")
    ttk.Checkbutton(frame,text="交换压力左右侧（仅在已确认镜像颠倒时勾选）",variable=swap).grid(row=12,column=0,columnspan=3,sticky="w")
    ttk.Label(frame,text="自动估计不代替独立同步。每次生成新结果目录，原始文件保持完整。",wraplength=760).grid(row=13,column=0,columnspan=3,sticky="w",pady=8)
    status = tk.StringVar(value="请选择两套设备的数据文件。")
    ttk.Label(frame,textvariable=status,wraplength=760).grid(row=15,column=0,columnspan=3,sticky="w",pady=10)
    last = []
    def open_report():
        if not last:
            return
        report = (last[0]/"对齐报告.html").resolve()
        try:
            # Open the local file directly. Some Windows URL handlers discard a
            # file:// URL and open a home page instead of the requested report.
            if sys.platform == "win32":
                os.startfile(str(report))
            elif not webbrowser.open(report.as_uri()):
                raise OSError("没有可用的默认浏览器")
        except OSError as exc:
            messagebox.showinfo("报告已保存",f"请手动打开：\n{report}\n\n{exc}")
    def completed(result=None, error=None):
        button.configure(state="normal")
        if error:
            status.set("处理失败："+error); messagebox.showerror("无法对齐",error); return
        folder, summary = result; last[:] = [folder]
        status.set(f"完成：匹配 {summary['matched_count']} 个周期。结果：{folder}")
        open_report()
    def start():
        try:
            if not chosen or not pressure.get():
                raise ValueError("请先选择系统 CSV/TXT 和压力支撑期 CSV")
            if not output.get().strip():
                raise ValueError("请选择结果保存目录")
            args = parser().parse_args([])
            args.gait, args.pressure, args.output = list(chosen), pressure.get(), output.get()
            args.tolerance = finite(tolerance.get())
            args.default_side = initial.default_side
            args.same_trial_confirmed, args.swap_sides = same.get(), swap.get()
            if mode.get().startswith("自动"):
                args.auto_align = True
            elif mode.get().startswith("压力"):
                args.pressure_zero = zero.get()
            elif mode.get().startswith("同一个"):
                args.anchor_pressure, args.anchor_system = finite(anchor_p.get()), anchor_s.get()
            else:
                args.offset_seconds = finite(offset.get())
        except Exception as exc:
            messagebox.showerror("请检查输入",str(exc)); return
        button.configure(state="disabled"); status.set("正在解析和对齐，请稍候…")
        def worker():
            try:
                result = run(args)
            except Exception as exc:
                root.after(0,lambda message=str(exc): completed(error=message))
            else:
                root.after(0,lambda: completed(result=result))
        threading.Thread(target=worker,daemon=True).start()
    button = ttk.Button(frame,text="开始对齐并打开报告",command=start)
    button.grid(row=14,column=0,columnspan=2,sticky="ew",pady=8)
    ttk.Button(frame,text="打开最近报告",command=open_report).grid(row=14,column=2)
    frame.columnconfigure(1,weight=1)
    root.mainloop()


def main():
    p = parser()
    args = p.parse_args()
    if args.gui or len(sys.argv)==1:
        gui(args); return 0
    if not args.gait or not args.pressure:
        p.error("命令行模式需要 --gait 与 --pressure")
    try:
        folder, summary = run(args)
        print(json.dumps({"output":str(folder),"matched":summary["matched_count"],"mode":summary["alignment_mode"]},ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        print("错误："+str(exc),file=sys.stderr); return 2


if __name__ == "__main__":
    raise SystemExit(main())

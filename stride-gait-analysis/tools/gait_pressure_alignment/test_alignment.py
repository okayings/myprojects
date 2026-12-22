"""Synthetic ground-truth tests; no patient data and no original-file mutations."""
import csv
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

import gait_pressure_align as g


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.origin = g.timestamp("2026-12-01 09:00:00")

    def series(self):
        periods = [1.21, 1.53, .97, 1.84, 1.12, 1.37, .86, 1.68, 1.07, 1.43]
        pressure, system = [], []
        t = 0.0
        for i, period in enumerate(periods):
            pressure.append(g.Cycle(f"P{i}", "right", t+4.25, t+4.25+period, period, .6*period, .4*period))
            system.append(g.Cycle(f"S{i}", "right", self.origin+t, self.origin+t+period, period, .6*period, .4*period, quality="REJECT"))
            t += period
        return system, pressure

    def stance_file(self, rows=None):
        path = self.root/"支撑期.csv"
        fields = ["side","cycle","start_time_s","end_time_s","duration_s","valid_for_time","complete","complete_entry","complete_exit"]
        if rows is None:
            rows = []
            for i, start in enumerate([4.25,5.46,6.99,7.96,9.8]):
                rows.append(dict(side="right",cycle=i+1,start_time_s=start,end_time_s=start+.6,
                                 duration_s=.6,valid_for_time="TRUE",complete="TRUE",complete_entry="TRUE",complete_exit="TRUE"))
        with path.open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader(); writer.writerows(rows)
        return path

    def system_file(self, cycles):
        path = self.root/"步态.txt"
        text=[]
        for i,c in enumerate(cycles):
            prefix="左" if c.side=="left" else "右"
            text.append(f"  周期 {i+1}\n    检测质量等级(诊断): {c.quality}\n    周期来源: sagittal_foot_events ({c.side})\n"
                        f"    开始时间(北京时间): {g.datetime_text(c.start)}\n    结束时间(北京时间): {g.datetime_text(c.end)}\n"
                        f"    步态周期时长: {c.period:.3f} s\n    {prefix}支撑相时间: {c.stance:.3f} s\n    {prefix}摆动相时间: {c.swing:.3f} s\n")
        path.write_text("".join(text),encoding="utf-8")
        return path

    def test_stride_is_same_foot_start_to_next_start_not_stance(self):
        cycles=g.parse_pressure(self.stance_file())
        self.assertAlmostEqual(cycles[0].period,1.21)
        self.assertAlmostEqual(cycles[0].stance,.6)
        self.assertAlmostEqual(cycles[0].swing,.61)
        self.assertFalse(cycles[-1].valid)
        self.assertIsNone(cycles[-1].period)

    def test_invalid_contact_is_not_bridged(self):
        path=self.stance_file()
        path.write_text(path.read_text(encoding="utf-8-sig").replace("right,2,", "right,3,"),encoding="utf-8-sig")
        with self.assertRaisesRegex(ValueError,"重复"):
            g.parse_pressure(path)
        rows=list(csv.DictReader(self.stance_file().read_text(encoding="utf-8-sig").splitlines()))
        rows[1]["complete"]="FALSE"
        cycles=g.parse_pressure(self.stance_file(rows))
        self.assertFalse(cycles[0].valid)
        self.assertIn("next_contact_invalid",cycles[0].reason)
        self.assertFalse(cycles[1].valid)
        self.assertTrue(cycles[2].valid)

    def test_missing_contact_number_marks_long_stride_invalid(self):
        rows=list(csv.DictReader(self.stance_file().read_text(encoding="utf-8-sig").splitlines()))
        del rows[1]
        cycles=g.parse_pressure(self.stance_file(rows))
        self.assertIn("non_consecutive",cycles[0].reason)
        self.assertFalse(cycles[0].valid)

    def test_known_offset_and_missing_cycle(self):
        system,pressure=self.series(); del system[3]
        pairs=g.ordered_pairs(system,pressure,self.origin,-4.25,.1)
        self.assertEqual(len(pairs),9)
        self.assertEqual([j for _,j in pairs],[0,1,2,4,5,6,7,8,9])
        self.assertEqual(len({j for _,j in pairs}),9)

    def test_duration_error_does_not_select_or_reject_pairs(self):
        system,pressure=self.series()
        system[2]=replace(system[2],period=3.0,end=system[2].start+3.0)
        pairs=g.ordered_pairs(system,pressure,self.origin,-4.25,.1)
        self.assertEqual(len(pairs),10)
        self.assertIn((2,2),pairs)

    def test_maximize_count_instead_of_greedy_nearest(self):
        system=[g.Cycle("s0","right",self.origin+.10,self.origin+.2,.1,.05,.05),
                g.Cycle("s1","right",self.origin+.30,self.origin+.4,.1,.05,.05)]
        pressure=[g.Cycle("p0","right",0,.1,.1,.05,.05),g.Cycle("p1","right",.16,.26,.1,.05,.05)]
        self.assertEqual(g.ordered_pairs(system,pressure,self.origin,0,.15),[(0,0),(1,1)])

    def test_auto_recovers_known_offset(self):
        system,pressure=self.series(); del system[4]
        offset,candidates=g.estimate_offset(system,pressure,self.origin,.1)
        self.assertAlmostEqual(offset,-4.25,places=5)
        self.assertEqual(candidates[0]["matched_count"],9)

    def test_auto_retains_periodic_alternatives(self):
        pressure=[g.Cycle(f"P{i}","right",i*1.2,i*1.2+1.2,1.2,.8,.4) for i in range(15)]
        system=[g.Cycle(f"S{i}","right",self.origin+i*1.2,self.origin+i*1.2+1.2,1.2,.8,.4) for i in range(8)]
        _,candidates=g.estimate_offset(system,pressure,self.origin,.1)
        self.assertGreater(len(candidates),1)
        self.assertTrue(all(c["matched_count"]==8 for c in candidates[:2]))

    def test_side_mapping_is_explicit(self):
        system,pressure=self.series()
        pressure=[replace(c,side="left") for c in pressure]
        self.assertEqual(g.ordered_pairs(system,pressure,self.origin,-4.25,.1),[])
        self.assertEqual(len(g.ordered_pairs(system,pressure,self.origin,-4.25,.1,True)),10)

    def test_parser_deduplicates_parts_and_preserves_reject(self):
        system,_=self.series()
        path=self.system_file(system)
        cycles,warnings=g.parse_system([path,path])
        self.assertEqual(len(cycles),10)
        self.assertEqual(len(warnings),10)
        self.assertTrue(all(c.valid and c.quality=="REJECT" for c in cycles))

    def test_conflicting_duplicate_rejected(self):
        system,_=self.series(); path=self.system_file(system)
        other=self.root/"conflict.txt"
        other.write_text(path.read_text(encoding="utf-8").replace("REJECT","GOOD"),encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"冲突"):
            g.parse_system([path,other])

    def test_timezones_missing_metrics_and_error_sign(self):
        self.assertEqual(g.timestamp("2026-12-01 09:00:00"),g.timestamp("2026-12-01T01:00:00Z"))
        values=g.error_metrics([(1.1,1.0),(.8,1.0)])
        self.assertAlmostEqual(values["bias_s"],-.05)
        self.assertAlmostEqual(values["mae_s"],.15)
        self.assertIsNone(g.error_metrics([])["mae_s"])
        self.assertIsNone(g.error_metrics([(1,1)])["loa_low_s"])

    def test_manual_anchor_and_zero_produce_identical_mapping(self):
        system,_=self.series(); path=self.system_file(system[:4]); pressure=self.stance_file()
        basic=["--gait",str(path),"--pressure",str(pressure),"--output",str(self.root/"results"),"--same-trial-confirmed"]
        zero=g.datetime_text(self.origin-4.25)
        a=g.parser().parse_args(basic+["--pressure-zero",zero])
        b=g.parser().parse_args(basic+["--anchor-pressure","4.25","--anchor-system",g.datetime_text(self.origin)])
        before=[g.source_record(p) for p in (path,pressure)]
        folder1,report1=g.run(a); folder2,report2=g.run(b)
        self.assertEqual(report1["matched_count"],4)
        self.assertEqual(report1["offset_seconds"],report2["offset_seconds"])
        self.assertNotEqual(folder1,folder2)
        self.assertEqual(before,[g.source_record(p) for p in (path,pressure)])
        self.assertTrue((folder1/"对齐报告.html").is_file())
        self.assertEqual((folder1/"逐周期对比.csv").read_bytes()[:3],b'\xef\xbb\xbf')
        self.assertTrue(all(m["n"]==0 for m in report1["metrics"] if m["子集"]!="全部匹配"))
        self.assertFalse(report1["time_alignment_fitted_to_current_cycles"])

    def test_no_matches_still_export_auditable_report(self):
        system,_=self.series(); path=self.system_file(system[:4]); pressure=self.stance_file()
        a=g.parser().parse_args(["--gait",str(path),"--pressure",str(pressure),"--offset-seconds","1000","--output",str(self.root/"results")])
        folder,summary=g.run(a)
        self.assertEqual(summary["matched_count"],0)
        self.assertEqual(summary["shared_window_eligible_pressure_count"],0)
        self.assertEqual(summary["unmatched_system_count"],4)
        self.assertTrue((folder/"未匹配周期.csv").exists())

    def test_nonfinite_inputs_and_mixed_modes_fail(self):
        for value in ("nan","inf","-inf"):
            with self.assertRaises(ValueError): g.finite(value)
        system,_=self.series(); path=self.system_file(system[:4]); pressure=self.stance_file()
        a=g.parser().parse_args(["--gait",str(path),"--pressure",str(pressure),"--auto-align","--offset-seconds","0"])
        with self.assertRaisesRegex(ValueError,"仅选择一种"):
            g.run(a)

    def new_log(self, audit=True, footer=True):
        text = """步态周期实时日志（与医护端界面一致）:
周期 1（记录 3）  周期时长 1.700 s  · 视频 3.633 s → 5.333 s
北京时间  开始 2026-11-30 19:25:27.869  · 结束 2026-11-30 19:25:29.569
左足  支撑相 1.267 s  · 摆动相 0.433 s  · 尝试期
右足  支撑相 —  · 摆动相 —  · 暂无完整支撑时间
周期来源  侧面足部事件  · 参考侧 左足  · 当时参考 —
"""
        if audit:
            text += """
Version3.1 检测质量审计（终审统计，重复候选排除单列）:
  最终合法周期: 1
保留候选终审明细（观察记录不在本节重复计数）:
  终审周期 1（候选 3）
    终审计数状态: 保留合法周期
    终审检测等级: VALID
    周期来源: sagittal_foot_events (left)
    开始时间(北京时间): 2026-11-30 19:25:27.869
    结束时间(北京时间): 2026-11-30 19:25:29.569
    人工复核提示（不改变检测等级）: 右足缺少完整支撑事件
"""
        if footer:
            text += """
兼容格式 · 剩余未自动保存的实时支撑观测（原始快照，非终审）:
  周期 1
    检测质量等级(诊断): REJECT
    周期来源: sagittal_foot_events (right)
    开始时间(北京时间): 2026-11-30 19:25:28.000
    结束时间(北京时间): 2026-11-30 19:25:29.500
    步态周期时长: 1.500 s
"""
        path=self.root/'新版.txt';path.write_text(text,encoding='utf-8')
        return path

    def test_new_log_selects_ui_cycles_not_compatibility_observations(self):
        path=self.new_log();cycles,_=g.parse_system([path]);c=cycles[0]
        self.assertEqual(len(cycles),1)
        self.assertEqual(c.side,'left')
        self.assertEqual(c.record_number,3)
        self.assertEqual(c.quality,'VALID')
        self.assertEqual(c.left_training_status,'尝试期')
        self.assertEqual(c.audit_status,'保留合法周期')
        self.assertEqual(c.review_hint,'右足缺少完整支撑事件')
        self.assertAlmostEqual(c.video_start,3.633)
        self.assertAlmostEqual(c.period,1.7)
        self.assertIsNone(c.right_stance)
        self.assertTrue(c.valid)
        self.assertEqual(path.read_text(encoding='utf-8').splitlines()[c.line-1][:4],'周期 1')

    def test_missing_audit_is_unknown_not_training_status_or_raw_reject(self):
        cycles,warnings=g.parse_system([self.new_log(audit=False)])
        self.assertEqual(cycles[0].quality,'unknown')
        self.assertTrue(any('unknown' in w for w in warnings))

    def test_new_log_audit_must_match_candidate_side_and_time(self):
        path=self.new_log()
        path.write_text(path.read_text(encoding='utf-8').replace('sagittal_foot_events (left)','sagittal_foot_events (right)'),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'不一致'):g.parse_system([path])

    def test_broken_new_header_does_not_fall_back_to_compatibility(self):
        path=self.new_log()
        path.write_text(path.read_text(encoding='utf-8').replace('周期时长 1.700','周期时长 ???'),encoding='utf-8')
        with self.assertRaises(ValueError):g.parse_system([path])

    def test_inconsistent_video_interval_is_retained_but_not_matched(self):
        path=self.new_log()
        path.write_text(path.read_text(encoding='utf-8').replace('→ 5.333','→ 8.333'),encoding='utf-8')
        cycles,_=g.parse_system([path])
        self.assertFalse(cycles[0].valid)
        self.assertIn('video_period_conflict',cycles[0].reason)

    def test_right_reference_and_training_slow_do_not_change_quality(self):
        path=self.new_log(footer=False)
        text=path.read_text(encoding='utf-8').replace('参考侧 左足','参考侧 右足').replace('(left)','(right)')
        text=text.replace('右足  支撑相 —  · 摆动相 —  · 暂无完整支撑时间','右足  支撑相 1.200 s  · 摆动相 0.500 s  · 偏慢')
        path.write_text(text,encoding='utf-8')
        cycles,_=g.parse_system([path]);c=cycles[0]
        self.assertEqual(c.side,'right')
        self.assertAlmostEqual(c.stance,1.2)
        self.assertEqual(c.quality,'VALID')
        self.assertEqual(c.right_training_status,'偏慢')

    def clean_csv(self, name='clean.csv', rows=None):
        fields=['周期序号','开始时间_北京时间','结束时间_北京时间','相对开始_s','相对结束_s',
                '步态周期_s','参考足','左支撑相_s','左摆动相_s','右支撑相_s','右摆动相_s']
        if rows is None:
            rows=[['1','2026-12-01 09:00:00.000','2026-12-01 09:00:01.200','2','3.2','1.2','左足','.8','.4','',''],
                  ['2','2026-12-01 09:00:01.200','2026-12-01 09:00:02.500','3.2','4.5','1.3','右足','.85','.45','.9','.4']]
        path=self.root/name
        with path.open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.writer(f);writer.writerow(fields);writer.writerows(rows)
        return path

    def test_clean_csv_times_reference_foot_and_blank_phases(self):
        cycles,_=g.parse_system([self.clean_csv()])
        self.assertEqual(len(cycles),2)
        a,b=cycles
        self.assertTrue(a.valid and b.valid)
        self.assertEqual(a.side,'left');self.assertEqual(b.side,'right')
        self.assertEqual(a.line,2);self.assertEqual(b.line,3)
        self.assertEqual(a.quality,'VALID');self.assertEqual(a.input_format,'qualified_csv')
        self.assertAlmostEqual(a.relative_start,2)
        self.assertIsNone(a.video_start)
        self.assertIsNone(a.right_stance)
        self.assertAlmostEqual(b.stance,.9)
        self.assertAlmostEqual(b.swing,.4)

    def test_cumulative_csv_snapshots_are_not_double_counted(self):
        a=self.clean_csv();b=self.root/'copy.csv';b.write_bytes(a.read_bytes())
        cycles,warnings=g.parse_system([a,b])
        self.assertEqual(len(cycles),2)
        self.assertEqual(len(warnings),2)

    def test_empty_clean_csv_and_pressure_csv_wrong_slot_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'没有合格周期'):
            g.parse_system([self.clean_csv(rows=[])])
        with self.assertRaisesRegex(ValueError,'系统 CSV 缺少列'):
            g.parse_system([self.stance_file()])

    def test_clean_csv_relative_time_conflict_is_audited(self):
        path=self.clean_csv()
        path.write_text(path.read_text(encoding='utf-8-sig').replace(',2,3.2,',',2,4.2,'),encoding='utf-8-sig')
        cycles,_=g.parse_system([path])
        self.assertFalse(cycles[0].valid)
        self.assertIn('relative_period_conflict',cycles[0].reason)


if __name__=="__main__":
    unittest.main()

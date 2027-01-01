"""双语区块、字幕轨和队列持久化。"""
from pathlib import Path
import json
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pysrt

from backend.migration import media
from backend.migration.ass import AssDocument
from backend.migration.bilingual import (Bilingual, DEFAULT_AREA, UPPER, LOWER, save_boxes,
                                         split_tracks, tracks_from_ass)
from backend.migration.storage import Entry
from backend.migration.style import SubtitleStyle
from backend.migration.timeline import read_srt, Point, Status, align
import test_migration as fixtures


def noop(*args):
    pass


UP = (.45, .7, .1, .9)
DOWN = (.7, .99, .1, .9)
AREA = (.45, .99, .1, .9)
ZH = "晚上好，欢迎收看\n我是KMP新闻的宫下升"
JA = "こんばんは、\nKMPニュース宮下昇です。"


def fake_ocr(source, output, language, area, prefer, report, check, *, mode, collect_boxes, profile, ocr_engine, languages):
    assert not prefer and collect_boxes
    rows = [(120, 460+i*80, 520+i*80, t) for i, t in enumerate((ZH+"\n"+JA).splitlines())]
    output.write_text(json.dumps([[500,1850,rows]]), encoding="utf-8")
    return output


class BilingualTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.style = SubtitleStyle(size=64)
        self.lower = SubtitleStyle(size=42, color="#ffaa00")
        self.both = Bilingual("both", "japan", self.lower)

    def test_boxes_preserve_multiple_lines_fragments_and_punctuation(self):
        raw = self.root/"raw.txt"
        raw.write_text("\n".join([
            "10\t(30, 500, 20, 60)\t台标",
            "10\t(150, 650, 841, 920)\tKMPニュース宮下昇です。",
            "10\t(360, 740, 489, 545)\t欢迎收看",
            "10\t(110, 320, 480, 550)\t晚上好",
            "10\t(120, 770, 600, 670)\t我是KMP新闻的宫下升",
            "10\t(150, 510, 733, 801)\tこんばんは、",
            "30\t(150, 510, 733, 801)\t次のニュースです。"]), encoding="utf-8")
        output = self.root/"test.json"
        stamps = [pysrt.SubRipItem(1, 1000, 2000), pysrt.SubRipItem(2, 3000, 4000)]
        area = SimpleNamespace(xmin=100, xmax=900, ymin=450, ymax=990)
        save_boxes(raw, stamps, output, area, lambda ms: ms//100)
        tracks = split_tracks([json.loads(output.read_text())], ("ch","japan"), "both", noop)
        self.assertEqual([cue.text for cue in tracks[UPPER]], ["晚上好 欢迎收看\n我是KMP新闻的宫下升"])
        self.assertEqual([cue.text for cue in tracks[LOWER]], [JA, "次のニュースです。"])

    def test_order_for_unequal_durations_and_lower_line_count(self):
        upper = [pysrt.SubRipItem(1, 200, 800, ZH), pysrt.SubRipItem(2, 1800, 2000, "上方")]
        lower = [pysrt.SubRipItem(1, 100, 900, JA), pysrt.SubRipItem(2, 1500, 2100, "下方")]
        path = self.root/"combined.ass"
        self.both.write(path, {UPPER:upper, LOWER:lower}, self.style, (1920,1080))
        doc = AssDocument(path)
        plain = doc.text_cues(regions=True)
        self.assertEqual(plain[0].blocks, ("", JA))
        self.assertEqual(plain[1].text, ZH+"\n"+JA)
        self.assertEqual(plain[4].text, "上方\n下方")
        margins = [int(row[7]) for row in doc.events.values() if row[3] == UPPER]
        self.assertGreater(margins[0], margins[1])

    def test_changing_line_counts_in_one_area(self):
        samples = [
            (["晚上好"], ["それでは", "また明日", "お会いしましょう。"]),
            (["感谢大家", "收看今天的节目", "明天再见"], ["またね"]),
            ([], ["それでは", "またね"]),
            (["欢迎收看", "明天再见"], []),
        ]
        for reverse in (True, False):
            pairs = [(b, a) if reverse else (a, b) for a,b in samples]
            languages = ("japan", "ch") if reverse else ("ch", "japan")
            scan = [(t*1000, t*1000+850, [(10, y*50, y*50+40, s) for y,s in enumerate(a+b)])
                    for t,(a,b) in enumerate(pairs)]
            tracks = split_tracks([scan], languages, "both", noop)
            for i, key in enumerate((UPPER, LOWER)):
                self.assertEqual([(s.start.ordinal, s.text) for s in tracks[key]],
                                 [(t*1000,"\n".join(pair[i])) for t,pair in enumerate(pairs) if pair[i]])

    def test_ambiguous_kanji_follow_font_size_and_spacing(self):
        rows = [(0, 0, 50, "欢迎收看"), (0, 55, 105, "我们出发"),
                (0, 130, 160, "東京"), (0, 165, 195, "に行きます。")]
        scan = [(0, 800, rows), (1000, 2000, [(0, 80, 110, "こんにちは")]),
                (2200, 3000, [(0, 80, 110, "京都")])]
        result = split_tracks([scan], ("ch", "japan"), "tracks", noop)
        self.assertEqual([s.text for s in result[LOWER]], ["東京\nに行きます。", "こんにちは", "京都"])
        self.assertEqual([s.text for s in result[UPPER]], ["欢迎收看\n我们出发"])

    def test_english_and_chinese_share_one_scan(self):
        scan = [(0, 1000, [(0, 0, 30, "这里是KMP新闻"), (0, 40, 70, "Welcome to"),
                           (0, 80, 110, "KMP news")])]
        result = split_tracks([scan], ("ch", "en"), "lower", noop)
        self.assertEqual(list(result), [LOWER])
        self.assertEqual(result[LOWER][0].text, "Welcome to\nKMP news")
        with self.assertRaises(ValueError):
            split_tracks([[(0, 1000, [(0, 0, 30, "只有中文")])]], ("ch", "en"), "tracks", noop)

    def test_models_with_missing_lines_are_matched_by_position(self):
        a = [(0, 1000, [(0, 0, 40, "大家好"), (0, 50, 90, "欢迎收看")])]
        b = [(0, 1000, [(0, 100, 140, "안녕하세요")])]
        tracks = split_tracks([a, b], ("ch","korean"), "tracks", noop)
        self.assertEqual(tracks[UPPER][0].text, "大家好\n欢迎收看")
        self.assertEqual(tracks[LOWER][0].text, "안녕하세요")

    def test_modes_and_tracks_in_actual_containers(self):
        video = self.root/"target.mp4"
        fixtures.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12", "-t", "3",
                        "-c:v", "libx264", video)
        for mode, expected in (("both", [ZH, JA]), ("upper", [ZH]), ("lower", [JA]), ("tracks", [ZH,JA])):
            option = Bilingual(mode, "japan", self.lower)
            raw = self.root/(mode+".ass")
            with patch.object(media, "extract", side_effect=fake_ocr) as extract:
                option.extract(video, raw, AREA, "ch", self.style, "accurate", noop, noop)
            extract.assert_called_once()
            self.assertEqual([v[0].text for v in tracks_from_ass(AssDocument(raw)).values()], expected)
            synced = self.root/(mode+"-aligned.ass")
            align(raw, synced, [Point(0, 125, Status.MATCH)], 3000)
            for ext in ("mp4", "mkv"):
                out = media.mux(video, synced, self.root/f"{mode}-{ext}.{ext}", 3000, "ch", True, True,
                                noop, noop, style=self.style, keep_ass=True, bilingual=option)
                sidecar = read_srt(out.with_suffix(".srt"))[0]
                self.assertEqual(sidecar.text, "\n".join(expected))
                self.assertAlmostEqual(sidecar.start.ordinal, 625, delta=5)
                tracks = [codec for k, codec in media._tracks(out, noop) if k=="Subtitle"]
                self.assertEqual(len(tracks), 2 if mode=="tracks" else 1)
                if mode == "tracks":
                    for i, (code, text) in enumerate(zip(("zho","jpn"),expected)):
                        result = fixtures.ffmpeg("-i", out, "-map", "0:s:m:language:"+code,
                                                  "-f", "srt", "-").decode()
                        self.assertIn(text, result)
                        self.assertNotIn(expected[1-i], result)

    def test_independent_models_and_validation(self):
        option = Bilingual("both", "korean", self.lower)
        with self.assertRaises(ValueError):
            option.validate((.8, .5, 0, 1))
        with patch.object(media, "_probe", return_value=([], (1920,1080))), \
                patch.object(media, "extract", side_effect=fake_ocr) as extract:
            option.extract(None, self.root/"test.ass", AREA, "ch", self.style, "fast", noop, noop)
        self.assertEqual([call.args[2] for call in extract.call_args_list], ["ch","korean"])


class BilingualUiTest(unittest.TestCase):
    setUpClass = classmethod(fixtures.MigrationUiTest.setUpClass.__func__)
    setUp = fixtures.MigrationUiTest.setUp
    wait = fixtures.MigrationUiTest.wait
    reopen = fixtures.MigrationUiTest.reopen

    def test_queue_roundtrip_export_and_styles(self):
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        w.bilingual.click()
        self.assertEqual(w.a.picture.box.region, DEFAULT_AREA)
        w._draw_region(AREA)
        w.edit_band.setCurrentIndex(1)
        self.assertEqual(w.a.picture.box.region, AREA)
        w.band_output.setCurrentIndex(w.band_output.findData("tracks"))
        w.style_toggle.click()
        self.assertFalse(w.lower_styles.isHidden())
        w.lower_styles.size_box.setValue(42)
        w.lower_styles.text_color.set_color("#ffaa00")
        w.ratings[0].click()
        w.enqueue.click()
        plan = w.queue.current.plan
        self.assertEqual(plan.area, AREA)
        old = Entry("legacy", plan, "等待中", "", None).encode()
        old["plan"]["area"] = UP
        old["plan"]["bilingual"]["lower_area"] = DOWN
        self.assertEqual(Entry.decode(old).plan, plan)
        self.assertFalse(plan.prefer)
        w = self.reopen()
        self.assertEqual(w.queue.current.plan, plan)
        w.queue.edit.click()
        self.wait(lambda: w.a.duration and w.b.duration and not w.restoring)
        self.assertTrue(w.bilingual.isChecked())
        self.assertEqual(w.a.picture.box.region, AREA)
        self.assertEqual(w.lower_styles.value.size, 42)
        self.assertEqual(w.lower_styles.value.color, "#ffaa00")
        w.enqueue.click()
        with patch.object(media, "extract", side_effect=fake_ocr):
            w.queue.start.click()
            self.wait(lambda: not w.job)
        item = w.queue.current
        self.assertEqual(item.state, "已完成", item.detail)
        self.assertEqual(sum(k == "Subtitle" for k, _ in media._tracks(item.result, noop)), 2)

    def test_extract_both_and_single_area(self):
        w = self.w
        w.mode.setCurrentText("只提取字幕")
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration)
        w.bilingual.click()
        self.assertTrue(w.enqueue.isEnabled())
        self.assertEqual(w._region(), DEFAULT_AREA)
        w._draw_region(AREA)
        w.erase.click()
        self.assertEqual(w._region(), DEFAULT_AREA)
        w.enqueue.click()
        w.queue.back.click()
        self.assertFalse(w.bilingual.isChecked())
        w.mode.setCurrentText("只提取字幕")
        w.bilingual.click()
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration)
        w.band_output.setCurrentIndex(w.band_output.findData("lower"))
        w.enqueue.click()
        with patch.object(media, "extract", side_effect=fake_ocr):
            w.queue.start.click()
            self.wait(lambda: not w.job)
        self.assertEqual([read_srt(t.result)[0].text for t in w.queue.items], [ZH+"\n"+JA,JA])

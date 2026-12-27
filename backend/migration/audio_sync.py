"""在独立目录里用项目自带的 Sushi 计算时间码，不改写原始 ASS 脚本。"""
from pathlib import Path
import re
import subprocess
import threading
import sys
import wave
from tempfile import TemporaryDirectory

import pysrt

from . import media
from .ass import AssDocument
from .timeline import read_srt


def audio_info(log, requested):
    tracks = [line for line in log.splitlines()
              if re.match(r"\s*Stream #0:\d+.*?: Audio:", line)]
    if not tracks or requested >= len(tracks):
        raise ValueError("找不到指定音轨，请重新选择。")
    if requested < 0:
        requested = next((i for i, line in enumerate(tracks) if "(default)" in line), 0)
    chapters = re.findall(r"Chapter #0:\d+: start ([\d.]+)", log)
    return requested, sorted(set(round(float(t)*1000) for t in chapters))


def run_sushi(args, work, report, check):
    tail = []
    def consume(stream):
        for line in stream:
            line = re.sub(r"\x1b\[[\d;]*m", "", line).strip()
            if line:
                tail.append(line)
                del tail[:-8]
                report(media.LOG, line)

    with subprocess.Popen([sys.executable, "-u", *args], cwd=work, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace") as proc:
        reader = threading.Thread(target=consume, args=(proc.stdout,), daemon=True)
        reader.start()
        try:
            while proc.poll() is None:
                check()
                try:
                    proc.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            reader.join()
        if proc.returncode:
            raise ValueError("音轨同步失败，可改用画面匹配。\n"+"\n".join(tail)[-400:])


def sync_audio(source, target, subtitle, output, duration, report, check, tracks=(-1, -1)):
    doc = AssDocument(subtitle) if subtitle.suffix.lower() == ".ass" else None
    cues = doc.cues if doc else read_srt(subtitle)
    with TemporaryDirectory(prefix="vse-sync-") as folder:
        work = Path(folder)
        chapter_args = []
        for name, video, track in (("A", source, tracks[0]), ("B", target, tracks[1])):
            report(-1, f"正在读取 {name} 的音轨")
            info = media._run(["-i", video], check, probe=True)
            idx, chapters = audio_info(info, track)
            report(media.LOG, f"{name} · 选用第 {idx+1} 条音轨")
            if name == "A" and chapters:
                path = work/"chapters.txt"
                path.write_text("".join(f"CHAPTER{i:02}={str(pysrt.SubRipTime.from_ordinal(t)).replace(',', '.')}\n"
                                        for i, t in enumerate(chapters, 1)), encoding="utf-8")
                chapter_args = ["--chapters", path.name]
                report(media.LOG, f"按来源视频的 {len(chapters)} 个章节辅助校时")
            media._run(["-i", video, "-map", f"0:a:{idx}", "-ar", "12000", "-ac", "1",
                        "-c:a", "pcm_s16le", work/(name+".wav")], check)
            with wave.open(str(work/(name+".wav")), "rb") as stream:
                while samples := stream.readframes(120000):
                    check()
                    if samples.strip(bytes(1)):
                        break
                else:
                    raise ValueError(f"{name} 的音轨是静音，请改用画面匹配。")
        # 用序号关联时间码，防止字幕换行、动画或重叠对白影响原始内容。
        timings = pysrt.SubRipFile([pysrt.SubRipItem(i, c.start, c.end, str(i))
                                    for i, c in enumerate(cues, 1)])
        timings.save(str(work/"input.srt"), encoding="utf-8")
        report(-1, "正在按音轨同步时间轴")
        sushi = Path(__file__).resolve().parents[1]/"sushi"
        check()
        run_sushi([str(sushi), "--src", "A.wav", "--dst", "B.wav",
                   "--script", "input.srt", "--output", "output.srt", *chapter_args],
                  work, report, check)
        shifted = read_srt(work/"output.srt")
        if len(shifted) != len(cues) or any(c.text != str(i) for i, c in enumerate(shifted, 1)):
            raise ValueError("音轨同步后字幕顺序或数量有变化，请改用画面匹配。")
        times = {}
        for original, event in zip(cues, shifted):
            if event.end.ordinal > duration:
                raise ValueError("音轨同步后字幕越界，请改用画面匹配。")
            original.start, original.end = event.start, event.end
            times[original.index] = event.start.ordinal, event.end.ordinal
        if doc:
            doc.save(output, times)
        else:
            cues.save(str(output), encoding="utf-8")

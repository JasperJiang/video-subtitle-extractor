"""用画面而非音量生成可编辑的候选点。"""
import math

import cv2
import numpy as np

from .timeline import Point, Status


def _feature(frame):
    h, w = frame.shape[:2]
    crop = frame[h//10:3*h//4, w//16:15*w//16]
    small = cv2.resize(crop, (32, 18), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    dev = gray.std()
    if dev < 9:
        return None
    return (gray-gray.mean()) / dev


def _frames(cap, start, end, step, check):
    # 按时间戳取样，连续解码邻近帧，避免为每个候选位置回到关键帧。
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0, start))
    last = -1
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    wanted = max(0, start)
    while cap.grab():
        check()
        ms = round(cap.get(cv2.CAP_PROP_POS_MSEC))
        if ms <= last or (not ms and start > 100):
            ms = round((cap.get(cv2.CAP_PROP_POS_FRAMES)-1)*1000/fps)
        last = ms
        if ms > end:
            break
        if ms+500/fps < wanted:
            continue
        ok, frame = cap.retrieve()
        if ok:
            yield ms, _feature(frame)
        wanted = ms + step


def _candidate(first, second, ms, shift, duration, check):
    x, reference = next(_frames(first, ms, ms+250, 0, check), (ms, None))
    fallback = min(duration, max(0, x+shift))
    if reference is None:
        return Point(x, fallback, Status.REVIEW, "画面细节不足，请手动检查。")

    def search(center, radius, step):
        return sorted((float(np.mean(np.abs(reference-f))), t)
                      for t, f in _frames(second, center-radius, min(duration, center+radius), step, check)
                      if f is not None)

    candidates = search(x+shift, 3000, 200)
    if not candidates or candidates[0][0] > .48:
        return Point(x, fallback, Status.MISMATCH, "附近未找到相同画面，请拖动 B 或修改偏移。")
    refined = search(candidates[0][1], 220, 0)
    error, y = min(candidates + refined)
    runner_up = min((e for e, t in candidates if abs(t-y) > 350), default=0)
    if error > .38:
        return Point(x, y, Status.MISMATCH, "画面差异较大，请核对片源。")
    if error > .14 or runner_up-error < .04:
        return Point(x, y, Status.REVIEW, "附近有相似画面，请联动播放核对。")
    return Point(x, y, Status.MATCH, "画面匹配，已自动通过。")


def scan(source, target, source_ms, target_ms, report, check):
    first, second = cv2.VideoCapture(str(source)), cv2.VideoCapture(str(target))
    try:
        if not first.isOpened() or not second.isOpened():
            raise ValueError("无法读取画面，可在时间轴上手动添加匹配点。")
        count = min(24, max(2, math.ceil(source_ms / 60000)))
        times = [round(source_ms*(i+.5)/count) for i in range(count)]
        points, shift = [], 0
        for i, ms in enumerate(times):
            check()
            report(-1, f"抽查画面 · {i+1} / {len(times)}")
            point = _candidate(first, second, ms, shift, target_ms, check)
            if point.status == Status.MATCH:
                if points and abs(point.offset-shift) > 500:
                    point.status = Status.REVIEW
                    point.reason = "偏移出现跳变，请核对附近是否有删减或插入。"
                shift = point.offset
            if (point.status != Status.MATCH and len(times) < count+4
                    and i+1 < len(times) and times[i+1]-ms > 12000):
                times.insert(i+1, (ms+times[i+1])//2)
            if not points or point.source > points[-1].source:
                points.append(point)
        return points
    finally:
        first.release()
        second.release()

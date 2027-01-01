"""本地任务列表和可复用的字幕。每次改动独立提交，不依赖应用退出回调。"""
from contextlib import closing
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from backend.tools.ocr_common import ENGINES
from .media import LOG, SubtitleTrack
from .bilingual import Bilingual
from .queue import MigrationPlan, Operation
from .style import SubtitleStyle
from .timeline import Point, Status, read_subtitle


@dataclass
class Entry:
    uid: str
    plan: MigrationPlan
    state: str
    detail: str
    result: Path | None

    def encode(self):
        data = asdict(self)
        data["plan"]["operation"] = self.plan.operation.name
        return data

    @classmethod
    def decode(cls, data):
        plan = data["plan"]
        plan["operation"] = Operation[plan["operation"]]
        if plan.get("ocr_engine", "paddle") not in ENGINES:
            raise ValueError("无法识别任务的 OCR 引擎")
        for name in ("source", "target", "subtitle", "folder", "output"):
            if plan[name] is not None:
                plan[name] = Path(plan[name])
        for name in ("area", "audio_tracks"):
            plan[name] = tuple(plan[name])
        plan["embedded"] = tuple(SubtitleTrack(**track) for track in plan.get("embedded", ()))
        plan["style"] = SubtitleStyle(**plan["style"])
        if dual := plan.get("bilingual"):
            # 旧版保存了两个独立选区。恢复时用并集覆盖两种语言。
            if lower := dual.pop("lower_area", None):
                areas = [a for a in (plan["area"], lower) if a]
                top, bottom, left, right = zip(*areas)
                plan["area"] = min(top), max(bottom), min(left), max(right)
            dual["lower_style"] = SubtitleStyle(**dual["lower_style"])
            plan["bilingual"] = Bilingual(**dual)
        points = []
        for values in plan["points"]:
            suggested = values.pop("suggested")
            values["status"] = Status(values["status"])
            point = Point(**values)
            point.suggested = suggested
            points.append(point)
        plan["points"] = tuple(points)
        data["plan"] = MigrationPlan(**plan)
        if data["result"]:
            data["result"] = Path(data["result"])
        if data["state"] not in ("等待中", "执行中", "已完成", "失败"):
            raise ValueError("未知任务状态")
        return cls(**data)


class QueueStore:
    def __init__(self, path):
        self.path = path
        self.revision = None

    def connect(self):
        # 工作线程和界面线程各自打开短连接。默认回滚日志在崩溃后由 SQLite 恢复。
        return sqlite3.connect(self.path, timeout=2)

    def load(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS queue (id INTEGER PRIMARY KEY, revision TEXT, data TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS progress (
                uid TEXT PRIMARY KEY, stage TEXT, inputs TEXT, filename TEXT, content BLOB, skipped INTEGER)""")
            db.execute("INSERT OR IGNORE INTO queue VALUES (1, '', '[]')")
            revision, payload = db.execute("SELECT revision,data FROM queue WHERE id=1").fetchone()
            entries = [Entry.decode(row) for row in json.loads(payload)]
            stages = {uid: (stage, path, skipped) for uid, stage, path, skipped in db.execute(
                "SELECT uid,stage,filename,skipped FROM progress")}
        for entry in entries:
            stage, path, skipped = stages.get(entry.uid, (None, None, 0))
            if entry.state == "执行中" and stage == "done":
                # 工作线程已经发布文件，但界面可能还未处理 finished 信号。
                entry.state, entry.result = "已完成", Path(path)
                entry.detail = f"已跳过 {skipped} 条字幕。" if skipped else "已导出。"
            elif entry.state == "执行中":
                entry.state = "等待中"
                entry.detail = "上次执行中断。"
            if entry.state == "等待中" and stage in ("original", "aligned"):
                step = "字幕提取" if stage == "original" else "时间轴同步"
                entry.detail = f"上次执行中断。已保存{step}结果，输入文件未变时可直接复用。"
        self.revision = revision
        return entries

    def save(self, entries):
        payload = json.dumps([e.encode() for e in entries], ensure_ascii=False, default=str)
        revision = uuid4().hex
        with closing(self.connect()) as db, db:
            updated = db.execute("UPDATE queue SET revision=?,data=? WHERE id=1 AND revision=?",
                                 (revision, payload, self.revision))
            if not updated.rowcount:
                raise ValueError("队列已在其他窗口更新，请重新打开应用。")
            # 编辑任务会分配新 ID，移除或完成任务时一并清理旧字幕。
            keep = {e.uid for e in entries if e.state != "已完成"}
            obsolete = [(uid,) for uid, in db.execute("SELECT uid FROM progress") if uid not in keep]
            db.executemany("DELETE FROM progress WHERE uid=?", obsolete)
        self.revision = revision

    def run(self, uid, plan, report, check):
        check()
        checkpoint = Checkpoint(self, uid, plan)
        result, skipped = plan.execute(report, check, checkpoint=checkpoint)
        try:
            checkpoint.write("done", str(result), None, skipped)
        except sqlite3.Error as error:
            # 文件已经发布，仍让界面把成功结果随整个列表提交，避免误报导出失败。
            report(LOG, f"未能单独记录导出结果 · {error}")
        return result, skipped


class Checkpoint:
    """只保留最近完整步骤的字幕，不缓存视频、音轨或未完成的 OCR 输出。"""
    def __init__(self, store, uid, plan):
        self.store = store
        self.uid = uid
        inputs = []
        for path in (plan.source, plan.target, plan.subtitle):
            if path:
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    raise ValueError(f"找不到输入文件 · {path}") from None
                inputs.append((str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))
        self.inputs = json.dumps(inputs)
        self.track_count = len(plan.embedded)

    def write(self, stage, filename, content, skipped):
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO progress VALUES (?,?,?,?,?,?)",
                       (self.uid, stage, self.inputs, filename, content, skipped))

    def save(self, stage, path, skipped=0):
        if isinstance(path, tuple):
            contents = [(p.suffix, p.read_text(encoding="utf-8")) for p in path]
            self.write(stage, "tracks.json", json.dumps(contents, ensure_ascii=False).encode(), skipped)
            return
        self.write(stage, path.name, path.read_bytes(), skipped)

    def restore(self, folder):
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT stage,filename,content,skipped FROM progress WHERE uid=? AND inputs=?",
                             (self.uid, self.inputs)).fetchone()
        if row:
            stage, filename, content, skipped = row
            if stage in ("original", "aligned") and self.track_count > 1:
                try:
                    tracks = json.loads(content)
                    if filename != "tracks.json" or len(tracks) != self.track_count:
                        return None, None, 0
                    paths = []
                    for i, (suffix, text) in enumerate(tracks):
                        if suffix not in (".srt", ".ass"):
                            return None, None, 0
                        path = folder / f"restored-{i}{suffix}"
                        path.write_text(text, encoding="utf-8")
                        read_subtitle(path)
                        paths.append(path)
                    return stage, tuple(paths), skipped
                except (ValueError, TypeError):
                    return None, None, 0
            suffix = Path(filename).suffix.lower()
            if stage in ("original", "aligned") and suffix in (".srt", ".ass"):
                path = folder / ("restored" + suffix)
                path.write_bytes(content)
                try:
                    read_subtitle(path)
                except ValueError:
                    return None, None, 0
                return stage, path, skipped
        return None, None, 0

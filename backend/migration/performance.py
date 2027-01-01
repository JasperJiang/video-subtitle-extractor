"""Mac 提取任务的资源设置。只在独立工作进程内调整优先级和线程环境。"""
from dataclasses import dataclass
import os
import sys


@dataclass(frozen=True)
class Profile:
    label: str
    finder: int
    ocr: int | None
    nice: int

    def summary(self):
        return f"{self.label} · 字幕定位 {self.finder} 线程 · PaddleOCR " + (
            f"{self.ocr} 线程" if self.ocr else "自动")

    def configure_worker(self):
        if self.ocr is None:
            return
        # 子进程先设置环境，再加载模型。VideoSubFinder 和 OCR 孙进程继承这些设置。
        # PaddleOCR 单独接收 cpu_threads，避免内部 OpenMP 继续嵌套并行。
        os.environ["OMP_NUM_THREADS"] = "1"
        for key in ("OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
            os.environ[key] = str(self.ocr)
        # 解码和图像处理已有外层并行，避免每个工作线程再开一组线程。
        os.environ["OPENCV_FFMPEG_THREADS"] = "1"
        os.environ["OPENCV_FOR_THREADS_NUM"] = "1"
        if os.getpriority(os.PRIO_PROCESS, 0) < self.nice:
            os.setpriority(os.PRIO_PROCESS, 0, self.nice)


PROFILES = {
    "eco": Profile("节能", 2, 1, 10),
    "balanced": Profile("均衡", 3, 2, 5),
    "high": Profile("高性能", 6, None, 0),
}


def current_profile():
    if sys.platform != "darwin":
        return None
    from backend.config import config
    preset = PROFILES[config.performanceMode.value]
    limit = config.videoSubFinderCpuCores.value or preset.finder
    finder = min(preset.finder, limit, os.cpu_count() or 1)
    return Profile(preset.label, finder, preset.ocr, preset.nice)

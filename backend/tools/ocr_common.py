"""两种 OCR 引擎共用的裁剪和坐标转换。"""

ENGINES = {"paddle": "PaddleOCR", "vision": "Apple Vision"}


def make_recogniser(engine, languages, area, profile, accelerator):
    if engine == "vision":
        from .vision_ocr import VisionRecogniser
        return VisionRecogniser(languages, area)
    if engine != "paddle":
        raise ValueError("未知的 OCR 引擎。")
    from .ocr import OcrRecogniser
    reader = OcrRecogniser(area=area, cpu_threads=profile.ocr if profile else None)
    reader.hardware_accelerator = accelerator
    return reader


def crop_for_ocr(image, area):
    """在原图选区四周保留少量背景以免笔画贴边，返回裁剪图和原点。"""
    if area is None:
        return image, 0, 0
    height, width = image.shape[:2]
    pad = max(8, round(height * .01))
    left = max(0, area.xmin - pad)
    top = max(0, area.ymin - pad)
    right = min(width, area.xmax + pad)
    bottom = min(height, area.ymax + pad)
    region = image[top:bottom, left:right]
    if not region.flags.c_contiguous:
        region = region.copy()
    return region, left, top


def get_coordinates(dt_box):
    """
    从返回的检测框中获取坐标
    :param dt_box 检测框返回结果
    :return list 坐标点列表
    """
    coordinate_list = list()
    if isinstance(dt_box, list):
        for i in dt_box:
            i = list(i)
            (x1, y1) = int(i[0][0]), int(i[0][1])
            (x2, y2) = int(i[1][0]), int(i[1][1])
            (x3, y3) = int(i[2][0]), int(i[2][1])
            (x4, y4) = int(i[3][0]), int(i[3][1])
            xmin = max(x1, x4)
            xmax = min(x2, x3)
            ymin = max(y1, y2)
            ymax = min(y3, y4)
            coordinate_list.append((xmin, xmax, ymin, ymax))
    return coordinate_list

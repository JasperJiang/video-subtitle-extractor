"""Apple Vision 只在用户选择原生 OCR 的工作进程中加载。"""
import sys

from backend.tools.ocr_common import crop_for_ocr


def recognition_languages(codes, supported):
    """按用户的上下语言顺序匹配本机 Vision 支持的区域标识。"""
    aliases = {"ch": "zh-Hans", "chinese_cht": "zh-Hant", "japan": "ja",
               "korean": "ko", "french": "fr", "german": "de"}
    selected = []
    for code in codes:
        tag = aliases.get(code, code)
        language = next((s for s in supported if s == tag or s.startswith(tag+"-")), None)
        if not language:
            raise ValueError(f"此 Mac 的 Apple Vision 不支持所选语言（{code}），请改用 PaddleOCR。")
        if language not in selected:
            selected.append(language)
    if "en-US" in supported and "en-US" not in selected:
        selected.append("en-US")
    return selected


class VisionRecogniser:
    def __init__(self, languages, area):
        if sys.platform != "darwin":
            raise ValueError("Apple Vision 仅在 macOS 可用，请改用 PaddleOCR。")
        try:
            import Vision
            request = Vision.VNRecognizeTextRequest.new()
            request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
            supported, error = request.supportedRecognitionLanguagesAndReturnError_(None)
        except (ImportError, AttributeError) as exc:
            raise ValueError("本机缺少 Apple Vision 文字识别支持，请改用 PaddleOCR。") from exc
        if error or not supported:
            raise ValueError("无法读取 Apple Vision 语言列表，请改用 PaddleOCR。")
        self.languages = recognition_languages(languages, list(map(str, supported)))
        self.area = area

    def predict(self, image):
        import cv2
        import Vision as V
        import Quartz as Q
        import objc
        from Foundation import NSData, NSDictionary

        region, left, top = crop_for_ocr(image, self.area)
        h, w = region.shape[:2]
        if not (h and w):
            raise ValueError("字幕选区太小，请重新选择。")
        with objc.autorelease_pool():
            rgba = cv2.cvtColor(region, cv2.COLOR_BGR2RGBA)
            data = NSData.dataWithBytes_length_(rgba.tobytes(), rgba.nbytes)
            cg = Q.CGImageCreate(w, h, 8, 32, w*4, Q.CGColorSpaceCreateDeviceRGB(),
                                 Q.kCGImageAlphaNoneSkipLast, Q.CGDataProviderCreateWithCFData(data),
                                 None, False, Q.kCGRenderingIntentDefault)
            request = V.VNRecognizeTextRequest.new()
            request.setRecognitionLevel_(V.VNRequestTextRecognitionLevelAccurate)
            request.setRecognitionLanguages_(self.languages)
            handler = V.VNImageRequestHandler.alloc().initWithCGImage_options_(cg, NSDictionary.dictionary())
            ok, error = handler.performRequests_error_([request], None)
            if not ok:
                detail = error.localizedDescription() if error else "系统未能处理当前画面"
                raise ValueError(f"Apple Vision 识别失败，{detail}。可改用 PaddleOCR。")
            lines = []
            for observation in request.results() or ():
                candidates = observation.topCandidates_(1)
                if not candidates:
                    continue
                candidate = candidates[0]
                text = str(candidate.string()).strip()
                if text:
                    (x, y), (dx, dy) = observation.boundingBox()
                    # Vision 原点在左下，输出与 Paddle 一致的原视频像素坐标。
                    x1, x2 = left+round(x*w), left+round((x+dx)*w)
                    y1, y2 = top+round((1-y-dy)*h), top+round((1-y)*h)
                    box = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
                    lines.append((box, (text, float(candidate.confidence()))))
            lines.sort(key=lambda item: (item[0][0][1], item[0][0][0]))
            return [box for box, _ in lines], [value for _, value in lines]

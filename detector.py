"""
detector.py - 异常检测：UI 文本关键词匹配 + OCR 兜底
"""
import logging
import re
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class DetectionResult:
    is_anomaly: bool
    matched_keywords: list
    detection_method: str   # "ui_text" | "ocr" | "load_failure" | "normal"
    confidence: float       # 0.0 - 1.0
    details: str


class AnomalyDetector:
    def __init__(
        self,
        keywords: list,
        use_ocr: bool = True,
    ):
        self.keywords = keywords
        self.use_ocr = use_ocr
        # 页面加载失败的通用标志文本
        self._load_failure_keywords = [
            '无法访问此网站',
            '网页无法打开',
            'ERR_',
            '找不到网页',
            '该页面无法访问',
        ]

    def detect_from_ui_texts(self, ui_texts: list) -> DetectionResult:
        """
        主检测：在 UI 文本节点列表中搜索拦截关键词。
        """
        normalized = [self._normalize(t) for t in ui_texts]
        matched = []
        for kw in self.keywords:
            kw_norm = self._normalize(kw)
            for text in normalized:
                if kw_norm in text:
                    matched.append(kw)
                    break

        if matched:
            return DetectionResult(
                is_anomaly=True,
                matched_keywords=matched,
                detection_method='ui_text',
                confidence=0.95,
                details=f"UI文本匹配到关键词: {matched}",
            )
        return DetectionResult(
            is_anomaly=False,
            matched_keywords=[],
            detection_method='ui_text',
            confidence=0.9,
            details='UI文本未发现拦截关键词',
        )

    def detect_load_failure(self, webview_loaded: bool, ui_texts: list) -> DetectionResult:
        """
        检测页面加载失败（区别于被拦截）：
        - WebView 未打开
        - 加载超时后页面显示通用网络错误
        """
        if not webview_loaded:
            return DetectionResult(
                is_anomaly=True,
                matched_keywords=[],
                detection_method='load_failure',
                confidence=0.85,
                details='WebView 未能打开或加载超时',
            )

        normalized = [self._normalize(t) for t in ui_texts]
        for kw in self._load_failure_keywords:
            kw_norm = self._normalize(kw)
            for text in normalized:
                if kw_norm in text:
                    return DetectionResult(
                        is_anomaly=True,
                        matched_keywords=[kw],
                        detection_method='load_failure',
                        confidence=0.8,
                        details=f"页面显示加载失败标志: {kw}",
                    )

        return DetectionResult(
            is_anomaly=False,
            matched_keywords=[],
            detection_method='load_failure',
            confidence=1.0,
            details='页面加载正常',
        )

    def detect_from_screenshot(self, screenshot_path: str) -> DetectionResult:
        """
        OCR 兜底检测：对截图进行 OCR 并匹配关键词。
        仅在 UI 文本检测未命中时调用。
        """
        try:
            import pytesseract
            from PIL import Image, ImageFilter, ImageEnhance
        except ImportError:
            logger.warning("pytesseract 或 Pillow 未安装，跳过 OCR 检测")
            return DetectionResult(
                is_anomaly=False,
                matched_keywords=[],
                detection_method='ocr',
                confidence=0.0,
                details='OCR 依赖未安装，跳过',
            )

        try:
            img = Image.open(screenshot_path)
            processed = self._preprocess_for_ocr(img)
            # 使用中文+英文语言包
            ocr_text = pytesseract.image_to_string(
                processed,
                lang='chi_sim+eng',
                config='--psm 6',
            )
            logger.debug(f"OCR 识别文本: {ocr_text[:200]}")
        except Exception as e:
            logger.warning(f"OCR 失败: {e}")
            return DetectionResult(
                is_anomaly=False,
                matched_keywords=[],
                detection_method='ocr',
                confidence=0.0,
                details=f'OCR 执行失败: {e}',
            )

        normalized_ocr = self._normalize(ocr_text)
        matched = []
        for kw in self.keywords:
            if self._normalize(kw) in normalized_ocr:
                matched.append(kw)

        if matched:
            return DetectionResult(
                is_anomaly=True,
                matched_keywords=matched,
                detection_method='ocr',
                confidence=0.75,
                details=f"OCR 匹配到关键词: {matched}",
            )
        return DetectionResult(
            is_anomaly=False,
            matched_keywords=[],
            detection_method='ocr',
            confidence=0.7,
            details='OCR 未发现拦截关键词',
        )

    def run_detection(self, webview_loaded: bool, ui_texts: list, screenshot_path: Optional[str]) -> DetectionResult:
        """
        按优先级运行所有检测层：
        1. 加载失败检测（最快）
        2. UI 文本关键词匹配
        3. OCR（仅在前两层未命中时）
        返回第一个命中的结果，或 NORMAL。
        """
        # 层 1：加载失败
        result = self.detect_load_failure(webview_loaded, ui_texts)
        if result.is_anomaly:
            return result

        # 层 2：UI 文本
        result = self.detect_from_ui_texts(ui_texts)
        if result.is_anomaly:
            return result

        # 层 3：OCR 兜底
        if self.use_ocr and screenshot_path:
            result = self.detect_from_screenshot(screenshot_path)
            if result.is_anomaly:
                return result

        return DetectionResult(
            is_anomaly=False,
            matched_keywords=[],
            detection_method='normal',
            confidence=0.9,
            details='所有检测层均正常',
        )

    def _normalize(self, text: str) -> str:
        """去除空白，统一全角字符，转小写。"""
        # 全角转半角
        result = ''
        for ch in text:
            code = ord(ch)
            if 0xFF01 <= code <= 0xFF5E:
                result += chr(code - 0xFEE0)
            elif ch == '\u3000':
                result += ' '
            else:
                result += ch
        return re.sub(r'\s+', '', result).lower()

    def _preprocess_for_ocr(self, img):
        """
        截图预处理：转灰度、提升对比度、放大，提高 OCR 准确率。
        只裁取中间内容区域（去掉顶部状态栏和底部导航栏）。
        """
        from PIL import ImageFilter, ImageEnhance
        w, h = img.size
        # 裁去顶部约 10%（状态栏+微信工具栏）和底部约 8%（导航栏）
        top = int(h * 0.10)
        bottom = int(h * 0.92)
        img = img.crop((0, top, w, bottom))

        img = img.convert('L')  # 灰度
        img = ImageEnhance.Contrast(img).enhance(2.0)
        # 放大 1.5x 提升识别率
        new_w, new_h = int(img.width * 1.5), int(img.height * 1.5)
        img = img.resize((new_w, new_h))
        img = img.filter(ImageFilter.SHARPEN)
        return img

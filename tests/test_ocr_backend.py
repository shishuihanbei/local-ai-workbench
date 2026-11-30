"""OCR 后端兼容：新版 rapidocr 返回对象、旧版 tuple 列表都要能解析。"""
from __future__ import annotations

from backend.services import attachments


class NewResult:
    def __init__(self, txts, scores=()):
        self.txts = txts
        self.scores = scores


class NewEngine:
    def __init__(self, result):
        self.result = result

    def __call__(self, _arr):
        return self.result


class OldEngine:
    def __init__(self, result):
        self.result = result

    def __call__(self, _arr):
        return self.result, None


def test_new_rapidocr_output_filters_low_scores(monkeypatch):
    monkeypatch.setattr(attachments, "_OCR_ENGINE",
                        NewEngine(NewResult(("第一行", "低分", "第二行"), (0.9, 0.2, 0.6))))
    monkeypatch.setattr(attachments, "_OCR_BACKEND", "rapidocr")
    assert attachments._run_ocr(object()) == "第一行\n第二行"


def test_new_rapidocr_output_without_scores_keeps_text(monkeypatch):
    monkeypatch.setattr(attachments, "_OCR_ENGINE",
                        NewEngine(NewResult(("无置信度",), ())))
    monkeypatch.setattr(attachments, "_OCR_BACKEND", "rapidocr")
    assert attachments._run_ocr(object()) == "无置信度"


def test_legacy_rapidocr_output_still_works(monkeypatch):
    monkeypatch.setattr(attachments, "_OCR_ENGINE",
                        OldEngine([[None, "旧版文字", 0.8], [None, "低分", 0.1]]))
    monkeypatch.setattr(attachments, "_OCR_BACKEND", "rapidocr_onnxruntime")
    assert attachments._run_ocr(object()) == "旧版文字"


def test_engine_status_reports_installed_backend(monkeypatch):
    monkeypatch.setattr(attachments, "_detect_ocr_backend", lambda: "rapidocr")
    status = attachments.engine_status()
    assert status["engine"] == "RapidOCR"
    assert status["backend"] == "rapidocr"
    assert status["installed"] is True

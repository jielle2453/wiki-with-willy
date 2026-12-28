"""OOXML 內容指紋（D-096）：Office 另存不改內容時位元組會變（zip 重壓、docProps 時間、共用字串換成 inlineStr），
抽出文字算 sha256，清冊用它認「假變動」。只用標準函式庫（zipfile、ElementTree），不讀 markitdown。
抽字的共用部分（_events、_paragraphs、_shared_strings、_cell_value、_number）住 _lib/extract，這裡只組指紋用的字串。

只認 .docx .docm .xlsx .xlsm .pptx .pptm（不分大小寫），其他回 None；抽不出來的任何例外（壞 zip、缺主成員、XML 壞、
zlib.error、加密成員的 RuntimeError、不支援壓縮的 NotImplementedError、OSError…）都回 None，呼叫端退回位元組指紋（審閱裁定 35）。
用 iterparse 邊讀邊丟，每 CHECK_EVERY 個元素、每讀 1 MB 問一次 should_stop（跨成員累計，B-044），回真就放棄、回 None
（審閱裁定 34，開場的時間預算）。解壓總量超過 max_bytes、累積字數超過 max_chars 也回 None（解壓炸彈，B-567）；
沒給就用 config 預設的 fingerprint_unzip_max_bytes、fingerprint_max_chars。
命名空間用完整 URI 比，不靠前綴。
- docx：word/document.xml 每個 w:p 底下所有 w:t 接成一行，段落之間 \n；頁首頁尾不抽。
- xlsx：sharedStrings 每個 si 底下所有 t 接成字串表；xl/worksheets/sheet<N>.xml 按 N 排；每格一行 sheet<N>!<r>=<值>|<公式>，
  沒有值也沒有公式的格不輸出；數字 float 後 format(x, ".10g")，轉不了取原文。
- pptx：ppt/slides/slide<N>.xml 按 N 排，每個 a:p 底下所有 a:t 接成一行。
"""
import hashlib
import re
import zipfile
from pathlib import Path

from kb._lib.extract import (  # noqa: F401  抽字的共用部分住 extract（ingest 製卡第 1 點），這裡的指紋不變
    A, CHECK_EVERY, EXCEL_EXTS, S, SLIDE_EXTS, W, WORD_EXTS, _Budget, _cell_value, _events, _joined, _number, _numbered,
    _paragraphs, _shared_strings, _Stopped, TEXT_EXTS,
)
from kb._lib import config
from kb._lib.paths import long_path

_SHEET = re.compile(r"^xl/worksheets/sheet(\d+)\.xml$")
_SLIDE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
READ_CHUNK = 1 << 20


def newline_shas(path, should_stop=None):
    """純文字檔只差換行時會有的兩個位元組指紋：{全部 \\n 的 sha256, 全部 \\r\\n 的 sha256}（B-937）。
    不是純文字檔、讀不了、should_stop 喊停回 None。UTF-16 的換行不是這兩種位元組，照舊當改過。"""
    if Path(str(path)).suffix.lower() not in TEXT_EXTS:
        return None
    lf, crlf, held = hashlib.sha256(), hashlib.sha256(), b""

    def feed(data):
        data = data.replace(b"\r\n", b"\n")
        lf.update(data)
        crlf.update(data.replace(b"\n", b"\r\n"))
    try:
        with open(long_path(path), "rb") as f:
            while chunk := f.read(READ_CHUNK):
                if should_stop is not None and should_stop():
                    return None
                chunk = held + chunk
                held = b"\r" if chunk.endswith(b"\r") else b""  # \r\n 可能切在兩塊中間
                feed(chunk[:-1] if held else chunk)
    except OSError:
        return None
    feed(held)
    return {lf.hexdigest(), crlf.hexdigest()}


def text_fingerprint(path, should_stop=None, max_bytes=None, max_chars=None):
    """OOXML 抽出的文字 UTF-8 算 sha256；不是 OOXML、抽不出來、should_stop 喊停、超過上限都回 None。"""
    ext = Path(str(path)).suffix.lower()
    if ext not in WORD_EXTS + EXCEL_EXTS + SLIDE_EXTS:
        return None
    base = config.defaults()
    budget = _Budget(should_stop, base.get("fingerprint_unzip_max_bytes") if max_bytes is None else max_bytes,
                     base.get("fingerprint_max_chars") if max_chars is None else max_chars)
    try:
        with zipfile.ZipFile(long_path(path)) as z:
            if ext in WORD_EXTS:
                text = _paragraphs(z, "word/document.xml", W + "p", W + "t", budget)
            elif ext in EXCEL_EXTS:
                text = _xlsx(z, budget)
            else:
                text = _pptx(z, budget)
    except Exception:  # noqa: BLE001  任何抽不出來的情況都退回位元組指紋
        return None
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pptx(z, budget):
    slides = _numbered(z, _SLIDE)
    if not slides:
        return None
    return "\n".join(f"slide{n}\n" + _paragraphs(z, name, A + "p", A + "t", budget) for n, name in slides)


def _xlsx(z, budget):
    sheets = _numbered(z, _SHEET)
    if not sheets:
        return None
    strings = _shared_strings(z, budget) if "xl/sharedStrings.xml" in z.namelist() else []
    lines = []
    for n, name in sheets:
        for event, elem in _events(z, name, budget):
            if event != "end":
                continue
            if elem.tag == S + "c":
                value = _cell_value(elem, strings)
                f = elem.find(S + "f")
                formula = f.text if f is not None and f.text is not None else None
                if value is not None or formula is not None:
                    lines.append(f"sheet{n}!{elem.get('r', '')}={value or ''}|{formula or ''}")
                    budget.add_chars(len(lines[-1]))  # 共用字串重複引用一萬次也算字數（B-567）
                elem.clear()
            elif elem.tag == S + "row":
                elem.clear()
    return "\n".join(lines)

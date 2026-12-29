"""Read only the fields needed for acquisition QC. Keep canonical files untouched."""
from __future__ import annotations

import csv
import math
import re
import statistics
import zipfile
from datetime import date, datetime, timedelta
from itertools import chain, islice
from pathlib import Path
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

EXPECTED_SAMPLES = 7200
VALID_THRESHOLD_PCT = 90.0
PARSER_VERSION = "light-v7"
ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".txt"}
CONTENT_DATE_WARNING = "文件已收到，但记录时间似乎与本实验日不符，请确认是否选错文件并重新上传"
TIME_LABELS = ("modify time", "modified time", "record time", "recorded time", "date time", "datetime", "timestamp", "time")


def _to_float(value):
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text.lower() in {"nan", "none", "null", "--", "-"}:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _is_saturated(value) -> bool:
    return str(value or "").strip().lower() in {"yes", "true", "1", "y", "saturate", "saturated", "sat", "饱和", "是"}


_NS = {"a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _excel_date_styles(zf: zipfile.ZipFile) -> tuple[datetime, dict[str, bool]]:
    """Map the workbook's date styles to whether they explicitly include a clock."""
    epoch = datetime(1899, 12, 30)
    if "xl/workbook.xml" in zf.namelist():
        workbook = ET.fromstring(zf.read("xl/workbook.xml"))
        props = workbook.find("a:workbookPr", _NS)
        if props is not None and props.get("date1904", "").lower() in {"1", "true"}:
            epoch = datetime(1904, 1, 1)
    if "xl/styles.xml" not in zf.namelist():
        return epoch, {}
    styles = ET.fromstring(zf.read("xl/styles.xml"))
    formats = {"14": False, "15": False, "16": False, "17": False, "22": True}
    for fmt in styles.findall("a:numFmts/a:numFmt", _NS):
        code = re.sub(r'"[^"]*"|\[[^]]*\]', "", fmt.get("formatCode", "")).lower()
        if "y" in code and "d" in code:
            formats[fmt.get("numFmtId")] = "h" in code or "s" in code
    indices = {str(i): formats[style.get("numFmtId")] for i, style in enumerate(styles.findall("a:cellXfs/a:xf", _NS))
               if style.get("numFmtId") in formats}
    return epoch, indices


def _xml_items(zf: zipfile.ZipFile, name: str, item: str):
    tag = f"{{{_NS['a']}}}{item}"
    with zf.open(name) as stream:
        for _, element in ET.iterparse(stream, events=("end",)):
            if element.tag == tag:
                yield element
                element.clear()


def _xlsx_col_index(ref: str) -> int:
    match = re.match(r"([A-Z]+)", ref or "")
    if not match:
        return 0
    result = 0
    for char in match.group(1):
        result = result * 26 + ord(char) - 64
        if result > 16384:
            raise ValueError("XLSX column is outside the worksheet")
    return result - 1


def _rows_from_xlsx(path: Path):
    ns = _NS
    with zipfile.ZipFile(path) as zf:
        epoch, date_styles = _excel_date_styles(zf)
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            shared = ["".join(node.text or "" for node in item.findall(".//a:t", ns))
                      for item in _xml_items(zf, "xl/sharedStrings.xml", "si")]
        sheets = sorted(name for name in zf.namelist() if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"))
        for sheet in sheets:
            for row in _xml_items(zf, sheet, "row"):
                values: dict[int, str] = {}
                for cell in row.findall("a:c", ns):
                    index = _xlsx_col_index(cell.attrib.get("r", ""))
                    value = ""
                    scalar = cell.find("a:v", ns)
                    inline = cell.find("a:is", ns)
                    if scalar is not None:
                        value = scalar.text or ""
                        if cell.attrib.get("t") == "s":
                            try:
                                value = shared[int(value)]
                            except (IndexError, ValueError):
                                pass
                        elif cell.get("t", "n") == "n" and cell.get("s", "0") in date_styles:
                            serial = _to_float(value)
                            if serial is not None and 1 <= serial < 100000:
                                stamp = epoch + timedelta(milliseconds=round(serial * 86400000))
                                # A fractional serial carries a clock even if the displayed style hides it.
                                has_time = date_styles[cell.get("s", "0")] or not serial.is_integer()
                                value = stamp.isoformat() if has_time else stamp.date().isoformat()
                    elif inline is not None:
                        value = "".join((node.text or "") for node in inline.findall(".//a:t", ns))
                    values[index] = str(value).strip()
                if values:
                    yield [values.get(index, "") for index in range(max(values) + 1)]


def _text_reader(handle):
    # Wide exports can end a fixed-size sample midway through a row. Prefer
    # the device's own field names over guesses based on uniform row widths.
    block = None
    for _ in range(80):
        line = handle.readline(128 * 1024)
        if not line or (len(line) == 128 * 1024 and not line.endswith(("\n", "\r"))):
            break
        if "photopic" not in line.lower() and "melanopic" not in line.lower():
            continue
        for delimiter in ",\t;|":
            if delimiter not in line:
                continue
            for quote in ('"', "'"):
                options = dict(delimiter=delimiter, quotechar=quote, skipinitialspace=True)
                labels = [_label(value) for value in next(csv.reader([line], **options))]
                if "photopic lux" in labels and "melanopic" in labels:
                    handle.seek(0)
                    return csv.reader(handle, **options)
                if len(labels) > 1 and labels[0] in ("photopic lux", "melanopic") and block is None:
                    block = options
    handle.seek(0)
    if block:
        return csv.reader(handle, **block)
    try:
        dialect = csv.Sniffer().sniff(handle.read(4096), delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    handle.seek(0)
    return csv.reader(handle, dialect)


def _read_records(path: Path, suffix: str) -> list[dict]:
    if suffix == ".xlsx":
        return _extract_records(_rows_from_xlsx(path))
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "big5"):
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                return _extract_records(_text_reader(handle))
        except (UnicodeError, csv.Error) as exc:
            last_error = exc
    raise ValueError(f"CSV/TXT 编码或格式无法读取：{last_error}")


def _label(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


_WAVELENGTH = re.compile(r"^(?:wavelength|wl|spd|光谱|波长)?[ _-]*(\d{3,4}(?:\.\d+)?)\s*(?:nm|纳米)?$", re.I)
_SPECTRUM = ("spectrum", "spectral", "spd", "光谱", "光谱数据")
_MIN_SPECTRAL_CHANNELS = 16


def _wavelength(label: str) -> float | None:
    match = _WAVELENGTH.fullmatch(label)
    if match and 250 <= (value := float(match[1])) <= 1100:
        return value
    return None


def _spectral_columns(row: list[str]) -> tuple[int, ...]:
    # A structural check, not a claim about calibration or instrument resolution.
    # Isolated wavelength summaries (e.g. blue and red peaks) are not a spectrum.
    columns = {w: i for i, cell in enumerate(row) if (w := _wavelength(cell.strip())) is not None}
    return tuple(columns.values()) if len(columns) >= _MIN_SPECTRAL_CHANNELS else ()


def _has_spectrum(values: list[str], columns) -> bool:
    return bool(columns) and all(i < len(values) and _to_float(values[i]) is not None for i in columns)


def _extract_repeated_records(rows) -> list[dict]:
    records: list[dict] = []
    current: dict = {}
    saw_repeated_marker = False
    wavelengths: set[float] = set()
    spectral_columns = ()

    def finish() -> None:
        nonlocal current, spectral_columns
        if current and ("photopic" in current or "melanopic" in current or "modify_time" in current):
            if len(wavelengths) >= _MIN_SPECTRAL_CHANNELS:
                current["spectrum"] = True
            records.append(current)
        current = {}
        wavelengths.clear()
        spectral_columns = ()

    for row in rows:
        if not row:
            continue
        key = _label(row[0])
        value = row[1] if len(row) > 1 else ""
        if key == "file name":
            saw_repeated_marker = True
            if current and ("photopic" in current or "melanopic" in current or "modify_time" in current):
                finish()
            current = {"file_name": value}
        elif key in TIME_LABELS:
            saw_repeated_marker = True
            if current and ("modify_time" in current or "photopic" in current or "melanopic" in current):
                finish()
            current["modify_time"] = value
        elif key == "is saturate":
            current["saturate"] = value
        elif key == "photopic lux":
            current["photopic"] = _to_float(value)
        elif key == "melanopic":
            current["melanopic"] = _to_float(value)
        elif len(row) >= _MIN_SPECTRAL_CHANNELS:
            if key.startswith(("wavelength", "波长")) or _wavelength(key) is not None:
                spectral_columns = _spectral_columns(row)
            elif spectral_columns:
                current["spectrum"] = _has_spectrum(row, spectral_columns)
            elif key.startswith(_SPECTRUM) and len(row) > _MIN_SPECTRAL_CHANNELS:
                current["spectrum"] = _has_spectrum(row, range(1, len(row)))
        elif (wavelength := _wavelength(key)) is not None and _to_float(value) is not None:
            wavelengths.add(wavelength)
    finish()
    if not saw_repeated_marker:
        return []
    return [record for record in records if "photopic" in record or "melanopic" in record]


def _extract_records(rows) -> list[dict]:
    # Keep just the format probe and projected fields. A full spectrum export may
    # contain millions of cells that are never used again after structural QC.
    rows = iter(rows)
    probe = list(islice(rows, 80))
    for index, row in enumerate(probe):
        labels = [_label(value) for value in row]
        if "photopic lux" not in labels or "melanopic" not in labels:
            continue
        photo_index = labels.index("photopic lux")
        melanopic_index = labels.index("melanopic")
        saturated_index = labels.index("is saturate") if "is saturate" in labels else -1
        time_index = next((labels.index(label) for label in TIME_LABELS if label in labels), -1)
        spectral_columns = _spectral_columns(labels)
        records: list[dict] = []
        for values in chain(probe[index + 1:], rows):
            if not any(str(value).strip() for value in values):
                continue
            record = {
                "photopic": _to_float(values[photo_index] if photo_index < len(values) else None),
                "melanopic": _to_float(values[melanopic_index] if melanopic_index < len(values) else None),
                "spectrum": _has_spectrum(values, spectral_columns),
            }
            if saturated_index >= 0:
                record["saturate"] = values[saturated_index] if saturated_index < len(values) else ""
            if time_index >= 0:
                record["modify_time"] = values[time_index] if time_index < len(values) else ""
            records.append(record)
        return records
    return _extract_repeated_records(chain(probe, rows))


def _stats(values: list[float]) -> tuple[float | None, float | None, float | None]:
    if not values:
        return None, None, None
    return round(sum(values) / len(values), 3), round(float(statistics.median(values)), 3), round(max(values), 3)


def _record_date(value: str) -> date | None:
    text = str(value or "").strip()
    match = re.search(r"(?<!\d)(20\d{2})[-/.:](\d{1,2})[-/.:](\d{1,2})(?!\d)", text)
    if not match:
        match = re.search(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)", text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _record_datetime(value: str) -> datetime | None:
    text = str(value or "").strip()
    # fromisoformat silently supplies midnight for a bare date. Keep that
    # calendar evidence for _record_date, but never invent a sampling time.
    if not re.search(r"[ Tt_]\d{1,2}(?::\d{1,2}|\d{2})", text):
        return None
    normalized = text.replace("/", "-")
    for candidate in (normalized, normalized.replace(".", "-", 2)):
        try:
            return datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            pass
    match = re.search(r"(20\d{2})[-:](\d{1,2})[-:](\d{1,2})[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?", text)
    if not match:
        return None
    try:
        values = [int(value or 0) for value in match.groups()]
        return datetime(*values)
    except ValueError:
        return None


def _record_time_range(parsed: set[datetime]) -> tuple[str, str, float | None]:
    if not parsed:
        return "", "", None
    start, end = min(parsed), max(parsed)
    return start.isoformat(), end.isoformat(), round((end - start).total_seconds() / 60, 1)


def _content_date_warning(parsed_dates: set[date], date_local: str) -> str:
    if not date_local or not parsed_dates:
        return ""
    experiment_day = date.fromisoformat(date_local)
    # A normal 20-hour record starts on its assigned day and may cross midnight.
    # Merely overlapping the following day must not make it that day's record.
    return CONTENT_DATE_WARNING if (
        min(parsed_dates) != experiment_day
        or max(parsed_dates) > experiment_day + timedelta(days=1)
    ) else ""


def _hourly_summary(day: date, bins: dict[int, int]) -> list[dict]:
    """Describe recorded time, never infer wear from the instrument's clock.

    One bitmask per local 10 s bin. A duplicated timestamp cannot buy coverage.
    Absent bins include times outside recording, so these are clock-hour checks,
    not compliance denominators. Hours after midnight retain the exposure day.
    """
    if not bins:
        return []
    rows = []
    for hour in range(max(23, max(bins) // 360) + 1):
        seen = valid = spectral = saturated = gap = longest = 0
        for idx in range(hour * 360, (hour + 1) * 360):
            flags = bins.get(idx, 0)
            seen += bool(flags)
            saturated += bool(flags & _SATURATED)
            valid += bool(flags & _VALID)
            spectral += bool(flags & _SPECTRAL)
            gap = 0 if flags & _SPECTRAL else gap + 10
            longest = max(longest, gap)
        rows.append(dict(hour=hour, clock_date=(day + timedelta(days=hour // 24)).isoformat(),
                         clock_hour=hour % 24, observed_bins=seen, missing_bins=360-seen,
                         valid_bins=valid, spectrum_bins=spectral, saturated_bins=saturated,
                         longest_spectrum_gap_seconds=longest))
    return rows


_OBSERVED, _VALID, _SPECTRAL, _SATURATED = 1, 2, 4, 8


def _clock_diagnostics(timestamps, bins):
    """Measure acquisition cadence separately from the existing valid-record rule.

    The internal gap excludes hours before the first or after the last observation.
    It spans midnight and includes saturated or otherwise non-spectral bins.
    """
    times = sorted(timestamps)
    cadence = statistics.median((b-a).total_seconds() for a, b in zip(times, times[1:])) if len(times) > 1 else None
    if not bins:
        return cadence, None, None
    spectral = longest = gap = 0
    for idx in range(min(bins), max(bins) + 1):
        if bins.get(idx, 0) & _SPECTRAL:
            spectral += 1
            gap = 0
        else:
            gap += 10
            longest = max(longest, gap)
    return cadence, spectral, longest


def parse_file(filename: str, path: Path, date_local: str, *, study_timezone: str,
               require_spectrum: bool, teaching: bool = False) -> dict:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise ValueError("Lighting 只支持 .csv、.xlsx 或 .txt")
    records = _read_records(path, suffix)
    zone = ZoneInfo(study_timezone)
    has_clock = any("modify_time" in r for r in records)
    has_saturation = any("saturate" in r for r in records)
    dates: set[date] = set()
    timestamps: set[datetime] = set()
    valid_times: set[datetime] = set()
    spectral_times: set[datetime] = set()
    origin = date.fromisoformat(date_local) if date_local and not teaching else None
    bins: dict[int, int] = {}
    total = len(records)
    photopic_values: list[float] = []
    melanopic_values: list[float] = []
    saturated = 0
    for record in records:
        raw_time = record.get("modify_time")
        when = _record_datetime(raw_time)
        if when is not None:
            if when.tzinfo is not None:
                when = when.astimezone(zone).replace(tzinfo=None)
            dates.add(when.date())
            timestamps.add(when)
        elif (day := _record_date(raw_time)) is not None:
            # A damaged time of day must not hide a readable calendar conflict.
            dates.add(day)
        is_saturated = _is_saturated(record.get("saturate"))
        saturated += int(is_saturated)
        photopic = record.get("photopic")
        melanopic = record.get("melanopic")
        usable = photopic is not None and melanopic is not None and not is_saturated
        if when is not None and origin is not None:
            offset = (when.date() - origin).days
            if offset in (0, 1):
                bucket = (24 * offset + when.hour) * 360 + when.minute * 6 + when.second // 10
                flags = _OBSERVED | (_SATURATED if is_saturated else 0)
                if usable:
                    flags |= _VALID | (_SPECTRAL if record.get("spectrum") else 0)
                bins[bucket] = bins.get(bucket, 0) | flags
        if usable:
            if when is not None and record.get("spectrum"):
                spectral_times.add(when)
            if has_clock and (when is None or when in valid_times):
                continue
            if when is not None:
                valid_times.add(when)
            photopic_values.append(photopic)
            melanopic_values.append(melanopic)
    valid = len(photopic_values)
    valid_pct = round(valid / EXPECTED_SAMPLES * 100, 1)
    quality = "unreadable" if total <= 0 else "valid" if valid * 100 >= EXPECTED_SAMPLES * VALID_THRESHOLD_PCT else "insufficient"
    photo_mean, photo_median, photo_max = _stats(photopic_values)
    melanopic_mean, melanopic_median, melanopic_max = _stats(melanopic_values)
    record_start, record_end, coverage_minutes = _record_time_range(timestamps)
    warning = _content_date_warning(dates, date_local)
    if not warning:
        if not has_clock and (teaching or require_spectrum or not has_saturation):
            warning = "未识别到记录时间，请核对是否上传了完整的设备原始文件"
        elif has_clock and not timestamps:
            warning = "未能解析记录时间，请联系主试核对原始格式"
        elif teaching:
            if len(spectral_times) < 2:
                warning = "请核对导出格式，至少需要两条含时间、照度和完整光谱且未饱和的记录。请勿上传汇总表。"
            else:
                recorded = sorted(spectral_times)
                # Short teaching runs only need to demonstrate the intended cadence.
                # Allow clock rounding and small vendor jitter without accepting
                # arbitrary high-rate or minute-level configurations.
                intervals = [(b-a).total_seconds() for a, b in zip(recorded, recorded[1:])]
                if not 8 <= statistics.median(intervals) <= 12 or not any(8 <= s <= 12 for s in intervals):
                    warning = "请将记录间隔设为 10 秒，重新短时试录后上传原件。"
        elif require_spectrum and len(spectral_times) * 100 < EXPECTED_SAMPLES * VALID_THRESHOLD_PCT:
            warning = "未识别到足量带光谱的有效记录，请核对完整原始文件或联系主试复核格式"
    cadence, spectrum_bins, gap = _clock_diagnostics(timestamps, bins) if (
        origin and warning != CONTENT_DATE_WARNING
    ) else (None, None, None)
    return {
        "median_interval_seconds": cadence,
        "spectrum_bins": spectrum_bins,
        "longest_gap_seconds": gap,
        "records_expected": EXPECTED_SAMPLES,
        "records_total": total,
        "records_valid": valid,
        "records_saturated": saturated,
        "valid_pct": valid_pct,
        "quality": quality,
        "photopic_mean": photo_mean,
        "photopic_median": photo_median,
        "photopic_max": photo_max,
        "melanopic_mean": melanopic_mean,
        "melanopic_median": melanopic_median,
        "melanopic_max": melanopic_max,
        "record_start": record_start,
        "record_end": record_end,
        "coverage_minutes": coverage_minutes,
        "hourly_qc": _hourly_summary(origin, bins) if origin and warning != CONTENT_DATE_WARNING else [],
        "parse_error": warning if total else "未识别到 Photopic Lux / Melanopic 光谱记录",
    }

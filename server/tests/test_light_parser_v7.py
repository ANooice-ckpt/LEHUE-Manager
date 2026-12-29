"""Synthetic export formats, without a server, database or real device files."""
from datetime import datetime, timedelta
from zipfile import ZipFile

import pytest

from app.modules.light import parser


DAY = "2026-09-01"


def parse(path, *, teaching=False, require_spectrum=True):
    return parser.parse_file(path.name, path, DAY, study_timezone="Asia/Shanghai",
                             require_spectrum=require_spectrum, teaching=teaching)


def table(path, times, *, width=16, delimiter=",", encoding="utf-8", preamble=""):
    header = ["Modify Time", "Photopic Lux", "Melanopic", "Is Saturate"]
    header.extend(f"{i} nm" for i in range(380, 380 + width))
    tail = delimiter + delimiter.join(["100", "80", "No"] + ["1.0234"] * width) + "\n"
    with path.open("w", encoding=encoding, newline="") as out:
        out.write(preamble + delimiter.join(header) + "\n")
        for t in times:
            out.write(str(t) + tail)


def test_only_a_real_midnight_sample_can_complete_an_exposure(tmp_path):
    start = datetime(2026, 9, 1, 8)
    times = [start + timedelta(seconds=i * 10) for i in range(6479)]
    path = tmp_path / "boundary.csv"
    table(path, [DAY, *times])
    row = parse(path)
    assert row["records_total"] == 6480
    assert row["records_valid"] == row["spectrum_bins"] == 6479
    assert row["quality"] == "insufficient"
    assert row["record_start"] == start.isoformat()
    assert row["coverage_minutes"] == 1079.7
    assert row["hourly_qc"][0]["observed_bins"] == 0
    table(path, [DAY + "T00:00:00", *times])
    row = parse(path)
    assert row["records_valid"] == row["spectrum_bins"] == 6480
    assert row["quality"] == "valid" and not row["parse_error"]
    assert row["hourly_qc"][0]["observed_bins"] == 1


@pytest.mark.parametrize("day", [DAY, "2026/09/01", "2026.09.01", "20260901"])
def test_calendar_date_alone_cannot_pass_a_teaching_test(tmp_path, day):
    path = tmp_path / "check.csv"
    table(path, [day, DAY + " 00:00:10"])
    row = parse(path, teaching=True)
    assert row["records_valid"] == 1 and row["parse_error"]
    table(path, ["2026-08-31", DAY + " 00:00:00", DAY + " 00:00:10"])
    assert parse(path)["parse_error"] == parser.CONTENT_DATE_WARNING


def test_xlsx_date_style_differs_from_explicit_midnight(tmp_path):
    path = tmp_path / "clock.xlsx"
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    serial = (datetime(2026, 9, 1) - datetime(1899, 12, 30)).days
    with ZipFile(path, "w") as z:
        z.writestr("xl/styles.xml", f"""<styleSheet {ns}><cellXfs>
            <xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="22"/>
            </cellXfs></styleSheet>""")
        z.writestr("xl/worksheets/sheet1.xml", f"""<worksheet {ns}><sheetData>
            <row><c r="A1"><v>Time</v></c><c r="B1"><v>Photopic Lux</v></c><c r="C1"><v>Melanopic</v></c></row>
            <row><c r="A2" s="1"><v>{serial}</v></c><c r="B2"><v>1</v></c><c r="C2"><v>1</v></c></row>
            <row><c r="A3" s="1"><v>{serial + 0.5}</v></c><c r="B3"><v>2</v></c><c r="C3"><v>2</v></c></row>
            <row><c r="A4" s="2"><v>{serial + 1}</v></c><c r="B4"><v>3</v></c><c r="C4"><v>3</v></c></row>
            </sheetData></worksheet>""")
    row = parse(path, require_spectrum=False)
    assert row["records_valid"] == 2
    assert row["record_start"] == DAY + "T12:00:00"
    assert row["record_end"] == "2026-09-02T00:00:00"


def test_wide_tab_separated_export_has_all_7200_samples(tmp_path):
    start = datetime(2026, 9, 1, 8)
    path = tmp_path / "record.txt"
    table(path, (start + timedelta(seconds=i * 10) for i in range(7200)), width=81, delimiter="\t")
    row = parse(path)
    assert row["records_valid"] == row["spectrum_bins"] == 7200
    assert row["quality"] == "valid" and not row["parse_error"]


@pytest.mark.parametrize(("delimiter", "encoding"), [
    ("\t", "utf-16"), (";", "gb18030"), ("|", "utf-8-sig"), (",", "utf-8"),
])
def test_wide_teaching_export_with_metadata(tmp_path, delimiter, encoding):
    path = tmp_path / "test.txt"
    table(path, [DAY + "T00:00:00", DAY + "T00:00:10"], width=401,
          delimiter=delimiter, encoding=encoding, preamble="仪器,Teaching\n")
    row = parse(path, teaching=True)
    assert row["records_valid"] == 2 and not row["parse_error"]


def test_tab_separated_repeated_blocks(tmp_path):
    path = tmp_path / "blocks.txt"
    path.write_text("".join(
        f"File Name\t{i},test\nModify Time\t{DAY} 00:00:{i:02}\nPhotopic Lux\t100\n"
        "Melanopic\t80\nSpectrum" + "\t0.002" * 81 + "\n" for i in (0, 10)
    ), encoding="utf-8")
    row = parse(path, teaching=True)
    assert row["records_valid"] == 2 and not row["parse_error"]

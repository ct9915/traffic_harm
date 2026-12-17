"""合成資料測試：python3 -m unittest discover -s tests"""
import csv
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import export  # noqa: E402
import update  # noqa: E402

CONFIG = Path(__file__).resolve().parent.parent / "config" / "causes.json"
ILLEGAL = "違規(臨時)停車"
MANEUVER = "停車操作時未注意安全"


def row(seq="1", own="其他", primary="其他", location="台中市測試路1號", time="080000",
        date="20250102", lon="120.6", lat="24.1", casualties="死亡0;受傷1"):
    return {
        "發生年度": date[:4], "發生日期": date, "發生時間": time, "發生地點": location,
        "經度": lon, "緯度": lat, "死亡受傷人數": casualties, "當事者順位": seq,
        "當事者區分-類別-大類別名稱-車種": "機車", "當事者區分-類別-子類別名稱-車種": "普通重型",
        update.PRIMARY_COL: primary, update.OWN_COL: own,
    }


def make_zip(path, a1, a2):
    with zipfile.ZipFile(path, "w") as z:
        for name, rows in (("114年度A1交通事故資料.csv", a1), ("114年度A2交通事故資料_1.csv", a2)):
            buf = io.StringIO()
            w = csv.DictWriter(buf, ["發生年度", *update.REQUIRED_COLS])
            w.writeheader()
            w.writerows(rows)
            buf.write("資料提供日期：115年07月01日\n事故類別：A類\n")
            z.writestr(name, buf.getvalue().encode("utf-8-sig"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.db = self.tmp / "t.db"
        self.con = update.connect(self.db)
        self.addCleanup(self.con.close)

    def load(self, a1, a2, verify=True, force=False, length=None):
        src = self.tmp / "src.zip"
        make_zip(src, a1, a2)

        def fake_download(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dest)
            return dest.stat().st_size

        with mock.patch.object(update, "download", fake_download), \
                mock.patch.object(update, "remote_length", lambda u: length or src.stat().st_size):
            return update.update_year(self.con, 114, 1, "u", verify=verify, force=force,
                                      raw_dir=self.tmp / "raw")

    def count(self, table="accidents"):
        return self.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def export(self):
        export.export(self.db, CONFIG, self.tmp / "out")
        return json.loads((self.tmp / "out" / "points.json").read_text(encoding="utf-8"))["points"]


class ParseTest(Base):
    def test_merges_parties_skips_footer_and_normalises_county(self):
        self.load([], [row("1"), row("2", own=ILLEGAL)])
        self.assertEqual((self.count(), self.count("parties")), (1, 2))
        self.assertEqual(self.con.execute("SELECT county,injured FROM accidents").fetchone(), ("臺中市", 1))
        self.assertEqual(self.con.execute("SELECT provided_date FROM sources").fetchone()[0], "115年07月01日")

    def test_primary_flag_and_maneuver_excluded(self):
        self.load(
            [row(own=ILLEGAL, casualties="死亡1;受傷0")],
            [row(primary=ILLEGAL, own=ILLEGAL, time="090000"),
             row(own=MANEUVER, primary=MANEUVER, time="100000"),
             row(own="其他", time="110000")])
        self.assertEqual(self.count(), 3)  # 停車操作仍存庫，沒有停車字樣者不存
        p = self.export()
        self.assertEqual(sorted(zip(p["a1"], p["primary"])), [(0, 1), (1, 0)])

    def test_unknown_parking_label_aborts_export(self):
        self.load([], [row(own="併排停車新代碼")])
        with self.assertRaises(SystemExit):
            self.export()


class ExportTest(Base):
    def generated(self):
        return json.loads((self.tmp / "out" / "points.json").read_text(encoding="utf-8"))["generated"]

    def test_unchanged_data_keeps_timestamp_and_changes_do_not(self):
        self.load([], [row(own=ILLEGAL)])
        self.export()
        points = self.tmp / "out" / "points.json"
        old = json.loads(points.read_text(encoding="utf-8"))
        old["generated"] = "2000-01-01T00:00:00+00:00"
        export.write_json(points, old)
        self.export()
        self.assertEqual(self.generated(), old["generated"])
        self.load([], [row(own=ILLEGAL, location="台中市另一條路")])  # 只有詳細資料改變
        self.export()
        self.assertNotEqual(self.generated(), old["generated"])


class UpdateTest(Base):
    def test_rerun_skips_and_does_not_duplicate(self):
        rows = [row(own=ILLEGAL)]
        self.load([], rows)
        self.assertIn("大小未變", self.load([], rows, verify=False))
        self.assertIn("內容未變", self.load([], rows, verify=True))
        self.assertEqual((self.count(), self.count("parties")), (1, 1))

    def test_revision_replaces_whole_year(self):
        self.load([], [row(own=ILLEGAL)])
        msg = self.load([row(own=ILLEGAL, casualties="死亡1;受傷0")], [])
        self.assertIn("新增 1、移除 1", msg)
        self.assertEqual((self.count(), self.count("parties")), (1, 1))
        self.assertEqual(self.con.execute("SELECT severity FROM accidents").fetchone()[0], "A1")

    def test_shrink_guard_and_failure_keep_old_data(self):
        self.load([], [row(own=ILLEGAL, time=f"{h:02d}0000") for h in range(10)])
        with self.assertRaises(update.DataError):
            self.load([], [row(own=ILLEGAL)])
        self.assertEqual(self.count(), 10)
        bad = [row(own=ILLEGAL, time=f"{h:02d}0000") for h in range(10)]
        bad[5]["死亡受傷人數"] = "壞資料"
        with self.assertRaises(update.DataError):
            self.load([], bad)
        self.assertEqual((self.count(), self.count("parties")), (10, 10))
        self.load([], [row(own=ILLEGAL)], force=True)
        self.assertEqual(self.count(), 1)


if __name__ == "__main__":
    unittest.main()

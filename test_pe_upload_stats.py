#!/usr/bin/env python3
"""
test_pe_upload_stats.py - unit tests for pe_upload_stats.py
"""
from datetime import datetime
import os
import shutil
import tempfile
import unittest

from pe_upload_stats import (
    parse_args,
    get_details_csv_filename,
    parse_target_date,
    parse_record_date,
    filter_records_by_date,
    calculate_statistics,
    build_table,
    build_txt_report,
    build_json_output,
    write_details_csv,
    load_details_csv,
    find_latest_csv,
    main,
)


class TestUploadStatistics(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.test_dir)

    def test_parse_args(self):
        args = parse_args(["fheimes", "-s", "--outdir", "/tmp"])
        self.assertEqual(args.lp_user, "fheimes")
        self.assertTrue(args.scan)
        self.assertEqual(args.outdir, "/tmp")

        args_rep = parse_args(["--anonymous", "-r=20240101"])
        self.assertTrue(args_rep.anonymous)
        self.assertEqual(args_rep.report, "20240101")

    def test_phase_resolution(self):
        # Credentials + report request => gather AND report (fixed behavior).
        a = parse_args(["fheimes", "--lastyear"])
        self.assertTrue(a.run_scan)
        self.assertTrue(a.run_report)
        self.assertTrue(a.lastyear)

        a = parse_args(["fheimes", "-r=2026Q1"])
        self.assertTrue(a.run_scan)
        self.assertTrue(a.run_report)

        # Bare defaults with credentials => gather + report.
        a = parse_args(["fheimes"])
        self.assertTrue(a.run_scan)
        self.assertTrue(a.run_report)

        # Scan-only.
        a = parse_args(["fheimes", "-s"])
        self.assertTrue(a.run_scan)
        self.assertFalse(a.run_report)

        # Report-only from latest local CSV (no credentials) => no gather.
        a = parse_args(["-r"])
        self.assertFalse(a.run_scan)
        self.assertTrue(a.run_report)

        a = parse_args(["--lastyear"])
        self.assertFalse(a.run_scan)
        self.assertTrue(a.run_report)

        # Explicit --csv => report-only, never gather (no credentials needed).
        a = parse_args(["-r=2026Q1", "--csv", "/tmp/x.csv"])
        self.assertFalse(a.run_scan)
        self.assertTrue(a.run_report)

        # Test mode => gather (from local CSV) + report, no credentials needed.
        a = parse_args(["-t", "-r"])
        self.assertTrue(a.run_scan)
        self.assertTrue(a.run_report)

    def test_get_details_csv_filename(self):
        dt = datetime(2026, 8, 14, 12, 0, 0)
        csv_fn = get_details_csv_filename(dt)
        self.assertEqual(csv_fn, "pe-upload-stats-details_20260814_12:00:00.csv")

    def test_date_parsing(self):
        dt1 = parse_target_date("20240101")
        self.assertEqual(dt1.year, 2024)
        self.assertEqual(dt1.month, 1)
        self.assertEqual(dt1.day, 1)
        self.assertEqual(dt1.hour, 23)

        dt_rec = parse_record_date("2023-02-20 15:02")
        self.assertEqual(dt_rec.year, 2023)
        self.assertEqual(dt_rec.month, 2)
        self.assertEqual(dt_rec.day, 20)
        self.assertEqual(dt_rec.hour, 15)

    def test_csv_roundtrip_and_filtering(self):
        records = [
            {
                "Member_LP_Name": "fheimes",
                "Member_Display_Name": "Frank Heimes",
                "Role": "sponsoree",
                "Date": "2022-05-10 10:00",
                "Sponsor": "Other Person",
                "Sponsoree": "Frank Heimes",
                "Package": "pkg-a",
                "Version": "1.0",
                "Distribution": "jammy",
                "Bugs_Fixed": "123456",
                "Action": "",
            },
            {
                "Member_LP_Name": "fheimes",
                "Member_Display_Name": "Frank Heimes",
                "Role": "sponsor",
                "Date": "2024-06-15 14:30",
                "Sponsor": "Frank Heimes",
                "Sponsoree": "Junior Dev",
                "Package": "pkg-b",
                "Version": "2.0",
                "Distribution": "noble",
                "Bugs_Fixed": "",
                "Action": "upgrade",
            },
        ]

        csv_path = os.path.join(self.test_dir, "pe-upload-stats-details_20260814_10:00:00.csv")
        write_details_csv(csv_path, records)

        loaded = load_details_csv(csv_path)
        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0]["Package"], "pkg-a")

        # Test finding latest CSV
        latest = find_latest_csv(self.test_dir)
        self.assertEqual(latest, csv_path)

        # Test filtering by historical date 2023-01-01
        target_dt = parse_target_date("20230101")
        filtered = filter_records_by_date(loaded, target_dt)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["Package"], "pkg-a")

    def test_calculate_statistics_and_reports(self):
        records = [
            {
                "Member_LP_Name": "fheimes",
                "Member_Display_Name": "Frank Heimes",
                "Role": "sponsoree",
                "Date": "2023-01-01 10:00",
                "Package": "pkg-a",
            },
            {
                "Member_LP_Name": "fheimes",
                "Member_Display_Name": "Frank Heimes",
                "Role": "sponsor",
                "Date": "2023-02-01 10:00",
                "Package": "pkg-b",
            },
            {
                "Member_LP_Name": "aittner",
                "Member_Display_Name": "Alexandre Erwin Ittner",
                "Role": "sponsoree",
                "Date": "2023-03-01 10:00",
                "Package": "pkg-a",
            },
        ]

        stats = calculate_statistics(records)
        self.assertEqual(stats["totals"]["total_activities"], 3)
        self.assertEqual(stats["totals"]["sponsoree_count"], 2)
        self.assertEqual(stats["totals"]["sponsor_count"], 1)
        self.assertEqual(stats["totals"]["unique_pkgs_total"], 2)

        table_str = build_table(stats)
        self.assertIn("Frank Heimes", table_str)
        self.assertIn("Alexandre Erwin Ittner", table_str)

        txt_rep = build_txt_report(stats, table_str)
        self.assertIn("OVERALL METRICS", txt_rep)

        json_doc = build_json_output(stats, records)
        self.assertEqual(json_doc["totals"]["total_activities"], 3)

    def test_main_test_mode(self):
        records = [
            {
                "Member_LP_Name": "fheimes",
                "Member_Display_Name": "Frank Heimes",
                "Role": "sponsoree",
                "Date": "2023-01-01 10:00",
                "Package": "testpkg",
            }
        ]
        csv_path = os.path.join(self.test_dir, "pe-upload-stats-details_20260814_00:00:00.csv")
        write_details_csv(csv_path, records)

        ret = main(["--test", "-r", "--outdir", self.test_dir])
        self.assertEqual(ret, 0)

        # Test explicit --csv option
        ret_csv = main(["-r=20230101", "--csv", csv_path, "--outdir", self.test_dir])
        self.assertEqual(ret_csv, 0)

        # Test --lastyear option
        ret_ly = main(["--lastyear", "--csv", csv_path, "--outdir", self.test_dir])
        self.assertEqual(ret_ly, 0)


if __name__ == "__main__":
    unittest.main()

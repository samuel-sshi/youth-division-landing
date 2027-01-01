#!/usr/bin/env python3
"""Tests for ONEIGHTY event date parsing and sheet-row sync."""
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sync_events import parse_date, parse_rows, sheets_serial_to_date


class ParseDateTests(unittest.TestCase):
    def test_sheets_serial_keeps_stored_year(self):
        # A2 on the live sheet stores 28 August 2026 as serial 46262.
        self.assertEqual(sheets_serial_to_date(46262), date(2026, 8, 28))
        self.assertEqual(parse_date(46262), date(2026, 8, 28))
        self.assertEqual(parse_date(46262.0), date(2026, 8, 28))
        self.assertEqual(parse_date("46262"), date(2026, 8, 28))

    def test_display_without_year_is_rejected(self):
        # Formatted "28 Aug" must not become 1 Jan-era current year.
        self.assertIsNone(parse_date("28 Aug"))
        self.assertIsNone(parse_date("28 Agu"))
        self.assertIsNone(parse_date("28 Agustus"))
        self.assertNotEqual(parse_date("28 Aug"), date(date.today().year, 8, 28))

    def test_full_text_dates_still_parse(self):
        self.assertEqual(parse_date("2026-08-28"), date(2026, 8, 28))
        self.assertEqual(parse_date("28-08-2026"), date(2026, 8, 28))
        self.assertEqual(parse_date("28/08/2026"), date(2026, 8, 28))
        self.assertEqual(parse_date("28 Aug 2026"), date(2026, 8, 28))
        self.assertEqual(parse_date("28 Agustus 2026"), date(2026, 8, 28))

    def test_other_sheet_serial(self):
        self.assertEqual(parse_date(46269), date(2026, 9, 4))


class ParseRowsTests(unittest.TestCase):
    def test_unformatted_serial_row_uses_stored_date(self):
        rows = [[
            46262,
            "Bible Study",
            "19.00",
            "WTC LT. 2",
            "Jumat, 28 Agustus 2026",
            "bit.ly/BibleStudyNextGen",
            True,
        ]]
        events = parse_rows(rows)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["date"], "2026-08-28")
        self.assertEqual(events[0]["name"], "Bible Study")
        self.assertEqual(events[0]["time"], "19.00")
        self.assertEqual(events[0]["link"], "https://bit.ly/BibleStudyNextGen")

    def test_formatted_yearless_date_cell_is_skipped(self):
        """A date cell displayed without a year must not invent the current year."""
        rows = [[
            "28 Aug",
            "Bible Study",
            "19.00",
            "WTC LT. 2",
            "Jumat, 28 Agustus 2026",
            "https://bit.ly/BibleStudyNextGen",
            "TRUE",
        ]]
        events = parse_rows(rows)
        self.assertEqual(events, [])

    def test_iso_formatted_row_still_works(self):
        rows = [[
            "2026-09-04",
            "Boys and Girls Night",
            "18.30",
            "WTC LT. 2 & 3",
            "FIFA + Barbie night",
            "",
            "TRUE",
        ]]
        events = parse_rows(rows)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["date"], "2026-09-04")

    def test_unpublished_boolean_false_is_hidden(self):
        rows = [[46262, "Draft", "19.00", "", "", "", False]]
        self.assertEqual(parse_rows(rows), [])


if __name__ == "__main__":
    unittest.main()

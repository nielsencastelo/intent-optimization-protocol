"""Uses invented lines only. The real dataset is never needed to run the tests."""
import unittest
from collections import Counter
from datetime import date

from benchmarks.replay import unique_intent
from benchmarks.report import tables
from benchmarks.retail import INTENT, moment, split, to_events


def line(invoice, quantity, day="2011-01-01", **extra):
    return {"invoice": invoice, "stock": "S", "quantity": str(quantity), "day": day, "hour": "9",
            "price": "2.5", "customer": "1", "country": "United Kingdom"} | extra


class EventTest(unittest.TestCase):
    def events(self, *lines):
        self.counts = Counter()
        return [event for _, _, event in to_events(lines, self.counts)]

    def test_cancellation_consumes_latest_sales_first(self):
        events = self.events(line("1", 4), line("2", 3), line("C3", -5))
        self.assertEqual([event[0] for event in events[:2]], ["insert", "insert"])
        self.assertEqual(events[2:], [("cancel", 2), ("correct_amount", 1, 500)])

    def test_unmatched_cancellation_changes_nothing(self):
        self.assertEqual(self.events(line("C1", -1)), [])
        self.assertEqual(self.counts["cancellations_unmatched"], 1)

    def test_cancellation_needs_same_customer_product_and_price(self):
        for other in ({"customer": "2"}, {"stock": "T"}, {"price": "3"}):
            with self.subTest(other):
                self.assertEqual(len(self.events(line("1", 1), line("C2", -1, **other))), 1)

    def test_skipped_lines_are_counted(self):
        self.assertEqual(
            self.events(line("1", 1, customer=""), line("2", 1, country="Spain"),
                        line("3", 1, price="0")),
            [],
        )
        self.assertEqual(sum(self.counts.values()), 3)

    def test_split_at_cutoff(self):
        lines = [line("1", 4), line("2", 3), line("C3", -1), line("C4", -1, day="2011-02-01"),
                 line("5", 1, day="2011-02-02")]
        events = list(to_events(lines, Counter()))
        flights, batches = split(events, date(2011, 2, 1), "day")
        self.assertEqual([flight[4] for flight in flights], [1000, 500])
        self.assertEqual([batch[0][0] for batch in batches], ["correct_amount", "insert"])

    def test_spreadsheet_dates(self):
        self.assertEqual(moment("40148.322916666664").isoformat(), "2009-12-01T07:45:00")


class HelperTest(unittest.TestCase):
    def test_unique_intents_do_not_repeat(self):
        seen = {tuple(unique_intent(INTENT, step).values()) for step in range(1, 1001)}
        self.assertEqual(len(seen | {tuple(INTENT.values())}), 1001)
        self.assertLessEqual(max(intent[5] for intent in seen), 100)

    def test_report_pairs_methods_by_step(self):
        records = [
            {"seed": 1, "condition": "x", "step": 1, "phase": "after_change", "method": method,
             "latency_ms": latency, "maintenance_ms": 10, "changed_groups": 1, "total_groups": 4}
            for method, latency in (("full", 10), ("invalidate", 10), ("repair", 5),
                                    ("adaptive", 5), ("adaptive_lazy", 5))
        ]
        self.assertIn("| x | 1 | 25.00% | repair | 5.00 | 5.00 | 0.50 | 0.75 |", list(tables(records)))


if __name__ == "__main__":
    unittest.main()

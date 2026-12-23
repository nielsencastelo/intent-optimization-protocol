"""Replay of real sales and cancellations from Online Retail II.

Chen, D. (2012). Online Retail II. UCI Machine Learning Repository.
https://doi.org/10.24432/C5CG6D (CC BY 4.0). The data is not part of this repository.

The contract is unchanged, so sales are mapped to it: a customer is a "passenger", an
invoice line is a "flight" and three countries stand for the three destinations.
"""
import argparse
import csv
import hashlib
import urllib.request
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.etree.ElementTree import iterparse

from benchmarks.e1 import passenger_name
from benchmarks.replay import Condition, add_arguments, run

URL = "https://archive.ics.uci.edu/static/public/502/online+retail+ii.zip"
SHA256 = "572e36277c2390fbfde10664750731e0a86f55e33470d91919085f0408e67bfb"
COUNTRIES = {"United Kingdom": "LON", "France": "PAR", "EIRE": "DUB"}
NAMESPACE = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
HEADER = ["Invoice", "StockCode", "Description", "Quantity", "InvoiceDate", "Price",
          "Customer ID", "Country"]
KEPT = ["invoice", "stock", "quantity", "day", "hour", "price", "customer", "country"]
INTENT = {
    "version": 1,
    "metric": "completed_spend",
    "destination": "LON",
    "year": 2011,
    "count_gt": 1,
    "limit": 10,
    "freshness": "exact",
}


def fetch(folder):
    """Download once and always check the digest before parsing."""
    archive = folder / "src.zip"
    if not archive.exists():
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / "src.zip.part"
        with urllib.request.urlopen(URL, timeout=60) as source, open(partial, "wb") as target:
            while block := source.read(1 << 20):
                target.write(block)
        partial.replace(archive)
    with open(archive, "rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != SHA256:
            raise SystemExit(f"{archive} does not match the expected SHA-256")
    return archive


def _shared_strings(book):
    strings = []
    with book.open("xl/sharedStrings.xml") as file:
        for _, element in iterparse(file):
            if element.tag == NAMESPACE + "si":
                strings.append("".join(t.text or "" for t in element.iter(NAMESPACE + "t")))
                element.clear()
    return strings


def _sheet_rows(book, name, strings):
    """Yield each row as eight strings, using "" for empty cells."""
    with book.open(name) as file:
        data = None
        for event, element in iterparse(file, ("start", "end")):
            if event == "start":
                if element.tag == NAMESPACE + "sheetData":
                    data = element
                continue
            if element.tag != NAMESPACE + "row":
                continue
            row = [""] * 8
            for cell in element:
                value = cell.find(NAMESPACE + "v")
                if value is not None:
                    text = value.text or ""
                    if cell.get("t") == "s":
                        text = strings[int(text)]
                    row["ABCDEFGH".index(cell.get("r")[0])] = text
            yield row
            data.clear()  # drop parsed rows to keep memory flat


def moment(serial):
    return datetime(1899, 12, 30) + timedelta(seconds=round(float(serial) * 86_400))


def read_lines(archive):
    """Yield usable lines. The sheets overlap in time, so the second one wins."""
    with zipfile.ZipFile(archive) as outer, outer.open("online_retail_II.xlsx") as inner:
        with zipfile.ZipFile(inner) as book:
            strings = _shared_strings(book)
            sheets = []
            for name in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
                rows = _sheet_rows(book, name, strings)
                if next(rows) != HEADER:
                    raise ValueError("unexpected columns")
                sheets.append([(moment(row[4]), row) for row in rows])
    start = min(when for when, _ in sheets[1])
    dropped = sum(when >= start for when, _ in sheets[0])
    lines = [item for item in sheets[0] if item[0] < start] + sheets[1]
    lines.sort(key=lambda item: item[0])  # stable: keeps the file order within a minute
    return lines, dropped


def prepare(folder):
    """Parse the spreadsheet once and keep a compact CSV next to it."""
    archive = fetch(folder)
    compact = folder / "lines-v1.csv"
    if not compact.exists():
        lines, dropped = read_lines(archive)
        print(f"parsed {len(lines)} lines; dropped {dropped} repeated between sheets")
        partial = folder / "lines-v1.csv.part"
        with open(partial, "w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(KEPT)
            for when, (invoice, stock, _, quantity, _, price, customer, country) in lines:
                writer.writerow((invoice, stock, quantity, when.date(), when.hour,
                                 price, customer, country))
        partial.replace(compact)
    with open(compact, encoding="utf-8", newline="") as file:
        yield from csv.DictReader(file)


def to_events(lines, counts):
    """Yield (day, hour, event). `counts` receives how many lines were used or skipped.

    The source does not link a cancellation to its sale. It is matched to the customer's
    most recent open lines with the same product, price and country.
    """
    open_lines = defaultdict(list)  # key -> [[flight_id, remaining quantity], ...]
    flight_id = 0
    for line in lines:
        destination = COUNTRIES.get(line["country"])
        if destination is None:
            counts["skipped_other_country"] += 1
            continue
        if not line["customer"]:
            counts["skipped_no_customer"] += 1
            continue
        quantity = int(line["quantity"])
        price = round(float(line["price"]), 3)
        day = date.fromisoformat(line["day"])
        when = day, int(line["hour"])
        key = line["customer"], destination, line["stock"], price
        if quantity > 0 and price > 0 and line["invoice"].isdigit():
            flight_id += 1
            counts["sales"] += 1
            name = passenger_name(int(line["customer"]))
            cents = round(price * quantity * 100)
            open_lines[key].append([flight_id, quantity])
            yield *when, ("insert", (flight_id, name, destination, day.year, cents, True))
        elif quantity < 0 and line["invoice"].startswith("C"):
            pending = -quantity
            matches = open_lines[key]
            counts["cancellations"] += 1
            if not matches:
                counts["cancellations_unmatched"] += 1
            while pending and matches:
                target, remaining = matches[-1]
                if remaining <= pending:
                    matches.pop()
                    pending -= remaining
                    yield *when, ("cancel", target)
                else:
                    matches[-1][1] = remaining - pending
                    cents = round(price * matches[-1][1] * 100)
                    pending = 0
                    yield *when, ("correct_amount", target, cents)
        else:
            counts["skipped_other"] += 1


def split(events, cutoff, batch):
    """Return the flights before the cutoff and the later events grouped by period."""
    flights = {}
    batches = defaultdict(list)
    for day, hour, event in events:
        if day >= cutoff:
            period = {"hour": (day, hour), "day": day, "week": day.isocalendar()[:2]}[batch]
            batches[period].append(event)
        elif event[0] == "insert":
            flights[event[1][0]] = event[1]
        elif event[0] == "cancel":
            flights[event[1]] = (*flights[event[1]][:5], False)
        else:
            flights[event[1]] = (*flights[event[1]][:4], event[2], True)
    return list(flights.values()), list(batches.values())


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--data", type=Path, default=Path("data/online_retail_ii"))
    parser.add_argument("--cutoff", type=date.fromisoformat, default=date(2011, 7, 1))
    parser.add_argument("--batches", nargs="+", choices=("hour", "day", "week"), default=["day"])
    parser.add_argument("--max-steps", type=int, help="replay only the first periods")
    add_arguments(parser)
    args = parser.parse_args(argv)
    if args.max_steps is not None and args.max_steps < 1:
        parser.error("max-steps must be positive")

    counts = Counter()
    events = list(to_events(prepare(args.data), counts))
    conditions = []
    for batch in args.batches:
        flights, batches = split(events, args.cutoff, batch)
        conditions.append(Condition(batch, None, flights, batches[: args.max_steps], INTENT))
    if not all(condition.batches for condition in conditions):
        parser.error("there are no events after the cutoff")
    args.cutoff = args.cutoff.isoformat()
    details = {"source": URL, "sha256": SHA256, "lines": counts, "initial_flights": len(flights)}
    print(dict(counts), f"initial flights: {len(flights)}")
    return run("retail", conditions, args, details)


if __name__ == "__main__":
    raise SystemExit(main())

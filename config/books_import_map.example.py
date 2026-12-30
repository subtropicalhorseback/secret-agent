"""Shape of config/books_import_map.py with INVENTED values (tracked, public).

scripts/books_import.py runs config/books_import_map.py (gitignored) inside its own namespace: the one-time
import's household mapping lives there, never in code. Copy this file, then fill in the owner's own workbook
and prior-year export names, account/category/vendor maps and the open items' wording.
"""
WB_NAME = "RANCH_Books_2030.xlsx"                       # the owner's workbook to import
WB_KEPT = "RANCH_Books_2030 (as imported {date}).xlsx"  # {date}: the day of the real run
AMBROOK = {"tx": "2029 Transactions.xlsx", "pl": "2029 P&L Accrual.xlsx", "sf": "2029 Schedule F.xlsx"}
NOTES_MD = ("preparer_notes.md", "bookkeeping_status.md")
IMPORTED = "_imported"
SRC_WB = "RANCH_Books_2030.xlsx"                        # the source name stored on entries

INPUT_KEYS = {4: "reporting_date", 5: "cap_threshold", 6: "life_equipment", 7: "life_fencing"}   # Inputs row -> key
ADJ_KEYS = {20: "adj_inventory", 21: "adj_unpaid", 22: "adj_interest"}

# prior-year export -> the chart
AMB_ACCOUNT = {"Cash": 3010, "Owner equity": 3010, "Example Hens": 1520,
               "Example Tractor": 1700, "Example Credit Union (Tractor)": 2390}
AMB_CATEGORY = {"Feed": 5010, "Veterinary": 5030, "Supplies": 5050, "Loan Interest": 5140, "Owner's Draw": 3020}
AMB_ENTERPRISE = {"Overhead": "Infrastructure", "Hens": "Eggs", "Cattle": "Cow-calf"}
NEW_ACCOUNTS = [  # (account, name, type, note)
    (1700, "Equipment", "Asset", "Equipment"),
    (2390, "Example Credit Union loan (tractor)", "Liability", ""),
]
LINE_ACCT = {"16": 5010, "31": 5030, "28": 5040, "25": 5050}   # Schedule F line -> account

VENDOR_ALIASES = {"acmefeed": "acmefeed", "springfieldvet": "springfieldvet", "hay": "hay"}
ENTRY_KEY_WORDS = [("hay", "hay"), ("mileage", "mileage")]
ACCT_ENTERPRISE = {1500: "Cow-calf", 1520: "Eggs"}
SALE_WORD, SALE_ENTERPRISE = "pigs", "Pigs"
AMBROOK_NOTE = "As recorded in the prior year's export."

PROPOSE_WORDS = ("egg", "hen")   # a line whose description has one of these -> PROPOSE_ENT["by_word"]
PROPOSE_ENT = {"by_word": "Eggs", "feed_vet": "Cow-calf", "other": "Infrastructure"}   # untagged 2026 lines

OPEN_STATUS = {"To do": "open", "Check": "open", "Ask preparer": "waiting", "Done": "closed"}


def seed_decisions(c, wbd, herd_diffs, matched, today):
    """The workbook's open items as D-items (the owner's numbering); wording is the owner's, so the real
    file carries it. This example records each open item as written."""
    from skills import books as B
    for num, item, need, status in wbd["open_items"]:
        B.add_decision(c, topic=item, question=need, book=2030, status=OPEN_STATUS.get(str(status).strip(), "open"),
                       origin=f"workbook open item {num} ({status})", source=f"{SRC_WB} open items",
                       source_id=f"item{num}")

"""Import the original demo data documents without unpacking the archive to disk."""

import argparse
import json
import re
import subprocess
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from app.bank_data import SOURCE_PATH, BankSource


WORD = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
NULL_TOKEN = re.compile(r'("(?:[^"\\]|\\.)*")|\bNULL\b')
HISTORY = re.compile(r"/Документы клиента ([0-9]+)\.docx$")


def read_document(archive, member):
    raw = subprocess.check_output(["bsdtar", "-xOf", str(archive), member])
    with ZipFile(BytesIO(raw)) as document:
        return ElementTree.fromstring(document.read("word/document.xml"))


def paragraphs(node):
    return ["".join(item.text or "" for item in paragraph.findall(".//w:t", WORD))
            for paragraph in node.findall(".//w:p", WORD)]


def embedded_json(node):
    text = paragraphs(node)
    start = next(index for index, line in enumerate(text) if line.strip() == "{")
    raw = "\n".join(text[start:]).lstrip()
    normalized = NULL_TOKEN.sub(lambda match: match[1] or "null", raw)
    return json.JSONDecoder().raw_decode(normalized)[0]


def table(node):
    rows = node.findall(".//w:tr", WORD)
    return [["".join(paragraphs(cell)).strip() for cell in row.findall("w:tc", WORD)] for row in rows[1:]]


def read_archive(path):
    members = subprocess.check_output(["bsdtar", "-tf", str(path)], text=True).splitlines()

    def named(name):
        member, = (item for item in members if item.endswith("/" + name))
        return read_document(path, member)

    counterparties = named("Контрагенты список.docx")
    raw = {
        "clients": embedded_json(named("Клиенты список.docx"))["clients"],
        "counterparties": embedded_json(counterparties)["counterparties"],
        "links": [{"clientId": int(client), "counterpartyId": party} for client, party in table(counterparties)],
        "balances": [
            {"clientId": int(client), "accountNumber": account,
             "balance": f"{Decimal(amount.replace(' ', '').replace(',', '.')):.2f}"}
            for client, account, amount in table(named("Балансы счетов.docx"))
        ],
        "history": [
            {"clientId": int(match[1]), "documents": embedded_json(read_document(path, member))["documents"]}
            for member in sorted(members) if (match := HISTORY.search(member))
        ],
    }
    return BankSource.model_validate_json(json.dumps(raw, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, default=SOURCE_PATH)
    parser.add_argument("--check", action="store_true", help="Compare instead of writing")
    args = parser.parse_args()
    source = read_archive(args.archive.resolve(strict=True))
    contents = source.model_dump_json(indent=2) + "\n"
    if args.check:
        if args.output.read_text(encoding="utf-8") != contents:
            parser.exit(1, f"Fixture differs from archive: {args.output}\n")
    else:
        args.output.write_text(contents, encoding="utf-8")
    print(f"{len(source.clients)} clients, {len(source.counterparties)} counterparties, "
          f"{len(source.balances)} balances, {sum(len(group.documents) for group in source.history)} documents")
    print(f"{sum(1 for _ in source.integrity_issues())} source discrepancies preserved")


if __name__ == "__main__":
    main()

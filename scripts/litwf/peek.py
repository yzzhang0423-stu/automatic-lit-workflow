"""Look inside a local tabular file (xlsx, csv, tsv, json) with the standard library only.

    litwf peek path/to/metadata.xlsx [--top 8] [--sheet 1]

Prints the header, the row count and the most frequent values of each column, so dataset facts
(classes, labels, outcome or event columns, patient counts) can be checked without openpyxl.
"""
from __future__ import annotations

import csv
import json
import re
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(path: Path, sheet: int = 1) -> list[list[str]]:
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
        name = f"xl/worksheets/sheet{sheet}.xml"
        if name not in z.namelist():
            sheets = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
            raise SystemExit(f"sheet {sheet} not found; available: {sheets}")
        rows = []
        for r in ET.fromstring(z.read(name)).iter(f"{{{NS['m']}}}row"):
            vals: dict[int, str] = {}
            for c in r.findall("m:c", NS):
                v = c.find("m:v", NS)
                t = c.get("t")
                if t == "s" and v is not None:
                    val = shared[int(v.text)]
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter(f"{{{NS['m']}}}t"))
                else:
                    val = v.text if v is not None else ""
                vals[_col_index(c.get("r", "A1"))] = val or ""
            if vals:
                rows.append([vals.get(i, "") for i in range(max(vals) + 1)])
        return rows


def read_any(path: Path, sheet: int = 1) -> list[list[str]]:
    suf = path.suffix.lower()
    if suf in (".xlsx", ".xlsm"):
        return read_xlsx(path, sheet)
    if suf in (".csv", ".tsv", ".txt"):
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            sample = f.read(4096)
            f.seek(0)
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;") if sample else csv.excel
            return [row for row in csv.reader(f, dialect)]
    if suf == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = next((v for v in data.values() if isinstance(v, list)), [data])
        keys = sorted({k for d in data if isinstance(d, dict) for k in d})
        return [keys] + [[str(d.get(k, "")) if isinstance(d, dict) else "" for k in keys] for d in data]
    raise SystemExit(f"unsupported file type: {suf} (xlsx, csv, tsv, json)")


def summarize(rows: list[list[str]], top: int = 8) -> dict:
    if not rows:
        return {"rows": 0, "columns": []}
    header, body = rows[0], rows[1:]
    cols = []
    for i, h in enumerate(header):
        vals = [r[i].strip() for r in body if i < len(r) and r[i].strip()]
        cnt = Counter(vals)
        cols.append({"name": h, "non_empty": len(vals), "distinct": len(cnt), "top": cnt.most_common(top)})
    return {"rows": len(body), "columns": cols}


def main(args) -> int:
    path = Path(args.file).expanduser()
    s = summarize(read_any(path, args.sheet), args.top)
    print(f"{path.name}: {s['rows']} data rows, {len(s['columns'])} columns")
    for c in s["columns"]:
        tops = ", ".join(f"{v} ({n})" for v, n in c["top"])
        print(f"- {c['name']}: {c['non_empty']} non-empty, {c['distinct']} distinct | {tops}")
    return 0

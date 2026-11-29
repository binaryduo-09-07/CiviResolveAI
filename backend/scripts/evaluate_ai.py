"""Summarize supplied human-labelled predictions; this script creates no labels."""
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

REQUIRED={"language","category_true","category_pred","priority_true","priority_pred","location_condition","image_condition"}


def accuracy(rows, actual, predicted):
    if not rows: return None
    return sum(row[actual].strip()==row[predicted].strip() for row in rows)/len(rows)


def main(path: Path) -> int:
    with path.open(newline="",encoding="utf-8-sig") as source:
        reader=csv.DictReader(source)
        missing=REQUIRED-set(reader.fieldnames or [])
        if missing:
            print(json.dumps({"error":"missing_columns","columns":sorted(missing)}));return 2
        rows=[row for row in reader if all((row.get(column) or "").strip() for column in REQUIRED)]
    if not rows:
        print(json.dumps({"rows":0,"metrics":None,"message":"No complete labelled rows supplied; no metrics computed."}));return 0
    report={"rows":len(rows),"source_file":path.name,"metrics":{"category_accuracy":accuracy(rows,"category_true","category_pred"),"priority_accuracy":accuracy(rows,"priority_true","priority_pred")},"groups":{}}
    for dimension in ("language","location_condition","image_condition"):
        groups=defaultdict(list)
        for row in rows:groups[row[dimension].strip()].append(row)
        report["groups"][dimension]={key:{"rows":len(group),"category_accuracy":accuracy(group,"category_true","category_pred"),"priority_accuracy":accuracy(group,"priority_true","priority_pred")} for key,group in sorted(groups.items())}
    print(json.dumps(report,indent=2,ensure_ascii=False));return 0


if __name__=="__main__":
    if len(sys.argv)!=2:
        print("Usage: python scripts/evaluate_ai.py path/to/labelled.csv",file=sys.stderr);raise SystemExit(2)
    raise SystemExit(main(Path(sys.argv[1])))

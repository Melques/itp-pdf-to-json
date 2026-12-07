"""Evaluate a frozen extraction on externally labelled rows, including blank controls."""
import argparse
import json
from pathlib import Path
from inventory import UNITS


def norm(value):
    return str(value or "").strip().lower().rstrip(".,")


def evaluate(folder, labels, engine, dpi, revision, thresholds):
    index={}
    for path in folder.glob(f"*-{engine}-{dpi}-{revision}.json"):
        page=json.loads(path.read_bytes())
        for row in page["rows"]:
            index[(page["sha256"],page["page"],row["row"])]=row
    scores=[]
    for threshold in thresholds:
        if not 0<=threshold<=1:
            raise ValueError("Threshold must be in [0,1]")
        exact=missing=false_accept=review=present=0
        observed=set()
        for label in labels:
            key=(label["sha256"],label["page"],label["row"])
            if key in observed:
                raise ValueError("Duplicate truth row")
            observed.add(key)
            row=index.get(key,{})
            missing+=not bool(row)
            raw=norm(row.get("unit_raw",row.get("unit","")))
            candidate=norm(row.get("unit_candidate",""))
            value=UNITS.get(raw)
            if value is None and candidate in UNITS and row.get("unit_score",0)>=threshold:
                value=UNITS[candidate]
            elif candidate in ("шт","шt") and ((candidate==raw=="шt") or
                    row.get("unit_crosscheck") in ("шт","шt")):
                value="шт."
            truth=norm(label["unit"])
            present+=bool(truth)
            exact+=bool(truth) and norm(value)==truth
            false_accept+=value is not None and norm(value)!=truth
            review+=value is None
        scores.append(dict(threshold=threshold,labels=len(labels),nonempty_units=present,
                           correct_nonempty=exact,wrong_accepted=false_accept,
                           needs_review=review,missing_rows=missing))
    return scores


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("pages",type=Path)
    p.add_argument("labels",type=Path)
    p.add_argument("--engine",default="paddle")
    p.add_argument("--dpi",type=int,default=216)
    p.add_argument("--revision",type=int,default=1)
    p.add_argument("--thresholds",type=float,nargs="+",default=[.8,.9,.95])
    a=p.parse_args()
    print(json.dumps(evaluate(a.pages,json.loads(a.labels.read_bytes()),a.engine,a.dpi,
                              a.revision,a.thresholds),indent=2))

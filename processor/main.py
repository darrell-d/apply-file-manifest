"""
Carries out a manifest of file operations on the run's Pennsieve dataset.

The manifest is the one interactive-review's file organizer writes: a list of
operations (create_folder, rename, move) a person did to the step's files, in
order. This app does the same to the packages in the dataset.

Pennsieve runs it with:

  INPUT_DIR          the folder holding manifest.json (anywhere below it)
  OUTPUT_DIR         where report/report.json is written
  DRY_RUN            "true": work everything out and report it, change nothing
  DATASET_FOLDER     the folder in the dataset the manifest's paths start
                     from. Empty: the folder the files were picked from,
                     when the manifest names the dataset view they came from
                     ("view"), else the top of the dataset
  EXECUTION_RUN_ID   the run, whose dataset is the one changed
  SESSION_TOKEN, REFRESH_TOKEN, PENNSIEVE_API_HOST, PENNSIEVE_API_HOST2
                     the platform's, to call the API as whoever started the run

Every operation is checked against the dataset before any is carried out
(plan.py), so a manifest that doesn't fit the dataset changes nothing. Exit 0
when done; anything else fails the step, and the log and the report say how
far it got.
"""
import json
import logging
import os
import sys

from processor.pennsieve import ApiError, Pennsieve
from processor.plan import PlanError, Tree, apply, check_result, picked_folder, plan

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger("apply-file-manifest")

# The output declared in app.yml.
REPORT = "report"


def find_manifest(input_dir):
    """The one manifest.json below INPUT_DIR."""
    found = []
    for dirpath, _, filenames in os.walk(input_dir, followlinks=True):
        found += [os.path.join(dirpath, name) for name in filenames if name == "manifest.json"]
    if len(found) != 1:
        raise PlanError(f"expected one manifest.json in the input, found {len(found)}")
    return found[0]


def describe(op):
    if op.get("op") == "create_folder":
        return f"create folder {op.get('path')!r}"
    if op.get("op") == "rename":
        return f"rename {op.get('path')!r} to {op.get('name')!r}"
    return f"move {op.get('path')!r} into {(op.get('to') or '/')!r}"


def run(api, cfg):
    """Plan the manifest's operations, apply them unless it's a dry run, and
    return (exit code, report)."""
    with open(find_manifest(cfg["input_dir"])) as f:
        manifest = json.load(f)
    operations = manifest.get("operations") or []
    dataset_id = cfg["dataset_id"] or api.run_dataset(cfg["run_id"])
    if not dataset_id:
        raise PlanError("the run has no dataset to change")
    # Files picked for a run arrive flat, without the folder they're in, so
    # the manifest's paths start from that folder, not the top of the
    # dataset. The view the manifest names says which folder it is.
    folder, view = cfg["folder"], manifest.get("view")
    if not folder and view:
        try:
            view_id, version = str(view["id"]), int(view["version"])
        except (TypeError, KeyError, ValueError):
            raise PlanError('the manifest\'s "view" needs an id and a version') from None
        folder = picked_folder(api.view_entries(view_id, version), dataset_id)
        log.info("the files were picked from %r in the dataset", folder or "/")
    report = {
        "dataset": dataset_id,
        "folder": folder,
        "dryRun": cfg["dry_run"],
        "operations": [{**op, "status": "not checked"} for op in operations],
    }
    log.info("dataset %s, folder %r: %d operation(s)%s", dataset_id, folder or "/", len(operations),
             " (dry run)" if cfg["dry_run"] else "")

    # 1. Plan: find what each operation means in the dataset. Changes nothing.
    tree = Tree(api, dataset_id)
    base = tree.find(tree.root, folder)
    if not base.folder:
        raise PlanError(f"{folder!r} isn't a folder of the dataset")
    steps = plan(tree, base, operations)
    check_result(tree, base, manifest.get("files"))
    # An operation that changes nothing here (a rename to the same name) has
    # no step.
    stepped = {id(step["operation"]) for step in steps}
    for op, entry in zip(operations, report["operations"]):
        entry["status"] = "planned" if id(op) in stepped else "nothing to do"
    for step in steps:
        log.info("planned: %s", describe(step["operation"]))
    if cfg["dry_run"]:
        log.info("dry run: nothing was changed")
        return 0, report

    # 2. Apply, in order. A failure stops it; what was done stays done.
    entries = {id(op): entry for op, entry in zip(operations, report["operations"])}

    def done(step):
        entry = entries[id(step["operation"])]
        entry["status"] = "done"
        entry["package"] = step["node"].id
        log.info("done: %s (%s)", describe(step["operation"]), step["node"].id)

    try:
        apply(api, dataset_id, steps, done)
    except ApiError as e:
        failed = next(entry for entry in report["operations"] if entry["status"] == "planned")
        failed["status"] = "failed"
        report["error"] = str(e)
        finished = sum(1 for entry in report["operations"] if entry["status"] == "done")
        log.error("stopped after %d of %d change(s): %s", finished, len(steps), e)
        return 1, report
    log.info("all %d change(s) made", len(steps))
    return 0, report


def write_report(output_dir, report):
    folder = os.path.join(output_dir, REPORT)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "report.json"), "w") as out:
        json.dump(report, out, indent=2)


def main():
    cfg = {
        "input_dir": os.environ.get("INPUT_DIR"),
        "output_dir": os.environ.get("OUTPUT_DIR"),
        "dry_run": os.environ.get("DRY_RUN", "false").strip().lower() == "true",
        "folder": os.environ.get("DATASET_FOLDER", "").strip().strip("/"),
        "run_id": os.environ.get("EXECUTION_RUN_ID", ""),
        # Only for running outside a workflow: in one, the dataset is the run's.
        "dataset_id": os.environ.get("DATASET_ID", ""),
    }
    if not cfg["input_dir"] or not cfg["output_dir"]:
        log.error("INPUT_DIR and OUTPUT_DIR must be set")
        return 2
    # A compliant-mode compute node gives its steps no way out to the
    # internet, and the Pennsieve API is only reachable that way.
    if os.environ.get("DEPLOYMENT_MODE") == "compliant":
        log.error("nothing was changed: this compute node is in compliant mode, where a step has no internet "
                  "access and so can't reach the Pennsieve API. Run the workflow on a secure-mode compute node.")
        return 1
    token = os.environ.get("SESSION_TOKEN", "")
    if not token:
        log.error("SESSION_TOKEN must be set")
        return 2
    api = Pennsieve(
        os.environ.get("PENNSIEVE_API_HOST", "https://api.pennsieve.io"),
        os.environ.get("PENNSIEVE_API_HOST2", "https://api2.pennsieve.io"),
        token,
        os.environ.get("REFRESH_TOKEN", ""),
    )
    try:
        code, report = run(api, cfg)
    except (PlanError, ApiError) as e:
        # Nothing was changed: this is before the first change.
        log.error("nothing was changed: %s", e)
        write_report(cfg["output_dir"], {"error": str(e), "operations": []})
        return 1
    write_report(cfg["output_dir"], report)
    return code


if __name__ == "__main__":
    sys.exit(main())

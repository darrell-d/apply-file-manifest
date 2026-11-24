"""Carrying out a manifest on a dataset: what changes, and what stops it
before anything does."""

import json
import os
import tempfile
import unittest

from processor.main import run
from processor.plan import PlanError, picked_folder
from tests.fakes import FakeDataset

DATASET = ["notes.txt", "raw/scan a.csv", "raw/scan_b.csv", "sub-01/volumes.csv", "study/raw/x.csv"]

# What interactive-review's file organizer writes.
OPERATIONS = [
    {"op": "rename", "kind": "folder", "path": "raw", "name": "source"},
    {"op": "rename", "kind": "file", "path": "source/scan a.csv", "name": "scan_a.csv"},
    {"op": "create_folder", "path": "archive"},
    {"op": "move", "kind": "file", "path": "notes.txt", "to": "archive"},
    {"op": "move", "kind": "folder", "path": "archive", "to": "source"},
    {"op": "move", "kind": "file", "path": "source/scan_b.csv", "to": ""},
]


class ApplyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.input_dir = os.path.join(tmp.name, "input")
        self.output_dir = os.path.join(tmp.name, "output")

    def run_manifest(self, api, operations, files=None, dry_run=False, folder="", view=None):
        # As a workflow hands it over: in the manifest output's own folder.
        manifest = {"version": 1, "operations": operations, "files": files or []}
        if view:
            manifest["view"] = view
        os.makedirs(os.path.join(self.input_dir, "manifest"), exist_ok=True)
        with open(os.path.join(self.input_dir, "manifest", "manifest.json"), "w") as f:
            json.dump(manifest, f)
        cfg = {"input_dir": self.input_dir, "output_dir": self.output_dir, "dry_run": dry_run, "folder": folder,
               "run_id": "run-1", "dataset_id": ""}
        return run(api, cfg)

    def written(self):
        """The files in the placeholders output, as paths."""
        root = os.path.join(self.output_dir, "placeholders")
        return sorted(
            os.path.relpath(os.path.join(d, name), root) for d, _, names in os.walk(root) for name in names
        )

    def test_operations_are_carried_out_in_order(self):
        api = FakeDataset(DATASET)
        code, report = self.run_manifest(api, OPERATIONS, files=[
            {"from": "raw/scan a.csv", "to": "source/scan_a.csv"},
            {"from": "notes.txt", "to": "source/archive/notes.txt"},
            {"from": "raw/scan_b.csv", "to": "scan_b.csv"},
        ])
        self.assertEqual(code, 0)
        self.assertEqual(api.paths(), [
            "scan_b.csv", "source/archive/notes.txt", "source/scan_a.csv", "study/raw/x.csv", "sub-01/volumes.csv",
        ])
        self.assertEqual([call[0] for call in api.calls], ["rename", "rename", "create_folder", "move", "move", "move"])
        self.assertEqual({entry["status"] for entry in report["operations"]}, {"done"})
        # The folder the manifest made is known by its new id afterwards.
        self.assertTrue(report["operations"][2]["package"].startswith("N:collection:"))

    def test_a_dry_run_plans_everything_and_changes_nothing(self):
        api = FakeDataset(DATASET)
        code, report = self.run_manifest(api, OPERATIONS, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual(api.calls, [])
        self.assertEqual({entry["status"] for entry in report["operations"]}, {"planned"})
        self.assertTrue(report["dryRun"])

    def test_paths_start_from_the_dataset_folder(self):
        api = FakeDataset(DATASET)
        code, _ = self.run_manifest(api, [{"op": "rename", "kind": "folder", "path": "raw", "name": "source"}], folder="study")
        self.assertEqual(code, 0)
        self.assertIn("study/source/x.csv", api.paths())
        self.assertIn("raw/scan a.csv", api.paths())

    # Files picked for a run arrive flat (files/a.mef), whatever folder of
    # the dataset they're in (ieeg/a.mef).
    def picked(self, *sources, dataset="N:dataset:1"):
        return [
            {"cratePath": "files/" + s.split("/")[-1], "sourcePath": s, "datasetId": dataset} for s in sources
        ] + [{"cratePath": "metadata/files.csv", "sourcePath": "", "datasetId": dataset}]

    def test_paths_start_from_the_folder_the_files_were_picked_from(self):
        api = FakeDataset(["ieeg/a.mef", "ieeg/b.mef", "notes.txt"])
        api.views[("view-1", 2)] = self.picked("ieeg/a.mef", "ieeg/b.mef")
        code, report = self.run_manifest(api, [
            {"op": "create_folder", "path": "archive"},
            {"op": "move", "kind": "file", "path": "a.mef", "to": "archive"},
            {"op": "rename", "kind": "file", "path": "b.mef", "name": "b2.mef"},
        ], files=[{"from": "a.mef", "to": "archive/a.mef"}, {"from": "b.mef", "to": "b2.mef"}],
            view={"id": "view-1", "version": 2})
        self.assertEqual(code, 0)
        self.assertEqual(api.paths(), ["ieeg/archive/a.mef", "ieeg/b2.mef", "notes.txt"])
        self.assertEqual(report["folder"], "ieeg")

    def test_files_picked_from_several_folders_change_nothing(self):
        api = FakeDataset(["ieeg/a.mef", "raw/b.mef"])
        api.views[("view-1", 1)] = self.picked("ieeg/a.mef", "raw/b.mef")
        with self.assertRaises(PlanError) as raised:
            self.run_manifest(api, [{"op": "rename", "path": "a.mef", "name": "c.mef"}], view={"id": "view-1", "version": 1})
        self.assertIn("more than one folder of the dataset ('ieeg', 'raw')", str(raised.exception))
        self.assertEqual(api.calls, [])

    def test_a_dataset_folder_that_is_set_is_used_as_it_is(self):
        api = FakeDataset(DATASET)
        code, _ = self.run_manifest(api, [{"op": "rename", "kind": "folder", "path": "raw", "name": "source"}],
                                    folder="study", view={"id": "view-1", "version": 1})
        self.assertEqual(code, 0)
        self.assertIn("study/source/x.csv", api.paths())
        self.assertEqual(api.view_calls, [])

    def test_a_view_the_manifest_does_not_name_properly_changes_nothing(self):
        api = FakeDataset(DATASET)
        with self.assertRaises(PlanError):
            self.run_manifest(api, OPERATIONS, view={"id": "view-1"})
        self.assertEqual(api.calls, [])

    def test_where_picked_files_are_in_the_dataset(self):
        ds = "N:dataset:1"
        self.assertEqual(picked_folder(self.picked("a.mef", "b.mef"), ds), "")
        self.assertEqual(picked_folder(self.picked("study/ieeg/a.mef"), ds), "study/ieeg")
        self.assertEqual(picked_folder([], ds), "")
        # A picked folder arrives with its own name, from wherever it is.
        folder = [{"cratePath": "files/raw/a.csv", "sourcePath": "study/raw/a.csv", "datasetId": ds}]
        self.assertEqual(picked_folder(folder, ds), "study")
        with self.assertRaises(PlanError) as raised:
            picked_folder(self.picked("ieeg/a.mef", dataset="N:dataset:2"), ds)
        self.assertIn("another dataset", str(raised.exception))
        renamed = [{"cratePath": "files/a.mef", "sourcePath": "ieeg/other.mef", "datasetId": ds}]
        with self.assertRaises(PlanError):
            picked_folder(renamed, ds)

    # A placeholder (create_file) stands in for a file that is missing. The
    # API can't make a file, so it's written to the placeholders output.
    ESDS = [
        {"op": "create_folder", "path": "primary"},
        {"op": "create_folder", "path": "primary/sub-1"},
        {"op": "rename", "kind": "file", "path": "a.mef", "name": "A1.mef"},
        {"op": "move", "kind": "file", "path": "A1.mef", "to": "primary/sub-1"},
        {"op": "create_file", "path": ".dataset_description.json", "for": "dataset_description.json"},
        {"op": "create_file", "path": "primary/sub-1/.sessions.tsv", "for": "sub-1_sessions.tsv"},
        {"op": "rename", "kind": "file", "path": "primary/sub-1/.sessions.tsv", "name": ".sub-1_sessions.tsv"},
    ]

    def test_placeholders_are_written_out_at_their_paths_in_the_dataset(self):
        api = FakeDataset(["raw mef/a.mef", "notes.txt"])
        api.views[("view-1", 1)] = self.picked("raw mef/a.mef")
        code, report = self.run_manifest(api, self.ESDS, view={"id": "view-1", "version": 1})
        self.assertEqual(code, 0)
        self.assertEqual(api.paths(), ["notes.txt", "raw mef/primary/sub-1/A1.mef"])
        # Only the real changes went to the API: two folders, a rename, a move.
        self.assertEqual([call[0] for call in api.calls], ["create_folder", "create_folder", "rename", "move"])
        # Below the folder the files were picked from: the dataset target
        # puts that folder back in front (its target folder).
        self.assertEqual(self.written(), [".dataset_description.json", "primary/sub-1/.sub-1_sessions.tsv"])
        self.assertEqual(report["placeholders"], [".dataset_description.json", "primary/sub-1/.sub-1_sessions.tsv"])
        self.assertEqual(report["folder"], "raw mef")
        self.assertEqual({entry["status"] for entry in report["operations"]}, {"done"})
        with open(os.path.join(self.output_dir, "placeholders", ".dataset_description.json")) as f:
            self.assertEqual(f.read(), "Placeholder: dataset_description.json has not been added yet.\n")

    def test_placeholders_for_the_top_of_the_dataset_have_their_whole_path(self):
        api = FakeDataset(["a.mef"])
        code, report = self.run_manifest(api, self.ESDS)
        self.assertEqual(code, 0)
        self.assertEqual(self.written(), [".dataset_description.json", "primary/sub-1/.sub-1_sessions.tsv"])
        self.assertEqual(report["folder"], "")

    def test_a_dry_run_writes_no_placeholders(self):
        api = FakeDataset(["a.mef"])
        code, report = self.run_manifest(api, self.ESDS, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual(api.calls, [])
        self.assertEqual(self.written(), [])
        self.assertEqual({entry["status"] for entry in report["operations"]}, {"planned"})

    def test_a_placeholder_where_something_is_changes_nothing(self):
        api = FakeDataset(["a.mef", ".dataset_description.json"])
        with self.assertRaises(PlanError) as raised:
            self.run_manifest(api, self.ESDS)
        self.assertIn("operation 5", str(raised.exception))
        self.assertEqual(api.calls, [])
        self.assertEqual(self.written(), [])

    def test_a_failure_part_way_writes_no_placeholders(self):
        api = FakeDataset(["a.mef"])
        api.fail_on = 2
        code, report = self.run_manifest(api, self.ESDS)
        self.assertEqual(code, 1)
        self.assertEqual(self.written(), [])
        self.assertNotIn("placeholders", report)
        self.assertEqual([entry["status"] for entry in report["operations"]],
                         ["done", "failed", "planned", "planned", "planned", "planned", "planned"])

    def test_a_failure_after_a_placeholder_is_not_blamed_on_it(self):
        api = FakeDataset(["a.mef"])
        api.fail_on = 1
        code, report = self.run_manifest(api, [self.ESDS[4], self.ESDS[2]])
        self.assertEqual(code, 1)
        self.assertEqual([entry["status"] for entry in report["operations"]], ["to write", "failed"])
        self.assertEqual(self.written(), [])

    def test_a_manifest_that_does_not_fit_the_dataset_changes_nothing(self):
        cases = {
            "a path that isn't there": [OPERATIONS[0], {"op": "rename", "path": "raw/scan a.csv", "name": "x.csv"}],
            "a name already taken": [OPERATIONS[0], {"op": "rename", "path": "source/scan a.csv", "name": "scan_b.csv"}],
            "a folder that already exists": [OPERATIONS[0], {"op": "create_folder", "path": "sub-01"}],
            "a move into a file": [OPERATIONS[0], {"op": "move", "path": "notes.txt", "to": "source/scan_b.csv"}],
            "a move onto a taken name": [{"op": "create_folder", "path": "raw/sub-01"}, {"op": "move", "path": "sub-01", "to": "raw"}],
            "a folder into itself": [OPERATIONS[0], {"op": "move", "path": "source", "to": "source"}],
            "a file the manifest calls a folder": [OPERATIONS[0], {"op": "rename", "kind": "folder", "path": "notes.txt", "name": "n"}],
            "an operation this app doesn't do": [OPERATIONS[0], {"op": "delete", "path": "notes.txt"}],
        }
        for name, operations in cases.items():
            api = FakeDataset(DATASET)
            with self.assertRaises(Exception, msg=name) as raised:
                self.run_manifest(api, operations)
            self.assertIn("operation 2", str(raised.exception), name)
            self.assertEqual(api.calls, [], name)

    def test_a_result_the_operations_do_not_give_changes_nothing(self):
        api = FakeDataset(DATASET)
        with self.assertRaises(Exception) as raised:
            self.run_manifest(api, OPERATIONS[:1], files=[{"from": "raw/scan a.csv", "to": "source/scan_a.csv"}])
        self.assertIn("would not exist", str(raised.exception))
        self.assertEqual(api.calls, [])

    def test_a_failure_part_way_stops_and_says_how_far_it_got(self):
        api = FakeDataset(DATASET)
        api.fail_on = 3
        code, report = self.run_manifest(api, OPERATIONS)
        self.assertEqual(code, 1)
        self.assertEqual([entry["status"] for entry in report["operations"]],
                         ["done", "done", "failed", "planned", "planned", "planned"])
        self.assertEqual(len(api.calls), 2)
        self.assertIn("the API said no", report["error"])

    def test_an_operation_that_changes_nothing_is_not_sent(self):
        api = FakeDataset(DATASET)
        code, report = self.run_manifest(api, [
            {"op": "rename", "path": "notes.txt", "name": "notes.txt"},
            {"op": "move", "path": "notes.txt", "to": ""},
        ])
        self.assertEqual(code, 0)
        self.assertEqual(api.calls, [])
        self.assertEqual({entry["status"] for entry in report["operations"]}, {"nothing to do"})


if __name__ == "__main__":
    unittest.main()

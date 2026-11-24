"""A dataset in memory, with the calls the app makes to Pennsieve."""

from processor.pennsieve import ApiError


class FakeDataset:
    def __init__(self, paths):
        """paths: files ("raw/a.csv") and folders ("empty/", with the slash)."""
        self.nodes = {}   # id -> {"name", "folder", "parent"}
        self.calls = []   # every change asked for, in order
        self.fail_on = None
        self.views = {}   # (view id, version) -> its entries
        self.view_calls = []
        self._next = 0
        for path in paths:
            parent = None
            parts = [p for p in path.split("/") if p]
            for i, part in enumerate(parts):
                folder = i < len(parts) - 1 or path.endswith("/")
                parent = self._child(parent, part) or self._add(part, folder, parent)

    def _add(self, name, folder, parent):
        self._next += 1
        id = f"N:{'collection' if folder else 'package'}:{self._next}"
        self.nodes[id] = {"name": name, "folder": folder, "parent": parent}
        return id

    def _child(self, parent, name):
        return next((i for i, n in self.nodes.items() if n["parent"] == parent and n["name"] == name), None)

    def _change(self, call):
        if self.fail_on == len(self.calls) + 1:
            raise ApiError("the API said no")
        self.calls.append(call)

    def paths(self):
        """Every file and empty folder, as paths."""
        def path(id):
            node = self.nodes[id]
            return (path(node["parent"]) + "/" if node["parent"] else "") + node["name"]
        parents = {n["parent"] for n in self.nodes.values()}
        return sorted(path(i) + ("/" if n["folder"] else "") for i, n in self.nodes.items() if i not in parents)

    # The API, as processor.pennsieve.Pennsieve has it.

    def run_dataset(self, run_id):
        return "N:dataset:1"

    def view_entries(self, view_id, version):
        self.view_calls.append((view_id, version))
        return self.views[(view_id, version)]

    def children(self, dataset_id, folder_id):
        return [
            {"id": i, "name": n["name"], "folder": n["folder"]}
            for i, n in self.nodes.items() if n["parent"] == folder_id
        ]

    def create_folder(self, dataset_id, name, parent_id):
        self._change(("create_folder", name, parent_id))
        return self._add(name, True, parent_id)

    def rename(self, package_id, name):
        self._change(("rename", package_id, name))
        self.nodes[package_id]["name"] = name

    def move(self, package_id, destination_id):
        self._change(("move", package_id, destination_id))
        self.nodes[package_id]["parent"] = destination_id

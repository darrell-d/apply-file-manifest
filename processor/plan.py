"""Turning a manifest's operations into changes to a dataset.

Two passes, so a manifest that can't be carried out changes nothing:

  plan    walk the operations over a picture of the dataset's folders (read
          from the API as needed), finding the package each one means and
          checking it can be done. Nothing is changed.
  apply   make each planned change, in order.

A manifest's paths are relative: operation N's path is where the thing is
after operations 1..N-1. The picture is updated as the plan goes, which is
what makes those paths resolve.
"""

import posixpath


class PlanError(Exception):
    """An operation that can't be carried out on this dataset."""


class Node:
    """A file or folder in the picture of the dataset."""

    def __init__(self, id, name, folder, parent=None, children=None):
        self.id = id              # None for a folder the plan will create
        self.name = name
        self.folder = folder
        self.parent = parent
        self.children = children  # {name: Node}; None until read from the API
        # A file the manifest makes as a placeholder for one that's missing.
        # It isn't in the dataset, so nothing about it is sent to the API.
        self.placeholder = False


class Tree:
    def __init__(self, api, dataset_id):
        self.api = api
        self.dataset_id = dataset_id
        self.root = Node(None, "", True)

    def children(self, node):
        if node.children is None:
            node.children = {}
            for child in self.api.children(self.dataset_id, node.id):
                if child["name"] in node.children:
                    raise PlanError(f"two things are named {child['name']!r} in {self.path(node) or 'the dataset'}")
                node.children[child["name"]] = Node(child["id"], child["name"], child["folder"], node)
        return node.children

    def find(self, start, path):
        """The node at a path below start ("" is start itself)."""
        node = start
        for part in [p for p in path.split("/") if p]:
            if not node.folder or part not in self.children(node):
                raise PlanError(f"nothing is at {path!r}")
            node = self.children(node)[part]
        return node

    def path(self, node):
        parts = []
        while node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return "/".join(reversed(parts))


# A dataset view lists the files picked for a run under files/.
VIEW_FILES = "files/"


def picked_folder(entries, dataset_id):
    """The folder of the dataset a view's files were picked from.

    A view hands a step its files flat, as they were picked: files/a.mef,
    whatever folder a.mef is in (sourcePath, say ieeg/a.mef). The manifest's
    paths are the flat ones, so they only mean something in the dataset when
    every file is at <one folder>/<its flat path>. That folder is returned
    ("" for the top); files picked from several folders are refused."""
    folders = {}
    for entry in entries:
        crate, source = entry.get("cratePath") or "", entry.get("sourcePath") or ""
        if not crate.startswith(VIEW_FILES):
            continue  # the view's records and other metadata, not picked files
        if entry.get("datasetId") != dataset_id:
            raise PlanError(f"the view holds files of another dataset ({entry.get('datasetId')})")
        flat = crate[len(VIEW_FILES):]
        if source == flat:
            folder = ""
        elif source.endswith("/" + flat):
            folder = source[: -len(flat) - 1]
        else:
            raise PlanError(f"{flat!r} is {source!r} in the dataset, which isn't that path in any folder")
        folders.setdefault(folder, flat)
    if len(folders) > 1:
        names = ", ".join(repr(f or "/") for f in sorted(folders))
        raise PlanError(
            f"the files were picked from more than one folder of the dataset ({names}), so the manifest's "
            "paths don't say where each one is. Pick files from one folder, or set DATASET_FOLDER"
        )
    return next(iter(folders), "")


def plan(tree, base, operations):
    """Check every operation against the tree, below the folder base, and
    return the steps to apply: [{"operation", "do", ...nodes}]. The tree ends
    up as the dataset would."""
    steps = []
    for n, op in enumerate(operations, start=1):
        try:
            what, path = op.get("op"), op.get("path") or ""
            if what in ("create_folder", "create_file"):
                parent, name = tree.find(base, posixpath.dirname(path)), posixpath.basename(path)
                if not parent.folder:
                    raise PlanError(f"{posixpath.dirname(path)!r} isn't a folder")
                if not name or name in tree.children(parent):
                    raise PlanError(f"{path!r} already exists")
                folder = what == "create_folder"
                node = Node(None, name, folder, parent, {} if folder else None)
                node.placeholder = not folder
                parent.children[name] = node
                steps.append({"operation": op, "do": what, "node": node, "parent": parent, "name": name})
                continue

            node = tree.find(base, path)
            if node is base:
                raise PlanError("an operation needs a path")
            if op.get("kind") and (op["kind"] == "folder") != node.folder:
                raise PlanError(f"{path!r} is a {'folder' if node.folder else 'file'} here, not a {op['kind']}")
            if what == "rename":
                name = op.get("name") or ""
                if not name or "/" in name:
                    raise PlanError(f"{name!r} isn't a name")
                if name != node.name:
                    siblings = tree.children(node.parent)
                    if name in siblings:
                        raise PlanError(f"{name!r} already exists next to {path!r}")
                    del siblings[node.name]
                    siblings[name] = node
                    node.name = name
                    steps.append({"operation": op, "do": "rename", "node": node, "name": name})
            elif what == "move":
                dest = tree.find(base, op.get("to") or "")
                if not dest.folder:
                    raise PlanError(f"{op.get('to')!r} isn't a folder")
                above = dest
                while above is not None:
                    if above is node:
                        raise PlanError("a folder can't go inside itself")
                    above = above.parent
                if dest is not node.parent:
                    if node.name in tree.children(dest):
                        raise PlanError(f"{node.name!r} already exists in {op.get('to') or 'the top folder'!r}")
                    del node.parent.children[node.name]
                    dest.children[node.name] = node
                    node.parent = dest
                    steps.append({"operation": op, "do": "move", "node": node, "dest": dest})
            else:
                raise PlanError(f"{what!r} isn't an operation this app carries out")
        except PlanError as e:
            raise PlanError(f"operation {n} ({op.get('op')} {op.get('path')!r}): {e}") from None
    return steps


def check_result(tree, base, files):
    """The manifest's "files" says where each file should be once its
    operations are done: check the planned tree agrees, before anything is
    changed."""
    for f in files or []:
        try:
            node = tree.find(base, f["to"])
        except PlanError:
            raise PlanError(f"after the operations, {f['to']!r} (from {f['from']!r}) would not exist") from None
        if node.folder:
            raise PlanError(f"after the operations, {f['to']!r} would be a folder")


def apply(api, dataset_id, steps, done):
    """Make each planned change, calling done(step) after each. A folder the
    plan made gets its id when it's created, so later steps can use it. A
    placeholder is only in the plan's picture: the API can't make a file, so
    it's written out afterwards (main.write_placeholders) from where the
    picture has it by then."""
    for step in steps:
        node = step["node"]
        if node.placeholder:
            pass
        elif step["do"] == "create_folder":
            node.id = api.create_folder(dataset_id, step["name"], step["parent"].id)
        elif step["do"] == "rename":
            api.rename(node.id, step["name"])
        else:
            api.move(node.id, step["dest"].id)
        done(step)

# apply-file-manifest

A Pennsieve app that carries out a manifest of file operations on the run's
dataset: creating folders, renaming, and moving files and folders. It is the
second half of a pair:

```
interactive-review            apply-file-manifest (this)
a person rearranges     ─▶    does the same to the
files in the browser          packages in the dataset
   manifest.json
```

[interactive-review](https://github.com/darrell-d/interactive-review) pauses a
workflow, lets a person rename and rearrange files, and writes what they did
as `manifest.json`. This app reads that manifest and makes the changes in
Pennsieve, as the person who started the run.

## The manifest it reads

```json
{
  "version": 1,
  "operations": [
    { "op": "rename", "kind": "folder", "path": "raw", "name": "source" },
    { "op": "create_folder", "path": "archive" },
    { "op": "move", "kind": "file", "path": "provenance.json", "to": "archive" }
  ],
  "files": [
    { "from": "provenance.json", "to": "archive/provenance.json" }
  ]
}
```

| Operation | Does | In Pennsieve |
|---|---|---|
| `create_folder` | makes the folder at `path` | `POST /packages` (a Collection) |
| `rename` | gives the file or folder at `path` the new `name` | `PUT /packages/{id}` |
| `move` | puts the file or folder at `path` into the folder `to` (`""` is the top) | `POST /data/move` |
| `create_file` | a placeholder for a file that is missing | none: written to the `placeholders` output (below) |

### Placeholders

interactive-review's "Arrange as an ESDS dataset" asks for a placeholder for
each file its layout expects but doesn't have: `.dataset_description.json`
for a missing `dataset_description.json`. The Pennsieve API can make a folder
but not a file, so this app writes each placeholder as a small text file to
`OUTPUT_DIR/placeholders/`, at its path below the folder the manifest's
paths start from: `placeholders/primary/sub-1/.sub-1_sessions.tsv` for files
picked from `raw mef`.

To get them into the dataset, link this step's **`placeholders`** output to
the workflow's **Pennsieve Dataset** target and set the target's folder to
that same folder (`raw mef`; the step's log names it). The target imports
them into the folders this step made. A dry run writes none.

Before v0.3.1 the paths were from the top of the dataset, which only worked
with an empty target folder.

Operations run in order, and each `path` is where the thing is after the
operations before it. `files`, when present, is where each file should be at
the end; the app checks its plan against it.

## How it runs

1. **Plan.** It reads the dataset's folders as needed and finds the package
   each operation means, keeping track of how earlier operations change the
   paths. Nothing is changed. If any operation can't be carried out (nothing
   at a path, a name already taken, a folder moved into itself) or the result
   wouldn't match `files`, it stops here and the dataset is untouched.
2. **Apply.** It makes each change, in order. A failure part way stops it;
   what was already done stays done, and the report says how far it got.

It writes `OUTPUT_DIR/report/report.json`: each operation with its status
(`done`, `planned`, `failed`, `nothing to do`) and the package it changed.

## Parameters

| Parameter | |
|---|---|
| `DRY_RUN` | `true` plans and reports without changing anything. Use it for a first run on a dataset. Default `false`. |
| `DATASET_FOLDER` | The folder in the dataset the manifest's paths start from. Empty (the default): the folder the files were picked from, when the manifest names the dataset view they came from (`view`); otherwise the top of the dataset. |

## Things to know

- **The manifest's paths must line up with the dataset's.** The manifest
  speaks in paths, not package ids: the paths the files had in the
  interactive step's input folder. Files picked for a run arrive there flat,
  without the folder they're in (`a.mef` for `ieeg/a.mef`). When the manifest
  names the dataset view the files came from (`"view": {"id", "version"}`,
  which interactive-review writes from v0.3.0), the app asks views-service
  where each file is and starts the paths from that folder (`ieeg`).
- **Files picked from several folders are refused.** Flat paths can't say
  which folder each file is in, so nothing is changed. Pick from one folder,
  or set `DATASET_FOLDER` yourself.
- If the paths don't line up, the plan fails and nothing is changed.
- **Names are matched exactly**, against the names packages have in
  Pennsieve.
- **It is not undone on failure.** The plan makes a failure during apply
  unlikely, but if the API refuses a change half way, the earlier changes
  stay. The operations are renames and moves, so they can be put back by hand.
- **It acts as the person who started the run**, with the session token the
  platform hands the step. That token is about an hour old at most when the
  run starts, and this step may run long after it (the step before it waits
  for a person), so an expired token is refreshed once with the run's refresh
  token.
- **It needs a compute node with internet access.** The Pennsieve API is
  reached over the internet, and a compliant-mode node gives its steps no way
  out. Run it on a secure-mode node; on a compliant one it stops at once and
  says so.
- **The dataset is the run's.** A manifest about files from another dataset
  isn't supported.

## Running it locally

```sh
make test       # unit tests: no network, nothing to install

# Plan sample-input's manifest against a real dataset. Changes nothing.
DATASET_ID=N:dataset:... make dry-run
```

`make dry-run` needs `mint-token` and Docker. Locally the app only ever
plans (`DRY_RUN=true` in `dev.env`); edit `sample-input/manifest/manifest.json`
to fit the dataset you point it at.

## Project structure

```
processor/
  main.py        # find the manifest, plan, apply unless DRY_RUN, write the report
  plan.py        # the picture of the dataset's folders; plan and apply
  pennsieve.py   # the API calls, and refreshing an expired session token
app.yml
Dockerfile
docker-compose.yml / dev.env / Makefile   # local dev
sample-input/    # an example manifest
tests/           # against a dataset in memory (tests/fakes.py) and a fake HTTP layer
```

## Publishing

As for any app: the Pennsieve GitHub App on the repository, then a release
(`v0.1.0` for the first).

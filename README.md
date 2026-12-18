[![PyPI Downloads](https://static.pepy.tech/personalized-badge/qgisprocess?period=total&units=INTERNATIONAL_SYSTEM&left_color=BLACK&right_color=GREEN&left_text=downloads)](https://pepy.tech/projects/qgisprocess)

# qgisprocess for Python

Discover and run QGIS Processing algorithms from Python or the terminal. The
library talks to QGIS through its standalone `qgis_process` command and works
with the tools, models and plugins available in the selected QGIS installation.

## Installation

Install QGIS separately and use Python 3.10 or later. This client uses the JSON
interface from QGIS 3.24 or later. The Processing catalog and provider
availability depend on the QGIS installation and profile.

```sh
python -m pip install qgisprocess
```

For a local checkout, install with `python -m pip install .`. The core has no
Python dependencies. Use `qgisprocess[vector]` for GeoPandas or
`qgisprocess[raster]` for Rasterio adapters.

The client uses `QGISPROCESS_PATH`, then searches `PATH` and the standard QGIS
locations on Windows and macOS. To select a specific installation, pass
`QgisProcess(executable=...)`. On Windows use the shipped
`bin/qgis_process-qgis.bat` or `bin/qgis_process-qgis-ltr.bat` launcher to set up
QGIS and its DLL paths. A direct executable also works with a prepared runtime.

## Python API

```python
from qgisprocess import QgisProcess

with QgisProcess() as qgis:
    print(qgis.version())
    print([a.id for a in qgis.search("buffer", provider="^native$")])
    print(qgis.describe("native:buffer").parameters["DISTANCE"])

    buffered = qgis.run("native:buffer", INPUT="points.gpkg", DISTANCE=10)
    centroids = qgis.run_from(
        buffered, "native:centroids", inputs={"OUTPUT": "centroids.gpkg"}
    )
    print(centroids.output("OUTPUT"))
```

- `algorithms()`, `providers()` and `plugins()` return typed catalog records.
  `describe()` returns the declared input and output types, default values and
  enumeration choices. `help_text()` returns QGIS's plain-text help.
- `run()` accepts keyword arguments or an `inputs` mapping. Use the mapping
  for model parameters with spaces or punctuation. Inputs can include QGIS
  layer URIs, paths, lists, dictionaries and enum labels. `Extent`, `Point`
  and `Color` provide typed values. Pass a model or script path wherever an
  algorithm ID is accepted, subject to the selected QGIS installation's support.
- `raw_json` accepts a QGIS Processing JSON document, including one exported
  by the QGIS desktop dialog. Use `project_path` and `ellipsoid` with
  structured inputs. An input set to `None` is omitted. QGIS supplies its own
  parameter defaults except for destinations allocated by the client.
- Missing destination parameters such as a vector sink get a unique temporary
  path, unless `auto_outputs=False`. Close the client, use a context manager,
  or call `result.cleanup()` to remove those files. Supply an explicit output
  path to keep it. `run_from(..., clean=True)` cleans the preceding result after
  a successful execution. Keep open datasets closed before cleanup on Windows.
- `Result` exposes the QGIS output mapping, `output()`, `output_at()`,
  `outputs_of_type()`, `log` and both subprocess streams. An unsuccessful exit
  or timeout raises `QgisCommandError`, which also exposes captured streams.
  `call()` gives direct access to other `qgis_process` commands.
- With the optional dependencies installed, `run()` accepts GeoDataFrames,
  GeoSeries and open Rasterio datasets. Access file-based outputs with
  `result.read_vector()` and `result.open_raster()`.
- Use `profile_dir=...` to select a separate QGIS configuration directory.
  `enable_plugins()` and `disable_plugins()` change the selected profile.
  After editing models, scripts or plugins in QGIS, call
  `qgis.configure(refresh=True)` to refresh the catalog and invalidate old
  help entries. Use `cache=False` to skip persistent metadata storage.
- `function(id, **fixed)` builds a reusable keyword-argument wrapper with the
  chosen inputs fixed. `timeout` applies to each QGIS subprocess and defaults
  to 120 seconds.

## Terminal

```sh
qgisprocess version
qgisprocess list buffer --provider native
qgisprocess help native:buffer --json
qgisprocess run native:buffer parameters.json
```

`parameters.json` uses the QGIS JSON structure. Use `-` or omit the filename
to read from stdin. Specify the destination you want the CLI to write.

```json
{
  "inputs": {
    "INPUT": "points.gpkg",
    "DISTANCE": 10,
    "OUTPUT": "buffers.gpkg"
  }
}
```

`python -m qgisprocess` provides the same commands.

## Build and validate a release

```sh
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

Run the unit tests from an installed checkout with
`python -m unittest discover -s tests -v`. Set `QGISPROCESS_TEST_EXECUTABLE`
to include the integration tests with a temporary QGIS profile.

To publish the generated distributions with your PyPI credentials, use
`python -m twine upload dist/*` or configure PyPI Trusted Publishing.

The project is licensed under GPL-3.0-or-later. Its API was informed by the
[R qgisprocess project](https://github.com/r-spatial/qgisprocess).

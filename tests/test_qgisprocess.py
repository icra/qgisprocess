import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from qgisprocess import (
    Extent, ProcessOutput, QgisCommandError, QgisNotFoundError, QgisProcess,
)
from qgisprocess.transport import invoke


PARAMETERS = {
    "INPUT": {"type": {"id": "source", "acceptable_values": ["str"]}},
    "OUTPUT": {"type": "sink"},
    "METHOD": {"type": {"id": "enum"}, "raw_definition": {"options": ["Round", "Flat"]}},
    "OPTIONS": {"type": "aggregates"},
    "EXTENT": {"type": "extent"},
}
HELP = {
    "algorithm_details": {"name": "Buffer", "short_description": "Buffer geometry"},
    "parameters": PARAMETERS,
    "outputs": {"OUTPUT": {"type": "outputVector"}},
}
CATALOG = {
    "providers": {
        "native": {"name": "QGIS native", "algorithms": {
            "native:buffer": {"name": "Buffer", "group": "Vector geometry"},
            "native:oldbuffer": {"name": "Old buffer", "deprecated": True},
        }},
        "model": {"name": "Models", "algorithms": {}},
    },
}


class ClientTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.launcher = self.root / "qgis_process"
        self.launcher.touch()
        self.calls = []
        self.enabled = False
        mocked = patch("qgisprocess.client.invoke", side_effect=self.fake_qgis)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.client = self.make_client()

    def make_client(self, **kwargs):
        client = QgisProcess(self.launcher, cache_dir=self.root / "cache", **kwargs)
        self.addCleanup(client.close)
        return client

    def fake_qgis(self, executable, args, *, env, timeout, stdin=None, check=True):
        self.calls.append((args, stdin))
        if args == ("--version",):
            return ProcessOutput((str(executable), *args), 0, b"QGIS 4.2.3-Test 'Test' (abcd)\n", b"")
        if "plugins" in args:
            if "enable" in args:
                self.enabled = True
            response = {"plugins": {"test_plugin": {"loaded": self.enabled}}}
        elif "list" in args:
            response = CATALOG
        elif "help" in args:
            response = HELP
        elif "run" in args:
            payload = json.loads(stdin)
            if payload["inputs"].get("INPUT") == "invalid":
                raise QgisCommandError(args, 1, "", "Invalid input")
            output = payload["inputs"].get("OUTPUT")
            if output:
                Path(output).touch()
            response = {"results": {"OUTPUT": output}, "log": {"status": "ok"}}
        else:
            raise AssertionError(args)
        return ProcessOutput((str(executable), *args), 0, json.dumps(response).encode(), b"")

    def count_calls(self, argument):
        return sum(argument in args for args, _ in self.calls)

    def test_discovery_catalog_and_types(self):
        self.assertEqual(self.calls, [])
        self.assertEqual(self.client.version(), "4.2.3-Test")
        self.assertEqual([a.id for a in self.client.search("BUFFER", group="geometry")], ["native:buffer"])
        self.assertEqual(len(self.client.algorithms()), 2)
        self.assertTrue(self.client.has_provider("model"))
        spec = self.client.describe("native:buffer")
        self.assertEqual(spec.parameters["METHOD"].options, ("Round", "Flat"))
        self.assertEqual(spec.outputs["OUTPUT"].type, "outputVector")

    def test_cache_reuse_and_refresh_invalidate_help(self):
        self.client.configure().describe("native:buffer")
        another = self.make_client()
        another.configure().describe("native:buffer")
        self.assertEqual(self.count_calls("list"), 1)
        self.assertEqual(self.count_calls("help"), 1)
        another.configure(refresh=True).describe("native:buffer")
        third = self.make_client()
        third.configure().describe("native:buffer")
        self.assertEqual(self.count_calls("list"), 2)
        self.assertEqual(self.count_calls("help"), 2)

    def test_closed_client_cannot_reuse_metadata(self):
        self.client.describe("native:buffer")
        self.client.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            self.client.describe("native:buffer")

    def test_nested_inputs_pipeline_and_ownership(self):
        result = self.client.run(
            "native:buffer", INPUT=self.root / "a.gpkg", METHOD="Flat",
            OPTIONS=[{"name": "a", "value": [1]}], EXTENT=Extent(1, 2, 3, 4, "EPSG:4326"),
        )
        temporary = Path(result.output())
        self.assertTrue(temporary.exists())
        self.assertEqual(result.inputs["METHOD"], 1)
        self.assertEqual(result.inputs["OPTIONS"], [{"name": "a", "value": [1]}])
        self.assertEqual(result.inputs["EXTENT"], "1,3,2,4[EPSG:4326]")
        self.assertEqual(result.outputs_of_type("outputVector"), dict(result.outputs))
        persistent = self.root / "final.gpkg"
        chained = self.client.run_from(result, "native:buffer", inputs={"OUTPUT": persistent}, clean=True)
        self.assertFalse(temporary.exists())
        self.assertEqual(Path(chained.output_at(0)), persistent)
        chained.cleanup()
        self.assertTrue(persistent.exists())

    def test_raw_json_and_strict_inputs(self):
        raw = b'{"inputs":{"INPUT":"raw","OUTPUT":null},"project_path":"example.qgz"}'
        self.assertIsNone(self.client.run("native:buffer", raw_json=raw).output())
        self.assertEqual(self.calls[-1][1], raw)
        with self.assertRaisesRegex(ValueError, "combined"):
            self.client.run("native:buffer", raw_json=raw, INPUT="conflict")
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.client.run("native:buffer", INPUT="raw", TYP0=3)
        with self.assertWarns(UserWarning):
            result = self.client.run("native:buffer", strict=False, INPUT="raw", TYP0=3, OUTPUT=None)
        self.assertNotIn("OUTPUT", result.inputs)
        self.assertNotIn("TYP0", result.inputs)

    def test_failure_removes_workspace(self):
        with self.assertRaises(QgisCommandError):
            self.client.run("native:buffer", INPUT="invalid")
        payload = json.loads(self.calls[-1][1])
        self.assertFalse(Path(payload["inputs"]["OUTPUT"]).parent.parent.exists())

    def test_fixed_wrapper_and_plugin_changes(self):
        execute = self.client.function("native:buffer", METHOD="Round")
        self.assertNotIn("METHOD", inspect.signature(execute).parameters)
        self.assertEqual(execute(INPUT="raw").inputs["METHOD"], 0)
        self.assertTrue(self.client.enable_plugins("test_plugin")[0].enabled)
        self.assertEqual(self.count_calls("list"), 1)


class TransportTests(unittest.TestCase):
    def test_timeout_and_process_metadata(self):
        output = invoke(Path(sys.executable), ("-S", "-c", "print('{\"value\": 3}')"),
                        env=os.environ, timeout=10)
        self.assertEqual(output.json(), {"value": 3})
        with self.assertRaises(QgisCommandError) as caught:
            invoke(Path(sys.executable), ("-S", "-c", "import time; time.sleep(20)"),
                   env=os.environ, timeout=0.1)
        self.assertEqual(caught.exception.timeout, 0.1)

    def test_explicit_missing_launcher(self):
        with tempfile.TemporaryDirectory() as root:
            client = QgisProcess(Path(root) / "missing-qgis")
            self.assertFalse(client.available())
            with self.assertRaises(QgisNotFoundError):
                client.version()


@unittest.skipUnless(os.environ.get("QGISPROCESS_TEST_EXECUTABLE"), "set QGISPROCESS_TEST_EXECUTABLE")
class IntegrationTests(unittest.TestCase):
    def test_catalog_vector_chain_and_gdal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {"APPDATA": str(root / "appdata"), "LOCALAPPDATA": str(root / "localappdata")}
            source = root / "point.geojson"
            source.write_text(json.dumps({
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
                "features": [{"type": "Feature", "properties": {"site": "A"},
                              "geometry": {"type": "Point", "coordinates": [0, 0]}}],
            }), encoding="utf-8")
            with QgisProcess(os.environ["QGISPROCESS_TEST_EXECUTABLE"], profile_dir=root / "profile",
                             env=env, cache_dir=root / "metadata") as qgis:
                self.assertTrue(qgis.has_algorithm("native:buffer"))
                buffered = qgis.run("native:buffer", INPUT=source, DISTANCE=10, END_CAP_STYLE="Round")
                temporary = Path(buffered.output())
                self.assertTrue(temporary.is_file())
                destination = root / "centro\u00efdes & result.geojson"
                qgis.run_from(buffered, "native:centroids", inputs={"OUTPUT": destination}, clean=True)
                self.assertFalse(temporary.exists())
                geometry = json.loads(destination.read_text(encoding="utf-8"))["features"][0]["geometry"]
                self.assertEqual(geometry["type"], "Point")
                self.assertTrue(all(abs(value) < 1e-8 for value in geometry["coordinates"][:2]))
                if qgis.has_algorithm("gdal:hillshade"):
                    elevation = root / "elevation.asc"
                    elevation.write_text(
                        "ncols 3\nnrows 3\nxllcorner 0\nyllcorner 0\ncellsize 1\nNODATA_value -9999\n"
                        "1 2 3\n4 5 6\n7 8 9\n", encoding="ascii",
                    )
                    shade = qgis.run("gdal:hillshade", INPUT=elevation)
                    self.assertTrue(Path(shade.output()).is_file())
            self.assertTrue(destination.is_file())

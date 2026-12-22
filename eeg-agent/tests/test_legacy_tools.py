"""Exercise legacy function bodies without eager import of every model weight."""
import ast
import json
from pathlib import Path
import types
import unittest


ROOT = Path(__file__).resolve().parents[2]


def legacy_function(file, name, namespace):
    tree = ast.parse((ROOT / "tools" / file).read_text(encoding="utf-8-sig"))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    function.decorator_list = []
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(file), "exec"), namespace)
    return namespace[name]


class Vector(list):
    def tolist(self):
        return list(self)


class Matrix:
    def __init__(self, rows):
        self.rows = rows

    def __getitem__(self, selection):
        if isinstance(selection, int):
            return Vector(self.rows[selection])
        rows, columns = selection
        indexes = range(len(self.rows)) if isinstance(rows, slice) else rows
        return Matrix([self.rows[i][columns] for i in indexes])

    def to(self, device):
        return self


class Probabilities:
    def __init__(self, inputs):
        self.inputs = inputs

    def __getitem__(self, key):
        row, column = key
        return types.SimpleNamespace(item=lambda: self.inputs.rows[row][0] + column / 100)


class LegacyToolRegression(unittest.TestCase):
    def test_nonleading_channel_subset_keeps_probability_labels_for_all_models(self):
        data = Matrix([[.1] * 8, [.2] * 8, [.3] * 8, [.4] * 8])
        fake_torch = types.SimpleNamespace(tensor=lambda x, **kw: x, float32=None,
                                           softmax=lambda x, **kw: Probabilities(x))
        for name in ("eyemMuscleModel_OneSecond", "seizureArtiBckgModel_OneSecond", "seizureNormalModel_OneSecond"):
            with self.subTest(tool=name):
                scope = {"List": list, "torch": fake_torch, "device": "cpu",
                         "getRegisteredData": lambda *args: data,
                         "name2index": {"A": 0, "B": 1, "C": 2, "D": 3},
                         "index2name": dict(enumerate("ABCD")),
                         "model_musle_eyem": lambda x: x, "model_seiz_arti_bckg": lambda x: x,
                         "model_seiz_normal": lambda x: x}
                function = legacy_function("singleChannel.py", name, scope)
                result = function(["D", "B"], 0, 1, {"fs": 8})[0]
                self.assertEqual(set(result) - {"duration"}, {"B", "D"})
                self.assertEqual(next(iter(result["B"].values())), .2)
                self.assertEqual(next(iter(result["D"].values())), .4)

    def test_reflected_samples_can_be_merged_as_json(self):
        scope = {"List": list, "getRegisteredData": lambda: Matrix([[1., 2., 3., 4.], [5., 6., 7., 8.]]),
                 "name2index": {"A": 0, "B": 1}}
        function = legacy_function("reflectData.py", "reflectData", scope)
        result = function(["B"], 0, 1, {"fs": 4})
        self.assertEqual(json.loads(json.dumps(result)), {"B": [5., 6., 7., 8.]})
        with self.assertRaisesRegex(ValueError, "1 second"):
            function(["A"], 0, 2, {"fs": 4})

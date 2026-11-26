from types import SimpleNamespace

import numpy as np
import pytest
from vtkmodules.util import numpy_support
from vtkmodules.vtkCommonDataModel import vtkImageData
from vtkmodules.vtkImagingCore import vtkImageMapToColors

from invesalius.data import slice_ as slice_module
from invesalius.data.slice_ import PLIST, WIDGET, Slice


def make_image(width, height, dtype=np.int16, components=1, allocate=True, choices=None):
    image = vtkImageData()
    image.SetDimensions(width, height, 1)
    if allocate:
        rng = np.random.default_rng(0)
        if choices is None:
            values = rng.integers(0, 256, width * height * components)
        else:
            values = rng.choice(choices, width * height * components)
        values = values.astype(dtype)
        if components > 1:
            values = values.reshape(-1, components)
        image.GetPointData().SetScalars(numpy_support.numpy_to_vtk(values, deep=True))
    return image


def pixels(image):
    return numpy_support.vtk_to_numpy(image.GetPointData().GetScalars()).copy()


@pytest.fixture
def slice_():
    s = Slice()
    s.matrix = np.random.default_rng(1).integers(0, 1000, (4, 64, 64), dtype=np.int16)
    s.spacing = (1.0, 1.0, 1.0)
    s.window_width = 400
    s.window_level = 40
    s.current_mask = SimpleNamespace(colour=(1.0, 0.0, 0.0))
    previous = (s.from_, getattr(s, "values", None), getattr(s, "nodes", None))
    yield s
    s.from_, s.values, s.nodes = previous


@pytest.mark.parametrize(
    ("width", "height", "single_threaded"),
    [(64, 64, True), (1024, 1024, True), (1025, 1024, False)],
)
def test_slice_filters_run_single_threaded_up_to_limit(width, height, single_threaded):
    algorithm = vtkImageMapToColors()
    default_threads = algorithm.GetNumberOfThreads()

    slice_module._configure_slice_filter_threads(
        algorithm, make_image(width, height, allocate=False)
    )

    expected = 1 if single_threaded else default_threads
    assert algorithm.GetNumberOfThreads() == expected


def _slice_steps(s):
    image = make_image(64, 64)
    # Values a mask slice actually holds (see Slice.do_threshold_to_a_slice).
    mask = make_image(64, 64, dtype=np.uint8, choices=[0, 1, 2, 253, 254, 255])
    watershed = make_image(64, 64, dtype=np.uint8, choices=[0, 1, 2])
    rgb = make_image(64, 64, dtype=np.uint8, components=3)
    rgba = make_image(64, 64, dtype=np.uint8, components=4)
    return {
        "ww_wl": lambda: s.do_ww_wl(image),
        "colour_image": lambda: s.do_colour_image(image),
        "colour_mask": lambda: s.do_colour_mask(mask, 0.5),
        "custom_colour": lambda: s.do_custom_colour(
            watershed,
            {0: (0.0, 0.0, 0.0, 0.0), 1: (0.0, 1.0, 0.0, 1.0), 2: (1.0, 0.0, 0.0, 1.0)},
        ),
        "blend": lambda: s.do_blend(rgb, rgba),
    }


@pytest.mark.parametrize("step", ["ww_wl", "colour_image", "colour_mask", "custom_colour", "blend"])
def test_slice_filters_are_single_threaded_with_unchanged_output(monkeypatch, slice_, step):
    run = _slice_steps(slice_)[step]

    monkeypatch.setattr(slice_module, "_configure_slice_filter_threads", lambda *args: None)
    expected = pixels(run())
    monkeypatch.undo()

    configured = []
    original = slice_module._configure_slice_filter_threads

    def spy(algorithm, imagedata):
        original(algorithm, imagedata)
        configured.append(algorithm.GetNumberOfThreads())

    monkeypatch.setattr(slice_module, "_configure_slice_filter_threads", spy)
    result = pixels(run())

    assert configured == [1]
    np.testing.assert_array_equal(result, expected)


@pytest.mark.parametrize("source", [PLIST, WIDGET])
def test_ww_wl_colour_tables_are_single_threaded(monkeypatch, slice_, source):
    slice_.from_ = source
    slice_.values = [(i, 255 - i, i // 2) for i in range(256)]
    slice_.nodes = [
        SimpleNamespace(value=0, colour=(0, 0, 0)),
        SimpleNamespace(value=1000, colour=(255, 255, 255)),
    ]
    configured = []
    original = slice_module._configure_slice_filter_threads

    def spy(algorithm, imagedata):
        original(algorithm, imagedata)
        configured.append(algorithm.GetNumberOfThreads())

    monkeypatch.setattr(slice_module, "_configure_slice_filter_threads", spy)
    slice_.do_ww_wl(make_image(64, 64))

    assert configured == [1]
